# Live control

This specification owns cross-device authority and protection. Refer to [Inputs](INPUTS.md) for HA and P1 quality, [EV](EV.md) and [ESS](ESS.md) for device behavior, [Planning](PLANNING.md#admission-and-recovery) for admission and [Persistence](PERSISTENCE.md) for recovery records.

## Hardware authority

Demo mode cannot actuate. The Overview master switch defaults off and persists its requested state in the selected store. Enabling requires configured mode, compatible loaded/saved settings, required mapped entities and usable current evidence. Saved-on restart waits for the same runtime checks. Legacy JSON flags, an available UI toggle or an old accepted plan cannot confer authority. Saving ordinary Settings requires an explicit restart. Treat device-specific readiness independently where shared critical inputs still support some actions.

Master off revokes ordinary authority immediately and independently requests permitted EV stop and ESS clearing. The EV hands-off veto defined in [EV](EV.md#ev-specific-hands-off-control) applies to master-off and shutdown as well. A failed write does not establish a physical stop. Persistence failure must be reported and never re-enable runtime authority. User device state and acknowledgement of storage are separate facts.

## Independent dispatch

Fast control responds to relevant state updates, accepted plans and timers, including protocol, rollover and health deadlines. EV and ESS have independent serialized writers. Replace stale queued targets with the latest applicable intent. Recheck generation/expiry, device availability, current permissions and safety around each asynchronous write. Slow or pending EV commands cannot block eligible ESS dispatch. Actual acknowledgements and measured response can arrive later and have separate meaning.

Keep ordinary variation in the next planning inputs. Trigger a fresh request for applicable structural changes. A still-admitted plan can run while calculation and historical work proceed. Preserve ledger and authorization boundaries when invalidating only part of a plan. Recheck source restrictions and quantity limits whenever modulating work.

Loss of an action's required input removes that action's authority. If the ESS command path still works, request the zero AC target for affected ESS dispatch. Complete subscription loss revokes prior-cache authority and leaves physical state unknown until fresh evidence. Reconcile on a validated new epoch. A valid independent meter may still protect the quarter when the combined household estimate has degraded. Local inverter fallback and command mapping are installation checks.

## Quarter-hour protection

Use actual direct P1 imported energy already accumulated plus the time integral of projected remaining import. Until a [plausible current-quarter total](INPUTS.md#meter-boundaries) arrives, estimate accumulated import from measured direct P1 grid power. The estimate alone supplies no confirmation of headroom freed by ESS discharge. Honor the valid intended peak for this quarter, including an explicitly authorized planned rise. A forecast of a higher future peak does not raise the incurred baseline. Keep remaining allocation and the measured prefix through an expected short pulse. Neither a forecast decrease nor a pending curtailment creates present headroom. Respect instantaneous physical limits separately from quarter averages. Before using extra EV headroom freed by ESS discharge, require measured ESS response and a valid direct P1 reading observed after that response in the current quarter. An ESS command acknowledgement or a P1 reading from before the response leaves the additional headroom unavailable. Limit any increase to the headroom the meter shows under the existing quarter and instantaneous limits.

Prefer reducing controlled EV current within legal bounds, then pause where the required reduction falls below minimum. Treat EV hands-off as externally controlled measured load, without hypothetical curtailment credit. Use physically available ESS dispatch for the remaining threat and to bridge measured load-response delay if the quarter would otherwise be at risk. The current quarter can use stock intended for a later peak where protection requires it. Apply the device-specific reserve limit and timing in [ESS](ESS.md#quarter-protection-dispatch). Recognize unavoidable excess when independent uncontrolled demand exceeds the possible response. Measured peak notices and projected peak indicators have separate evidence.

## Startup, shutdown and recovery

After restart, restore only compatible still-usable admitted instructions from the selected durable store. Review archived snapshot/digest and acceptance/activation, loaded configuration and goal/permission identity, remaining horizon and forecast freshness, fresh observations and actual charger progress. Unknown connection/phase, missing advancing readbacks, latched/reported faults, travel boundaries or a revoked scope prevent affected recovery. A structural invalidation or explicit Off cancels a pending startup candidate. Failed/missing or incompatible historical context requires a fresh plan with a visible reason.

Preserve the original evidence and remaining live authority. Do not manufacture OFF time or command acknowledgements from startup dry-run values. An uncertain phase follows the guarded device protocol. A candidate recorded without timely activation cannot replace the previously recoverable plan. See [decision evidence and activation](PERSISTENCE.md#decision-evidence-and-activation).

Shutdown requests EV stop where permitted and clears the ESS target independently. [ARCH-021](../BACKLOG.md#arch-021--charging-across-restarts) tracks the separately deferred charger-enforced limit required for unattended continuity through an app, HA or host outage. Failure recovery and worker termination do not relax any device authority.
