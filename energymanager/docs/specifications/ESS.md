# ESS

This specification owns battery constraints, inverter-facing intent and measured delivery. Read [Live control](LIVE_CONTROL.md#quarter-hour-protection) and [Inputs](INPUTS.md#meter-boundaries) when changing peak intervention. Read [Optimization model](OPTIMIZATION_MODEL.md) and [Economics](ECONOMICS.md) when changing planned allocations.

## Stock and operating limits

Carry measured stock in battery-side energy and use configured capacity to convert percentages. Configure automatic operating minimum and physical lower discharge limit separately. At or below the lower limit, allow recovery charge and block discharge. At or below the automatic minimum cancel ordinary discharging. Between the limits, discharge only for a qualifying direct-P1 peak protection decision. When that justification ends, clear the dispatch unless another permitted action applies. A valid SoC below either bound remains a measurement and initial stock. Do not clamp it to the dispatch limit. Enforce conversion losses, inverter and battery bounds, configured shared power and actual measured response.

The 5.0 example configuration sets both values to 20%. ARCH-008 compared 20% automatic with 5% lower as a sizing case. The usable case depends on the actual native lower limit, converter output and command mapping. Keep those unresolved until verified on the installation. See [reserve evidence](../VERIFICATION.md#ess-reserve-historical-screen-arch-008).

## Planned dispatch and delivery

Ordinary V5 follows accepted charge, discharge or idle intent and its source/destination allocation. Planned idle stays idle during ordinary household import. Without a usable plan the default is idle, with a qualified peak override still available. The configured actuator must accept an ESS AC power target whose zero is idle. A Victron grid exchange target of zero can instead request load support. Use an appropriate mapping and independently verify mode, command and fallback before relying on it.

Convert interval average power into energy over the actual interval. Instantaneous power can vary to meet the intent under device bounds, approved source/destination, remaining interval energy and the current quarter budget. Household support is an upper allowance. It may deliver less if demand is absent. Explicit reserve charge and scheduled export for PV headroom have an energy target and time window. Do not make up a deficit by creating unplanned export or grid charge. Material shortfalls can inform later planning.

Use measured ESS AC delivery and elapsed time, not requested commands, to account for consumption of allowance. Keep invalid periods explicit and plan/actual attribution distinct. Preserve consumed energy and prior-boundary measurements at handover. At handover use the smaller of the full interval's unspent budget and the new plan's future-slice budget after measured delivery since adoption. An unsupported prefix or a gap zeros the usable allowance for that direction. A new plan can only allocate its remaining time. Account for pending response near exhaustion and boundaries and wake at the relevant expiry even if HA inputs do not change.

## Quarter protection dispatch

Use the direct P1 projection and valid intended quarter target described in [Live control](LIVE_CONTROL.md#quarter-hour-protection). Calculate how much of the projected excess can be recovered with measured/expected load reduction and available ESS output, remaining stock and time. Wait through a brief recoverable excursion where appropriate. Act when persistence or an additional input/response delay would miss the recoverable window. Apply available reserve only for the remaining need and re-evaluate on new P1 observations.

The timing estimate starts at a provisional 2 kW sustained AC output per available Victron unit, lowered by known device, battery or shared constraints. Only output additional to what the projection already counts can cover residual excess. The estimate controls timing and is separate from actual physical command limits. A pending change is not measured delivery. Stop reserve discharge when threat clears, evidence fails or the true lower limit is reached. Record measured reserve use and distinguish it from the command request.

## Reserve recovery and refill

Open a refill window on measured discharging below the automatic minimum following an eligible protection request. A request alone does not start the clock, and actual recovery to the automatic limit clears it. Refill the measured deficit to that limit. Preserve the original use time across replans. Allow up to three hours for forecast surplus PV. For the part PV cannot cover by then, use grid power at the earliest feasible opportunity. Prioritize that recovery before ordinary weighted scheduling. Flexible work, including required EV charging, can move even at a higher modeled score if required deadlines, device/source permissions and authorized import remain satisfied. Recovery may finish after three hours when those constraints require it.

Preserve source attribution and measured recovery across revisions. Refill authorization is not a general new peak grant. Compare reserve benefit with a baseline using the same protection and available stock at the time of the threat. [ARCH-027](../BACKLOG.md#arch-027--ess-session-classification) retains the deferred scheduled-session presentation question.
