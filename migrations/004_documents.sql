CREATE TABLE IF NOT EXISTS documents (
    id uuid PRIMARY KEY,
    source_url text NOT NULL UNIQUE CHECK (source_url LIKE 'https://%')
);

CREATE TABLE IF NOT EXISTS document_versions (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    version_no integer NOT NULL CHECK (version_no > 0),
    source_type text NOT NULL CHECK (source_type IN
        ('dart', 'edgar', 'ecos', 'fred', 'central_bank', 'brokerage_pdf', 'manual_html')),
    provider text NOT NULL CHECK (provider <> ''),
    language text NOT NULL CHECK (language IN ('ko', 'en')),
    title text NOT NULL CHECK (title <> ''),
    publisher text NOT NULL CHECK (publisher <> ''),
    published_at date NOT NULL,
    collected_at timestamptz NOT NULL,
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[a-f0-9]{64}$'),
    raw_sha256 text NOT NULL CHECK (raw_sha256 ~ '^[a-f0-9]{64}$'),
    parser_version text NOT NULL CHECK (parser_version <> ''),
    body text NOT NULL CHECK (body <> ''),
    UNIQUE (document_id, content_sha256),
    UNIQUE (document_id, version_no)
);
CREATE INDEX IF NOT EXISTS document_versions_filter_idx
    ON document_versions (source_type, published_at);

CREATE TABLE IF NOT EXISTS instruments (
    id uuid PRIMARY KEY,
    market text NOT NULL CHECK (market IN ('KRX', 'US')),
    symbol text NOT NULL,
    name text NOT NULL,
    UNIQUE (market, symbol),
    CHECK ((market = 'KRX' AND symbol ~ '^[0-9]{6}$')
        OR (market = 'US' AND symbol ~ '^[A-Z0-9.-]{1,10}$'))
);

CREATE TABLE IF NOT EXISTS document_instruments (
    version_id uuid NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
    instrument_id uuid NOT NULL REFERENCES instruments(id),
    PRIMARY KEY (version_id, instrument_id)
);
CREATE INDEX IF NOT EXISTS document_instruments_instrument_idx
    ON document_instruments (instrument_id);

CREATE TABLE IF NOT EXISTS document_indexes (
    id uuid PRIMARY KEY,
    version_id uuid NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
    processing_version text NOT NULL,
    status text NOT NULL CHECK (status IN ('ready')),
    UNIQUE (version_id, processing_version)
);

CREATE TABLE IF NOT EXISTS document_chunks (
    id uuid PRIMARY KEY,
    index_id uuid NOT NULL REFERENCES document_indexes(id) ON DELETE CASCADE,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    page integer CHECK (page > 0),
    locator text NOT NULL CHECK (locator <> ''),
    content text NOT NULL CHECK (length(content) BETWEEN 1 AND 1800),
    search_text text NOT NULL,
    search_vector tsvector GENERATED ALWAYS AS (to_tsvector('simple', search_text)) STORED,
    embedding vector(768) NOT NULL,
    UNIQUE (index_id, ordinal)
);
CREATE INDEX IF NOT EXISTS document_chunks_search_idx ON document_chunks USING gin (search_vector);

CREATE TABLE IF NOT EXISTS legacy_document_links (
    report_id uuid PRIMARY KEY REFERENCES reports(id) ON DELETE CASCADE,
    version_id uuid NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS legacy_document_links_version_idx ON legacy_document_links (version_id);
