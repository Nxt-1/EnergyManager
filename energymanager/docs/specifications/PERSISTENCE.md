# Persistence

Read [Planning](PLANNING.md) and [Live control](LIVE_CONTROL.md#startup-shutdown-and-recovery) for the use of saved authority. Consult [Diagnostics](DIAGNOSTICS.md) for export and [RUNBOOK.md](../RUNBOOK.md#backup-recovery-and-rollback) for operations.

## Backend selection and ownership

SQLite remains the default. V5 can use PostgreSQL for EnergyManager and HA Recorder in the same database, with separate writable ownership and schemas. A nonblank masked HA app option `postgres_dsn` takes precedence over `ENERGYMANAGER_POSTGRES_DSN`. If both are unset, select SQLite. An invalid or unreachable configured PostgreSQL destination fails without exposing its DSN or silently switching stores. Preserve the selected configuration and original database. No automatic V3 import or SQLite-to-PostgreSQL history migration is implied.

The app owns its configuration revision, requested hardware states, trips, goal and permission state, EV measurements/progress and manual scope, ESS reserve evidence, appliance profiles/captures, forecasts, decisions, recovery state and application events. Recorder owns its original selected source measurements in the shared topology. Maintain original identities, observations, units and quality. Preserve the difference between original source series, validated combined readings and derived histories. Repeated reads of a single validated frame do not invent distinct measurements.

## Decision evidence and activation

Keep immutable canonical input bytes, input digest, forecast identity, versioned execution context, result bytes/checksums, disposition and producer identity. Preserve actual clock and time metadata and scopes needed to explain missing evidence. Support legacy text and compressed snapshots without normalizing bytes when the original digest applies. Protocol versions mark historical semantics and unsupported formats fail explicitly. Use separate derived evidence when replaying under a new interpretation.

Stage a candidate independently of authorization to activate. The application observes archive acknowledgement and applies current admission under the original request deadline. Record actual activation and change the recoverable accepted reference atomically. A late/unconfirmed archive can remain for diagnosis, but only a valid activation can supersede recovery. Preserve permitted legacy recovery based on compatible existing metadata, verification and current runtime gates. Do not infer missing provenance or retroactively promote older evidence.

## PostgreSQL analysis, faults and resource boundaries

PostgreSQL stores selected original entity states under HA Recorder ownership and application data under separate EnergyManager ownership. The versioned `energy_analysis` interface exposes allowlisted Recorder series and separate forecast, decision and execution records. Resolve Recorder tables during the query so Recorder can migrate independently. Preserve source IDs, units and unavailable states. Use explicit interval/timestamp and decision identities for joins. App graphs, forecast learning, midnight meter totals, appliance evidence and diagnostics use the selected backend with independent historical connections. For exact browser archive selection see [Diagnostics](DIAGNOSTICS.md#archive-selection-and-format).

Use bounded asynchronous reporting for application events. PostgreSQL's archive worker retries writes with a bounded in-memory queue and reports rejected writes or backlog failure. An extended outage, exceeded backlog or process loss can leave gaps. A historical query must not block control. Preserve useful source-resolution energy and replayable decision history where capacity permits. Storage or retention changes and consolidation of prior stores require explicit design and cutover decisions. ARCH-029 operational acceptance and remaining limits are indexed in [VERIFICATION.md](../VERIFICATION.md).
