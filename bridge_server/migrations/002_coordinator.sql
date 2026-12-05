ALTER TABLE tasks
    ADD COLUMN idempotency_key uuid,
    ADD COLUMN spec jsonb,
    ADD COLUMN workspace text,
    ADD COLUMN priority integer NOT NULL DEFAULT 0,
    ADD COLUMN retry_of uuid,
    ADD COLUMN state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued','accepted','running','waiting_for_approval','blocked','completed','failed','cancelled')),
    ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN agent_id text,
    ADD COLUMN run_id uuid,
    ADD COLUMN instance_id uuid,
    ADD COLUMN lease_until timestamptz,
    ADD COLUMN deadline timestamptz,
    ADD COLUMN session_id uuid,
    ADD COLUMN cancel_requested boolean NOT NULL DEFAULT false,
    ADD COLUMN result jsonb,
    ADD COLUMN late_result jsonb,
    ADD UNIQUE (project, idempotency_key),
    ADD UNIQUE (project, retry_of),
    ADD FOREIGN KEY (project, retry_of) REFERENCES tasks;
CREATE UNIQUE INDEX coordinator_agent_active ON tasks (project, agent_id)
    WHERE state IN ('accepted','running','waiting_for_approval');
CREATE UNIQUE INDEX coordinator_workspace_active ON tasks (project, workspace)
    WHERE state IN ('accepted','running','waiting_for_approval');
CREATE INDEX coordinator_claim ON tasks (project, priority DESC, seq)
    WHERE state = 'queued' AND workspace IS NOT NULL;
CREATE INDEX coordinator_lease ON tasks (lease_until)
    WHERE state IN ('accepted','running','waiting_for_approval');

CREATE TABLE coordinator_operations (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project text NOT NULL,
    task_id uuid NOT NULL,
    operation_id uuid NOT NULL,
    session_id uuid NOT NULL,
    operation jsonb NOT NULL,
    fingerprint text NOT NULL,
    tier text NOT NULL CHECK (tier IN ('preapproved','coordinator','owner')),
    status text NOT NULL CHECK (status IN ('pending','approved','denied','expired','issued','manual_only','policy_denied')),
    reason text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    decided_at timestamptz,
    decided_by text,
    decision text CHECK (decision IN ('approve','deny')),
    consumed_at timestamptz,
    UNIQUE (project, task_id, operation_id),
    FOREIGN KEY (project, task_id) REFERENCES tasks
);
CREATE INDEX coordinator_pending ON coordinator_operations (project, seq) WHERE status = 'pending';
