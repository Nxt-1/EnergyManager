# ESS

**V6.** [F6 baseline](../research/V6_PACKAGE_4.md) with the approved 6.0.2 measurement-gap amendment. See [work state](../WORK_STATE.md) for publication and site status.

This specification owns battery constraints, inverter-facing intent and measured delivery. Read [Live control](LIVE_CONTROL.md#quarter-hour-protection) and [Inputs](INPUTS.md#meter-boundaries) when changing peak intervention. Read [Optimization model](OPTIMIZATION_MODEL.md) and [Economics](ECONOMICS.md) when changing planned allocations.

## Stock and operating limits

Use one physical ESS inventory for all planning routes. Keep evidence of actual metering, conversion and destination without dividing stock by historical source.

Carry measured stock in battery-side energy and use configured capacity to convert percentages. Configure automatic operating minimum and physical lower discharge limit separately. At or below the lower limit, allow recovery charge and block discharge. At or below the automatic minimum cancel ordinary discharging. Between the limits, discharge only for a qualifying direct-P1 peak protection decision. When that justification ends, clear the dispatch unless another permitted action applies. A valid SoC below either bound remains a measurement and initial stock. Do not clamp it to the dispatch limit. Enforce conversion losses, inverter and battery bounds, configured shared power and actual measured response.

The 5.0 example configuration sets both values to 20%. ARCH-008 compared 20% automatic with 5% lower as a sizing case. The usable case depends on the actual native lower limit, converter output and command mapping. Keep those unresolved until verified on the installation. See [reserve evidence](../VERIFICATION.md#ess-reserve-historical-screen-arch-008).

## Planned dispatch and delivery

Ordinary dispatch follows accepted charge, discharge or idle intent and its source/destination allocation. Planned idle stays idle during ordinary household import. Without a usable plan the default is idle, with a qualified peak override still available. The configured actuator must accept an ESS AC power target whose zero is idle. A Victron grid exchange target of zero can instead request load support. Use an appropriate mapping and independently verify mode, command and fallback before relying on it.

For normal live dispatch, convert the authorised AC target to watts, truncate to a 10 W step toward zero, and use the inverter sign (negative for discharge). Immediately before sending, under the ESS write lock, compare the result with the configured HA number in the current subscription. Skip the write only for an equal, finite value in watts. An unchanged value remains usable. A missing or invalid setting cannot establish equality. Respect [connection, authority and expiry checks](LIVE_CONTROL.md#independent-dispatch) on every pass and retain the independent master-off clear.

Each comparison uses the latest target and setting. No separate poll, acknowledgement wait, resend counter or remembered request governs this comparison. A delayed report can cause repeated writes or suppress a needed change until the target or report changes. A match adds no service record or measured power. A match at a different target retires the previous discharge hold. Repeating the same successful request does not restart its response clock.

For ordinary household support with [separate P1 channels](INPUTS.md#meter-boundaries), use the net AC demand before inverter support. Pair the latest signed inverter output with grid import minus export when the three readings first become available together and on each subsequent import or export power update. A 131 W import with 374 W of output gives a 505 W demand. Inverter feedback, counter changes and metadata alone do not change that demand. Discard the pair on disconnect. Continue using actual inverter readings for delivery and independent [quarter protection](#quarter-protection-dispatch).

During ordinary tracking with direct P1, hold the last successful idle or discharge setting on this connection for up to three seconds while a higher discharge target persists. Use the latest authorized target at expiry. Only wait when demand, including outstanding EV power and a known reduction of supply, fits both the connection and the remaining quarter without further support. Changes below a 10 W command step do not start a hold. Cancel the hold on a reduction, reversal, lost evidence, mandatory stop or peak intervention. Never delay urgent corrections or retries after an unsuccessful write. The successful setting supplies no delivery credit.

For each authorized dispatch window integrate the planned AC power in its direction over actual elapsed hours. Retain its identity, limits, purpose and expiry independently of LP and publication subdivisions. Instantaneous power can vary to meet the intent under device bounds, approved source/destination, remaining window energy and the current quarter budget. Household support is an upper allowance. It may deliver less if demand is absent. Explicit reserve charge and scheduled export for PV headroom have an energy target and time window. Do not make up a deficit by creating unplanned export or grid charge. Material shortfalls can inform later planning.

### Automatic solar surplus charging

With ESS control enabled, a current accepted plan and usable fresh measurements, automatically absorb unexpected AC solar surplus during supply, idle or charge. This exception is independent of ordinary directional allowances. It grants no grid input, discharge, export or peak permission. Keep the scheduled AC charge rate available within its ordinary authority. For any increase use the larger of that authorized charge and the safe solar target, never their sum. Preserve intervals of planned export. Withdraw the exception on lost authority, expired forecast or plan, unreliable inputs, insufficient surplus or peak intervention.

Use measured AC PV less House and nonnegative EV demand. For separate P1 readings require no import and bound surplus by export less signed converter output, both at that export observation and now. A charging readback alone cannot increase this bound. Deduct later EV increases and solar decreases. Keep 30 W of export margin before actuator rounding. Meter and inverter delays can still cause transient exchange.

Give measured, requested, pending and imminent EV demand priority. Reserve appliance increases and suspend around the planned start. Look ahead by the measurement watchdog plus one control period (at least one second). Preserve room for the largest remaining planned stock rise from the current instant, including DC capture, without relying on discharge displaced during that response interval. Bound total input by free capacity through the response interval, converter limits and combined battery charging after DC conversion.

Record the extra requested AC power separately in command evidence. Count all measured power under the existing directional rules, including any overlapping charge window. Surplus capture cannot refund supply, extend a window or change the accepted plan. The next normal calculation uses measured stock.

### Measured delivery

For charge and discharge separately integrate measured AC power magnitude in that direction over elapsed time. Opposite delivery never refunds spent energy. Preserve boundary readings, uncertainty, source and attribution. An acknowledgement, requested setpoint or forecast supplies no measured credit.

At actual adoption `a` within `[s,e)`, let `B` be the authorized full-window energy and `F` the authorized directional schedule over `[a,e)`, limited by any tighter still-binding remainder at adoption. For each interval `[x,y)`, `M` counts only measured directional kWh and `U` bounds unmeasured use.

```text
U(x,y) = sum(directional AC limit in kW × hours of each recorded gap inside [x,y))
remaining(t) = max(0, min(B - M(s,t) - U(s,t), F - M(a,t) - U(a,t)))
```

Include the actual prefix before adoption. For a future window use its start when reached. Deduct each gap only for the part within each applicable budget, including any tighter inherited limit. Use the configured physical AC charging maximum for charge and AC discharge maximum for supply and scheduled export. Preserve a higher prior bound across restart while earlier history can apply. Count downtime from the last recorded boundary to the next reading as unmeasured. At 2.5 kW a 1.824734 s gap consumes at most 1.2672 Wh. Keep that amount separate from measured delivery, stock, reserve recovery and task completion.

A missing prefix, discontinuous or overlapping records, or a gap without a valid physical bound leave zero usable allowance for the affected budget. A timed gap never authorizes control with unavailable live inputs. Resume ordinary dispatch only with current valid inputs and positive remaining authority. At expiry no remainder carries forward. Account for pending response near exhaustion and wake at actual changes and expiry even without a new measurement. Physical power, stock, control and peak constraints continue to bind.

On compatible replacement preserve the original window, its measured use and any still-binding unspent allowance. Recompute the new plan's future slice at adoption and intersect applicable limits. Merely subdividing a window or changing plan identity must neither replenish nor independently shrink the allowance. A genuinely changed instruction must establish its own valid scope and reconcile overlapping use before dispatch. Never turn unused energy into permission for another direction or a later window. Keep [live protection](#quarter-protection-dispatch) distinct and include actual physical delivery in the applicable measurement history.

## Quarter protection dispatch

Project import without the override from the [same paired net demand as household support](#planned-dispatch-and-delivery). Subtract ordinary discharge once and floor projected import at zero. If the pair is unavailable, use direct import plus signed inverter output without assuming any export. This calculation grants no additional EV headroom.

Use the direct P1 projection and valid intended quarter target described in [Live control](LIVE_CONTROL.md#quarter-hour-protection). Calculate how much of the projected excess can be recovered with measured/expected load reduction and available ESS output, remaining stock and time. Wait through a brief recoverable excursion where appropriate. Act when persistence or an additional input/response delay would miss the recoverable window. Apply available reserve only for the remaining need and re-evaluate on new P1 observations.

The timing estimate starts at a provisional 2 kW sustained AC output per available Victron unit, lowered by known device, battery or shared constraints. Only output additional to what the projection already counts can cover residual excess. The estimate controls timing and is separate from actual physical command limits. A pending change is not measured delivery. Stop reserve discharge when threat clears, evidence fails or the true lower limit is reached. Record measured reserve use and distinguish it from the command request.

## Reserve recovery and refill

Open recovery on the first valid measurement below the automatic minimum and at or below that minimum minus the configured hysteresis. The cause is immaterial. A low initial reading qualifies without a preceding command, power reading or peak intervention. Missing or invalid SoC cannot start or clear recovery. Keep the two [operating limits](#stock-and-operating-limits) and live protection binding. Neither recovery nor forecast precharging creates additional peak authority.

Configure `ess_recovery_hysteresis_pp` in **ESS and conversion** from zero to the automatic minimum in percentage points. New installations and configurations missing the setting default to 2 pp, capped at the minimum. Preserve explicit settings on upgrade. At a 20% minimum and 2 pp hysteresis, ordinary discharge stops at 20%, recovery starts at 18% or below, and 19% sustains an existing recovery without starting one. This keeps whole-percent readings alternating between 19% and 20% from repeatedly triggering recovery. Zero hysteresis starts recovery strictly below the minimum.

**Opening evidence.** Freeze measured stock, applicable limits and any active recovery with its original detection instant, remaining measured deficit to the automatic minimum and original PV cutoff. Preserve that clock across restart and replanning, including existing recovery records from earlier versions. An elapsed cutoff stays elapsed. Only measured restoration to the automatic minimum clears the obligation. Keep protection decisions separate from ordinary dispatch.

Give required EV service precedence over recovery whenever they genuinely compete, including the achievable part of a shortfall. Never sacrifice an appliance obligation by applying this rule. Use [concurrent service selection](PLANNING.md#concurrent-obligations) for competing requirements. Preserve feasible service while reconsidering EV timing and appliance starts to advance recovery, even at higher ordinary cost.

Maximize usable surplus PV restoration within three elapsed hours of the original low reading. For the residual that PV cannot cover by then, recover at the earliest feasible authorized opportunity, including before the cutoff where available. Do not wait out the window for a known residual. Recovery may finish later than three hours if constrained. Preserve the outstanding deficit when blocked. Neither optional demand nor an ordinary economic benefit may knowingly delay restoration.

Require [priority evidence](OPTIMIZATION_MODEL.md#recovery-priority-proof) within the selected schedule and compare recovery across EV and appliance choices. A globally earliest schedule is unnecessary. Preserve measured recovery and source attribution across revisions. Compare reserve benefit with the same protection and stock at the time of the threat.

## Strategic activity evidence

Discover noteworthy activities automatically on ordinary plans. Use the actual plan revision and its [retained evidence](OPTIMIZATION_MODEL.md#candidate-evidence). Examine measured recovery events, forecast PV and available space, tariff changes, demand, threatened quarter limits and stock held for later use. A power direction, a flat stock trace or a profitable interval alone cannot establish purpose. Consider operational effects before filtering on money.

| Possible activity | Supporting evidence |
|---|---|
| Recovery | Measured deficit, original cutoff, protected restoration and source evidence. Distinguish forecast recovery from delivery already measured. |
| Discharge to make room | Link released capacity to forecast PV capture and quantify additional utilization compared with retaining stock. |
| Anticipatory charging | Link earlier storage to a later reduction in quarter import demand or demonstrated protection of an applicable limit. |
| Tariff shift | Link purchase or foregone export to later use or export. Account for conversion losses, capacity cost and terminal stock. |
| Deliberate hold | Establish a feasible earlier use forgone and a later benefit from preserving energy. Idle time alone gives no explanation. |

Reuse direct policy proofs or existing matched candidates first. A provisional additional check varies only the nominated intervention, for example withholding precharge, and reopens electrical dispatch. Match frozen inputs, commitments, EV waveform, appliance starts, service, reserve priority, tariffs, horizon and caps. Independently check the counterpart. Report differences relative to that specific alternative. If none verifies, mark the comparison unresolved. A separate valid proof of a threatened breach can support protection. A failed trial alone cannot. Do not claim a unique cause, global savings or additional authority.

When replaying fixed EV commands in a comparison, apply the same inclusive `1e-9 kWh` tolerance above the normal EV target as the [executable assessment](OPTIMIZATION_MODEL.md#ev-event-representation-and-audit). Carry that boundary through idle periods. Physical capacity, required service, justification for higher charging and solver tolerances remain unchanged.

Group related periods around the same evidenced purpose or linked sequence before testing relevance. Preserve constituent times and overlapping purposes. Measure a shared effect once using a common comparison or keep non-additive estimates separate. Record plan and evidence references, activity type, start and end, energy and measurement side, purpose, forecast or policy basis, comparison scope, confidence or limitation and quantifiable effects with units. Distinguish a measured event, a verified comparison and an unconfirmed hypothesis. Keep underlying evidence for calibration.

For the [activity timeline](FRONTEND.md#strategic-ess-timeline), apply these provisional inclusive display tests to supported groups. Financial-only benefit must round to at least €0.01. Additional PV utilization of at least 0.1 kWh or quarter demand reduction of at least 0.1 kW qualifies independently. Use actual quarter energy differences divided by 0.25 h. Meaningful recovery from a measured deficit or demonstrated protection against an authority violation qualifies independently even at zero cash benefit. Preserve smaller effects in diagnostic evidence. Display rules never influence dispatch or authority.

For the historical timeline, record effective controller intent from the time of each active instruction. An explicit ESS peak override takes precedence, including a request to pause charging. A generic peak warning or advance charging alone does not establish an override. Otherwise use supported purposes from the matching plan review while ESS tracking is authorized. Apply its constituent periods and reviewed coverage. Only a review for that same identity can explain its pending periods. Keep restrictions, dry runs, expired instructions and gaps separate from active strategy. Never apply a replacement plan retrospectively.

Preserve [compact strategy history](PERSISTENCE.md#backend-selection-and-ownership) across recalculations and restarts. Coalesce contiguous identical strategies, irrespective of plan identity, setpoint or meter readings. A missing, delayed or contradictory reading does not erase intent. Intent provides no evidence of delivery, reserve recovery or permission to dispatch.

Keep optional explanations separate from planning and admission unless sharing work brings a demonstrated advantage. Reuse already available results without delaying admission. Bound extra comparisons by time and count, record effort and omissions, and yield to new requests. Never overlap explanations with a [planning calculation](PLANNING.md#requests-and-prior-authority), extend the request, or restart the planner idle clock for diagnostics. A missing, interrupted, late or inconclusive explanation cannot change a plan or invalidate admission. Attach results only to their matching revision. Distinguish pending or incomplete coverage from a completed review finding no relevant activity.

Record reviewed time intervals separately from the overall status. Once discovery covers the plan, exclude the constituent periods of every omitted or unresolved activity from the plan horizon. Use inclusive starts and exclusive ends. A checked activity below display thresholds stays within coverage. Preserve these intervals with the archived review and the dashboard summary. A missing or interrupted review without reliable boundaries establishes no ordinary coverage.
