# EnergyManager work state

Scope, owners, authority and next actions only. See [Architecture](ARCHITECTURE.md) for contracts and [Verification](VERIFICATION.md) for retained evidence. Chat identifiers use host `local`. Verify the current chat before coordinating under the [runbook](RUNBOOK.md#task-specific-implementation-chats).

## Published baseline

EnergyManager **5.0.3**, `53046ada6f758fa05e76e584bbb3e7513f754a48`, is published. The [publication workflow](https://github.com/Nxt-1/EnergyManager/actions/runs/46495532490) and registry provenance passed. See the external `checkpoints/calendar-proxy-5.0.3.md` for image and verification evidence. EnergyManager **5.0.2** was the last user-confirmed installed baseline recorded here.

## Current coordination

| Topic | Owner and authority | Next action |
|---|---|---|
| Documentation restructuring | Docs Review `01a2248f-27a3-72f2-99c1-92f33a1d37d0`. User authorized the docs migration, listed removals and docs validation tooling. Earlier architecture audit chat `01a1ead3-f844-78d1-b2de-16f4d77bbddf` is prior context. | User approved the reviewed documentation changes. Branch codex/docs-restructure is based on published 5.0.0. Preserve the primary draft and external checkpoint for integration. |
| 5.0.1 planner hotfix | Implementation - EnergyManager 5.0.1 planner hotfix `01a2299a-e888-76a0-9254-05ff0e6e2d08` (local). Planning architecture `01a1cc3a-ed08-7f50-9aba-20552446bce1`. User authorized the hotfix after the live cold-start timeout reproduced offline. | Retain an independently checked starting plan within the existing deadline and allow unrestricted optimization. Verify the exact private export locally through plan admission and cover existing V5 regressions before publication. |
| Planning, data and reporting | Planning review `01a1cc3a-ed08-7f50-9aba-20552446bce1`. Published V5 delivery is complete. Additional solver research, policy or implementation needs its own scope. | Use the [V5 acceptance and retained research](VERIFICATION.md) for future questions. Preserve retained original datasets. |
| EV-A014 and ARCH-035 | Planning review. EV-A014 handoff withheld. Historical task view remains design work. | See the [EV follow-up](proposals/EV-FOLLOWUPS.md) and [ARCH-035](BACKLOG.md#arch-035--persistent-task-history). |
| EV physical non-delivery | EV charging errors architecture `01a1b5ee-a26d-7481-8cfe-f160c58f7efc`. User-operated exploratory campaign closed with working assumptions. | Preserve `evidence/ev-error-investigation/`. The physical cause remains unresolved. See [go-e evidence](VERIFICATION.md#ford-puma-and-go-e-evidence). |
| EV forecast timing and protocol retirement | ARCH-037. Architecture `01a22dcf-0331-71e3-8214-030997cb8e4a`, Create EV timing work package. Implementation `01a22ded-3e93-7702-8cce-81d2498969a5`, Implementation - EV timing consolidation, host local, branch `codex/ev-timing-consolidation`. User authorized implementation and release on 30 November 2026. | The [shared forecast](specifications/EV.md#planning-forecast) and protocol retirement passed scoped offline verification. Verify and publish 5.0.4. Evidence is in external `checkpoints/arch-037-ev-timing.md`. |
| Calendar installation | EV calendar architecture `01a1c271-d7eb-7e03-b136-30173682df74`. Implementation — Calendar proxy port and log privacy `01a22d05-38a6-7741-a271-ab26513c575e` (local), branch `codex/calendar-proxy-port`. User authorized the optional add-on port mapping and credential-safe logging patch. | 5.0.3 release evidence is tracked externally in `checkpoints/calendar-proxy-5.0.3.md`. The installation owner controls host-port mapping and deployment checks. See the [calendar cutover boundary](RUNBOOK.md#calendar-callback-and-proxy-boundary). |
| Google Calendar picker labels | Implementation — Google Calendar picker labels `01a22e14-d4b9-7c22-9a83-f6306ed8ffdc` (local), branch `codex/calendar-picker-labels`. EV calendar architecture `01a1c271-d7eb-7e03-b136-30173682df74` (local). User authorized the picker label fix and patch release. | Verify and publish 5.0.5. See external `checkpoints/calendar-picker-labels-5.0.5.md` for current release status and evidence. |
| Dynamic tariff | V4.8 architecture `01a17cd0-618b-77f2-be82-7809155f6722`. Discussion only, implementation unassigned. | Use [ARCH-016](BACKLOG.md#arch-016--dynamic-tariff-comparison). |
| Altherma | ESPAltherma architecture `01a16511-37fd-7e83-93bd-ebb0e536d514`. Hardware/evidence outstanding, implementation unassigned. | Verify hardware and telemetry before commissioning design. See [Altherma](proposals/ALTHERMA.md). |
| Development workflow | Setup V2 `01a1968e-1b06-7db1-98d8-a0c3e26d071a`. | Use [runbook](RUNBOOK.md) for new isolated tasks and shared-state integration. |

## Preserved local state

The primary checkout at `C:/Users/Arne/Dropbox/Documents/Github/EnergyManager` was at `51fe8c6` with a local documentation draft when the restructuring started. External `checkpoints/docs-restructure-20261129T082434Z/before.zip` contains its Git/index state and original files. The review branch uses published 5.0.0 from the verified release bundle. Consult actual Git status when resuming. Reconcile the primary draft and any newer edits before integrating.

External paths are relative to the workspace in [RUNBOOK.md](RUNBOOK.md#local-development-workspace-and-completion-based-cleanup). Earlier unique drafts remain in `history/documentation-review-2026-11-18/` and `history/instruction-review-2026-11-13/`. Retained checkouts under `checkouts/ev-a002` and `checkouts/v4-7` contain historical work. Inspect them only for their specific retained evidence. Preserve supplied original data and installation backups.
