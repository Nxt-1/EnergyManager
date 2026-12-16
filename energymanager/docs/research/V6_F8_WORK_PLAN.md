# F8 · Release and operational transition plan

**Approved · 16 December 2026.** [F7 closed](V6_F7_CASES.md#final-f7-assessment) for representative offline qualification. The user authorized gate 1 and synthetic offline work in gate 2 only. The reviewed plan matched all 261 files in the managed checkout. Version 6.0.0 is accepted for the candidate. Remote publication of a candidate branch and hosted CI require separate approval. No access to installation data, automatic transition, publication of a release, installation, operational migration or commissioning.

## Starting evidence

- GitHub [main](https://github.com/Nxt-1/EnergyManager/commit/8fde9f46b0e19c047f6d3e852849e160665c943a) matched the published 5.0.12 base on 16 December. No intervening main changes were found. The [published record](../WORK_STATE.md#published-baseline) identifies its registry index. The installed version, current settings, backend and running digest require separate confirmation. Do not infer them from main.
- The managed P7g source matched tree `e04bf13da07167cb7338db27099093b3479648bc` before these documentation edits. Preserve the twelve approved specifications and the [qualification archive](V6_F7_CASES.md#final-f7-assessment). Their F6 header dates the original implementation status. The hosted subset and test wheel carrying 5.0.12 metadata are evidence only.
- Carry forward all 20 accepted cases, the shutdown and load evidence, the 147 covered and 30 retired former functions and the recorded proof limits. A restricted miss stays unresolved. Unsupported residual authority stays withheld. Interrupted explanations stay incomplete. Recheck affected behavior for a demonstrated defect or changed release inputs. Keep mandatory release CI. No repeat research campaign.

## Gate 1 · Release preparation

**Authorized for offline preparation.** Use an isolated candidate based on the then-current published main. Compare its intervening fixes, schemas, workflows, device mappings and shared records against the qualified tree. Preserve unrelated work. Record every delta, affected cases, checks and the exact integrated commit. Keep a single V6 planner throughout. No operational MILP fallback or runtime selector.

Prepare **6.0.0**, subject to release review and availability. Align config.yaml, pyproject.toml, package version, changelog, Dockerfile defaults and labels, add-on docs and release notes. Flag the existing V5 image description. Preserve existing mount paths including the legacy SQLite filename unless a separately reviewed migration changes them.

Follow the [release checks](../RUNBOOK.md#release-and-package-verification). Verify wheel contents, installed imports outside the checkout, locked native dependencies, assets, migrations and absence of retired execution paths. Build the actual linux/amd64 Dockerfile with release version arguments in an isolated Linux environment. The V5 CI placeholder build version is superseded by the candidate version check. Exercise the image entry point, ingress, disposable stores and both offline configurations with fake endpoints. Record build inputs, base digest, package hashes, labels and results. Hosted execution or remote branch publication requires authorization before use.

**Exit** with an exact candidate, required CI evidence and an inventory of compatibility changes to rehearse at gate 2.

## Gate 2 · Compatibility and restoration rehearsal

Only disposable synthetic configurations and stores are authorized here. See the [site inventory and recovery procedure](../RUNBOOK.md#v6-transition-and-recovery) for the later site gates. Any access to the installation, acquisition of a backup or use of private data needs explicit scope first. Keep sensitive materials outside Git and public workflows.

1. Compare the selected JSON, HA options, paths, secrets handling, time zone, units, entity identities, limits, tariffs, calendars, notification targets and device capabilities with [Inputs](../specifications/INPUTS.md). Record unknowns. Check the actual installed V5 upgrade path. An unconfirmed installation profile blocks cutover.
2. Follow [backend ownership](../specifications/PERSISTENCE.md#backend-selection-and-ownership). Check masked PostgreSQL option precedence over the environment, default SQLite selection and failure without silent fallback. Keep the existing backend. Isolate EnergyManager data and grants from Recorder.
3. Rehearse [consistent backup and recovery](../RUNBOOK.md#backup-recovery-and-rollback). Include the V5 image identity, settings, options, permissions and store. Use SQLite backup or a stopped consistent copy including WAL state. For PostgreSQL use a consistent dump with schema, ownership and grant evidence. Keep originals immutable. Restore to a new isolated target and verify integrity and V5 startup with outputs blocked.
4. Upgrade a working clone with the candidate. Exercise interruption, restart and retry. Compare counts, snapshot digests, measured peaks, EV and ESS progress, appliance state, permissions, incidents and decision history. Reject incompatible execution references. Verify off-state persistence, fresh admission and restoration back to the matched V5 set. Record elapsed downtime, post-backup changes at risk and recovery steps. No writes to original evidence or Recorder.

**Exit** with demonstrated forward and reverse paths, a verified restore point and explicit limits on applicability to the actual site. Resolve any release-critical gaps before publication.

## Gate 3 · Release authorization and image verification

Obtain explicit approval for the exact revision, version and publication scope. A config.yaml change on main can trigger [publication](../../../.github/workflows/ci.yml). Keep that push behind this gate. Confirm automatic installation or restart cannot bypass later gates.

After authorized publication, verify the registry tag, index, amd64 manifest and config digests, source provenance and HA version. Pull by digest in isolation. Repeat the image checks against that published artifact, including startup, installed code and native solver, migrations, fake-service planning and shutdown. A workflow rebuild may differ from the candidate image. Investigate discrepancies and withhold installation if provenance or behavior fails. Record the approved digest. Publication confers no site access.

## Gate 4 · Installation with outputs inhibited

Obtain installation approval for the named host, exact digest, maintenance window, responsible operator and rollback procedure. Confirm the actual running image, configuration and store against the rehearsed baseline. Rehearse any material difference on a copy before proceeding. Verify independent blocking of actuator writes and real notifications before any start. Account for restart, saved-on state, shutdown clearing commands and the EV hands-off veto. A UI switch alone cannot prove physical state.

Stage without connecting V6 to the production store. Store construction itself can run schema changes. If the add-on cannot stage without starting against real data, stop before installation until migration is separately authorized and both gates can be enforced in one window. Keep V5 as sole controller until the authorized handover. Never run two writers.

## Gate 5 · Operational migration

Require separate approval of the backup, migration and restoration scope. At handover disable V5 authority, confirm actual EV, ESS and appliance behavior, quiesce the writer and take a fresh consistent backup. Verify recoverability before touching the selected store. Record in-flight work, clocks, meter prefix, peak, stocks and outstanding actions.

Apply only the rehearsed changes. Keep writes to devices and phones inhibited. Confirm master off across restart, correct backend and source mapping, history integrity, progress, expired consent and fresh permissions. Compare measured state with the first V6 request and independent admission. Check both dashboards and diagnostic access. Uncertain actions must be reconciled before resuming them. Keep supervised or safely inhibited until the next approval.

## Gate 6 · Supervised commissioning

Require explicit live approval for each device and notification scope, operator, observation window and safe stop. Verify prerequisites before enabling any output. If isolation cannot be guaranteed, withhold that exercise.

- Check meter signs, freshness, P1 rollover, time alignment, forecasts and provider access. Confirm [independent protection](../specifications/LIVE_CONTROL.md) and actual stop behavior safely. Avoid deliberately creating a peak violation.
- Observe charger acknowledgement, ramp, phase transition, measured delivery, disconnect and hands-off. Verify ESS target clearing, directional allowances, reserve recovery, inverter fallback, DC tracking and protection response. Follow an appliance through start, feedback, completion and tail without duplicating an uncertain start.
- Confirm delivery to the intended phone, scoped decisions, expiry, stale responses, rejection, retry, escalation and recovery. No test response may grant unintended authority.
- On the actual Proxmox HA guest, record effective quotas and competing load against the two reserved cores and 8 GB shared RAM. Measure CPU, throttling, memory peaks and growth, swap, storage latency, calculation and admission time, cancellation and reaping, control gaps, actuator latency and HA responsiveness during quiet and busy periods. Compare with configured deadlines and the accepted offline evidence. No new timing thresholds follow from hosted measurements.

## Stop, restore and unattended acceptance

At every gate stop progression on identity mismatch, uncertain backup, unintended authority or delivery, invalid metering, unsafe response, inconsistent storage, resource exhaustion or missed protection. Preserve timestamps and evidence. Inhibit outputs, independently establish physical safety and identify the sole controller. Escalate unresolved state to the operator.

Use only the authorized recovery plan. Preserve the failed state and reconcile intervening measurements, monthly peak, fulfilled work and consent before restoring authority. Restore the matching V5 image, configuration and store together with outputs disabled. Never run V5 against an unverified V6 store. Validate physical and persisted state before an authorized restart of control.

**Gate 7 requires explicit unattended acceptance.** Review representative supervised cycles, real HA load, restart, recovery, phone outcomes, outstanding risks and operator ownership. Record the accepted image and store identities, observations, exceptions and rollback readiness. Failed, blocked or unobserved checks stay visible. A passed earlier gate never authorizes a later one.
