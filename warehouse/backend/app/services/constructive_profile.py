"""Vehicle profile on three levels, from records that are already known. No network, no database, no guessing.

  1. universal rules   ``derive``: facts that follow from others, never stronger than their weakest premise;
  2. model profile     ``model_profile``: verified facts of the modification and its generation, reused by every such vehicle;
  3. VIN equipment     ``compose``: statements about one vehicle; they never change the model profile.

``create_vehicle`` needs no answers. ``question_plan`` orders the questions that settle the most types, for later.
"""
import copy
from functools import lru_cache
import json
import re

from app.services.canonical_base import digest
from app.services.constructive_engine import DATA, ProfileError, _paths, fact_evidence, generate, master, validate
from app.services.constructive_trust import DOCUMENT_SCOPES, applies, full_identity, get_fact, inferred, spread
from app.services.constructive_trust import load as load_trust
from app.services.master_parts_oracle_profile import oracle_profile
from app.services.master_parts_preview import evaluate


@lru_cache(maxsize=None)
def _data(name):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


ASSUMPTION = dict(level="model_knowledge", source="загальновідома будова моделі; документом цієї модифікації не підтверджено")


def _set(profile, path, value):
    *parents, last = path.split(".")
    node = profile
    for part in parents:
        node = node[int(part) - 1] if isinstance(node, list) else node.setdefault(part, {})
    node[last] = value


def from_oracle(answer, *, kind, car_id):
    """(profile, {fact: attribute that states it}, unresolved). Several different values of one attribute state nothing."""
    known = oracle_profile(answer, expected_kind=kind, expected_car_id=car_id)
    base = known["profile"]; profile, evidence = {}, {}
    unresolved = [dict(attribute=a, reason="several_values") for a in known["conflicts"]]

    def state(path, value, attribute):
        _set(profile, path, value)
        evidence[path] = attribute
    if base.get("kind") == "passenger":
        profile["axles"] = [{}, {}]
    elif base.get("axles"):
        profile["axles"] = [{} for _ in base["axles"]]
    for path, attribute in (("kind", "PlatformType" if kind == "commercial" else "kind"), ("body", "PlatformType" if kind == "commercial" else "BodyType"), ("rear_closure", "PlatformType"), ("fuel", "FuelType"), ("counts.cylinders", "NumberOfCylinders")):
        if get_fact(base, path) is not None:
            state(path, get_fact(base, path), attribute)
    for i, axle in enumerate(base.get("axles") or [], 1):
        for k, v in axle.items():
            state(f"axles.{i}.{k}", v, "Suspension")
    for flag, medium in (("hydraulic_brakes", "hydraulic"), ("air_brakes", "air")):
        if base["flags"].get(flag):
            state("brake_medium", medium, "BrakeSystem")
    seen = {}
    for item in answer["items"]:
        seen.setdefault(item["attribute_type"], set()).add(str(item["display_value"]).strip().casefold())
    for name, rule in _data("profile_sources")["oracle"].items():
        values = sorted(seen.get(name, ()))
        if not values or rule.get("only_fuel", profile.get("fuel")) != profile.get("fuel") or rule.get("only_kind", profile.get("kind")) != profile.get("kind"):
            continue
        facts = {}
        if rule["type"] == "present":
            facts = rule["set"]
        elif len(values) == 1 and rule["type"] == "map":
            facts = rule["values"].get(values[0], {})
        elif len(values) == 1 and rule["type"] == "integer" and re.fullmatch(r"[1-9]\d?", values[0]):
            facts = {rule["fact"]: int(values[0])}
        elif len(values) == 1 and rule["type"] == "year_from" and re.match(r"\d\d\.\d{4}\b", values[0]):
            facts = {"year_from": int(values[0][3:7])}
        if not facts:
            unresolved.append(dict(attribute=name, reason="several_values" if len(values) > 1 else "value_proves_nothing", values=values))
        for path, value in facts.items():
            state(path, value, name)
    return profile, evidence, unresolved


def derive(profile, evidence):
    """Inference to a fixed point. The value of a stated fact is never changed; contradiction with a strict rule is an error."""
    m = master(); levels = m["facts"]["evidence_levels"]; rank = lambda e: levels[e["level"]]["rank"]
    profile, evidence, log, changed = copy.deepcopy(profile), dict(evidence), [], True
    while changed:
        changed = False
        for rule in m["inference"].values():
            proven, level, used = inferred(rule, profile, lambda p: fact_evidence(p, evidence), m)
            for path, value in proven.items():
                old = get_fact(profile, path); new = dict(level=level, source=rule["reason"], record="inference:" + rule["id"], derived_from=used, layer="universal_rule", **({"url": rule["url"]} if rule.get("url") else {}))
                current = fact_evidence(path, evidence) if old is not None else None
                if old is None or old == value and current and rank(new) < rank(current):
                    _set(profile, path, value); evidence[path] = new; changed = True      # a new fact, or the same fact on a better premise
                    log.append(dict(fact=path, value=value, rule=rule["id"], derived_from=used, level=level))
                elif old != value and rule.get("strict"):
                    raise ProfileError(f"{path}={old!r} contradicts {rule['id']}: {rule['reason']}")
    return profile, evidence, log


def document_from_oracle(answer_, *, kind, car_id, belongs_to=None, checked_at=None):
    """Registry document of one modification record. It becomes trusted only when an operator adds it to a registry."""
    profile, facts, unresolved = from_oracle(answer_, kind=kind, car_id=car_id)
    return dict(id=f"oracle:{kind}:{car_id}", version=1, level="vehicle_record", scope="modification", subject={"ktype" if kind == "passenger" else "oracle_commercial_id": car_id},
                title=f"Oracle, атрибути модифікації {car_id}", input_sha256=digest(answer_), checked_at=checked_at, belongs_to=belongs_to or {}, axles=len(profile.get("axles") or []) or None,
                attributes=facts, unresolved=unresolved, facts={p: get_fact(profile, p) for p in facts})


def model_profile(identity, *, trust=None, unregistered=()):
    """Level 1 + level 2: universal rules over the verified facts of the modification and its generation.

    The result depends on the identity and the registry only, so every vehicle of the modification reuses it without a new search.
    ``unregistered``: documents nobody has registered yet. Their facts are used, but never shown as documented.
    """
    trust = trust or load_trust(); m = master(); levels = m["facts"]["evidence_levels"]
    extra = [dict(d, level="unregistered_record") for d in unregistered if d["id"] not in trust["documents"]]
    who = {k: v for k, v in full_identity(identity, trust).items() if k != "vin"}                 # one VIN is not part of the model
    for d in extra:
        who = {**(d.get("belongs_to") or {}), **who} if applies(d, who) else who
    docs = sorted((d for d in [*trust["documents"].values(), *extra] if d["scope"] != "vin" and applies(d, who)), key=lambda d: (levels[d["level"]]["rank"], -DOCUMENT_SCOPES.index(d["scope"]), d["id"]))
    profile, evidence, conflicts = {}, {}, []
    axles = {d["axles"] for d in docs if d.get("axles")}
    if len(axles) == 1:
        profile["axles"] = [{} for _ in range(axles.pop())]
    elif axles:
        conflicts.append(dict(fact="axles", reason="documents_disagree", values=sorted(axles)))
    dropped = set()
    for d in docs:
        for path, value in d["facts"].items():
            if path in dropped or path.startswith("axles.") and not spread(path, profile):
                continue
            old = get_fact(profile, path)
            if old is None:
                _set(profile, path, value)
                evidence[path] = dict(level=d["level"], source=d["title"], record=d["id"], version=d["version"], layer="model_profile", scope=d["scope"], **({"url": d["url"]} if d.get("url") else {}))
            elif old != value:
                same = levels[evidence[path]["level"]]["rank"] == levels[d["level"]]["rank"]
                conflicts.append(dict(fact=path, reason="documents_disagree", kept=None if same else old, values=[old, value], records=[evidence[path]["record"], d["id"]]))
                if same:                                    # nobody is stronger: the fact stays unknown
                    _set(profile, path, None); del evidence[path]; dropped.add(path)
    profile, evidence, log = derive(_clean(profile), evidence)
    used = [dict(id=d["id"], version=d["version"], scope=d["scope"], level=d["level"], sha256=digest(d)) for d in docs]
    body = dict(identity=who, profile=profile, evidence=evidence, documents=used, rules_version=m["version"]["rules"], conflicts=conflicts, derived=log)
    return dict(body, sha256=digest(body))


def _clean(v):
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items() if x is not None}
    return [_clean(x) if isinstance(x, dict) else x for x in v] if isinstance(v, list) else v


def compose(identity, *, vin_facts=None, assumptions=None, assumption=ASSUMPTION, trust=None, unregistered=()):
    """Three levels: universal rules, model profile, equipment of one VIN. Missing facts stay unknown, never false.

    ``vin_facts``: {path: value | {value, level, source, record}} about this vehicle only; they never enter the model profile.
    A contradicting statement does not block the vehicle: the documented fact stays and the statement goes to ``conflicts``.
    ``assumptions`` fill facts nobody stated and are always marked as such.
    """
    trust = trust or load_trust(); m = master(); levels = m["facts"]["evidence_levels"]
    base = model_profile(identity, trust=trust, unregistered=unregistered); who = {**(identity or {}), **base["identity"]}
    profile, evidence, conflicts = base["profile"], base["evidence"], list(base["conflicts"])

    def put(facts, why):
        nonlocal profile, evidence
        p, e = copy.deepcopy(profile), dict(evidence)
        for path, (value, proof) in facts.items():
            _set(p, path, value); e[path] = proof
        p, e, _ = derive(p, e); validate(p, e, who, trust); profile, evidence = p, e

    def apply(items, why):
        """All at once if they fit together, otherwise one by one, so that one wrong answer does not hide the others."""
        if not items:
            return
        try:
            put(items, why)
        except (ProfileError, KeyError, IndexError, TypeError):
            for path, fact in items.items():
                try:
                    put({path: fact}, why)
                except (ProfileError, KeyError, IndexError, TypeError) as e:
                    conflicts.append(dict(fact=path, reason=why, values=[get_fact(profile, path), fact[0]], detail=str(e)))
    docs = [d for d in trust["documents"].values() if d["scope"] == "vin" and applies(d, who)]
    stated = {p: (v, dict(level=d["level"], source=d["title"], record=d["id"], version=d["version"], layer="vin", scope="vin")) for d in docs for p, v in d["facts"].items()}
    for path, v in (vin_facts or {}).items():
        v = v if isinstance(v, dict) and "value" in v else dict(value=v)
        if v["value"] is not None and path not in stated:
            stated[path] = (v["value"], dict(level=v.get("level", "owner_statement"), source=v.get("source", "відповідь користувача"), record=v.get("record", "answer"), layer="vin", scope="vin"))
    ready = {}
    for path, (value, proof) in stated.items():
        old = get_fact(profile, path)
        if old is None or proof["level"] != "owner_statement" and levels[proof["level"]]["documented"] or not levels[fact_evidence(path, evidence)["level"]]["documented"]:
            ready[path] = (value, proof)
        elif old != value:
            conflicts.append(dict(fact=path, reason="statement_contradicts_a_document", values=[old, value], records=[fact_evidence(path, evidence)["record"]]))
    apply(ready, "statement_not_applicable")
    if assumptions:
        shape = _clean(assumptions)
        if "axles" in shape and "axles" not in profile:
            profile = dict(profile, axles=[{} for _ in shape["axles"]])
        apply({p: (v, dict(assumption, layer="assumption")) for p, v in _paths(shape) if get_fact(profile, p) is None and (not p.startswith("axles.") or spread(p, profile))}, "assumption_not_applicable")
    return dict(identity=who, profile=profile, evidence=evidence, conflicts=conflicts, model_profile_sha256=base["sha256"], documents=base["documents"], layers=layers(profile, evidence))


def layers(profile, evidence):
    out = dict(universal_rule=[], model_profile=[], vin=[], assumption=[])
    for path, _ in _paths(profile):
        out[fact_evidence(path, evidence).get("layer", "assumption")].append(path)
    return out


def create_vehicle(identity, *, vin_facts=None, packages=(), trust=None, unregistered=(), suggestions=3):
    """A vehicle from whatever is reliably known now. Questions are suggestions: nothing has to be answered to create it."""
    v = compose(identity, vin_facts=vin_facts, trust=trust, unregistered=unregistered)
    c = generate(v["profile"], identity=v["identity"], evidence=v["evidence"], packages=packages, trust=trust)
    return dict(vehicle=v, catalogue=c, suggestions=[q for q in question_plan(v["profile"])["questions"] if q["who"] == "користувач"][:suggestions])


def fact_classes(profile, evidence):
    """Where every stated fact comes from."""
    levels = master()["facts"]["evidence_levels"]; out = dict(automatic=[], derived=[], documented=[], generation_only=[], unverified=[])
    for path, _ in _paths(profile):
        e = fact_evidence(path, evidence); record = str(e.get("record", ""))
        out["generation_only" if e["level"] == "generation_record" else "unverified" if not levels[e["level"]]["documented"]
            else "derived" if record.startswith("inference:") else "automatic" if record.startswith(("oracle:passenger:", "oracle:commercial:")) else "documented"].append(path)
    return out


def missing_facts(rule, profile):
    """Facts that still decide the type: a set; an empty set if no fact can prove presence; None if already determined."""
    c = master()["conditions"]
    need, why = evaluate(c[rule["requires"]], profile, c)
    if need is False or rule["role"] == "supply_form":
        return None
    there, why2 = evaluate(c[rule["present"]], profile, c) if rule["present"] else (False, [])
    if need and there:
        return None
    if there is False:
        return frozenset()
    return frozenset(a["fact"] for a in (why if need is None else []) + (why2 if there is None else []))


def question_plan(profile):
    """Greedy cover of undetermined types by question groups.

    A type is determinable when the asked groups contain every fact its conditions still miss. The answer may prove the part or
    rule it out; the plan does not promise inclusion. Types that no fact can prove are counted apart as design dependent.
    """
    m = master(); groups = _data("questions")["questions"]; open_, design = {}, 0
    for tid, rule in m["rules"].items():
        miss = missing_facts(rule, profile)
        if miss:
            open_[tid] = miss
        elif miss is not None:
            design += 1
    left, asked, plan, total = dict(open_), set(), [], 0
    sold = lambda ids: sum(m["types"][i]["commercially_significant"] for i in ids)
    while left:
        # First by what the question settles alone, then by how many open types it brings closer.
        options = [([i for i, f in left.items() if f <= asked | set(q["facts"])], sum(bool(f & set(q["facts"])) for f in left.values()), q) for q in groups if q["id"] not in [p["id"] for p in plan]]
        options = [o for o in options if o[1]]
        if not options:                                     # the rest needs facts that only a modification record gives, such as the vehicle kind
            break
        done, _, q = max(options, key=lambda o: (len(o[0]) + sold(o[0]), o[1], o[2]["id"]))
        asked |= set(q["facts"]); total += len(done)
        plan.append(dict(id=q["id"], who=q["who"], text=q["text"], facts=sorted(f for f in q["facts"] if any(f in v for v in open_.values())), types_determinable=len(done), commercial=sold(done), cumulative=total))
        for i in done:
            del left[i]
    return dict(questions=plan, determinable=len(open_) - len(left), needs_record=len(left), design_dependent=design)
