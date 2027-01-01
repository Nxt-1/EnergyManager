# Diagnostics

**Approved V6 target · [F6 closed 15 December 2026](../research/V6_PACKAGE_4.md).** The published [V5 contracts](https://github.com/Nxt-1/EnergyManager/tree/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications) remain in force. Implementation and verification are pending.

Requirement: ARCH-030

The shared browser Diagnostics view provides planning dataset coverage and export. Read [Persistence](PERSISTENCE.md) when changing the source or capture consistency, [Planning](PLANNING.md) for decisions, and [Frontend](FRONTEND.md) for shared presentation.

## Schedule downloads

Use the current accepted plan ID for **Download schedule JSON**, even when a later attempt failed. Show the planned start and calculation duration when available. With no accepted plan, show that explicitly and omit its link. Show any open planning failure and its evidence separately. Opening Diagnostics uses dashboard state for these actions without scanning the archive.

**Download recent diagnostics** returns a private, no-store JSON attachment with the last 30 elapsed minutes of planning requests, failures, retries, recovery, input and forecast errors and related events by recording time. Use the existing field allowlist, report filtered or malformed records, and fail explicitly above the 32 MiB limit. It does not start a dataset job.

**Recent calculations** requests the latest 30 recorded decisions on demand. Distinguish the current accepted schedule, earlier acceptances, candidates, rejections, superseded and expired attempts and other outcomes. Show the installation-local recording time, duration and recorded reason or status when available. Allow individual downloads and record inspection without displaying raw decision JSON.

Download the original server response directly, including the input snapshot, digest, result, disposition and any saved strategic evidence. A failed attempt carries its stage, request, timing, budget, cause, exception type when available and previous plan identity. Before snapshot creation the snapshot is JSON null with its own checksum. Include the available observation, policy, capabilities, goals, revision and forecast identity separately in the result. Such an attempt cannot be replayed or activated. Keep the payload independent of display conversions. Name files by record type and local recording date, time and UTC offset. Keep household files private. These downloads are independent of dataset jobs.

## Workflow

Opening Diagnostics requests indexed available dates. Entry is immediately available. Default to the latest seven days clipped to available history, or restore the completed dataset's period. Keep each untouched instant, including fractions of a second and the later occurrence of a repeated hour. Preserve edits during date discovery, polling and job completion. Allow all available history or a contiguous interval. Use the [shared local clock rules](FRONTEND.md#display-and-source-attribution). Include Start and mark End with “End time excluded”. Identify missing or invalid fields, skipped times and an End at or before Start, and explain how to correct them.

Polling only retrieves job status. **Analyze full history** optionally starts a cancellable coverage job. Show the history range, event and decision counts, source size and capture time. Keep **Download coverage** with its own analysis or dataset, including earlier exports.

**Prepare dataset** starts one shared cancellable job. Read the selected period and necessary context only. Report stages, records read, decisions processed and identified, and bytes processed while packaging. Never invent progress or shorten the request silently. Reopening the page restores job status. Group each completed dataset's own period, elapsed duration in human units, file size, download and removal actions and expiry. Show a separate selected interval and duration only when it differs from completed periods.

Keep the household privacy reminder. Show failures, empty periods, omitted decisions, unavailable starting context and incomplete coverage in plain language. Identify sampling gaps by series using the selected gap counts for a dataset and full counts for an analysis. Keep filtered field counts, technical JSON and general limitations in the downloads. Never sum field exclusions with lost records or infer continuity from counts.

## Archive selection and format

Use a disk-streamed ZIP with UTF-8 JSON/JSONL. Selection is a half-open UTC interval `[start,end)`. Preserve installation zone and source times.

- Manifest records format version (currently 1), exporter version, schema fingerprint, requested UTC/local range, capture bounds, selection rules, member counts/ranges/SHA256, omissions and limitations. Exporter version is separate from historical producer identity.
- Coverage describes the export's own consistent snapshot. Prior coverage may differ. Use compact per-series UTC daily counts and a 300 s gap threshold on actual observation/sample timestamps, retaining separate recording times.
- Events preserve supported observation/measurement, intent, outcome, lifecycle, goal, permission, control and EV progress/incident fields. Planning request and overrun events carry the request identity and effective budget in seconds. Cancellation can link a replacement request. Include events by recording time and measurement/observation entries by valid source time. Deduplicate and label the selector. Include supported dated load and background samples.
- Preserve all decision dispositions selected by recording time, complete horizons, forecast/observation context, execution protocol, result identity and the input digest. Results processed for admission record the request identity and effective budget. The frozen input retains the budget for archived candidates. Decode legacy text or zlib while preserving digest-bearing JSON bytes. Explain corrupt, unsupported or incomplete records as omissions.
- Include labelled boundary context: latest applicable pre-start accepted decision, latest observation/measurement, context-changing goals/permissions/execution events and referenced predecessors. Include each selected request’s direct prior schedule and follow activation, hold and running-work dependencies. Stop following unrelated earlier warm starts at the boundary. Report absence of valid context. Preserve stable ordering and identity, including same-timestamp ties.

Export represents evidence with explicit gaps and unavailable initial context. Counterfactual replay requires separate checks. Do not fabricate missing historical measurements/forecasts or force stocks and peaks from actual history into alternative scheduling.

### Planning evidence

For selected decisions retain the [candidate evidence](OPTIMIZATION_MODEL.md#candidate-evidence) and [activation links](PERSISTENCE.md#decision-evidence-and-activation) within the export allowlist. Include effective differences and identities, variable-duration commands, physical events and publication mapping, applicable service and priority proofs, consent and certificate lifecycle, quarter prefixes, measured handover and remaining allowances, validation, reasons and comparison components. Distinguish forecast, command, acknowledgement and measurement. Preserve missing context explicitly, including absent links and unavailable or incompatible protocols.

Distinguish internal trial summaries from rejected decisions, expired or superseded results, staged candidates, actual activation and recovery. Link incident, retry, escalation and resolution outcomes without unrelated notification content. Report any evidence excluded for privacy, format or size within the existing limits. Never alter digest-bearing bytes to imply complete replay.

Export available [strategic ESS evidence](ESS.md#strategic-activity-evidence) under its own revision, including grouping, unrounded effects, confidence, omissions and effort. Mark missing or interrupted coverage. Do not trigger comparisons on export or wait for optional results at staging, admission or activation. Preserve the accepted result unchanged when explanations arrive later.

## Capture, access and limits

Run each dataset and full analysis in a fresh process. Send the PostgreSQL login over a private pipe, exclude HA tokens and do not load the controller or credential store. A worker connection failure fails that job alone. Keep controller database loss handling independent. The parent owns cancellation, the deadline, progress, artifact publication and partial cleanup.

Validate the V6 encoded candidate as a typed binary field with strict base64. Preserve the original decision bytes. Keep field selection, sensitive-key detection and free-text checks on legacy and unstructured fields. Repeated token-like prefixes must not cause repeated scans of the same encoded text.

Use an independent read-only repeatable-read PostgreSQL transaction for every capture. Create a session-local temporary table before the transaction for coverage timestamps and gap calculations. Closing the connection drops the table. Record capture bounds. Keep scans, compression and hashing off the control connection and event loop. PostgreSQL exports the application dataset, with selected original Recorder series available separately from its analysis interface. Export does not change operational state, request planning or control hardware.

Keep job/status/download/cancel/delete within local or authenticated same-origin ingress authorization. Use opaque IDs, fixed managed paths and no-store attachments. A field allowlist excludes credentials, setup files, raw provider payloads and unrelated notification data. Omit sensitive legacy content without rewriting a valid digest. State that filtered output can still contain household operation data. The catalog can count excluded kinds without dumping them.

One active job, 30-minute runtime, 32 MiB decoded-record cap and 256 MiB free-disk reserve bound the worker. Full analysis preflight reserves three times the estimated source size plus the disk reserve. Period exports need no full copy. Check free space throughout both operations. Bound packaging buffers and scan memory. Catalog limits are 100,000 decisions, 1,000 event kinds, 2,000 omission categories, 36,600 daily buckets per series and 16 completed artifacts. Fail with cleanup rather than truncating silently. Cancellation must act during longer phases.

Retain completed artifacts for 24 hours including across validated restart. Expire links immediately and protect active downloads. Cancel, explicitly remove or expire only managed artifacts. Clean partial/orphaned jobs and report interruption instead of resuming unknown state. [ARCH-032](../BACKLOG.md#arch-032--diagnostics-page) tracks the unresolved page disposition.

## EV consumption

In configured mode show [shadow learning](EV.md#passive-consumption-learning) status, configured fixed rate, accepted drives, kilometres, estimated consumption, lower-confidence and weather coverage counts and exclusions. Compare mean absolute kWh errors on common samples for each group. Separate pre-departure forecasts, distance-corrected forecasts and retrospective estimates. Missing scores remain absent. Confirm Reset learning explicitly. Only new observations count afterwards. Keep Journey consumption in Settings and all charging behaviour unchanged.

Show the usable capacity behind estimated consumption. For models migrated from multiple older drives, explain that varying capacity settings could make their contributions approximate. Display only the current [comparison period](PERSISTENCE.md#ev-consumption-history). When learning exists but no new drives have been scored, show that learning is retained and the comparison awaits its first eligible drive. Older aggregate errors cannot reconstruct individual past predictions.

## Belgian market status

When the [Elia archive](PERSISTENCE.md#belgian-market-archive) is enabled, show Data collection separately from Planning dataset. Summarize current feeds, last update, tomorrow's publication state, historical price gaps and how many configured local meters have saved readings. Details shows current and historical attempts, successes, errors and retries, stored ranges, checked days, missing intervals by component, rejected timestamps and storage size. Distinguish pending publication from transport failure. Keep the unverified price reference visible in Details. Omit backfill monitoring and completion estimates.

For each active [meter mapping](INPUTS.md#meter-boundaries) for P1 import/export energy, go-e total or indoor/outdoor heat pump power, show its latest PostgreSQL event matching both role and entity. Include recorded and source timestamps, kWh or W, unavailable values and errors. Distinguish missing records from failed archive reads. Never substitute live readings. Keep the private planning ZIP allowlist unchanged.
