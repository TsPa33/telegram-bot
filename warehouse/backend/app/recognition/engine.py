"""CarPot Part Recognition Engine 2.0: one offer (any source adapter) -> explained, multi-dimensional result.

Pipeline (pure, no database or network):
  1. Input Normalizer      folded tokens, raw text kept                       (normalize)
  2. OEM Resolver          raw + scoped key + flags, several numbers split    (oem)
  3. Attribute Extractor   side / axle / level / pillar / door / unit / kit   (attributes)
  4. Candidate Generator   shared rules (exact phrase), lexicon, market title classifier, fuzzy (optional)
  5. Conflict Detector     context / head / function guards                   (guards)
  6. Collective evidence   other independent listings of the same scoped OEM  (collective)
  7. Catalogue evidence    OEM Registry first (OEM First: catalogue facts about the number, human decisions), then
                           brand-scoped OEM in stored catalogue exports (Oracle article graph / PartsBond EPC), optional
  8. Confidence Engine     a separate status per dimension: type, oem, attributes, compatibility, master mapping
  9. Evidence record       every input, rule, candidate, rejection and version that produced the decision

Statuses: VERIFIED, HIGH_CONFIDENCE, CANDIDATE, AMBIGUOUS, CONFLICT, UNRESOLVED, REJECTED. Only VERIFIED and
HIGH_CONFIDENCE are automatic; everything else waits for evidence or a person. No status is a probability.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.recognition import attributes as attrs
from app.recognition import equivalents, families, guards, lexicon as lex, oem as oemlib
from app.recognition.normalize import fold, phrase_key, tokens

ENGINE_VERSION = "carpot.recognition.engine.2.1.2"
STATUSES = ("VERIFIED", "HIGH_CONFIDENCE", "CANDIDATE", "AMBIGUOUS", "CONFLICT", "UNRESOLVED", "REJECTED")
AUTOMATIC = ("VERIFIED", "HIGH_CONFIDENCE")
# Thresholds fixed on the dev split (docs/recognition/CP01_BENCHMARK_REPORT.md); they are rule counts, not probabilities.
COLLECTIVE_MIN_INDEPENDENT = 3      # independent other listings naming the same type to lift a title-less offer to HIGH_CONFIDENCE
COLLECTIVE_MAX_DISSENT = 0          # independent listings naming another type tolerated before the OEM group is a conflict


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Sources:
    """Optional evidence sources. All may be absent; the engine never depends on them being complete."""
    collective: object | None = None          # app.recognition.collective.CollectiveIndex
    catalogue: object | None = None           # app.recognition.catalogue_index.CatalogueIndex
    images: object | None = None              # app.recognition.images.ImageEngine
    registry: object | None = None            # app.recognition.registry.OemRegistry (OEM First)
    knowledge: object | None = None           # app.recognition.knowledge.Knowledge: feedback decisions, disabled rules

    def fingerprints(self):
        """Versions of every connected source: a result is reusable only for the same sources (cache key)."""
        out = {}
        for name in ("collective", "catalogue", "registry", "knowledge"):
            src = getattr(self, name)
            if src is not None:
                fp = getattr(src, "fingerprint", None)
                out[name] = fp() if callable(fp) else "connected-unversioned"
        return out


class RecognitionEngine:
    def __init__(self, sources: Sources | None = None, *, use_market_classifier=True, use_fuzzy=False, lexicon=None,
                 use_proposed_types=True):
        from app.services.canonical_rules import MASTER_TYPES, RULE_FINGERPRINT, TYPES
        from app.services import market_classifier

        self.types = dict(TYPES)
        self.proposed_fn, self.proposed_ids, proposed_sha = {}, set(), None
        if use_proposed_types:
            from app.recognition import proposed_types
            self.proposed_fn, extra, proposed_sha = proposed_types.load()
            for tid, rec in extra.items():
                self.types.setdefault(tid, rec)
            self.proposed_ids = set(extra)
        self.by_name = {t["name"]: tid for tid, t in self.types.items()}
        self.master_ids = set(MASTER_TYPES.values())
        self.lexicon = lexicon or lex.load()
        missing = lex.validate(self.lexicon, set(self.by_name)) + equivalents.validate(set(self.by_name))
        if missing:
            raise ValueError("lexicon targets missing from the canonical vocabulary: " + ", ".join(missing))
        self.sources = sources or Sources()
        self.use_market = use_market_classifier
        self.fuzzy = None
        if use_fuzzy:
            from app.recognition.fuzzy import FuzzyMatcher
            self.fuzzy = FuzzyMatcher()
        self.versions = dict(engine=ENGINE_VERSION, lexicon=self.lexicon.version, lexicon_sha256=self.lexicon.sha256,
                             shared_rules=RULE_FINGERPRINT, market_classifier=market_classifier.VERSION, attributes=attrs.VERSION,
                             oem=oemlib.VERSION, guards=guards.VERSION, equivalents_sha256=equivalents.load()[2],
                             sources=self.sources.fingerprints(), proposed_types=proposed_sha,
                             families=families.fingerprint())
        self.disabled = set(getattr(self.sources.knowledge, "disabled_rules", ()) or ())
        self.version_key = hashlib.sha256(json.dumps(self.versions, sort_keys=True).encode()).hexdigest()[:16]

    @classmethod
    def for_benchmark(cls, collective=None):
        """No catalogue source: the reference labels come from PartsBond EPC / Oracle, so the engine must not see them."""
        return cls(Sources(collective=collective))

    # ------------------------------------------------------------------ candidates
    def _shared_and_market(self, offer, base):
        from app.services import aleto_evidence as ae

        o = dict(paths=offer.get("paths") or [])
        shared = ae.shared_types(o, base) if o["paths"] else set()
        if not o["paths"]:
            from app.services.canonical_rules import classify
            r = classify(dict(base, category="", subcategory=""))
            shared = {r["type_id"]} if r.get("type_id") else set()
        market = None
        if not shared and self.use_market:
            market = ae.market_type(o, base)
        return shared, market

    def _candidates(self, offer, toks):
        from app.services import aleto_evidence as ae

        base = dict(title=offer.get("title") or "", manufacturer=offer.get("manufacturer") or "",
                    model=ae.model_line(offer.get("model") or ""), oem=offer.get("oem") or "", article=str(offer.get("article") or ""))
        out = []
        shared, market = self._shared_and_market(offer, base)
        for tid in sorted(shared if "shared_rules" not in self.disabled else ()):
            out.append(dict(source="shared_rules", type_id=tid, name=self.types[tid]["name"], strength=3, rule="canonical_rules.exact_phrase"))
        if market and "market_classifier" not in self.disabled:
            out.append(dict(source="market_classifier", type_id=market, name=self.types[market]["name"], strength=1,
                            rule="market_classifier.prefix_or_alias"))
        hits = [r for r in self.lexicon.match(toks) if f"lexicon:{r.id}" not in self.disabled]
        if hits:
            top = hits[0].specificity
            for r in hits:
                if r.specificity < top:
                    break
                if r.no_type and r.target[1:] in self.proposed_fn:
                    # a recognised function without a Master type that CP-01.8 proposes as a canonical type
                    tid = self.proposed_fn[r.target[1:]]
                    out.append(dict(source="lexicon", type_id=tid, name=self.types[tid]["name"], strength=2, rule=f"lexicon:{r.id}",
                                    specificity=r.specificity, kind=r.kind, no_type=False, proposed=True))
                    continue
                out.append(dict(source="lexicon", type_id=None if r.no_type else self.by_name[r.target], name=r.target, strength=2,
                                rule=f"lexicon:{r.id}", specificity=r.specificity, kind=r.kind, no_type=r.no_type))
        if self.fuzzy and not out:
            f = self.fuzzy.best(" ".join(toks))
            if f:
                out.append(dict(source="fuzzy", type_id=f["type_id"], name=self.types[f["type_id"]]["name"], strength=0,
                                rule=f"fuzzy:{f['scorer']}:{f['score']}", phrase=f["phrase"]))
        return out

    # ------------------------------------------------------------------ main
    def recognise_offer(self, offer: dict, *, exclude_self=True) -> dict:
        title = offer.get("title") or ""
        make = offer.get("manufacturer") or ""
        toks = tokens(title)
        a = attrs.extract(title)
        entries = oemlib.parse(offer.get("oem") or "", make)
        cands = self._candidates(offer, toks)
        negative, rejected = [], []
        for c in cands:
            if c.get("no_type"):
                continue
            no_first = c["source"] == "lexicon" and not self._rule(c).first
            # a proposed type is the lexicon's own function (its ∅ target): the head check does not apply to it, exactly as it
            # never applied to the ∅ target; context guards (tailgate vs side door ...) still do
            reasons = guards.check(c["name"], toks, source=c["source"], skip=lex.LEAD_SKIP,
                                   head_check=False if c.get("proposed") else True if no_first else None)
            if reasons:
                c["blocked"] = reasons
                negative.append(dict(candidate=c["name"], source=c["source"], reasons=reasons))
        live = [c for c in cands if not c.get("blocked")]
        collective = self._collective(entries, offer, exclude_self) if "collective_oem" not in self.disabled else {}
        catalogue = self._catalogue(entries, offer)
        registry = self._registry(entries)
        type_res = self._decide_type(live, cands, collective, catalogue, rejected, toks)
        type_res = self._oem_first(type_res, registry)
        type_res = self._kit_check(type_res, a)
        type_res = self._phrase_decision(type_res, title)     # a person's verdict on this exact title is final
        oem_res = self._oem_status(entries, collective, catalogue, type_res, registry)
        attr_res = self._attribute_status(a, collective, catalogue)
        compat = self._compatibility(offer, a, catalogue, registry)
        mapping = self._master_mapping(type_res)
        mapping["placement_key"] = "|".join([equivalents.canonical(type_res["name"]) if type_res.get("name") else "-"] +
                                            [str(a[k]) for k in ("side", "position", "vertical", "depth", "pillar", "door", "seat_row")])
        images = self.sources.images.describe(entries, offer) if self.sources.images else dict(status="NOT_CONNECTED")
        return dict(
            source=dict(source=offer.get("source") or "aleto", source_id=str(offer.get("article") or offer.get("source_id") or ""),
                        catalogue=offer.get("catalogue"), title=title, oem_raw=offer.get("oem") or "", condition=offer.get("condition"),
                        price_uah=offer.get("price_uah"), paths=offer.get("paths") or []),
            type=type_res, oem=oem_res, attributes=dict(a, status=attr_res["status"], reasons=attr_res["reasons"]),
            compatibility=compat, master=mapping, images=images,
            evidence=dict(tokens=toks, phrase_key=phrase_key(title), candidates=cands, negative=negative, rejected=rejected,
                          collective=collective, catalogue=catalogue, registry=registry),
            versions=self.versions, version_key=self.version_key, processed_at=_now())

    # ------------------------------------------------------------------ dimensions
    def _decide_type(self, live, cands, collective, catalogue, rejected, toks):
        lexicon_hits = [c for c in live if c["source"] == "lexicon"]
        shared = [c for c in live if c["source"] == "shared_rules"]
        market = [c for c in live if c["source"] == "market_classifier"]
        fuzzy = [c for c in live if c["source"] == "fuzzy"]
        blocked = [c for c in cands if c.get("blocked")]

        def result(status, c=None, reason="", basis=None):
            out = dict(status=status, reason=reason, basis=basis, candidates=[dict(name=x["name"], source=x["source"], rule=x["rule"],
                       blocked=x.get("blocked", [])) for x in cands])
            if c and c.get("type_id"):
                out.update(type_id=c["type_id"], name=c["name"], kind=c.get("kind"))
            elif c:
                out.update(type_id=None, name=None, proposed_type=c["name"][1:] if c["name"].startswith("∅") else c["name"], kind=c.get("kind"))
            else:
                out.update(type_id=None, name=None)
            return out

        # Catalogue evidence (brand-scoped) and confirmed decisions outrank titles.
        confirmed = catalogue.get("type_name") if catalogue else None
        canon = equivalents.canonical
        lex_targets = {canon(c["name"]) for c in lexicon_hits}
        if len(lex_targets) > 1:
            return self._with_catalogue(result("AMBIGUOUS", reason="several equally specific functional rules: " + "; ".join(sorted(lex_targets))), confirmed)
        lex_hit = lexicon_hits[0] if lexicon_hits else None
        strong = [c for c in shared] + ([lex_hit] if lex_hit and not lex_hit.get("no_type") else [])
        names = {canon(c["name"]) for c in strong}
        if lex_hit and lex_hit.get("no_type"):
            if (shared or market) and len(self._rule(lex_hit).groups) == 1:
                pass   # a one-word "no type" head (bracket, cap ...) yields to a rule that names the whole function
            else:
                for c in shared + market:
                    rejected.append(dict(candidate=c["name"], source=c["source"], reason=f"{lex_hit['rule']}: function without a Master type"))
                status = "REJECTED" if lex_hit.get("kind") == "consumable" else "UNRESOLVED"
                return self._with_catalogue(result(status, lex_hit, reason="no Master type for this function: " + lex_hit["name"][1:],
                                                   basis=lex_hit["rule"]), confirmed)
        if len(names) > 1:
            return self._with_catalogue(result("CONFLICT", reason="exact phrase rule and functional rule disagree: " + "; ".join(sorted(names))), confirmed)
        if strong:
            c = strong[0]
            for m in market:
                if canon(m["name"]) != canon(c["name"]):
                    rejected.append(dict(candidate=m["name"], source=m["source"], reason="weaker than " + c["source"]))
            dissent = self._dissent(collective, c["name"])
            note = ("; other listings of the same OEM name other functions (" + dissent + "): the OEM is in conflict, the title is not") if dissent else ""
            return self._with_catalogue(result("HIGH_CONFIDENCE", c, reason=f"{c['source']} names one function; no guard objects" + note,
                                               basis=c["rule"]), confirmed)
        if market:
            c = market[0]
            agree = self._agreement(collective, c["name"])
            dissent = self._dissent(collective, c["name"])
            if dissent:
                return self._with_catalogue(result("CONFLICT", c, reason="market title class contradicted by listings of the same OEM: " + dissent,
                                                   basis=c["rule"]), confirmed)
            status = "HIGH_CONFIDENCE"
            return self._with_catalogue(result(status, c, reason=f"market title classifier; collective agreement {agree}", basis=c["rule"]), confirmed)
        if blocked:
            return self._with_catalogue(result("CONFLICT", reason="every candidate blocked: " + "; ".join(
                f"{b['name']} ({', '.join(b['blocked'])})" for b in blocked)), confirmed)
        top = (collective or {}).get("top")
        if top and top["independent"] >= COLLECTIVE_MIN_INDEPENDENT and not top["dissent"] and top["name"] in self.by_name:
            c = dict(source="collective", type_id=self.by_name[top["name"]], name=top["name"], rule="collective_oem", strength=1)
            return self._with_catalogue(result("HIGH_CONFIDENCE", c, reason=f"{top['independent']} independent listings of the same OEM name this function; title adds nothing against it",
                                               basis="collective_oem"), confirmed)
        if top:
            c = dict(source="collective", type_id=self.by_name.get(top["name"]), name=top["name"], rule="collective_oem")
            return self._with_catalogue(result("CANDIDATE", c, reason=f"only {top['independent']} independent listings of the same OEM", basis="collective_oem"), confirmed)
        if fuzzy:
            return self._with_catalogue(result("CANDIDATE", fuzzy[0], reason="similar wording only; never automatic", basis=fuzzy[0]["rule"]), confirmed)
        return self._with_catalogue(result("UNRESOLVED", reason="no rule names a function"), confirmed)

    @staticmethod
    def _kit_check(res, a):
        """A kit type is not an automatic answer for a single item: the title must say kit / N pcs (part vs kit)."""
        name = res.get("name") or ""
        if res["status"] in AUTOMATIC and name.startswith("Комплект") and not a["kit"]:
            res = dict(res, status="CANDIDATE", reason=res["reason"] + "; kit type but the title states no kit or quantity (single item?)")
        return res

    def _rule(self, cand):
        rid = cand["rule"].split(":", 1)[1]
        return next(r for r in self.lexicon.rules if r.id == rid)

    def _with_catalogue(self, res, confirmed):
        if not confirmed:
            return res
        same = res.get("name") and equivalents.canonical(res["name"]) == equivalents.canonical(confirmed)
        if same and res["status"] in ("HIGH_CONFIDENCE", "CANDIDATE"):
            res.update(status="VERIFIED", reason=res["reason"] + "; confirmed by a brand-scoped catalogue link of the same OEM")
        elif res.get("name") and not same and res["status"] in AUTOMATIC:
            rel = families.relate(res["name"], confirmed)
            if rel:   # stored exports carry no supplier consensus: a related member never replaces the title, nothing is verified
                res.update(reason=res["reason"] + f"; catalogue export names {confirmed} (same constructive family {rel['family']}, "
                                                  "not the same part)", family=rel)
            else:
                res.update(status="CONFLICT", reason=f"catalogue names {confirmed}, title names {res['name']}")
        elif not res.get("name") and res["status"] in ("UNRESOLVED", "AMBIGUOUS") and confirmed in self.by_name:
            res.update(status="CANDIDATE", type_id=self.by_name[confirmed], name=confirmed,
                       reason=res["reason"] + "; catalogue link of the OEM names this function (title silent)")
        return res

    def _registry(self, entries):
        reg = self.sources.registry
        if not reg or not entries:
            return {}
        return reg.lookup([e.key for e in entries if oemlib.usable(e)]) or {}

    def _oem_first(self, res, registry):
        """OEM First: what catalogues say about the number decides; the seller's title confirms or contradicts it.

        registry CONFIRMED / CATALOGUE type  + title names the same function   -> VERIFIED
                                             + title names another function    -> CONFLICT (a person decides)
                                             + title silent / no Master type    -> HIGH_CONFIDENCE from the number
        A registry conflict between catalogue sources blocks an automatic answer. The number never proves a fitment."""
        if not registry:
            return res
        if registry["status"] == "CONFLICT":
            if res["status"] in AUTOMATIC:
                return dict(res, status="CONFLICT", reason=res["reason"] + "; OEM Registry: " + registry["reason"])
            return res
        rname = registry.get("type_name")
        func = registry.get("function")
        if (not rname or registry["status"] not in ("CONFIRMED", "CATALOGUE") or rname not in self.by_name) and func:
            # 2.1.1: the catalogue names the function reliably but it has no (or another) Master type. A title type of a
            # different function must not be confirmed automatically: the catalogue contradicts it.
            if res["status"] in AUTOMATIC and res.get("name") and not self._same_function(res["name"], func):
                return dict(res, status="CONFLICT", registry_function=func,
                            reason=f"the catalogue names the number {func!r} ({registry.get('catalog_name')!r}); title names {res['name']}")
            return res
        if not rname or registry["status"] not in ("CONFIRMED", "CATALOGUE") or rname not in self.by_name:
            return res
        canon = equivalents.canonical
        basis = f"oem_registry:{registry['key']}"
        if res.get("name") and canon(res["name"]) == canon(rname):
            if res["status"] in ("HIGH_CONFIDENCE", "CANDIDATE", "VERIFIED", "AMBIGUOUS"):
                return dict(res, status="VERIFIED", reason=res["reason"] + f"; the OEM Registry names the same function ({registry['reason']})")
            return res
        if res.get("name") and res["status"] in AUTOMATIC + ("CANDIDATE",):
            rel = families.relate(res["name"], rname)
            if rel and registry["status"] in ("CATALOGUE", "CONFIRMED"):
                # 2.1.2: two members of one constructive family - related, never the same part: no CONFLICT, never VERIFIED
                w = rel["winner"]
                return dict(res, status="HIGH_CONFIDENCE", type_id=self.by_name[w], name=w, basis=f"family:{rel['family']}",
                            family=rel, reason=f"catalogue names {rname}, title names {res['name']}: one constructive family "
                                               f"({rel['family']}); {rel['reason']}; not the same part, not verified")
            return dict(res, status="CONFLICT", reason=f"OEM Registry names {rname} ({registry['reason']}), title names {res['name']}",
                        registry_type=rname)
        if res["status"] == "AMBIGUOUS":
            names = {canon(c["name"]) for c in res.get("candidates", []) if not c.get("blocked")}
            if canon(rname) in names:
                return dict(res, status="VERIFIED", type_id=self.by_name[rname], name=rname, basis=basis,
                            reason=res["reason"] + f"; the OEM Registry selects {rname} ({registry['reason']})")
        if res["status"] == "CONFLICT":
            return dict(res, reason=res["reason"] + f"; OEM Registry names {rname}", registry_type=rname)
        # title silent (UNRESOLVED), function without a Master type, or only a weak candidate: the number decides
        note = res["reason"]
        return dict(res, status="HIGH_CONFIDENCE", type_id=self.by_name[rname], name=rname, basis=basis, proposed_type=None,
                    reason=f"OEM First: {registry['reason']}; catalogue name {registry.get('catalog_name')!r}; title: {note}")

    def _same_function(self, type_name, func):
        if func.startswith("∅"):
            # a function without a Master type equals only the proposed type made for exactly that function
            tid = self.proposed_fn.get(func[1:])
            return bool(tid) and self.types[tid]["name"] == type_name
        return equivalents.canonical(type_name) == equivalents.canonical(func)

    def _phrase_decision(self, res, title):
        """Feedback on an exact folded title (key phrase:<phrase_key>): a person's verdict outranks every rule."""
        kn = self.sources.knowledge
        if not kn:
            return res
        d = kn.decisions.get("phrase:" + phrase_key(title))
        if not d:
            return res
        if d["verdict"] == "confirmed" and d.get("type_name") in self.by_name:
            return dict(res, status="VERIFIED", type_id=self.by_name[d["type_name"]], name=d["type_name"], basis=f"decision:{d['id']}",
                        reason=f"confirmed by a person (decision {d['id']})")
        if d["verdict"] == "rejected" and (not d.get("type_name") or (res.get("name") and equivalents.canonical(res["name"]) == equivalents.canonical(d["type_name"]))):
            return dict(res, status="REJECTED" if not d.get("type_name") else "UNRESOLVED", type_id=None, name=None, basis=f"decision:{d['id']}",
                        reason=f"rejected by a person (decision {d['id']})")
        return res

    def _collective(self, entries, offer, exclude_self):
        idx = self.sources.collective
        if not idx or not entries:
            return {}
        keys = [e.key for e in entries if oemlib.usable(e)]
        return idx.summary(keys, exclude_article=str(offer.get("article") or "") if exclude_self else None,
                           exclude_phrase=phrase_key(offer.get("title") or ""))

    @staticmethod
    def _votes(collective):
        out = {}
        for k, v in ((collective or {}).get("votes") or {}).items():
            out[equivalents.canonical(k)] = out.get(equivalents.canonical(k), 0) + v
        return out

    @classmethod
    def _agreement(cls, collective, name):
        return cls._votes(collective).get(equivalents.canonical(name), 0)

    @classmethod
    def _dissent(cls, collective, name):
        votes = cls._votes(collective)
        name = equivalents.canonical(name)
        other = {k: v for k, v in votes.items() if k != name and v >= 2}
        if sum(other.values()) > COLLECTIVE_MAX_DISSENT and sum(other.values()) > votes.get(name, 0):
            return ", ".join(f"{k} x{v}" for k, v in sorted(other.items()))
        return ""

    def _catalogue(self, entries, offer):
        idx = self.sources.catalogue
        if not idx or not entries:
            return {}
        return idx.lookup([e for e in entries if oemlib.usable(e)], offer) or {}

    def _oem_status(self, entries, collective, catalogue, type_res, registry=None):
        if not entries:
            return dict(status="UNRESOLVED", entries=[], reason="no OEM in the offer")
        rows = []
        for e in entries:
            st, why = "CANDIDATE", "one listing states it"
            reg = self.sources.registry.get(e.key) if self.sources.registry else None
            # catalogue links decide the make of a number; the number format is only a hint (checked last)
            if reg is not None and reg.status in ("CONFIRMED", "CATALOGUE", "CANDIDATE"):
                st, why = "VERIFIED", "known to the OEM Registry under this make: " + ", ".join(sorted({ev.source for ev in reg.evidence}))
            elif reg is not None and reg.status == "REJECTED":
                st, why = "REJECTED", "OEM Registry: " + reg.reason
            elif catalogue.get("oem_keys") and e.key in catalogue["oem_keys"]:
                st, why = "VERIFIED", "present in a brand-scoped catalogue source: " + ", ".join(catalogue.get("sources", []))
            elif not oemlib.usable(e):
                st, why = "REJECTED", ", ".join(e.flags)
            elif e.format_ok is False:
                st, why = "CONFLICT", "no catalogue link under this make and the format is of another make or unknown: " + ", ".join(e.flags)
            elif collective and collective.get("independent_listings", 0) >= 2:
                if self._dissent(collective, type_res.get("name") or ""):
                    st, why = "CONFLICT", "listings of this OEM name different functions"
                else:
                    st, why = "HIGH_CONFIDENCE", f"{collective['independent_listings']} independent listings carry it"
            rows.append(dict(raw=e.raw, code=e.code, scope=e.scope, key=e.key, flags=e.flags, status=st, reason=why))
        order = {s: i for i, s in enumerate(STATUSES)}
        best = min(rows, key=lambda r: order[r["status"]])
        return dict(status=best["status"], entries=rows, reason=best["reason"])

    @staticmethod
    def _attribute_status(a, collective, catalogue=None):
        reasons = list(a["conflicts"])
        epc = set((catalogue or {}).get("epc_sides") or ())
        if a["side"] in ("left", "right") and len(epc) == 1 and a["side"] not in epc:
            reasons.append(f"catalogue (EPC) states {next(iter(epc))} for this OEM, title states {a['side']}")
        sides = (collective or {}).get("sides") or {}
        if a["side"] in ("left", "right") and sides.get({"left": "right", "right": "left"}[a["side"]], 0) >= 2 and sides.get(a["side"], 0) == 0:
            reasons.append("independent listings of the same OEM state the other side")
        if reasons:
            return dict(status="CONFLICT", reasons=reasons)
        stated = [k for k in ("side", "position", "vertical", "depth", "pillar", "door") if a[k] != attrs.UNKNOWN]
        return dict(status="HIGH_CONFIDENCE" if stated else "UNRESOLVED", reasons=["stated in title: " + ", ".join(stated)] if stated else [])

    @staticmethod
    def _compatibility(offer, a, catalogue, registry=None):
        """What the offer proves about fitment. A listing on a generation page proves the generation at most."""
        level, status, notes = "none", "UNRESOLVED", []
        if offer.get("catalogue") or offer.get("model"):
            level, status = "generation", "CANDIDATE"
            notes.append("market listing on the source catalogue of a model generation; never a modification or a VIN")
        yf, yt = offer.get("year_from"), offer.get("year_to")
        if a["title_years"] != attrs.UNKNOWN and yf and yt:
            lo, hi = (int(x) for x in a["title_years"].split("-"))
            if not (lo <= int(yt) % 100 and hi >= int(yf) % 100):
                status = "CONFLICT"
                notes.append(f"title years {a['title_years']} outside catalogue years {yf}-{yt}")
        model = fold(offer.get("model") or "").split(" (")[0].split()[0] if offer.get("model") else ""
        title_toks = tokens(offer.get("title") or "")
        if model and model not in title_toks:
            notes.append("title does not name the catalogue model (cross-listing)")
        mods = [str(m) for m in catalogue.get("modifications") or ()]
        if mods:
            target = offer.get("modification_id")
            notes.append("catalogue applications of the OEM: modification(s) " + ", ".join(mods))
            if target is not None and str(target) in mods:
                level, status = "modification", "VERIFIED"
                notes.append(f"the target modification {target} is among them")
            elif target is not None:
                level, status = "modification", "CONFLICT"
                notes.append(f"the target modification {target} is NOT among the catalogue applications")
            else:
                # the offer names no target modification: catalogue applications are candidates, never a verified fitment
                status = "CANDIDATE" if status != "CONFLICT" else status
                notes.append("no target modification on the offer: fitment not verified")
        return dict(level=level, status=status, notes=notes, engine_codes=a["engine_codes"], drive=a["drive"], fuel=a["fuel"])

    def _master_mapping(self, t):
        if t.get("type_id") in self.proposed_ids:
            # the engine names the function; the type itself is not in Master until the owner approves it
            return dict(status="CANDIDATE", canonical_type_id=t["type_id"], name=t["name"], scope="proposed_type",
                        proposal=dict(kind="new_type", name=t["name"], reason="CP-01.8 proposed canonical type, awaiting approval"))
        if t.get("type_id"):
            in_seed = t["type_id"] in self.master_ids
            return dict(status=t["status"], canonical_type_id=t["type_id"], name=t["name"],
                        scope="master_seed" if in_seed else "canonical_vocabulary", proposal=None)
        if t.get("proposed_type"):
            return dict(status="UNRESOLVED", canonical_type_id=None, name=None, scope=None,
                        proposal=dict(kind="new_type", name=t["proposed_type"], reason=t["reason"]))
        return dict(status=t["status"] if t["status"] in ("AMBIGUOUS", "CONFLICT") else "UNRESOLVED", canonical_type_id=None, name=None,
                    scope=None, proposal=None)

    # ------------------------------------------------------------------ batch
    def recognise_many(self, offers):
        for o in offers:
            yield self.recognise_offer(o)
