CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS reports (
    id uuid PRIMARY KEY,
    sha256 text NOT NULL CHECK (length(sha256) = 64),
    processing_version text NOT NULL,
    title text NOT NULL,
    company_code text NOT NULL CHECK (company_code ~ '^[0-9]{6}$'),
    publisher text NOT NULL,
    published_at date NOT NULL,
    source_url text NOT NULL,
    status text NOT NULL CHECK (status IN ('ready')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (sha256, processing_version)
);

CREATE TABLE IF NOT EXISTS report_chunks (
    id uuid PRIMARY KEY,
    report_id uuid NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    page integer NOT NULL CHECK (page > 0),
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    content text NOT NULL CHECK (length(content) BETWEEN 1 AND 1800),
    search_text text NOT NULL,
    search_vector tsvector GENERATED ALWAYS AS (to_tsvector('simple', search_text)) STORED,
    embedding vector(768) NOT NULL,
    UNIQUE (report_id, ordinal)
);

CREATE INDEX IF NOT EXISTS reports_company_date_idx ON reports (company_code, published_at);
CREATE INDEX IF NOT EXISTS report_chunks_search_idx ON report_chunks USING gin (search_vector);
CREATE INDEX IF NOT EXISTS report_chunks_report_idx ON report_chunks (report_id);
