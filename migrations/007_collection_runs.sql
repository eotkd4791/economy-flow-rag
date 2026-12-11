CREATE TABLE IF NOT EXISTS collection_runs (
    id uuid PRIMARY KEY,
    started_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz,
    status text NOT NULL CHECK (status IN ('running', 'success', 'failed'))
);

CREATE TABLE IF NOT EXISTS collection_source_results (
    run_id uuid NOT NULL REFERENCES collection_runs(id) ON DELETE CASCADE,
    source_id text NOT NULL,
    status text NOT NULL CHECK (status IN ('success', 'failed', 'skip')),
    reason text,
    created_count integer NOT NULL,
    unchanged_count integer NOT NULL,
    skipped_count integer NOT NULL,
    failed_count integer NOT NULL,
    PRIMARY KEY (run_id, source_id)
);

CREATE TABLE IF NOT EXISTS collection_cursors (
    source_id text PRIMARY KEY,
    last_success_at timestamptz NOT NULL,
    cursor jsonb NOT NULL DEFAULT '{}'
);
