CREATE TABLE IF NOT EXISTS market_bars (
    id uuid PRIMARY KEY,
    instrument_key text NOT NULL,
    provider text NOT NULL,
    session_date date NOT NULL,
    price_basis text NOT NULL CHECK (price_basis IN ('raw')),
    open numeric NOT NULL CHECK (open > 0),
    high numeric NOT NULL CHECK (high > 0),
    low numeric NOT NULL CHECK (low > 0),
    close numeric NOT NULL CHECK (close > 0),
    volume numeric CHECK (volume >= 0),
    currency text NOT NULL,
    source_url text NOT NULL,
    collected_at timestamptz NOT NULL,
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[a-f0-9]{64}$'),
    corporate_action boolean NOT NULL,
    CHECK (high >= greatest(open, close, low) AND low <= least(open, close)),
    UNIQUE (instrument_key, provider, session_date, price_basis, content_sha256)
);

CREATE TABLE IF NOT EXISTS market_sessions (
    market text NOT NULL CHECK (market IN ('KRX', 'US')),
    session_date date NOT NULL,
    PRIMARY KEY (market, session_date)
);

CREATE TABLE IF NOT EXISTS market_coverage (
    provider text NOT NULL,
    market text NOT NULL CHECK (market IN ('KRX', 'US')),
    start_date date NOT NULL,
    end_date date NOT NULL CHECK (end_date >= start_date),
    collected_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (provider, market, start_date, end_date)
);

CREATE TABLE IF NOT EXISTS macro_series (
    id uuid PRIMARY KEY,
    provider text NOT NULL,
    series_key text NOT NULL,
    title text NOT NULL CHECK (title <> ''),
    unit text NOT NULL CHECK (unit <> ''),
    frequency text NOT NULL CHECK (frequency <> ''),
    source_url text NOT NULL,
    UNIQUE (provider, series_key)
);

CREATE TABLE IF NOT EXISTS macro_observations (
    id uuid PRIMARY KEY,
    series_id uuid NOT NULL REFERENCES macro_series(id) ON DELETE CASCADE,
    period_start date NOT NULL,
    period_end date NOT NULL CHECK (period_end >= period_start),
    released_at date NOT NULL,
    value numeric,
    missing_reason text,
    vintage_key text NOT NULL,
    collected_at timestamptz NOT NULL,
    source_url text NOT NULL,
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[a-f0-9]{64}$'),
    CHECK ((value IS NULL) <> (missing_reason IS NULL)),
    UNIQUE (series_id, period_start, period_end, vintage_key, content_sha256)
);
