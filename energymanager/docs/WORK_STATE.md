# EnergyManager work state

Use the [maintenance procedure](RUNBOOK.md#maintaining-work-state) when ownership, authority or status changes. Chat IDs below use host `local`. Checkpoints and runs are relative to the [development workspace](RUNBOOK.md#local-development-workspace-and-completion-based-cleanup).

## Published baseline

| Evidence as of 21 December 2026 | Version | Source |
|---|---|---|
| On main and published | **6.1.10** · [18c74c2](https://github.com/Nxt-1/EnergyManager/commit/18c74c20b32d3f95cbc6bc6adc394c88a0be1d2e) | [All six jobs passed](https://github.com/Nxt-1/EnergyManager/actions/runs/50897102355), including publication. |
| Last independently verified image | **6.1.10** · [18c74c2](https://github.com/Nxt-1/EnergyManager/commit/18c74c20b32d3f95cbc6bc6adc394c88a0be1d2e) | GHCR version and linux/amd64 provenance in `runs/ev-consumption/registry-6110/verified.json`. See `checkpoints/ev-consumption-learning.md`. |
| Last operator-reported installation | **6.1.9** | `checkpoints/ev-header-619.md`. Live sensor archiving remains unverified. |

## Active implementations

**[Automatic washer recording](specifications/APPLIANCES.md#automatic-washer-recording) · 6.1.11.** Implementation — Automatic washer recording (`01a29a77-c923-7cc3-90bc-385643a88f12`) with architecture Automate washer energy tracking (`01a29a18-924f-7f73-8de5-2a6469d16d86`) owns `codex/washer-recording` in `checkouts/washer-recording`. User authorized direct release to main after offline verification. [Replay](VERIFICATION.md#automatic-washer-recording) matched 24 inclusions and one exclusion. The sandbox blocks the Windows process check on this branch and unchanged main. Verify CI, automatic publication and registry provenance in `checkpoints/washer-recording.md`. No live access or installation.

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
