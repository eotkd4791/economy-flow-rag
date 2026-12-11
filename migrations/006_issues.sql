CREATE TABLE IF NOT EXISTS issues (
    id uuid PRIMARY KEY,
    issue_key text NOT NULL UNIQUE,
    occurred_on date NOT NULL,
    title text NOT NULL CHECK (title <> ''),
    origin text NOT NULL CHECK (origin IN ('disclosure', 'config', 'manual'))
);

CREATE TABLE IF NOT EXISTS issue_documents (
    issue_id uuid NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    version_id uuid NOT NULL REFERENCES document_versions(id),
    PRIMARY KEY (issue_id, version_id)
);
CREATE INDEX IF NOT EXISTS issue_documents_version_idx ON issue_documents (version_id);

CREATE TABLE IF NOT EXISTS issue_instruments (
    issue_id uuid NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    instrument_id uuid NOT NULL REFERENCES instruments(id),
    PRIMARY KEY (issue_id, instrument_id)
);
CREATE INDEX IF NOT EXISTS issue_instruments_instrument_idx ON issue_instruments (instrument_id);
