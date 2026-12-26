# EnergyManager work state

Use the [maintenance procedure](RUNBOOK.md#maintaining-work-state) when ownership, authority or status changes. Chat IDs below use host `local`. Checkpoints and runs are relative to the [development workspace](RUNBOOK.md#local-development-workspace-and-completion-based-cleanup).

## Published baseline

| Evidence as of 26 December 2026 | Version | Source |
|---|---|---|
| Last confirmed publication | **6.2.3** - [088b6dc](https://github.com/Nxt-1/EnergyManager/commit/088b6dcd76d889609314d2114cdcbc774b9bdbd3) | [All six jobs passed, including publication](https://github.com/Nxt-1/EnergyManager/actions/runs/51971050618/job/160690077267). |
| Last independently verified image | **6.2.3** - 088b6dc | GHCR tag, linux/amd64 labels and attested source verified. Index `sha256:eb874d9c9f9f9e289d4a066c1644c92d5c2416fa95643050f66da9484e02c9bf`. |
| Last operator-reported installation | **6.1.21** | Operator reported using 6.1.21 on 24 December. |

## Active implementations

**[EV current control](specifications/EV.md#ev-a015-setpoint-driven-ev-actuator) - 6.2.5.** Local architecture chat `01a1b5ee-a26d-7481-8cfe-f160c58f7efc`, isolated `codex/ev-current-625` from 989514a. User authorised B directly to main. Use successful current writes for the ramp, remove current acknowledgement faults, retain physical supervision. Verify offline, then check CI, publication and image. C remains separate.

**[EV feedback](specifications/EV.md#vehicle-soc-warnings) - 6.2.4.** Same owner. [989514a on main](https://github.com/Nxt-1/EnergyManager/commit/989514a4f0731fb71cc9f0dbe6e2ab3e983a289d). [Upgrade and paired comparisons](VERIFICATION.md#624-ev-feedback) checked offline. [CI passed, publication failed](https://github.com/Nxt-1/EnergyManager/actions/runs/51985707470/job/160737299319) pulling the base image (ECR 429). Publication retry requested. Verify its result and image on resumption.

**[Quarter rollover](specifications/PLANNING.md#requests-and-prior-authority) and [EV waiting reasons](specifications/EV.md#ev-a015-setpoint-driven-ev-actuator) · 6.1.24.** Local architecture chat `01a1b5ee-a26d-7481-8cfe-f160c58f7efc`. [Main push CI passed](https://github.com/Nxt-1/EnergyManager/commit/199f2c3b74efb0a6275321062f67bfd3ce246841/checks). Separate publication job and registry verification remain unrecorded. See `checkpoints/ev-quarter-status.md`.

**[Appliance fault isolation](specifications/PLANNING.md) · 6.1.22.** Local architecture chat `01a1b5ee-a26d-7481-8cfe-f160c58f7efc` implements C at the user's request. Isolated `codex/appliance-fault-isolation` after 6.1.21 on main. Integrated on [70a9199](https://github.com/Nxt-1/EnergyManager/commit/70a9199fe02eba1fcf27db807209a8e815ff3e23). [CI](https://github.com/Nxt-1/EnergyManager/actions/runs/51599942550) running at last check. Publication and image verification pending. Keep battery retries and grid protection unchanged. See `checkpoints/appliance-fault-isolation.md`.

**[Automatic ESS surplus charging](specifications/ESS.md#automatic-solar-surplus-charging) · 6.1.21.** Local architecture and implementation chat `01a2a831-2557-76c0-b46a-4d817997d775` by user request. Isolated `codex/ess-surplus` from 9dc4d10. Verify automatic measured PV capture and existing dispatch safeguards offline, then release directly to main. See `checkpoints/ess-surplus.md`. No installation.

**[EV P1 headroom](specifications/LIVE_CONTROL.md#quarter-hour-protection) · 6.1.20.** Local architecture chat `01a1b5ee-a26d-7481-8cfe-f160c58f7efc` implements both A fixes at the user's request. Isolated `codex/ev-p1-headroom` from ee2c5a2. Published on [9dc4d10](https://github.com/Nxt-1/EnergyManager/commit/9dc4d10e210ca930e3e09d4c5e457d8672c6f83e) after [publication retry](https://github.com/Nxt-1/EnergyManager/actions/runs/51594036419). Independent image verification pending. See `checkpoints/ev-p1-headroom.md`.

**[EV protective stop confirmation](specifications/EV.md#charging-supervision-and-incident-recovery) · 6.1.19.** Local EV architecture chat `01a1b5ee-a26d-7481-8cfe-f160c58f7efc` implements B directly at the user's request. Isolated `codex/ev-stop-confirmation` from 107154d. On main [ee2c5a2](https://github.com/Nxt-1/EnergyManager/commit/ee2c5a2bbe81208aa50011ad9ad568880e95e7a2). [CI and publication passed](https://github.com/Nxt-1/EnergyManager/actions/runs/51590076847). Independent image verification pending. No metering or scheduling changes. See `checkpoints/ev-stop-confirmation.md`.

**Washer forecast and appliance uncertainty** (local `01a29a18-924f-7f73-8de5-2a6469d16d86`, combined architecture and implementation by user request). Isolated `codex/washer-reserve` from `b1afc043`. 6.1.18 adds [passive wash forecasts](specifications/APPLIANCES.md#washer-demand-and-reserve) and generic capacity headroom. Recalculation timing and dishwasher control are unchanged. Direct main release after [solver review](VERIFICATION.md#washer-forecast-and-quarter-reserve). Track CI, publication and image verification separately. See `checkpoints/washer-reserve.md`.

**[ESS recovery](specifications/ESS.md#reserve-recovery-and-refill) · 6.1.16.** Local chat `01a29cd0-daba-7782-85cf-9638112e0ba8` owns the 2 pp default on `codex/ess-recovery-default` in `runs/ess-default-6116/integration`. Published. Independent verification of GHCR version and linux/amd64 provenance remains with the release owner. See `checkpoints/ess-recovery-hysteresis.md`. No installation.

**[Overview and EV](specifications/FRONTEND.md#overview-and-ev) · 6.1.6.** UI overhaul (`01a27fa3-a5d0-77e0-a9be-5cef69788c78`) owns the authorized release from `codex/ui-overview`. Verify the GHCR version and linux/amd64 provenance against the published commit, then update `checkpoints/ui-overhaul.md` and close this entry. No installation authority.

## Active architecture and research

- **Dynamic tariff** (`01a17cd0-618b-77f2-be82-7809155f6722`). [ARCH-016](BACKLOG.md#arch-016--dynamic-tariff-comparison) remains unassigned. The [Elia archive](specifications/PERSISTENCE.md#belgian-market-archive) leaves price identity unverified and gaps explicit.
- **Altherma** (`01a16511-37fd-7e83-93bd-ebb0e536d514`). [Commissioning design](proposals/ALTHERMA.md) depends on hardware and telemetry evidence. Implementation is unassigned.
- **Planning review** (`01a1cc3a-ed08-7f50-9aba-20552446bce1`). The user withheld [EV-A014](proposals/EV-FOLLOWUPS.md) handoff. [Task history](BACKLOG.md#arch-035--persistent-task-history) remains design work. Further solver research or implementation requires separate scope.

## Outstanding verification and blockers

- **Site operator.** [F7](research/V6_F7_CASES.md#final-f7-assessment) covered all 20 cases offline. The operator reported active control, confirmed backup coverage, disabled automatic updates and declined a site rollback rehearsal and a `breaking_versions` change. [Supervised commissioning and unattended acceptance](research/V6_F8_WORK_PLAN.md) remain open. Obtain separate authorization before site work.
- **Measurements and retention.** The operator still needs to verify indoor and outdoor heat pump power mappings, live archiving, P1 boundaries, archive growth and actual Recorder purge settings. See [market history checks](RUNBOOK.md#market-history-checks), `checkpoints/market-612.md` and Data retention (`01a25278-6a0c-7622-9d94-399c14dfc719`). No retention change authorized.
- **EV delivery.** The user-operated investigation closed with [working limits](VERIFICATION.md#ford-puma-and-go-e-evidence). The physical cause of non-delivery remains unresolved. Preserve `evidence/ev-error-investigation/` for EV charging errors architecture (`01a1b5ee-a26d-7481-8cfe-f160c58f7efc`). Timing research chat `01a2a4a8-c5d8-74a1-a1c0-3b2d6a72d07b` remains open.
- **Calendar.** The installation owner controls [proxy and callback checks](RUNBOOK.md#calendar-callback-and-proxy-boundary). Live [synchronization](specifications/EV.md#trip-calendar-and-synchronization) and [reminder delivery](VERIFICATION.md#6015-referee-departure-reminders) need separate verification.

## Preserved local work

- **Project cleanup** (`01a28ea8-96cd-7933-9f8a-34b7b165eb83`). See `checkpoints/project-cleanup-20261219/README.md` for the cleanup report.
- Keep `codex/dashboard-cleanup-agents` and `backup/dashboard-cleanup` pending a dashboard decision. Review remaining checkouts separately, including the independent `checkouts/v6-f7-p0` clone. Preserve external F7 qualification evidence. See the cleanup report for the retired V6-F7 folder and remaining EV-A002 and V4.7 files. Keep LP research and original datasets.
- Earlier drafts remain in `checkpoints/docs-restructure-20261129T082434Z/before.zip`, `history/documentation-review-2026-11-18/` and `history/instruction-review-2026-11-13/`. Preserve installation backups and user-supplied evidence.
