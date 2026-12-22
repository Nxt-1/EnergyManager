# EnergyManager work state

Use the [maintenance procedure](RUNBOOK.md#maintaining-work-state) when ownership, authority or status changes. Chat IDs below use host `local`. Checkpoints and runs are relative to the [development workspace](RUNBOOK.md#local-development-workspace-and-completion-based-cleanup).

## Published baseline

| Evidence as of 22 December 2026 | Version | Source |
|---|---|---|
| On main and published | **6.1.13** – [0f4e6bd](https://github.com/Nxt-1/EnergyManager/commit/0f4e6bdd7cb2f22a540447c1551062ffaefecfdc) | [All six jobs passed](https://github.com/Nxt-1/EnergyManager/actions/runs/51008461181), including publication. |
| Last independently verified image | **6.1.12** · [a88241d](https://github.com/Nxt-1/EnergyManager/commit/a88241d91f0d3fd2d5c5962131d5a44d11bc4865) | GHCR version and linux/amd64 provenance in `runs/washer-endpoints-6112/registry-6112/verified.json`. See `checkpoints/washer-endpoints-6112-launch.md`. |
| Last operator-reported installation | **6.1.9** | `checkpoints/ev-header-619.md`. Live sensor archiving remains unverified. |

## Active implementations

**[ESS recovery](specifications/ESS.md#reserve-recovery-and-refill) – 6.1.14.** Local chat `01a29cd0-daba-7782-85cf-9638112e0ba8` owns design and implementation on `codex/ess-recovery-hysteresis` in `runs/ess-hysteresis/integration`. User authorized cause-independent recovery with configurable hysteresis and direct release to main after 6.1.13. Verify offline, CI, publication and image provenance in `checkpoints/ess-recovery-hysteresis.md`. No installation.

**[EV consumption learning](specifications/EV.md#passive-consumption-learning) · 6.1.13.** Implementation - EV consumption learning (`01a29a4f-3e95-75f3-8635-d0358775d6df`) with architecture `01a29a01-81d2-74b0-b5de-9f6a04d26067` owns `codex/ev-capacity-recalibration` in `runs/ev-capacity/release`. User authorized automatic capacity recalibration, retaining older learning with a labelled approximation for mixed capacities, and direct release to main. Verify offline, CI, publication and registry provenance in `checkpoints/ev-consumption-learning.md`. No live access or installation.

**[Overview and EV](specifications/FRONTEND.md#overview-and-ev) · 6.1.6.** UI overhaul (`01a27fa3-a5d0-77e0-a9be-5cef69788c78`) owns the authorized release from `codex/ui-overview`. Verify the GHCR version and linux/amd64 provenance against the published commit, then update `checkpoints/ui-overhaul.md` and close this entry. No installation authority.

## Active architecture and research

- **Dynamic tariff** (`01a17cd0-618b-77f2-be82-7809155f6722`). [ARCH-016](BACKLOG.md#arch-016--dynamic-tariff-comparison) remains unassigned. The [Elia archive](specifications/PERSISTENCE.md#belgian-market-archive) leaves price identity unverified and gaps explicit.
- **Altherma** (`01a16511-37fd-7e83-93bd-ebb0e536d514`). [Commissioning design](proposals/ALTHERMA.md) depends on hardware and telemetry evidence. Implementation is unassigned.
- **Planning review** (`01a1cc3a-ed08-7f50-9aba-20552446bce1`). The user withheld [EV-A014](proposals/EV-FOLLOWUPS.md) handoff. [Task history](BACKLOG.md#arch-035--persistent-task-history) remains design work. Further solver research or implementation requires separate scope.

## Outstanding verification and blockers

- **Site operator.** [F7](research/V6_F7_CASES.md#final-f7-assessment) covered all 20 cases offline. The operator reported active control, confirmed backup coverage, disabled automatic updates and declined a site rollback rehearsal and a `breaking_versions` change. [Supervised commissioning and unattended acceptance](research/V6_F8_WORK_PLAN.md) remain open. Obtain separate authorization before site work.
- **Measurements and retention.** The operator still needs to verify indoor and outdoor heat pump power mappings, live archiving, P1 boundaries, archive growth and actual Recorder purge settings. See [market history checks](RUNBOOK.md#market-history-checks), `checkpoints/market-612.md` and Data retention (`01a25278-6a0c-7622-9d94-399c14dfc719`). No retention change authorized.
- **EV delivery.** The user-operated investigation closed with [working limits](VERIFICATION.md#ford-puma-and-go-e-evidence). The physical cause of non-delivery remains unresolved. Preserve `evidence/ev-error-investigation/` for EV charging errors architecture (`01a1b5ee-a26d-7481-8cfe-f160c58f7efc`).
- **Calendar.** The installation owner controls [proxy and callback checks](RUNBOOK.md#calendar-callback-and-proxy-boundary). Live [synchronization](specifications/EV.md#trip-calendar-and-synchronization) and [reminder delivery](VERIFICATION.md#6015-referee-departure-reminders) need separate verification.

## Preserved local work

- **Project cleanup** (`01a28ea8-96cd-7933-9f8a-34b7b165eb83`). See `checkpoints/project-cleanup-20261219/README.md` for the cleanup report.
- Keep `codex/dashboard-cleanup-agents` and `backup/dashboard-cleanup` pending a dashboard decision. Review remaining checkouts separately, including the independent `checkouts/v6-f7-p0` clone. Preserve external F7 qualification evidence. See the cleanup report for the retired V6-F7 folder and remaining EV-A002 and V4.7 files. Keep LP research and original datasets.
- Earlier drafts remain in `checkpoints/docs-restructure-20261129T082434Z/before.zip`, `history/documentation-review-2026-11-18/` and `history/instruction-review-2026-11-13/`. Preserve installation backups and user-supplied evidence.
