"""Confirmed knowledge from the database, frozen into one snapshot per job (so every row of a job sees the same state).

What reaches the engine (and changes its behaviour, not only its records):
  * feedback decisions (recognition_decisions, not revoked; the latest per key wins):
      - key SCOPE:CODE  -> a human evidence row of that OEM in the registry (CONFIRMED / REJECTED number);
      - key phrase:<folded title> -> a verdict on that exact title (engine._phrase_decision);
  * disabled rules (recognition_rule_versions kind='rule', enabled=false, name = rule id such as 'lexicon:door_armrest',
    'market_classifier', 'shared_rules', 'collective_oem'): the engine skips them;
  * the OEM Registry (recognition_oem_registry) plus active OEM links of applied change batches (recognition_catalogue_overlay
    kind='oem_link'), which enter the registry as evidence of source 'change_batch';
  * fingerprint(): hash of all of the above, part of the engine version key, so cached results of another knowledge state
    are never reused.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from sqlalchemy import select

from app.recognition import oem as oemlib
from app.recognition.registry import Evidence, OemRegistry, RegistryEntry, decide


@dataclass
class Knowledge:
    decisions: dict = field(default_factory=dict)        # key -> {"id", "verdict", "type_name"}
    disabled_rules: frozenset = frozenset()
    _fp: str | None = None

    def fingerprint(self):
        if self._fp is None:
            payload = [sorted((k, v["id"], v["verdict"], v.get("type_name") or "") for k, v in self.decisions.items()),
                       sorted(self.disabled_rules)]
            self._fp = hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()[:16]
        return self._fp


def load_knowledge(db) -> Knowledge:
    from app.models.recognition import RecognitionDecision, RecognitionRuleVersion

    decisions = {}
    rows = db.execute(select(RecognitionDecision).where(RecognitionDecision.revoked.is_(False))
                      .order_by(RecognitionDecision.created_at, RecognitionDecision.id)).scalars()
    for d in rows:
        decisions[d.key] = dict(id=d.id, verdict=d.verdict, type_name=d.type_name)
    latest = {}
    for r in db.execute(select(RecognitionRuleVersion).where(RecognitionRuleVersion.kind == "rule")
                        .order_by(RecognitionRuleVersion.created_at, RecognitionRuleVersion.id)).scalars():
        latest[r.name] = r.enabled            # the newest registration of a rule name decides
    disabled = {name for name, on in latest.items() if not on}
    return Knowledge(decisions=decisions, disabled_rules=frozenset(disabled))


def entry_from_row(row) -> RegistryEntry:
    ev = [Evidence(**e) for e in (row.evidence or [])]
    return RegistryEntry(key=row.key, scope=row.scope, code=row.code, raw=list(row.raw or []), catalog_name=row.catalog_name,
                         uk_name=row.uk_name, type_name=row.type_name, type_id=row.type_id, category=row.category,
                         subcategory=row.subcategory, attributes=dict(row.attributes or {}), replacements=list(row.replacements or []),
                         applications=list(row.applications or []), images=list(row.images or []), evidence=ev,
                         status=row.status, reason=row.reason or "")


def load_registry(db, knowledge: Knowledge | None = None) -> OemRegistry:
    """Registry rows + applied OEM links + human OEM decisions, each entry re-decided from its evidence."""
    from app.models.recognition import RecognitionCatalogueOverlay as Overlay, RecognitionOemRegistry, RecognitionOemSource

    entries = {r.key: entry_from_row(r) for r in db.execute(select(RecognitionOemRegistry)).scalars()}
    for o in db.execute(select(Overlay).where(Overlay.kind == "oem_link", Overlay.active.is_(True))).scalars():
        key, name = o.value.get("oem_key"), o.value.get("type_name")
        if not key or not name:
            continue
        e = entries.get(key) or _new_entry(key)
        e.evidence = [x for x in e.evidence if not (x.source == "change_batch" and x.ref == o.batch_id)]
        e.evidence.append(Evidence(source="change_batch", ref=o.batch_id, name=name, type_name=name, mapping="approved_oem_link"))
        entries[key] = e
    for key, d in (knowledge.decisions if knowledge else {}).items():
        if ":" not in key or key.startswith("phrase:"):
            continue
        e = entries.get(key) or _new_entry(key)
        e.evidence = [x for x in e.evidence if x.source != "human"]
        e.evidence.append(Evidence(source="human", ref=d["id"], name=d.get("type_name"),
                                   type_name=d.get("type_name") if d["verdict"] == "confirmed" else None, mapping="decision"))
        entries[key] = e
    for e in entries.values():
        if any(x.source in ("human", "change_batch") for x in e.evidence) or not e.status:
            decide(e)
    versions = {s.id: s.version for s in db.execute(select(RecognitionOemSource)).scalars()}
    return OemRegistry(entries.values(), source_versions=versions)


def _new_entry(key):
    scope, _, code = key.partition(":")
    return RegistryEntry(key=key, scope=scope, code=oemlib.code_of(code))
