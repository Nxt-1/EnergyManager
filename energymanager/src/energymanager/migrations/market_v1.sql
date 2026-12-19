-- Additive, independently initialized by the research worker. No Recorder dependencies.
CREATE TABLE IF NOT EXISTS energy_manager.market_batches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    stream text NOT NULL CHECK (stream IN ('price','wind','solar','load')),
    dataset text NOT NULL,
    delivery_day date NOT NULL,
    capture text NOT NULL CHECK (capture IN ('current','backfill','reconcile')),
    retrieved_at timestamptz NOT NULL,
    available_at timestamptz,
    missing integer NOT NULL CHECK (missing >= 0),
    anomalies integer NOT NULL CHECK (anomalies >= 0)
);
CREATE INDEX IF NOT EXISTS market_pending ON energy_manager.market_batches(id) WHERE available_at IS NULL;
CREATE INDEX IF NOT EXISTS market_recent ON energy_manager.market_batches(stream, retrieved_at DESC);

CREATE TABLE IF NOT EXISTS energy_manager.market_revisions (
    dataset text NOT NULL,
    starts timestamptz NOT NULL,
    area text NOT NULL,
    minutes smallint NOT NULL CHECK (minutes IN (15,60)),
    batch bigint NOT NULL REFERENCES energy_manager.market_batches(id),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    issued_at timestamptz,
    published_at timestamptz,
    PRIMARY KEY (dataset, starts, area, batch)
);
-- Range replays span multiple datasets, including on PostgreSQL without index skip scans.
CREATE INDEX IF NOT EXISTS market_delivery ON energy_manager.market_revisions USING brin(starts)
    WITH (pages_per_range = 16);

CREATE TABLE IF NOT EXISTS energy_manager.market_days (
    stream text NOT NULL,
    delivery_day date NOT NULL,
    checked_on date,
    missing integer,
    anomalies integer,
    PRIMARY KEY (stream, delivery_day)
);

CREATE OR REPLACE VIEW energy_analysis.meters_v1 AS
    SELECT sequence AS event_id, at AS recorded_at, body::jsonb -> 'source_readings' AS readings
    FROM energy_manager.events WHERE kind='meter_readings';

CREATE OR REPLACE FUNCTION energy_analysis.market_v1(
    begins timestamptz, ends timestamptz, cutoff timestamptz
) RETURNS TABLE (
    provider text, stream text, dataset text, area text, starts_at timestamptz, ends_at timestamptz,
    unit text, payload jsonb, issued_at timestamptz, published_at timestamptz,
    retrieved_at timestamptz, available_at timestamptz, capture text, revision bigint, verified_price boolean
)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $body$
    SELECT DISTINCT ON (r.dataset, r.starts, r.area)
           'Elia'::text, b.stream, r.dataset, r.area, r.starts, r.starts + r.minutes * interval '1 minute',
           CASE WHEN b.stream = 'price' THEN 'EUR/MWh' ELSE 'MW' END,
           r.payload, r.issued_at, r.published_at, b.retrieved_at, b.available_at, b.capture, r.batch,
           CASE WHEN b.stream = 'price' THEN false END
      FROM energy_manager.market_revisions r
      JOIN energy_manager.market_batches b ON b.id = r.batch
     WHERE r.starts >= begins AND r.starts < ends AND b.available_at <= cutoff AND b.retrieved_at <= cutoff
     ORDER BY r.dataset, r.starts, r.area, r.batch DESC
$body$;
REVOKE ALL ON FUNCTION energy_analysis.market_v1(timestamptz,timestamptz,timestamptz) FROM PUBLIC;
