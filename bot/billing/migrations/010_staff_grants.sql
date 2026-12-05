CREATE TABLE billing.staff_grants (
    binding_id text NOT NULL REFERENCES billing.bindings(id),
    request_id text NOT NULL,
    actor_id text NOT NULL,
    fingerprint text NOT NULL,
    reason text NOT NULL,
    event_id text NOT NULL UNIQUE REFERENCES billing.outbox(id),
    changes jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(binding_id, request_id)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON billing.staff_grants
    FOR EACH ROW EXECUTE FUNCTION billing.immutable();
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON billing.staff_grants
    FOR EACH STATEMENT EXECUTE FUNCTION billing.immutable();
