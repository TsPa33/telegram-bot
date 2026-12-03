"""The canonical snapshot follows the rules on staging, and only then."""
from sqlalchemy.orm import Session

from app.db import engine
from app.models.canonical import CanonicalState
from app.services import canonical_autopublish as module
from app.services.canonical_rules import RULE_FINGERPRINT


def state(snapshot, rules_sha):
    with Session(engine()) as db:
        row = db.get(CanonicalState, 1)
        row.snapshot_sha, row.policy = snapshot, {'rules_sha': rules_sha}
        db.commit()


def stub(monkeypatch, calls):
    plan = dict(snapshot_sha='f' * 64, mappings=[], policy={'rules_sha': RULE_FINGERPRINT})
    monkeypatch.setattr(module, 'is_staging', lambda: True)
    monkeypatch.setattr(module, 'analyze', lambda db: calls.append('analyze') or plan)

    def publish(db, value):
        calls.append('publish')
        row = db.get(CanonicalState, 1)
        row.snapshot_sha, row.policy = value['snapshot_sha'], value['policy']
    monkeypatch.setattr(module, 'publish_checked_plan', publish)


def test_stale_snapshot_is_republished_once(monkeypatch):
    calls = []
    stub(monkeypatch, calls)
    state('d' * 64, 'old-rules')
    assert module.publish_if_stale(engine()) is True
    assert calls == ['analyze', 'publish']
    assert module.publish_if_stale(engine()) is False
    assert calls == ['analyze', 'publish']


def test_current_snapshot_first_snapshot_and_production_are_left_alone(monkeypatch):
    calls = []
    stub(monkeypatch, calls)
    state('d' * 64, RULE_FINGERPRINT)
    assert module.publish_if_stale(engine()) is False
    state(None, 'old-rules')
    assert module.publish_if_stale(engine()) is False
    state('d' * 64, 'old-rules')
    monkeypatch.setattr(module, 'is_staging', lambda: False)
    assert module.publish_if_stale(engine()) is False
    assert calls == []
