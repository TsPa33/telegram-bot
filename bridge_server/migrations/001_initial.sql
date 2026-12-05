CREATE TABLE agents (
    project text NOT NULL,
    agent_id text NOT NULL,
    registered_at timestamptz NOT NULL DEFAULT now(),
    heartbeat_at timestamptz,
    pending_events integer,
    dropped_events integer,
    processes jsonb NOT NULL DEFAULT '[]',
    PRIMARY KEY (project, agent_id)
);

CREATE TABLE events (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project text NOT NULL,
    agent_id text NOT NULL,
    event_id uuid NOT NULL,
    session_id uuid NOT NULL,
    kind text NOT NULL,
    occurred_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    data jsonb NOT NULL,
    UNIQUE (project, agent_id, event_id),
    FOREIGN KEY (project, agent_id) REFERENCES agents
);
CREATE INDEX events_by_project ON events (project, seq DESC);
CREATE INDEX events_by_session ON events (project, agent_id, session_id, occurred_at DESC, seq DESC);
CREATE INDEX events_retention ON events (occurred_at);

CREATE TABLE request_nonces (
    project text NOT NULL,
    agent_id text NOT NULL,
    nonce uuid NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project, agent_id, nonce)
);
CREATE INDEX nonces_retention ON request_nonces (received_at);

CREATE TABLE rate_buckets (
    principal text NOT NULL,
    minute timestamptz NOT NULL,
    hits integer NOT NULL,
    PRIMARY KEY (principal, minute)
);

CREATE TABLE audit (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project text NOT NULL,
    actor text NOT NULL,
    operation text NOT NULL,
    outcome smallint NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_by_project ON audit (project, seq DESC);
CREATE INDEX audit_retention ON audit (recorded_at);

CREATE TABLE tasks (
    seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    project text NOT NULL,
    task_id uuid NOT NULL,
    title text NOT NULL,
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project, task_id)
);
CREATE INDEX tasks_queue ON tasks (project, seq);

CREATE TABLE task_actions (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project text NOT NULL,
    task_id uuid NOT NULL,
    action_id uuid NOT NULL,
    actor text NOT NULL,
    action text NOT NULL,
    instruction text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project, task_id, action_id),
    FOREIGN KEY (project, task_id) REFERENCES tasks
);
CREATE INDEX task_actions_by_project ON task_actions (project, task_id, seq);
