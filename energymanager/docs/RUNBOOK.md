# Development and operations runbook

Select the procedure you need. Use [AGENTS.md](../../AGENTS.md) for authorization,
[Architecture](ARCHITECTURE.md#documentation-routing) for behavior, and
[WORK_STATE.md](WORK_STATE.md) for ownership and release status.

For historical V5.0.12 behavior use the [published specifications](https://github.com/Nxt-1/EnergyManager/tree/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications). Local specification links describe the [approved V6 target](research/V6_PACKAGE_4.md). F6 approval changes no operating procedure or release authority.

## Development coordination and current work state

Before implementation, identify the approved task, current owner and published workflow
baseline. A small, isolated fix can be developed on main when the checkout is clean
and matches published main. Use separate branches from the approved baseline for
large releases, parallel work or unrelated local changes. Keep pending drafts separate
and reconcile shared records before integration.

For project coordination, message another chat only when the assigned work is complete
or when a question needs that chat's answer to proceed. This applies in both directions.
Verify the registered destination chat ID/host and link the task. Record routine progress
and CI run links in the existing checkpoint. The implementation chat owns verification,
integration and authorized publication, subject to the external dependency rules in
AGENTS.md. Neither chat waits for the other. Record durable answers in the maintained
contract or decision and current ownership or blockers in WORK_STATE.md. New behavior
or expanded scope returns to the user. Continue independent authorized work if useful.
Otherwise record the dependency and end the turn.

### Maintaining work state

Keep [WORK_STATE.md](WORK_STATE.md) short enough to read at the start of every task.
Before editing, compare the current file, published main and any announced drafts.
Reconcile changes by topic and preserve other owners' updates.

1. **Start.** Register each authorized implementation once. Record the owner and
   counterpart, actual chat IDs and host, scope, checkout or branch, target release
   if assigned, dependencies and next action. Keep design discussions under research
   until the user authorizes implementation.
2. **Update.** Edit the existing entry when scope, ownership or status changes.
   Keep blocked work visible with the unresolved dependency and who can clear it.
   Record detailed results and workflow links in the external checkpoint.
3. **Release.** Distinguish the commit on main, successful publication, verified
   registry image and operator-confirmed installation. Update the baseline in place
   with the version, commit and evidence. Keep any outstanding check explicit.
   Record results that arrive after a push in the checkpoint and reconcile them
   at the next authorized documentation update.
4. **Close.** Once the authorized scope and all required gates pass, preserve release
   changes in the [changelog](../CHANGELOG.md), contracts in the specifications,
   rationale in [Decisions](DECISIONS.md) and reusable evidence in
   [Verification](VERIFICATION.md) or its linked records. Remove the completed
   entry after confirming those records are accessible. Carry forward only genuine
   follow-ups with their owner, authority and next action. Move deferred ideas to
   the [backlog](BACKLOG.md). Retire local preservation notes only after the
   underlying work has been reconciled or explicitly released for cleanup.

### Task-specific implementation chats

The user's request, for example "Start a new implementation chat for [task]", authorizes
creating and starting that scoped chat. Design agreement/backlog entries alone do not.
Automate these steps within the ordinary task flow; no recurring polling task is needed:

1. Create a fresh chat in the EnergyManager project and follow the existing isolation
   rules. Use the configured model/reasoning defaults unless the user specifies them.
   Do not fork the old implementation history. If creation is pending, record the
   request and end the turn. Do not issue a duplicate request. On resumption, confirm
   the actual chat identity before registration.
2. Name it **Implementation — [short task name]**. Include a release number only when
   assigned; the task, not an assumed version, determines its identity.
3. Supply a concise initial brief with the explicit authorization/scope, relevant
   architecture/backlog section links, acceptance criteria, architecture-chat identity,
   dependencies and starting-state constraints that matter. Refer to existing documents;
   do not copy transcripts, whole specifications, old logs or create another handoff file.
4. Register the actual title and task details following [Maintaining work state](#maintaining-work-state).
5. Keep the same chat for related fixes, retries, verification and release. Starting a
   different task requires a new user request; do not launch unrelated follow-ups.
6. When the authorized outcome and required verification/integration/publication are
   complete, save a concise completion report and evidence links, close the
   [work state entry](#maintaining-work-state) and report completion to the registered architecture counterpart. Then
   archive the completed implementation chat using the app tool. This is standing
   authorization for that completion message and archiving, not permanent deletion.
   Keep incomplete, failed, paused, blocked or decision-pending chats open. Worktree
   retirement remains subject to its separate cleanup checks; retain required evidence.

For large planning research/benchmark operations, the user also prefers a fresh task
chat with a concise evidence-based brief, registration and a report back to Planning
review before archiving. Keep heavy execution out of the architecture chat. A question
about prerequisites authorizes read-only preparation; the comparison/repair scope
must be explicitly authorized before starting new runs. Preserve the task chat through
related preparation, fixes and tests; archive only after its authorized operation is
complete and the completion report has been received. Leave decision-pending or
unfinished work open. This does not change live-operation or delivered-code boundaries.

## Solver changes

Apply this procedure to changes that can affect solver behaviour, including small changes to candidate generation, search order, budgets, objectives or the mathematical model. Scale the experiments to the risks and trace indirect effects across the joint plan.

1. **Define what must hold.** Identify the affected specifications and the general behaviour under review. Preserve joint EV, ESS and appliance planning, service and recovery priorities, physical and permission constraints, economic calibration, independent verification and retention of the best verified schedule. Bring any proposed change to these rules to the user for an explicit decision.
2. **Research before implementation.** Keep the triggering example as a regression case. Compare plausible approaches across historical inputs, original V6 research cases and labelled synthetic variations. Include cases where the opposite choice should win. Check which alternatives the search actually generates as well as how it ranks supplied alternatives.
3. **Compare like for like.** Follow [frozen comparisons](#frozen-ev-replays-and-comparisons) against the published baseline. Match inputs, prior state, budgets and environment. Record per-case service, cash, stock-adjusted cost, full score and components, EV delivery and transitions, ESS recovery and final stocks, grid peaks, appliance outcomes, time to first verified schedule, total time, memory and timeouts. Test restricted budgets and retention on interruption. Investigate every material regression individually, even when averages improve.
4. **Review with the user.** Present the evidence, trade-offs, uncertainty and proposed acceptance criteria before choosing an approach. Research approval alone gives no implementation authority.
5. **Requalify before adoption.** Map the change against [all 20 V6 cases](research/V6_F7_CASES.md#owners-and-status). Explain unaffected cases and rerun affected experiments, paired comparisons and the full application regression suite on the authorized integrated change. Record missing coverage, unresolved results and differences from baseline. Review results with the user before adoption. The [normal verification and release gates](#verification-sequence-and-stopping-rules) still apply.

## Verification sequence and stopping rules

During development, use focused checks. Before expensive full-suite, contention,
packaging or release runs, review the implementation against the agreed behavior and
acceptance criteria, including relevant failure paths and boundary cases. Use the
existing task/checkpoint if a brief acceptance map is useful; do not create another
specification or review document. Resolve identified gaps before starting release gates.
After a relevant correction, repeat affected checks and required release gates rather
than restarting unrelated investigation. A passing run does not cover later source edits.

Keep heavy benchmarks separate from tests with strict solver/time budgets so resource
contention does not obscure failures. When a failure appears unrelated to the change,
compare it early with unchanged main using the same environment and confirmed imports.
Once a controlled baseline reproduces it, preserve the case/result and stop unrelated
repair work. Expand only for new evidence or actual regression risk. Existing mandatory
CI and publication checks on the integrated revision remain required; a baseline failure
is not permission to skip or weaken them.

Use supported browser timeouts and short, bounded waits. If a download stalls, inspect
job/browser/file status before retrying; separate starting the download from checking
completion where the tool supports it. Avoid repeatedly invoking a long blocking save.
When browser-download acceptance is required, verify the actual saved artifact once
complete, retaining compact hash/result evidence. Do not repeat a successful interaction
unless a relevant change affects it. Keep full build/test output in external run logs
and return concise results or the relevant failure excerpt to the chat.

Finish when the authorized outcome and required checks pass. If remote checks or
external dependencies remain pending, record their status and end the turn instead of
waiting. Do not mark the task complete, archive its chat or retire its worktree while
required gates remain unresolved. Do not add optional features, extra rounds of review
or broader cleanup solely to continue polishing. Report genuine remaining limitations
and hand off unresolved policy choices explicitly.

## Local development workspace and completion-based cleanup

Keep the repository for versioned project files. Local development storage defaults to
`~/.codex/project-data/EnergyManager`, or `ENERGYMANAGER_DEV_HOME` when explicitly set.
The default respects `CODEX_HOME` when set. This is a project convention; do not put
original evidence in disposable Codex-managed worktrees. Use `evidence/` for original
incident exports/backups, `research/` for investigations, `checkpoints/` for local
release records, `runs/` for synthetic output, `environments/` and `cache/` for tools,
and `history/` for preserved local history. Existing manual checkouts may live in
`checkouts/`; create new isolated work using Codex-managed worktrees outside Git.
The ignored machine-local `.codex/config.toml` grants the approved external directory
as an additional workspace-write root for trusted project sessions. `.worktreeinclude`
copies that local config to new managed worktrees. Saved configuration applies when
a session loads it; an already running session retains its current permission snapshot.

Prepared Windows environment (Python 3.13, pinned runtime/dev locks):

```powershell
$dev = Join-Path $env:USERPROFILE '.codex/project-data/EnergyManager'
$py = Join-Path $dev 'environments/py313/Scripts/python.exe'
$env:ENERGYMANAGER_DEV_HOME = $dev
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPATH = (Resolve-Path 'energymanager/src').Path
$env:RUFF_CACHE_DIR = Join-Path $dev 'cache/ruff'
$env:MYPY_CACHE_DIR = Join-Path $dev 'cache/mypy'
$env:UV_CACHE_DIR = Join-Path $dev 'cache/uv'
& $py -m energymanager --version
```

Use a unique external pytest `--basetemp` per concurrent task. `PYTHONPATH` must select
the checkout being tested; a shared dependency environment
does not select another checkout's source automatically. On a fresh machine, create an
external environment with Python 3.13 and install `energymanager/requirements.lock` and
`energymanager/requirements-dev.lock`; keep interpreter and dependency paths outside Git.

From `energymanager/`, `python tools/offline_e2e.py` and
`python tools/benchmark.py --case mixed --budget 120` create unique external runs and
print their paths. `--artifacts-dir` overrides their external parent directory.
Each run contains its synthetic databases/configuration and report. Promote compact useful reports into versioned evidence only when appropriate. CI uses the same
external defaults without a machine-specific path. Use explicit external `--data`,
`--config`, `--solve` and replay `--output` paths for local application runs. Build with
`--outdir` outside Git; setuptools may create temporary build metadata in the checkout,
which must be removed after the build completes.

Successful disposable output can be removed after verification is recorded and any
required publication succeeds. For failures, first preserve the minimal reproduction,
inputs and diagnostic conclusions; then remove the remaining temporary output. Keep
that diagnostic evidence until the issue/fix is resolved and verified. Original
installation backups and user-supplied evidence need explicit deletion approval.
Active/paused work is protected. There are no 7-day/30-day retention timers.

```powershell
python tools/dev_workspace.py path
python tools/dev_workspace.py complete RUN_ID --record EXTERNAL_CHECKPOINT --reason 'Verification recorded; publication complete or not required'
python tools/dev_workspace.py cleanup
python tools/dev_workspace.py cleanup --apply
```

Completion requires the run owner to have exited and its retained record to exist
outside `runs/`. Cleanup checks ownership, completion, record hash and directory links;
preview is the default. Legacy material without run ownership records stays protected
until explicitly classified. Worktree retirement separately checks integration, current
changes, chat activity and unique ignored evidence. Retain branches when retiring a
checkout. The 13 November migration inventory maps historical repository paths to
their new locations under `checkpoints/storage-migration-2026-11-13/`.

## Offline fixtures and diagnosis

Commands below run from `energymanager/` using the interpreter and absolute PYTHONPATH
selected above. Tool `--help` and source are authoritative for available options.
Use separate preview ports and disposable stores for concurrent chats. These fixtures
use fake/local services; live systems and original evidence retain the authorization
and protection rules in AGENTS.md.

### Synthetic application previews

`tools/offline_e2e.py` runs the configured full-horizon integration before exposing
its optional preview. `--serve` keeps it on localhost:8102. In a second terminal,
`tools/native_dashboard_preview.py` serves localhost:8103/native-preview against that
backend. The latter simulates HA built-ins/Supervisor and is not live HA validation.
A preview may seed display-only scenarios after normal integration acceptance; such
scenarios are not new solver proofs or hardware results.

```powershell
& $py tools/offline_e2e.py --serve --feedback-fixture
# Separate terminal, with the same environment:
& $py tools/native_dashboard_preview.py
```

Choose only scenarios relevant to the task; flags can be combined where supported:

| Fixture/option | Purpose and important limit |
| --- | --- |
| `--routing-fixture` | A synthetic Google referee match produces one outbound and one return drive through fake Calendar and Maps and a real seven-day joint solve. This is also a CI fixture. |
| `--history-fixture` | Synthetic older five-second archive samples, peaks, an outage and unknown EV stock; leaves current readings and control authority unchanged. |
| `--profiles-fixture` | Synthetic appliance recordings, incomplete/gapped reviews and fake Bosch feedback. Requires `--serve`. |
| `--feedback-fixture` | Counter/connection faults, manual-stock completion and changed-report recovery via the local-only `/synthetic/feedback` endpoint. Requires `--serve`. |
| `--ev-fault-fixture` | Synthetic incident and pre-onset diagnostic samples, seeded after normal E2E acceptance. Requires `--serve`. |
| `--planner-failure-fixture` | Synthetic rejected decision for diagnostic/export display. Requires `--serve`. |
| `--deadline-margin-fixture` | Display-only cautious-deadline warning; no infeasibility proof. Requires `--serve`. |
| `--input-fault quarter\|stale\|unavailable\|read_failure\|charger\|progress` | Fault projection after baseline acceptance; inspect the tool for each scenario's scope. Requires `--serve`. |

Stop owned preview processes after inspection; do not disturb another chat's server.
For alternate ports, pass `--port` to the backend and both `--backend` and `--port` to
the native preview.

`tools/trip_calendar_preview.py` is the lightweight Drive editor fixture: fake
Google Calendar, Places and Routes and disposable storage, deliberately without a plan solve.
Use it for calendar interactions; use the full application fixture when planning/control
integration is part of acceptance.

```powershell
& $py tools/trip_calendar_preview.py --port 8104
# Separate terminal:
& $py tools/native_dashboard_preview.py --backend http://127.0.0.1:8104/ --port 8105
```

### Frozen EV replays and comparisons

Preserve the original snapshot/export, digest, producer version and original solve
budget. The application replay accepts a snapshot or `{snapshot,result}` decision and
checks an available input checksum. An explicit `--budget` changes that policy field;
match the original when comparing like-for-like. A fresh solve can return a different
time-limited incumbent and is not a bit-identical replay guarantee.

```powershell
& $py -m energymanager --fixture EXTERNAL_SNAPSHOT.json --solve EXTERNAL_RUN_DIRECTORY/replay.json --budget 120
& $py tools/verify_ev_replay.py EXTERNAL_SNAPSHOT.json --output EXTERNAL_RUN_DIRECTORY/ev-replay.json --budget 120
```

The EV tool performs fresh planning and independent physical/rolling/certificate checks,
retains full output and writes a compact `.report.json`. `--matched BASELINE_OUTPUT`
conditions the comparison on the baseline's final EV/direct-grid quantities, common
required reference and financial envelope. This is a conditioned comparison, not an
unrestricted economic optimum. Report energy, bill, comparison cost, peak and starts
together; fewer starts with less delivered energy does not establish an improvement.
Timeout is unverified, not proof of infeasibility or phase necessity. A valid historical
audit cannot grant current execution authority; use the versioned protocol boundaries
in the [delivery/execution contract](specifications/EV.md#delivered-energy-return-stock-and-reconciliation).

Run comparisons serially without other solver workers. Do not impose recorded later
stocks or peaks after a changed schedule and call it a counterfactual execution replay.
Retain original inputs, source revision, assumptions, raw stages and unresolved outcomes
when the experiment still supports diagnosis or future work.

### Performance investigations

Use `tools/benchmark.py --case mixed|winter|permission --budget 120` for synthetic
planning cases. Stop competing solver/preview workers; record the actual source and
case, inspect independent validity and per-stage bounds, and repeat representative
cases before making latency claims. A single historical runtime is not a guarantee.

For a Diagnostics contention investigation, `tools/diagnostics_benchmark.py` creates
its own synthetic database (default two million events); it never accepts an installation
database. Its report independently counts selection and records concurrent commits,
API/memory and actual fake-actuator ticks. The 1.1s tick gate belongs to its configured
one-second synthetic cadence, not a hardware response specification. Do not run this
large fixture as a routine check for unrelated changes.

## Release and package verification

[CI](../../.github/workflows/ci.yml) and the
[image-publication workflow](../../.github/workflows/publish.yml) define the current
commands, checks and build targets. Use those sources rather than a copied test list.
For a small fix already authorized for publication, reconcile published main, complete
local verification and fast-forward main with the versioned commit in one push.
This also works from an isolated local branch. The workflow runs the checks and both
offline fixtures in parallel, then publishes automatically on success.
If CI fails, the commit is on main but publication is blocked. Investigate the failure.
Use a separate branch when only CI is authorized or repository rules require it.

On a fast-forward push to main, CI can reuse a successful run from a branch
push in this repository on the exact integrated SHA. If no eligible run exists, or if
the lookup fails, main runs all checks on its own revision. A push resulting from a merge
or rebase that changes the SHA therefore runs full CI unless that exact integrated SHA
was already checked on a branch push. The `test` job reports the result of the full
checks or links the reused run. Publication requires that job to pass. When reusing
branch results, check the publication job explicitly. It was skipped on the
[6.0.0 main push](https://github.com/Nxt-1/EnergyManager/actions/runs/49822617306).
Verify the registry digest separately.

After applicable local verification, initiate the authorized remote workflow and record
the exact revision, workflow link, pending status and next gated action in the task
checkpoint. Return control to the user without polling or waiting. On resumption,
check the relevant outcome once for that revision before continuing. If the result is
still pending, end the turn unless independent authorized work remains. If the user
reports a failure, investigate the relevant evidence and repeat affected checks. Never
treat a pending run as passed or bypass required CI, integration or publication gates.

Keep application releases ordered on main. Integrate earlier releases and reconcile
latest shared documents and announced drafts before publication; preserve unrelated
changes. For an authorized application release, match the version in `config.yaml`,
the `ARG BUILD_VERSION` default in `Dockerfile`, `pyproject.toml` and
`src/energymanager/__init__.py`. Check all four before pushing and update CHANGELOG.md.
The published image is `ghcr.io/nxt-1/energymanager:<version>` for amd64. A push to main
changing `energymanager/config.yaml` requests publication. For a manual publication,
dispatch CI on main with `publish` enabled. Inspect the workflow at the revision
being released. Documentation-only changes require no application version bump or
image release.

The Dockerfile pulls Python from Amazon ECR Public. The publication workflow pulls
BuildKit from Google's mirror. Both use digest pins so builds can use the same
images when Docker Hub authentication fails. When refreshing either pin, compare
the upstream image index for `python:3.13-slim` or `moby/buildkit:buildx-stable-1`
with its mirror and verify the linux/amd64 manifest and layers. Update the digest
in the Dockerfile or publication workflow. Tag updates alone do not refresh a pin.

Build locally with `--outdir` in an external run directory. Verify packaged runtime
code/assets/defaults against the intended source, and import the built wheel from an
isolated location that cannot silently load the checkout. Linux container verification
remains required when the local Windows host has no Docker. Capture source revision,
package identity and substantive failures in the task checkpoint. Record known remote
outcomes and pending checks in the checkpoint and reply. Update them on resumption
when confirmed, without a verification-only follow-up commit.
Linux CI runs `bash energymanager/tools/verify_image.sh` on the release Dockerfile using the manifest version. After an authorized publication, supply the already pulled digest reference as its only argument to exercise the exact registry image without rebuilding. Check registry provenance separately. Public image publication does not authorize installation deployment.

## Backup, recovery and rollback

Installation access requires its own authorization. Before an authorized operation,
identify the exact image/revision, selected JSON and SQLite files and a restorable
backup. Default add-on paths are `/config/energymanager.json` and
`/data/energymanager-v4.sqlite3`; custom configuration paths may differ. Preserve
original installation evidence under the external workspace's `evidence/`, outside
disposable worktrees and runs.

Use SQLite's backup API for a consistent snapshot, or stop the application before
copying the database and WAL files. Copying only a live main database file is insufficient.
Preserve source files, timestamps and provenance; do not initialize Store, vacuum,
checkpoint or rewrite an original database merely to inspect it. An existing consistent
copy can be inspected read-only. Original backups and supplied evidence are not subject
to routine run-output cleanup.

Before handover, disable EnergyManager authority and independently verify physical EV/
ESS state. The [EV hands-off contract](specifications/EV.md#ev-specific-hands-off-control)
can veto EV stop writes, so a switch acknowledgement is not a physical-stop guarantee.
Establish the reviewed safe state and sole controller before enabling a replacement.
Keep the V4 configuration/database/logs for diagnosis. V3 options and databases are not
automatically migrated; never point V3 at the V4 SQLite database.

For rollback to V4 before4.0.6, the SQLite master-switch state is not used: those
releases use JSON control/commissioning flags. Restore an explicitly disabled earlier
JSON backup and review the flags before starting that image. Automatic HA connection
and phone-destination configuration differ in older releases. Preserve both current
and earlier backups rather than constructing an assumed compatible configuration.
Current [configuration/authority contracts](specifications/INPUTS.md#settings-and-connections)
and archived release metadata govern the actual versions involved.

## V6 transition and recovery

Use the [approved F8 gates](research/V6_F8_WORK_PLAN.md) and [current authority](WORK_STATE.md) before acting. The following site evidence is required later. Keep secrets, exact identifiers, historical inputs and copies local to the authorized operator. An unknown item is a blocker for its gate.

| Gate | Inventory and required confirmation |
|---|---|
| Before publication | Identify the installed repository, slug, version, architecture, digest and all managed instances. Confirm Supervisor automatic updates are off for this app. Check HA automations, scheduled updates, external management and restart policies. Confirm a repository refresh cannot trigger installation or restart. Record the operator and timestamp, then reconfirm immediately before publication. Manual boot alone gives no such assurance. |
| Compatibility | Record HA OS, Supervisor and Core versions, Proxmox guest limits and free disk. Record actual mode, selected JSON path and checksum, options, environment overrides, paths, permissions, ingress, dashboard resource versions and callback configuration. Confirm credential availability through the operator without exporting secrets. |
| Storage | Identify the effective backend using [selection precedence](specifications/PERSISTENCE.md#backend-selection-and-ownership). Record SQLite path, WAL mode and database size, or PostgreSQL major version, database, schema version, owner, grants, Recorder separation, connectivity and backup tooling. No backend switch. |
| Installation | Compare policy, timezone, tariff, measured monthly peak, P1 quarter sensors, forecast mappings, EV and ESS capacity, limits and stock, charger protocol and hands-off, inverter sign and fallback, appliances, calendars, notification actions and phone destinations. Identify all controllers and independent inhibition methods. |
| Handover | Name the operator, window, acceptable downtime and recovery point. Check master state, in-flight commands, running appliances, deadlines, measured progress, reserve state, manual references, outstanding approvals, alerts and fresh meter evidence. Check again after restart. |

Before any installation change keep an **accessible offline rollback set**. Export the exact running V5 image by verified local image ID with matching architecture and registry provenance. Keep the corresponding app metadata and a supported reinstall route. Store the image archive, cryptographic checksum, configuration, options, secret recovery references, dashboard files and consistent backup together outside the installation. Verify the archive can be loaded on an isolated compatible host without a registry, then test startup with outputs blocked and a restored copy. A tag, a digest alone or an untested cache is insufficient. If the platform cannot export or restore that image, block the transition until an equivalent verified recovery route exists.

Use the [backup procedure](#backup-recovery-and-rollback). Include PostgreSQL ownership, grants and dependent schema definitions. Restore into an isolated destination and protect unrelated Recorder data. For SQLite, open a working copy for integrity checks so WAL sidecars cannot change the preserved set. Repeat the consistent backup after quiescing V5 before the first V6 store open. Reconfirm master off, physical state and independent output and notification inhibition. Never allow two writers.

On a failed check, stop progression, inhibit outputs independently, preserve the failed state and account for post-backup changes. With recovery authority restore the matching V5 image, settings and pre-transition store together. Check the actual controller, master state, stocks, elapsed work, measured peak, outstanding commands and permissions before authorizing control. Never roll back by pointing V5 at a changed V6 database.

## Configure the installation

Use the [app guide](../DOCS.md), [input contract](specifications/INPUTS.md) and
[authority contract](specifications/LIVE_CONTROL.md#hardware-authority) to identify
the exact installation and keep control off until commissioning is authorized.

- For standalone use, set ENERGY_MANAGER_HA_URL and ENERGY_MANAGER_HA_TOKEN
  in the environment. A non-loopback destination requires explicit
  ENERGY_MANAGER_ALLOW_REMOTE=true. The installed HA app uses Supervisor
  discovery/access instead. Use a trusted endpoint and keep tokens out of examples.
- Map P1 import, export and quarter-average demand to the actual sensor entities.
  Check W/kW, clock alignment and the fixed quarter denominator. For daily totals,
  map the combined cumulative import/export sensors (Wh/kWh), rather than individual
  tariff registers, and retain them in Recorder where historical backfill is needed.
- Under Actuators choose go-e Phase switch mode. Use the charger cumulative
  Total energy (eto) sensor for delivery. Under EV fault recovery use the raw numeric
  Car state, model status and error sensors and advancing device frame age. Enable
  those entities if needed. Do not choose translated counterparts or Time since boot
  rounded in hours. See [EV supervision](specifications/EV.md#charging-supervision-and-incident-recovery)
  for optional Ford and reboot mappings and their effect.
- Save and restart to apply installed measurement and ordinary device options.
  Verify valid units/availability and matching reads with writes disabled.
  The immediate hardware switches are separate from JSON and commissioning.
- For a V3 replacement, save old data/config and record an independent rollback
  owner and verified state. Map the existing P1, PV, ESS, vehicle and go-e roles
  explicitly in the new setup. Verify power/energy signs, capacities, limits,
  tariff/peak assumptions, charger transition and actual ESS idle semantics.
  Do not point the later app at an incompatible legacy database.

### Market history checks

On a configured PostgreSQL installation, confirm the combined cumulative import and export sensors in Settings → Measurements. Check go-e Total energy. Select the W or kW power sensor from each heat pump clamp under its corresponding indoor or outdoor unit. Leave unavailable fields blank. Save and restart to apply mappings. No API key is needed. The installed app allows Elia access. Standalone requires existing remote authorization. Look under Diagnostics → Data collection → Details after the first cycle. Tomorrow can be pending before publication.

Use the application owner or grant the analysis reader schema usage, SELECT on `energy_analysis.meters_v1` and EXECUTE on `energy_analysis.market_v1(timestamptz,timestamptz,timestamptz)` after initialization. For a synthetic example of a decision at noon UTC, inspect:

```sql
SELECT * FROM energy_analysis.market_v1(
    '2026-12-19 23:00Z', '2026-12-20 23:00Z', '2026-12-19 12:00Z');
SELECT recorded_at, readings FROM energy_analysis.meters_v1
 WHERE recorded_at >= '2026-12-19 23:00Z' AND recorded_at < '2026-12-20 23:00Z'
 ORDER BY recorded_at, event_id;
```

Check the actual earliest timestamps, missing entities and gaps. Compare matching cumulative kWh readings at consecutive Belgian quarter boundaries separately for import and export. Check meter identity, rounding, discontinuities and timestamp precision. Retain the current tariff card and verify SMR3 and interval availability independently before any contract comparison.

Review Recorder include/exclude rules, `auto_purge`, `purge_keep_days` and scheduled purge actions. [Recorder defaults](https://www.home-assistant.io/integrations/recorder/) remove raw states after ten days. Hourly long-term statistics cannot recover them. Preserve needed originals and backups before any retention change. Check PostgreSQL maintenance jobs, disk headroom, WAL, backup growth and isolated restores. The application cannot measure free space on a remote database server. No global Recorder changes are made.

Synthetic PostgreSQL sizing with indexes gave about 210 bytes per price and 450–760 bytes per forecast interval and component. Allow roughly 2 GB for initial historical observations at December 2026 coverage. A 1% change rate across the rolling forecast windows adds about 1.8 GB per year, 10% about 18 GB. These scenarios exclude local events, WAL, backups and database overhead. Measure the actual rate from Diagnostics after backfill. One additional 500-byte local event per second would add about 16 GB per year before indexes.

For the optional integration test set `EM_SYNTHETIC_PG_PORT` only for an isolated loopback PostgreSQL lab with a `fixture` role allowed to create databases. Run `python -m pytest tests/test_market.py` from the application directory. The test creates and removes its own randomized synthetic database.

## Shared PostgreSQL fixture (ARCH-029)

Use a dedicated synthetic database and a local Recorder instance for acceptance.
Create three distinct logins and set their credentials outside the installation JSON.
The following example assumes logins `em_recorder`, `em_app` and `em_reader` and
a database named `em_fixture`. Run the schema setup as its administrator.

```sql
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA ha_recorder AUTHORIZATION em_recorder;
CREATE SCHEMA energy_manager AUTHORIZATION em_app;
CREATE SCHEMA energy_analysis AUTHORIZATION em_app;
ALTER ROLE em_recorder IN DATABASE em_fixture SET search_path = ha_recorder, pg_catalog;
ALTER ROLE em_reader IN DATABASE em_fixture SET default_transaction_read_only = on;
GRANT USAGE ON SCHEMA ha_recorder TO em_app;
ALTER DEFAULT PRIVILEGES FOR ROLE em_recorder IN SCHEMA ha_recorder GRANT SELECT ON TABLES TO em_app;
```

Start Recorder first with its own PostgreSQL URL. For the lab fixture, include the
selected synthetic entity IDs and turn off Recorder's automatic global purge. Use
`recorder.purge_entities` on a separate unrelated fixture entity for the cleanup
check. The global Recorder purge includes selected entities and would remove their
raw history. Installation-specific retention policy belongs to the cutover.

Set `ENERGYMANAGER_POSTGRES_DSN` to the app login's connection string and start
EnergyManager with the usual command. Keep using an explicit external `--data` path
for standalone lab runs because its parent holds the generated configuration and
Diagnostics artifacts. The app creates version 1 of its schema transactionally.
Unset the environment variable for an existing SQLite run. Schema bootstrap
expects Recorder's tables to be present.

After the first app start, populate the analysis allowlist and grant access through
the analysis schema only. The reader needs neither app-state access nor direct
Recorder table access.

```sql
INSERT INTO energy_manager.analysis_series VALUES ('sensor.synthetic_meter') ON CONFLICT DO NOTHING;
GRANT USAGE ON SCHEMA energy_analysis TO em_reader;
GRANT EXECUTE ON FUNCTION energy_analysis.measurements_v1(text,timestamptz,timestamptz) TO em_reader;
GRANT SELECT ON energy_analysis.forecasts_v1, energy_analysis.decisions_v1,
    energy_analysis.execution_v1 TO em_reader;
```

For a joined read, select the decision ID and entity explicitly. Join the decision
to the forecast by `forecast_id`, select the forecast interval that contains
`observed_at`, and join execution by `decision_id`. Compare measured, forecast,
planned and commanded values using their own units and time bases. An execution
intent or service event does not establish physical delivery.

Exercise backup and restore on the fixture with matching-major `pg_dump -Fc` and
`pg_restore --exit-on-error`. Create the distinct roles on the destination first and
reapply database-specific login settings when restoring into a differently named
database. Compare source rows and the accepted decision against the archive before
considering any installation procedure.

## Prepare a shared PostgreSQL database for V5

Historical procedure for V5. A V6 upgrade preserves the selected backend. Any separate database move needs its own review.

Use one database with separate logins for HA Recorder and EnergyManager.
On Proxmox, a separate Debian guest is one way to host it. Give it a stable
private address reachable from the HA VM and enable its startup with Proxmox.
Run the Linux and SQL commands in the **database guest**. Use its address for
`DB_IP` and the HA VM's address for `HA_VM_IP`. This preparation leaves both
applications using their existing databases. V5 continues to use SQLite
when no PostgreSQL connection string is configured.

### Install PostgreSQL and create the database

PostgreSQL 18 matches the V5 verification. On Debian 12 or 13, use these
commands. If PostgreSQL 18 is already installed, skip to `psql`.
[PostgreSQL Debian packages](https://www.postgresql.org/download/linux/debian/)

~~~bash
sudo apt update
sudo apt install postgresql-common
sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh
sudo apt update
sudo apt install postgresql-18
pg_lsclusters
sudo -u postgres psql -v ON_ERROR_STOP=1
~~~

Each `\password` command prompts twice. Generate a different password for
each login. EnergyManager can read Recorder tables. Each login writes its
own schema.

~~~sql
CREATE ROLE em_recorder LOGIN;
\password em_recorder
CREATE ROLE em_app LOGIN;
\password em_app
CREATE DATABASE energy_manager TEMPLATE template0 ENCODING 'UTF8';
\connect energy_manager
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA ha_recorder AUTHORIZATION em_recorder;
CREATE SCHEMA energy_manager AUTHORIZATION em_app;
CREATE SCHEMA energy_analysis AUTHORIZATION em_app;
ALTER ROLE em_recorder IN DATABASE energy_manager SET search_path = ha_recorder, pg_catalog;
GRANT USAGE ON SCHEMA ha_recorder TO em_app;
GRANT SELECT ON ALL TABLES IN SCHEMA ha_recorder TO em_app;
ALTER DEFAULT PRIVILEGES FOR ROLE em_recorder IN SCHEMA ha_recorder GRANT SELECT ON TABLES TO em_app;
\quit
~~~

### Allow the HA VM to connect

Find the configuration files with `sudo -u postgres psql -Atc 'SHOW config_file'`
and `sudo -u postgres psql -Atc 'SHOW hba_file'`. Set
`listen_addresses = 'localhost,DB_IP'` in `postgresql.conf` with the
database guest's address. Add this rule to `pg_hba.conf` before any rule
that would already match these clients. In the firewall, allow TCP 5432
from the HA VM's address. Keep the server on the private network.
[PostgreSQL connection settings](https://www.postgresql.org/docs/18/runtime-config-connection.html) ·
[PostgreSQL client authentication](https://www.postgresql.org/docs/18/auth-pg-hba-conf.html)

~~~text
host    energy_manager    em_recorder,em_app    HA_VM_IP/32    scram-sha-256
~~~

Restart and test both logins locally. If the cluster differs from
`18/main`, use the version and cluster name shown by `pg_lsclusters`.

~~~bash
sudo systemctl restart postgresql@18-main
psql -h 127.0.0.1 -U em_recorder -d energy_manager -W -c 'SELECT current_user, current_schema()'
psql -h 127.0.0.1 -U em_app -d energy_manager -W -c 'SELECT current_user, current_database()'
~~~

Expect `em_recorder | ha_recorder` and `em_app | energy_manager`.
This completes database preparation.

### Connect HA and EnergyManager during cutover

Before switching, save a restorable HA backup and consistent copies of the
Recorder database and EnergyManager JSON and SQLite files. Retain the
InfluxDB stores. Rehearse rollback using copies and decide how to retain or
import old history. HA does not provide a supported automatic Recorder
migration between database engines. EnergyManager's PostgreSQL state also
starts fresh unless populated by a separate migration. Keep hardware control
disabled during the cutover.
[Home Assistant Recorder databases](https://www.home-assistant.io/integrations/recorder/)

Put the Recorder connection string in the HA configuration directory's
`secrets.yaml`. Merge `db_url` into the existing `recorder:` block in
`configuration.yaml` and retain its other settings. Percent-encode any
characters that have a special meaning in a URL password.
[Home Assistant secrets](https://www.home-assistant.io/docs/configuration/secrets/) ·
[PostgreSQL connection URIs](https://www.postgresql.org/docs/18/libpq-connect.html#LIBPQ-CONNSTRING)

~~~yaml
# secrets.yaml
energy_manager_recorder_url: 'postgresql://em_recorder:RECORDER_PASSWORD@DB_IP:5432/energy_manager'
# configuration.yaml
recorder:
  db_url: !secret energy_manager_recorder_url
~~~

Validate the HA configuration and restart Core. Stop the Energy Manager V5 app.
Open **Settings → Apps → Energy Manager → Configuration**, enter the following
value in **PostgreSQL connection string** and save. The YAML key is `postgres_dsn`.
For standalone EnergyManager, set `ENERGYMANAGER_POSTGRES_DSN` to this value.
If both are set in an HA app environment, the nonempty app option takes
precedence. An unset or empty option uses the environment setting. If neither
is set, EnergyManager uses SQLite. A configured connection that fails prevents startup until corrected.

~~~text
postgresql://em_app:APP_PASSWORD@DB_IP:5432/energy_manager
~~~

Start EnergyManager with hardware control disabled. In the database guest,
open `sudo -u postgres psql -d energy_manager` and confirm that Recorder and
EnergyManager initialized their tables. Verify the installed Victron setpoint,
limits, response and communications-loss behavior before enabling ESS reserve.

~~~sql
SELECT max(schema_version) FROM ha_recorder.schema_changes;
SELECT version FROM energy_manager.storage_version;
SELECT m.entity_id, to_timestamp(s.last_updated_ts) AS recorded_at
FROM ha_recorder.states s JOIN ha_recorder.states_meta m USING (metadata_id)
ORDER BY s.state_id DESC LIMIT 5;
~~~

For rollback, disable control and stop EnergyManager. Restore the original
Recorder configuration and restart HA against its original database. Restore
the previous app options, including an empty PostgreSQL field when returning
to SQLite. Restore the pre-cutover EnergyManager version, configuration and
database before resuming control. Preserve the PostgreSQL data for diagnosis
and history.

## Calendar callback and proxy boundary

Supervisor ingress uses container port 8099. The app's Network settings also offer an
optional host mapping for `8099/tcp`, disabled by default. Enable it only on installations
using a separate calendar reverse proxy. Restrict access to the mapped host port to that
proxy and use HTTPS for the public URLs.

For separately authorized calendar deployment, use the installation's exact OAuth
client, redirect URI, public HTTPS push URI and account/calendar permissions. Forward
only GET `/api/ev/calendar/callback` and POST `/api/ev/calendar/push`, preserving query
parameters and Google's channel/resource/token headers; do not expose the remaining
application API. Configure proxy access and error logs to omit callback query strings
and webhook token headers. Saving settings or passing fake-provider tests does not validate
real account, billing, certificate, proxy or webhook reachability. See the
[calendar integration prerequisites](specifications/EV.md#trip-calendar-and-synchronization).

For an authorized referee cutover, open **Load calendars** and mark **Referee calendar**
on the subscribed source calendars. **Show appointments** controls visibility independently.
Keep the existing writable calendar selected, then use **Sync**. Check matched drives
and any pending disappearance confirmations on the EV page. The Settings editor accepts
the former subscription configuration and removes it when saving, with the old file
retained in the normal configuration backup.


## Documentation validation

From the repository root run:

```sh
python energymanager/tools/validate_docs.py
python -m pytest energymanager/tests/test_validate_docs.py
```

The validator checks local Markdown paths and heading anchors, declared identifier
uniqueness, links to retired specifications and proposal status. Declare a stable ID
on a standalone line such as `Requirement: ARCH-030` only at its authoritative
owner. Ordinary mentions do not declare it. Put one `Status: Accepted`, `Status: Proposed`
or `Status: Deferred` line near the top of each proposal. Keep removed-path references
as pinned Git links. The validator ignores external targets and fenced examples.

Use `--help` for configurable word-count thresholds. Excess size is a warning.
Use the documented source links for semantic review. The main CI checks run the
validator before the more expensive steps. Publication requires passing CI.
