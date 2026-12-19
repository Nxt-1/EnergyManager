# Appliances

**Approved V6 target · [F6 closed 15 December 2026](../research/V6_PACKAGE_4.md).** The published [V5 contracts](https://github.com/Nxt-1/EnergyManager/tree/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications) remain in force. Implementation and verification are pending.

Read [Forecasting](FORECASTING.md) for background separation, [Planning](PLANNING.md) and [Economics](ECONOMICS.md) for managed scheduling, and [Frontend](FRONTEND.md) for shared controls. The implemented managed workflow is Bosch dishwasher. The manual library remains available for recording and reviewed profiles.

## Profile collection and completeness

Capture actual power from the selected dedicated W/kW sensor. The user can arm the next manual cycle with configurable idle threshold/time, inspect live setup and samples, then review before inclusion. A capture must show the active cycle and sufficiently observed trailing idle. Measurement gaps above 15 s do not count as covered or idle. Flag partial/interrupted recordings, reject them as reusable complete profiles and retain evidence for review. Bound arm/capture to 24 hours. Stop/discard manages the capture, not the physical device. Preserve recorder freshness and show missing/unavailable/unsafe capture reasons separately from normal idle readiness. Default manual idle threshold/time (10 W and 15 minutes where configured) are starting values.

Manual programs have stable names and identities, with multiple reviewed recordings and no separate variants. Washing-machine programs can be created and renamed inline with validated distinct names and revision-aware writes. A new name creates no invented duration/profile. Rename updates displays/selectors but leaves actual capture identity, samples and prior frozen plans intact. Bosch uses its device catalogue. Mazak retains editable provisional flat 2,500 / 3,500 / 7,000 W for Program/Light/Production, with no inferred cycle duration.

## Recording review and averaging

Store raw samples, selected trim bounds, notes, quality, source/identity and contribution membership. Support one expanded graph/editor, linked graph handles and numeric start/end, cursor, zoom and pan. Save reviewed first capture and include it in its average. Re-trim updates the same capture and keeps its inclusion state. Removing average membership retains raw evidence. Confirmed recording deletion removes that capture, samples, membership and aliases transactionally. Preserve manual drafts, revision conflicts and current state on failure.

Average reviewed contributors equally in real elapsed time. Preserve the full unwarped power curve and energy, including the tail to the longest contributor. Use the mean measured duration for estimated finish/deadline, with no added margin. A short cycle contributes nothing outside its measured duration. Do not stretch heating peaks or truncate the longer tail. Report contributors, duration, energy and available interval coverage. A selection signature includes IDs, saved trims/statistics and save times. Changed selection can cause a queued run to replan. Neither already accepted evidence nor the frozen curve of a running appliance changes.

Legacy duplicated trims collapse transactionally per mode. Identify a physical capture by provenance, keep its original ID where available (otherwise first surviving ID), choose the latest saved trim and preserve membership. Merge compatible raw samples, roll back contradictory same-time samples and retain aliases for historical IDs. Use trim save time, with deterministic fallback, rather than armed/start time. Repeating migration is safe. The library remains available without a 100-row truncation.

## Bosch feedback and capture

Map known Home Connect power/operation, selected and active program, door, start/control permissions, native delay and dedicated Refoss power. Optional modifiers are explicit controls. Keep base profile estimation when modifiers change and retain modifier evidence for review. A control switch is not a W/kW measurement and no automatic modifier profile is supplied.

Observe actual program start from fresh eligible state and power context, including panel/app starts. Arm-free collection uses run transitions and does not treat power-on or delayed-start waiting as work. Retain interrupted captures for errors, non-run transitions, restart or manual capture stop. Only finished feedback completes automatic capture. A same continuously observed run cannot be captured again by deleting or discarding its recording. Keep raw total-house readings and separate dedicated standby/power evidence.

When fresh operation and active programme feedback confirm a running cycle without a reviewed profile, keep planning EV and ESS with the [ordinary household correction](FORECASTING.md#near-term-planning-correction). Retain measured standby once and identify the unprofiled programme in the snapshot. Show a non-blocking household load explanation on the dishwasher panel. Keep tracking and recording the run through completion. Do not assign a curve, estimate a finish, schedule another start or grant peak permission. This applies to panel starts and observed changes to a managed run. The existing feedback, standby and timing checks for other states still apply.

Explicit actions include power-on, selected-program change, modifier changes and eligible Start now and record. Write through the appropriate mapped entity only. An idle active-program value of unknown can still have a valid option list. Never use selected program as active execution feedback. Failed/unavailable/malformed options do not authorize a start. Accepted service calls wait for observed confirmation. Show a failed/unknown request or lack of confirmation after 30 s. No automatic retry or replay of an ambiguous start.

## V6 start opportunities

Freeze the start choices independently of LP subdivisions. For queued work include the earliest instant allowed by readiness and the applicable hold, then eligible original snapshot starts at or after it. Preserve the existing clock-aligned five-minute points, the initial 15-second preparation cut where present, and original goal, travel, work and execution cuts. An added solver or profile cut alone creates no opportunity. No merge may remove one.

Use the reviewed mean finish for the deadline and fit the entire recorded tail inside the horizon. Keep confirmed ASAP at the first eligible start. For a running cycle with a reviewed profile keep its actual start and remaining curve. Align the [physical audit](OPTIMIZATION_MODEL.md#continuous-balances-and-discrete-controls) with every resulting profile change. These opportunities leave the following live start guards intact.

## Guarded Bosch execution

An eligible Ready handoff persists selected program, latest finish and approved scope. It allows the scheduler to choose a start from handoff onward. Deadline entry has no committed default. The start may move while waiting. Opening the door preserves readiness and blocks starting. Resume eligibility after closing and restored permissions. Panel/app changes use the newly selected program against the existing deadline, without rewriting the appliance choice. Explicit cancel remains available. A running cycle is fixed and uninterrupted.

With no usable reviewed profile, offer Start now and record under the same authority instead of fabricating a duration or using another program's data. Do not treat this as an automatically schedulable curve.

For each eligible queued run choose one [eligible start](#v6-start-opportunities) for its complete reviewed frozen profile. Consider all pending runs and EV and ESS obligations together. Different appliances may overlap within physical and authorized limits. Add each running remainder and selected profile once, integrating partial bins and including the full recorded tail. Account for measured standby only outside its own curve and exclude the device from background. Check instantaneous peaks and all affected quarters. Keep actual starts fixed. An unstarted placement remains flexible subject to readiness, hold, deadline and confirmed ASAP.

A changed program requires current reviewed evidence and a new check against the unchanged deadline. Preserve door and remote guards. A failed placement cannot establish a conflict. For a [proven impasse](PLANNING.md#conflicts-and-pending-decisions), compare verified on-time, later-finish and applicable [peak alternatives](ECONOMICS.md#collective-certification) with their cost and service effects. Keep affected runs queued until an original solution or an evidenced user choice applies. Allow change or cancellation. Notification, offered start and hypothetical authority cannot start a cycle.

Execution requires the exact admitted queued run, enabled hardware authority, fresh validated forecasts/inputs and eligible selected program, device powered on, idle, closed door, remote permissions, usable meter and confirmed zero native delay. Save starting intent before a single write and recheck generation and mappings at dispatch. EnergyManager holds the timer rather than programming native delayed start. Reconcile actual run/finish state after ambiguous feedback or startup, without replaying a start. Automatic management does not turn on the device, change program or modify options.

The [appliance library proposal](../proposals/APPLIANCE-LIBRARY.md) owns the deferred generalization. Manual scheduling suggestions, future fixed user commitments and broader automatic recognition remain separate.
