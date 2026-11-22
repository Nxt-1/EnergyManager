CREATE TABLE IF NOT EXISTS energy_manager.storage_version (
    version integer PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS energy_manager.state (
    key text PRIMARY KEY,
    value text NOT NULL
);

CREATE TABLE IF NOT EXISTS energy_manager.events (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL,
    kind text NOT NULL,
    body text NOT NULL,
    observed_at timestamptz,
    archive_id uuid UNIQUE
);
CREATE INDEX IF NOT EXISTS event_time ON energy_manager.events (at, sequence);
CREATE UNIQUE INDEX IF NOT EXISTS measurement_time ON energy_manager.events (observed_at)
    WHERE kind = 'measurement';

CREATE TABLE IF NOT EXISTS energy_manager.decisions (
    id text PRIMARY KEY,
    at timestamptz NOT NULL,
    disposition text NOT NULL,
    digest text NOT NULL,
    snapshot text NOT NULL,
    result text NOT NULL,
    evidence_version integer NOT NULL,
    producer_version text NOT NULL
);
CREATE INDEX IF NOT EXISTS decision_time ON energy_manager.decisions (at DESC, id);
CREATE TABLE IF NOT EXISTS energy_manager.accepted_decision (
    singleton boolean PRIMARY KEY CHECK (singleton),
    decision_id text NOT NULL REFERENCES energy_manager.decisions (id)
);

CREATE TABLE IF NOT EXISTS energy_manager.forecasts (
    id text PRIMARY KEY,
    issued_at timestamptz NOT NULL,
    provenance text NOT NULL,
    body jsonb NOT NULL,
    evidence_version integer NOT NULL,
    producer_version text NOT NULL
);

CREATE FUNCTION energy_manager.reject_evidence_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $body$
BEGIN
    RAISE EXCEPTION 'Stored EnergyManager evidence is immutable' USING ERRCODE = '55000';
END
$body$;
CREATE TRIGGER immutable_decision BEFORE UPDATE OR DELETE ON energy_manager.decisions
    FOR EACH ROW EXECUTE FUNCTION energy_manager.reject_evidence_change();
CREATE TRIGGER immutable_forecast BEFORE UPDATE OR DELETE ON energy_manager.forecasts
    FOR EACH ROW EXECUTE FUNCTION energy_manager.reject_evidence_change();

CREATE TABLE IF NOT EXISTS energy_manager.load_samples (
    at double precision PRIMARY KEY,
    power_w double precision NOT NULL
);
CREATE TABLE IF NOT EXISTS energy_manager.background_samples (
    at double precision PRIMARY KEY,
    house_w double precision NOT NULL,
    meter_w double precision,
    background_w double precision,
    source text NOT NULL,
    quality text NOT NULL
);

CREATE TABLE IF NOT EXISTS energy_manager.appliance_recordings (
    id text PRIMARY KEY,
    mode text NOT NULL,
    status text NOT NULL,
    body text NOT NULL,
    recording_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE
);
CREATE INDEX IF NOT EXISTS appliance_recording_mode
    ON energy_manager.appliance_recordings (mode, status, recording_order);
CREATE TABLE IF NOT EXISTS energy_manager.appliance_samples (
    recording_id text NOT NULL REFERENCES energy_manager.appliance_recordings (id),
    at double precision NOT NULL,
    power_w double precision,
    error text,
    PRIMARY KEY (recording_id, at)
);

CREATE TABLE IF NOT EXISTS energy_manager.ev_incidents (
    id text PRIMARY KEY,
    detected_at text NOT NULL,
    body text NOT NULL
);
CREATE TABLE IF NOT EXISTS energy_manager.analysis_series (
    entity_id text PRIMARY KEY
);

-- String bodies resolve Recorder tables at execution time. No view, foreign
-- key or parsed SQL body can take a dependency on the Recorder schema.
CREATE OR REPLACE FUNCTION energy_analysis.measurements_v1(
    series text, begins timestamptz, ends timestamptz
)
RETURNS TABLE (
    entity_id text, observed_at timestamptz, source_id bigint, raw_state text, unit text, source text
)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $body$
    SELECT m.entity_id::text, to_timestamp(s.last_updated_ts), s.state_id::bigint,
           s.state::text, a.shared_attrs::jsonb ->> 'unit_of_measurement', 'home_assistant_recorder'::text
      FROM energy_manager.analysis_series selected
      JOIN ha_recorder.states_meta m ON m.entity_id = selected.entity_id
      JOIN ha_recorder.states s ON s.metadata_id = m.metadata_id
      LEFT JOIN ha_recorder.state_attributes a ON a.attributes_id = s.attributes_id
     WHERE selected.entity_id = series
       AND s.last_updated_ts >= extract(epoch FROM begins)
       AND s.last_updated_ts < extract(epoch FROM ends)
     ORDER BY s.last_updated_ts, s.state_id
$body$;
REVOKE ALL ON FUNCTION energy_analysis.measurements_v1(text,timestamptz,timestamptz) FROM PUBLIC;

CREATE OR REPLACE VIEW energy_analysis.decisions_v1 AS
    SELECT id AS decision_id, at AS recorded_at, disposition, digest AS input_digest,
           evidence_version, producer_version, snapshot::jsonb ->> 'forecast_id' AS forecast_id,
           snapshot::jsonb ->> 'provenance' AS provenance,
           snapshot::jsonb AS decision_input, result::jsonb AS decision_result
      FROM energy_manager.decisions;

CREATE OR REPLACE VIEW energy_analysis.forecasts_v1 AS
    SELECT f.id AS forecast_id, f.issued_at, f.provenance, f.body ->> 'source' AS source, f.evidence_version,
           f.producer_version, (slot.value ->> 'start')::timestamptz AS starts_at,
           (slot.value ->> 'end')::timestamptz AS ends_at,
           (slot.value ->> 'house_kw')::double precision AS house_kw,
           (slot.value ->> 'pv_ac_kw')::double precision AS pv_ac_kw,
           (slot.value ->> 'pv_dc_kw')::double precision AS pv_dc_kw
      FROM energy_manager.forecasts f
      CROSS JOIN LATERAL jsonb_array_elements(f.body -> 'intervals') slot(value);

CREATE OR REPLACE VIEW energy_analysis.execution_v1 AS
    SELECT sequence AS event_id, at AS recorded_at, kind, body::jsonb ->> 'plan_id' AS decision_id,
           body::jsonb AS event
      FROM energy_manager.events
     WHERE kind IN ('command_intent', 'commanded_dry_run', 'actuator_service', 'actuator_error',
                    'deadline_fallback_activated', 'ev_incident', 'ev_diagnostics', 'plan_recovery');

INSERT INTO energy_manager.storage_version VALUES (1) ON CONFLICT DO NOTHING;
