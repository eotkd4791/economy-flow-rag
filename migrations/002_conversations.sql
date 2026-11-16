CREATE TABLE IF NOT EXISTS threads (
    id uuid PRIMARY KEY,
    user_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS threads_user_idx ON threads(user_id);
CREATE TABLE IF NOT EXISTS preferences (
    user_id text PRIMARY KEY,
    length text NOT NULL CHECK (length IN ('short', 'normal', 'detailed')),
    level text NOT NULL CHECK (level IN ('beginner', 'standard'))
);
CREATE TABLE IF NOT EXISTS message_requests (
    thread_id uuid NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    request_id uuid NOT NULL,
    payload_hash text NOT NULL,
    status text NOT NULL CHECK (status IN ('pending', 'completed', 'failed')),
    response jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (thread_id, request_id)
);
