# Appliances

**Approved V6 target · [F6 closed 15 December 2026](../research/V6_PACKAGE_4.md).** The published [V5 contracts](https://github.com/Nxt-1/EnergyManager/tree/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications) remain in force. Implementation and verification are pending.

Read [Forecasting](FORECASTING.md) for background separation, [Planning](PLANNING.md) and [Economics](ECONOMICS.md) for managed scheduling, and [Frontend](FRONTEND.md) for shared controls. The implemented managed workflow is Bosch dishwasher. The library also supports manually armed recording and automatic washer profiles.

## Profile collection and completeness

Capture actual power from the selected W/kW sensor. The user can arm the next manual cycle with configurable idle threshold/time and inspect live setup and samples. A manually recorded dishwasher cycle requires a dedicated sensor, sufficiently observed trailing idle and review before inclusion. The [washer](#automatic-washer-recording) has its own completion rules. Measurement gaps above 15 s do not count as covered or idle. Flag partial/interrupted recordings, reject them as reusable complete profiles and retain evidence for review. Bound arm/capture to 24 hours. Stop/discard manages the capture, not the physical device. Preserve recorder freshness and show missing/unavailable/unsafe capture reasons separately from normal idle readiness. Default manual idle threshold/time (10 W and 15 minutes where configured) are starting values.

Manual programs have stable names and identities, with multiple recordings and no separate variants. Washing-machine programs can be created and renamed inline with validated distinct names and revision-aware writes. A new name creates no invented duration/profile. Rename updates displays/selectors but leaves actual capture identity, samples and prior frozen plans intact. Bosch uses its device catalogue. Mazak retains editable provisional flat 2,500 / 3,500 / 7,000 W for Program/Light/Production, with no inferred cycle duration.

## Automatic washer recording

The user chooses the program and arms the next wash. Require observed idle at or below the configured start threshold followed by activity above it. A gap or unavailable reading while armed resets idle evidence. A restart while armed also requires fresh idle. Retain the last idle reading as a reference for the shared washer and dryer circuit.

Detect laundry readiness from the following sequence. No completion beep or independent dryer signal is available.

1. Look for sustained motor power above the observed background for at least three minutes after the early heating phase, then a sharp relative drop. Check stability over the final three minutes. Resume searching if sustained washing returns. Brief movements may continue after readiness.
2. Collect up to 15 minutes after the drop. Require continuous measurement through the wash and at least three minutes after the drop, with sufficient quiet samples. A later loss of readings can end observation without supplying evidence across the gap. A large subsequent load requires independently observed readiness before that load. Without a qualifying drop, close an idle recording outside the average after the configured idle timeout with a three-minute minimum. The overall 24-hour limit remains in effect.
3. Estimate the local quiet power between movements. A sustained rise in the first few minutes gives **medium** confidence. Use the midpoint between observations bracketing the rise. A return to the earlier level about ten minutes later (within 20 seconds) upgrades confidence to **high** without moving the endpoint. If no rise is clear, **fallback** uses the spin drop plus the median observed delay from earlier included, uncorrected high-confidence runs across programs on this sensor in this mode. Keep a clean spin without a learned delay outside the average until evidence arrives.

Automatically save and include each usable result once at all three confidence levels. Saving requires no confirmation or review and is independent of the [ready alert](#washer-ready-alert). Retain the raw curve, including observations after the selected end. Show the detection reason and timing on inspection. Stop, service interruption, missing required coverage, unsafe evidence and suspected combined consumption stay outside the average with a reason. Check for excessive peaks, additional sustained load, unstable spin and excessive activity after the drop. A shared meter cannot distinguish every overlap. Never apportion a suspected combined load to the washer.

On upgrade to 6.1.12 or later, automatically reprocess pre-6.1.11 manually saved washer recordings once on every installation, including upgrades that skip 6.1.11. Detect readiness from raw readings using the same hierarchy. Resolve fallback estimates after evaluating the available confirmed runs and outstanding reviews. Replace only the endpoint of a complete, valid selection. Preserve its start, identity, raw data, notes and membership, including removal from the average. Update detection evidence, summary, revision and affected averages. Keep the saved selection unchanged if interrupted, unsafe or without a valid replacement. Protect automatic recordings and explicit corrections made since 6.1.11 (`manual_trim`). Retries must preserve completed conversions and subsequent edits.

Evaluate outstanding unreviewed washer captures on startup with the same evidence checks. Recompute included automatic estimates, including converted estimates, as high-confidence evidence accumulates and reconcile after restart. Preserve the start and update the original recording, summary and revision. Leave explicit trims and removed contributions alone. Deletion removes the evidence. Keep optional inspection, trim revision and membership controls for saved runs. These changes grant no appliance scheduling or control authority.

## Washer ready alert

Use the configured washer power sensor for both armed and unarmed washes. A single live observer uses the same idle, start, final spin and [readiness checks](#automatic-washer-recording) as the recorder. Queue one [phone notification](FRONTEND.md#notifications) per sensor and observed start as soon as at least three minutes of readings after the spin support a quiet power rise or a previously learned delay. Wait for any active movement to subside. Without a learned delay, a rise can still become clear during the first five minutes. Require a fresh idle observation after a restart, sensor change or break in coverage.

Keep unarmed observations in memory only. They create no profile, forecast demand, schedule or device command. An armed recording continues its full checks after the alert. Later evidence can change the recording result. Suspected overlap, missing spin or insufficient evidence cannot trigger an alert. Never generate a new alert from stored recordings, corrections or recalculated estimates.

## Washer demand and reserve

Selecting a program or arming alone adds no demand. On measured start, take the
current contributors of that program and freeze their real-time mean and variability
for this wash. No start opportunity, completion obligation or command is created.
Without usable history or a reading within 15 seconds, leave demand in the household
forecast. A missing sample, a gap over 15 seconds, a reading above 2,600 W on the
shared circuit or a withdrawn spin drop disables separation for that run. Discard,
deletion, completion and restart end the live forecast. A dryer can still confound
the shared meter. No separate dryer identification is assumed.

Use seconds from measured start. For each grid quarter through the longest profile
rounded up to a minute plus 15 minutes, integrate each contributor's **positive**
departure from the frozen mean and take the largest energy. Zero completed traces.
Use the same calculation for each eligible suffix. Keep the largest applicable floor
below, capped by the overlap seconds times the rate divided by 900. Express all
margins and mean demand here as W averaged over a full quarter, including partials.

| Window | Floor W | Rate W |
|---|---:|---:|
| Start through longest profile plus 15 min | 45 | 150 |
| First 12 min | 450 | 2,500 |
| Minutes 10 to 55 | 150, or 500 with repeated late heat | 2,500 |
| Earliest spin end minus 60 min through longest profile plus 10 min | 70, or 80 with fast spin | 350 |
| Earliest spin end minus 15 min through longest profile plus 10 min | 70, or 210 with fast spin | 550 |

On one-second training holds, repeated late heat requires power above 1 kW in
minutes 13–20 and after minute 24 across the library. Use the last 100–800 W
plateau lasting at least three minutes starting at or after minute 30. Fast spin
requires a median above 300 W from 150 to 10 seconds before its end in any trace.
A missing plateau uses the higher floor and a reference one minute before that
trace ends, bounded at zero.

Raise historical variability toward the floor by at most 400 W. Add 5% of mean
plus adjusted margin together and another 50 W for quarters starting before minute
30. Cap the total increase over history at 500 W. Divide by 4,000 for kWh.

At ordinary snapshot time, reconstruct eligible cutoffs at minutes 5, 10 and 13
of the current quarter using only evidence through each cutoff. Require heating
for at least 15 seconds, currently off and two minutes since confirmed shutoff.
Use 55% of the median of training heater medians above 1 kW, default 1 kW.
Limit the allowance to the smallest of its initial value and each recomputed
suffix plus positive departures already spent at that cutoff. Deduct measured
positive departures to date once, bounded at zero. Preserve future heating cover.
At the recorder's observed spin drop, end the mean and retain at most 1 Wh per
quarter touching the next two minutes. Spin onset alone releases nothing.

Only the remaining mean and per-quarter allowance enter [planning](PLANNING.md#requests-and-prior-authority).
The washer has no knowledge of the loads that may use the released capacity.

## Recording review and averaging

Calculate sample and trim differences in integer microseconds. Publish seconds. Rebuild queued curves with submicrosecond edges on restart.

Store raw samples, selected trim bounds, notes, quality, source/identity and contribution membership. Support one expanded graph/editor, linked graph handles and numeric start/end, cursor, zoom and pan. Include a manual dishwasher cycle after review. For automatic inclusion see [washer recording](#automatic-washer-recording) and [Bosch feedback and capture](#bosch-feedback-and-capture). Re-trim updates the same capture and keeps its inclusion state. Removing average membership retains raw evidence. Confirmed recording deletion removes that capture, samples, membership and aliases transactionally. Preserve manual drafts, revision conflicts and current state on failure.

Average included contributors equally in real elapsed time. Preserve the full unwarped power curve and energy, including the tail to the longest contributor. Use the mean measured duration for estimated finish/deadline, with no added margin. A short cycle contributes nothing outside its measured duration. Do not stretch heating peaks or truncate the longer tail. Report contributors, duration, energy and available interval coverage. A selection signature includes IDs, saved trims/statistics and save times. Changed selection can cause a queued run to replan. Neither already accepted evidence nor the frozen curve of a running appliance changes.

Legacy duplicated trims collapse transactionally per mode. Identify a physical capture by provenance, keep its original ID where available (otherwise first surviving ID), choose the latest saved trim and preserve membership. Merge compatible raw samples, roll back contradictory same-time samples and retain aliases for historical IDs. Use trim save time, with deterministic fallback, rather than armed/start time. Repeating migration is safe. The library remains available without a 100-row truncation.

## Bosch feedback and capture

Map known Home Connect power/operation, selected and active program, door, start/control permissions, native delay and dedicated Refoss power. Optional modifiers are explicit controls. Keep base profile estimation when modifiers change and retain modifier evidence for review. A control switch is not a W/kW measurement and no automatic modifier profile is supplied.

Show the Bosch finish reading as a [local clock time](FRONTEND.md#display-and-source-attribution) beside progress. Show Unavailable if the reading is missing or invalid. Keep the mapped history action. Show the date on the separately chosen latest finish so a deadline on a later day stays clear.

With Bosch operation, active program and dedicated meter mapped, hide manual arming and idle settings. Use the observed transition from idle or delayed start to Run for the active program, including panel and app starts. Only Finished completes the cycle. Power readings measure the curve and never set either boundary. Include quiet phases and the full interval through Finished.

Automatically save each new complete cycle and include it once in the program average without confirmation. Require an observed start, uninterrupted execution and full measurement coverage under the 15-second gap rule. Retain incomplete recordings for inspection outside the average, including missing samples, missed starts, program changes, lost operation feedback, non-finished exits, service restarts and manual stops. Trimming cannot repair an interrupted cycle. Preserve existing recordings and membership choices. Inspection, optional trim revision and removal from the average remain available. A same continuously observed run cannot be captured again by deleting or discarding its recording. Keep raw total-house readings and separate dedicated standby/power evidence.

A missing, stale or invalid operation, or Run without an identifiable active program, leaves an observed cycle in progress. Preserve its identity, actual start and frozen profile for both managed and panel starts. Continue the remaining curve on its original clock. Resume observation on a matching Run and close the cycle on Finished, even if Run never reappeared. A confirmed [Home Connect interruption](https://api-docs.home-connect.com/states/) such as Pause or Error still ends uninterrupted execution. A gap disqualifies the recording from learning even when the forecast remains usable.

Without a usable profile or observed start, or once the curve ends, account for consumption as [ordinary household demand](FORECASTING.md#near-term-planning-correction). Keep any known program and run identity for reconciliation. Show household accounting for an unprofiled cycle. Never infer completion from elapsed time, grant authority from a missing reading, fabricate a start or extend the curve. Continue EV and ESS planning with valid shared inputs even if no dishwasher run is identifiable. See the [synthetic feedback and planning checks](../../tests/test_appliance_runs.py).

Explicit actions include power-on, selected-program change, modifier changes and eligible Start now and record. Write through the appropriate mapped entity only. An idle active-program value of unknown can still have a valid option list. Never use selected program as active execution feedback. Failed/unavailable/malformed options do not authorize a start. Accepted service calls wait for observed confirmation. Show a failed/unknown request or lack of confirmation after 30 s. No automatic retry or replay of an ambiguous start.

## V6 start opportunities

Freeze the start choices independently of LP subdivisions. For queued work include the earliest instant allowed by readiness and the applicable hold, then eligible original snapshot starts at or after it. Preserve the existing clock-aligned five-minute points, the initial 15-second preparation cut where present, and original goal, travel, work and execution cuts. An added solver or profile cut alone creates no opportunity. No merge may remove one.

Use the profile mean finish for the deadline and fit the entire recorded tail inside the horizon. Keep confirmed ASAP at the first eligible start. For a running cycle with a usable profile keep its actual start and remaining curve. Align the [physical audit](OPTIMIZATION_MODEL.md#continuous-balances-and-discrete-controls) with every resulting profile change. These opportunities leave the following live start guards intact.

## Guarded Bosch execution

Before saving intent and after reading Bosch, recheck freshness, placement, connection and every affected quarter using measured import, outstanding EV load and valid grants, even with the EV idle. Allow up to 15 seconds of delay subject to the deadline or confirmed ASAP.

An unconfirmed start that reaches attention, an ambiguous service failure or a confirmed interruption of a managed cycle triggers [independent household planning](PLANNING.md#appliance-fault-isolation). Retain the request for inspection. A later matching Finished report can close a previously observed cycle left in attention. A missing status alone creates no interruption fault.

Keep an unstarted request queued if idle operation or the first standby reading is missing. Withdraw its placement and request a new plan when eligibility returns. A start already sent keeps the existing confirmation timeout and cannot be sent again automatically.

An eligible Ready handoff persists selected program, latest finish and approved scope. It allows the scheduler to choose a start from handoff onward. Deadline entry has no committed default. The start may move while waiting. Opening the door preserves readiness and blocks starting. Resume eligibility after closing and restored permissions. Panel/app changes use the newly selected program against the existing deadline, without rewriting the appliance choice. Explicit cancel remains available. A running cycle is fixed and uninterrupted.

With no usable profile, offer Start now and record under the same authority instead of fabricating a duration or using another program's data. Do not treat this as an automatically schedulable curve.

For each eligible queued run choose one [eligible start](#v6-start-opportunities) for its complete frozen profile. Consider all pending runs and EV and ESS obligations together. Different appliances may overlap within physical and authorized limits. Add each running remainder and selected profile once, integrating partial bins and including the full recorded tail. Account for measured standby only outside its own curve and exclude the device from background. Check instantaneous peaks and all affected quarters. Keep actual starts fixed. An unstarted placement remains flexible subject to readiness, hold, deadline and confirmed ASAP.

A changed program requires a current usable profile and a new check against the unchanged deadline. Preserve door and remote guards. A failed placement cannot establish a conflict. For a [proven impasse](PLANNING.md#conflicts-and-pending-decisions), compare verified on-time, later-finish and applicable [peak alternatives](ECONOMICS.md#collective-certification) with their cost and service effects. Keep affected runs queued until an original solution or an evidenced user choice applies. Allow change or cancellation. Notification, offered start and hypothetical authority cannot start a cycle.

Execution requires the exact admitted queued run, enabled hardware authority, fresh validated forecasts/inputs and eligible selected program, device powered on, idle, closed door, remote permissions, usable meter and confirmed zero native delay. Save starting intent before a single write and recheck generation and mappings at dispatch. EnergyManager holds the timer rather than programming native delayed start. Reconcile actual run/finish state after ambiguous feedback or startup, without replaying a start. Automatic management does not turn on the device, change program or modify options.

The [appliance library proposal](../proposals/APPLIANCE-LIBRARY.md) owns the deferred generalization. Manual scheduling suggestions, future fixed user commitments and broader automatic recognition remain separate.
