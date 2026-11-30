# EnergyManager work state

Scope, owners, authority and next actions only. See [Architecture](ARCHITECTURE.md) for contracts and [Verification](VERIFICATION.md) for retained evidence. Chat identifiers use host `local`. Verify the current chat before coordinating under the [runbook](RUNBOOK.md#task-specific-implementation-chats).

## Published baseline

EnergyManager **5.0.2**, `a1cca4b58a06f668a650d7958bc11cc28eb3b2ee`, is published and user-confirmed installed on 30/11/2026. [Publication run](https://github.com/Nxt-1/EnergyManager/actions/runs/46428972979) passed and the registry image was verified. The measurement contracts and offline evidence are in the published specifications and `VERIFICATION.md`. See external `checkpoints/live-measurement-settling.md` for release evidence. The user previously verified PostgreSQL writes during commissioning. Hardware control was last confirmed off.

The **5.0.1** planner hotfix at `cd6450f5bee2e16fe4107f8000691380898b8621` produced a checked starting plan on the original commissioning snapshot in 16.239 seconds and committed it in the normal offline application at 113.905 seconds. See external `checkpoints/v5-0-1-planner-hotfix.md` for the release and verification evidence.

The initial **5.0.0** release at `5fa13cbb4c792ee3179d181d026e1d557ad4b073` included stage 3 `33bfadd`, pushed HA inputs `80b07fb` and PostgreSQL foundation `42b2ea5`. Its implementation chat `01a218b6-5e4a-7d50-8431-8d5e799e260b` is archived. See the external `runs/v5-release-5.0.0/release-checkpoint.md` for its evidence.

## Current coordination

| Topic | Owner and authority | Next action |
|---|---|---|
| Documentation restructuring | Docs Review `01a2248f-27a3-72f2-99c1-92f33a1d37d0`. User authorized the docs migration, listed removals and docs validation tooling. Earlier architecture audit chat `01a1ead3-f844-78d1-b2de-16f4d77bbddf` is prior context. | User approved the reviewed documentation changes. Branch codex/docs-restructure is based on published 5.0.0. Preserve the primary draft and external checkpoint for integration. |
| V5 commissioning | Planning architecture `01a1cc3a-ed08-7f50-9aba-20552446bce1`. The 5.0.1 planner hotfix and 5.0.2 live measurement implementation completed publication. The user observed stable House readings and complete new chart history since the 5.0.2 update. | A request returned no checked plan after 112.6 seconds. The next exported request was accepted at 14:46, 117.8 seconds after its input capture. Reliable plan replacement and the separate admission deadline issue remain open. [ARCH-036](BACKLOG.md#arch-036---configurable-v5-planning-request-budget) tracks the hardcoded request budget. Implementation is unassigned and awaits authorization. Review the scheduled EV and ESS actions before enabling hardware control. |
| Planning, data and reporting | Planning review `01a1cc3a-ed08-7f50-9aba-20552446bce1`. Published V5 delivery is complete. Broader solver research and policy work need their own scope. | Use the [V5 acceptance and retained research](VERIFICATION.md) for future questions. Preserve retained original datasets. |
| EV-A014 and ARCH-035 | Planning review. EV-A014 handoff withheld. Historical task view remains design work. | See the [EV follow-up](proposals/EV-FOLLOWUPS.md) and [ARCH-035](BACKLOG.md#arch-035--persistent-task-history). |
| EV physical non-delivery | EV charging errors architecture `01a1b5ee-a26d-7481-8cfe-f160c58f7efc`. User-operated exploratory campaign closed with working assumptions. | Preserve `evidence/ev-error-investigation/`. The physical cause remains unresolved. See [go-e evidence](VERIFICATION.md#ford-puma-and-go-e-evidence). |
| Calendar installation | Architecture `01a1c271-d7eb-7e03-b136-30173682df74`; implementation `01a22d05-38a6-7741-a271-ab26513c575e` (local), Implementation — Calendar proxy port and log privacy, managed worktree `C:/Users/Arne/.codex/worktrees/d3e0/EnergyManager`. User authorized add-on update/release on 30 November: optional 8099/tcp mapping and synthetic access/debug-log privacy checks; preserve ingress/OAuth/webhook validation. | Implement, verify and publish scoped patch; no installation or real Google actions. User will map host18099 and verify nginx upstream. Public callback/push use `https://energymanager-calendar.aertsnet.be` plus the existing exact paths. See [proxy boundary](RUNBOOK.md#calendar-callback-and-proxy-boundary). |
| Dynamic tariff | V4.8 architecture `01a17cd0-618b-77f2-be82-7809155f6722`. Discussion only, implementation unassigned. | Use [ARCH-016](BACKLOG.md#arch-016--dynamic-tariff-comparison). |
| Altherma | ESPAltherma architecture `01a16511-37fd-7e83-93bd-ebb0e536d514`. Hardware/evidence outstanding, implementation unassigned. | Verify hardware and telemetry before commissioning design. See [Altherma](proposals/ALTHERMA.md). |
| Development workflow | Setup V2 `01a1968e-1b06-7db1-98d8-a0c3e26d071a`. | Use [runbook](RUNBOOK.md) for new isolated tasks and shared-state integration. |

## Preserved local state

The primary checkout at `C:/Users/Arne/Dropbox/Documents/Github/EnergyManager` was at `51fe8c6` with a local documentation draft when the restructuring started. External `checkpoints/docs-restructure-20261129T082434Z/before.zip` contains its Git/index state and original files. The review branch uses published 5.0.0 from the verified release bundle. Consult actual Git status when resuming. Reconcile the primary draft and any newer edits before integrating.

External paths are relative to the workspace in [RUNBOOK.md](RUNBOOK.md#local-development-workspace-and-completion-based-cleanup). Earlier unique drafts remain in `history/documentation-review-2026-11-18/` and `history/instruction-review-2026-11-13/`. Retained checkouts under `checkouts/ev-a002` and `checkouts/v4-7` contain historical work. Inspect them only for their specific retained evidence. Preserve supplied original data and installation backups.
