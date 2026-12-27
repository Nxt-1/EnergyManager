# Planning

**Approved V6 target · [F6 closed 15 December 2026](../research/V6_PACKAGE_4.md).** The published [V5 contracts](https://github.com/Nxt-1/EnergyManager/tree/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications) remain in force. Implementation and verification are pending.

This specification owns calculation lifecycle and the transition from a frozen input to an admitted plan. Read [Optimization model](OPTIMIZATION_MODEL.md) for equations and validation, [Economics](ECONOMICS.md) for permissions, and [Live control](LIVE_CONTROL.md) and [Persistence](PERSISTENCE.md) when changing handover or recovery.

## Immutable inputs and time

This section defines the shared request for every V6 route.

**Original request.** Use the [single request deadline](#requests-and-prior-authority). Freeze request identity, calculation start, revision, effective budget, configuration and policy, capabilities and connections, [observations](INPUTS.md#live-input-source), [issued forecasts](FORECASTING.md#time-coverage-and-issuance), applied tariff periods, measured quarter import and monthly peak. Include goals and provenance, permissions and their revisions, reserve state, appliance profiles and readiness, prior applicable instructions, holds, progress, pending operations and the [EV protocol](EV.md#planning-forecast). Preserve units, source identities, quality, timestamps and distinguish unknowns from zero.

**Effective context.** Keep the original canonical bytes and SHA-256 digest. Identify each derived input by its own canonical digest, parent, purpose and explicit differences, including forecast corrections, fixed commitments and hypothetical changes. Carry the original issue times, charger evidence and deadline. Validate against the exact effective inputs and report against the original obligations and permissions. A derived assumption cannot rewrite an observation, create authority or reset a clock.

### Horizon and events

Start at the actual calculation-start instant and cover exactly 168 elapsed UTC hours. Use contiguous, nonoverlapping half-open periods with positive elapsed duration. Include the initial and final partial periods and evaluate checkpoints at the closing instant. Interpret deadlines, billing quarters and month changes in installation local time. Preserve UTC instants and local offsets through repeated or skipped hours. Keep the measured prefix of the current quarter exactly once.

Represent every material boundary at its actual instant. Include price and forecast changes, local quarters and months, opening commitments and release times, work references, eligibility and connection changes, goals, departures and returns, stock events, reserve cutoffs, grant revisions or expiry, appliance profile edges and charger transitions. Keep simultaneous events distinct by identity. Integrate preceding delivery first, apply the [EV checkpoint order](EV.md#readiness-travel-and-availability), then enforce the conditions governing the following period. Never duplicate a point event on subdivision.

### Time representations

- Preserve native input periods and evidence. Use variable-duration LP intervals and continuous executable coverage without a general five-minute maximum. Follow the [independent idle refresh](#requests-and-prior-authority). No interval width sets a polling, command or admission delay.
- **Equivalent coarsening** preserves material events, constraints, objective contributions and available decisions, including [appliance starts](APPLIANCES.md#v6-start-opportunities). Identical adjacent forecasts alone do not establish equivalence. On subdivision retain applicable power limits and rates, integrate by elapsed overlap, carry state at shared boundaries and keep each window total as one constraint over the original window.
- **Deliberate restriction** may remove choices, for example by holding dispatch constant. Identify the restriction. A proposed executable candidate may qualify after independent reconstruction against the original evidence. Neither its restricted bound nor its failure proves equivalence or unrestricted infeasibility. Only a proof covering the relevant alternatives, such as infeasibility of a valid relaxation, supports that wider claim.
- Map every published physical segment back to the effective snapshot, resolved placements and timed commands. Verify uninterrupted coverage, exact power and energy, caps and expiry across that mapping. A changed row count must neither lose a command nor reset [measured ESS delivery](ESS.md#planned-dispatch-and-delivery). An unverified mapping cannot be admitted.

### Goal identity

Goal generation is independent of schedule selection. Each accepted task exposes an origin and reason, quantities/targets, deadline, and applicable execution and permission scope. Optional energy selected by the planner is expressed as named work with its contribution and reason. Actuators adapt valid instructions and enforce protection without scheduling new goal-driven work. Goal and forecast histories retain their original scope.

## Requests and prior authority

Before starting a live calculation, check the [quarter import reading](INPUTS.md#meter-boundaries) at its meter timestamp. If a positive reading belongs to the previous quarter, exceeds the energy possible at sample time, or a new value has not reached the observation yet, keep the latest request waiting for the quarter meter. A valid unchanged zero remains usable. Show the wait without recording a failed calculation. Existing schedule authority continues under its normal checks and live grid protection stays active. The first usable observation wakes the request automatically with fresh inputs and the full calculation budget. Later requests supersede earlier ones. Missing or invalid inputs still follow normal input handling, and worker validation remains mandatory.

During an [early P1 reset](INPUTS.md#meter-boundaries), hold new calculations until the first observation on or after the clock boundary. If the measured total needs the early reset to be plausible, include the two readings bracketing the drop in the frozen request. The worker independently checks them before accepting the total. Preserve the ordinary schedule times, objective and energy accounting.

A [washer forecast](APPLIANCES.md#washer-demand-and-reserve) is passive input to
the next ordinary snapshot. Start, phase evidence, released capacity and completion
do not initiate, cancel or replace calculations. Freeze identity, contributors,
remaining sample holds, spin evidence and allowance with that snapshot. Capture
combines passive loads by addition, retaining their demand edges and summing
[uncertainty per quarter](OPTIMIZATION_MODEL.md#selection-order).

Requirement: ARCH-036

Use a single pending request signal and coalesce related changes to the latest request. Apply structural invalidation for changes such as goals/permissions, relevant connection state, critical inputs or configuration. Invalidate only the affected authority and dependent instructions. Still-valid prior instructions continue under live guards until replaced. In the absence of a new request, start a periodic recalculation after five minutes of planner idle time. Forecast-only changes and ordinary stock, load or PV variation update the next scheduled snapshot. They do not on their own replace authority, cancel a calculation or trigger an extra one. See [forecast correction](FORECASTING.md#near-term-planning-correction).

Run one calculation at a time. The application owns a fresh group of terminable spawned processes for this request. A lead solver can delegate independent candidate checks on the same immutable input to reusable siblings. Each process runs one single-threaded HiGHS model at a time. Only the lead selects and reports checked schedules. No solver has database or actuator authority. The application independently checks the returned schedule.

Ignore ordinary same-revision control requests while their calculation is active. Manual recalculation and material revisions can replace active work. Cancel and reap the whole group off the control event loop, terminating or killing individual children as needed, then take a fresh snapshot for the latest request. Reap all children at shutdown and retain their parent-exit watchdogs. History and export stay independent of the solvers. Any optional [explanation solve](ESS.md#strategic-activity-evidence) shares solver exclusion, yields to planning and cannot hold up admission.

Manual recalculation gets its own request identity and preserves the control revision and still-valid accepted instructions. Expose request and replacement identities, real stage, elapsed time and terminal state. Discard superseded results for publication and record cancellation separately from failure. A checked candidate kept from a cancelled calculation is diagnostic evidence. A refresh response must not erase acknowledgement of a newer manual request.

Capture the effective budget and worker count for each request from the active [configuration](INPUTS.md#settings-and-connections). Start one absolute monotonic deadline before building its snapshot. Worker startup, model construction, seed and feasibility work, primary search, independent audit and application admission all share that deadline. Stage allowances use the remaining time and can impose shorter limits. The lead retains checked candidates and reports progress and timings. The parent bounds overruns, reaps cancelled workers and retains checked late or superseded candidates as diagnostic evidence only.

Carry the request identity, effective budget, original absolute cutoff, generation and input epoch through worker messages, archive and activation. Measure elapsed budget on a monotonic clock, separately from physical instants. Reject mismatched or stale replies. Keep the [verified incumbent](OPTIMIZATION_MODEL.md#joint-search-contract) available for return, including a qualifying seed. When optional work would exhaust finalization time, stop it and return that candidate while still eligible. Reserve time for transfer, publication checks, archive acknowledgement, final admission and activation authorization. An internal cutoff cannot demote an otherwise eligible candidate to diagnostics. An actual request overrun cannot be extended by a new stage.

### Appliance fault isolation

An [EV delivery fault](EV.md#charging-supervision-and-incident-recovery) or a
[managed dishwasher request requiring attention](APPLIANCES.md#guarded-bosch-execution)
supersedes the current calculation. Withdraw the affected work and any grant
that depends on it. Recalculate for the other devices with ordinary limits,
admission and measured grid protection. Preserve the incident, original
requirements and device readings. Invalid shared inputs, uncertain measured
demand and inadequate headroom still block unsafe work. ESS command retries
remain independent of these two fault states.

While EV delivery is blocked, retain the actual observation and charger evidence
in the snapshot. Use the independent planning path for unavailable EV stock.
Omit prior charging instructions and EV stock evidence from scheduling. Place
charging goals on hold and prohibit charging commands, delivery credit and
EV grants. Pending charger acknowledgements and phase changes cannot invalidate
this independent plan. A change in the fault state invalidates its scope.
A guarded verification trial or acknowledgement requires fresh planning before
EV control resumes. A failed trial restores the exclusion.

Keep the dishwasher request and its reason for attention. Clear its placement
and exclude it from start selection. Never automatically retry an ambiguous
start. Missing Bosch feedback alone leaves a [timed cycle](APPLIANCES.md#bosch-feedback-and-capture)
fixed at its observed start. Use the [ordinary household correction](FORECASTING.md#near-term-planning-correction)
for uncertain demand with no usable curve. No dishwasher status or individual
meter reading is required to plan other devices from valid shared measurements.
Reconcile actual execution on return and replan before any queued start.

## Route selection

Apply one request, deadline and joint household model across ordinary planning, [measured EV progress](EV.md#vehicle-soc-warnings), [appliance alternatives](APPLIANCES.md#guarded-bosch-execution) and [peak review](ECONOMICS.md#collective-certification). Every route uses the normal forecast, shared physical replay, one ESS inventory, the same service and preference rules, and the original permission checks. Record any hypothetical change separately. No historical or synthetic input format selects different policy.

### Concurrent obligations

1. Preserve measured progress, running noninterruptible profiles, actual execution holds and unavoidable effects of sent commands. Reconcile uncertain writes before relying on a change. Reconsider all remaining flexible work jointly, including a running EV, queued starts and ESS dispatch. The EV may pause, change or resume under device guards. Neither a previous plan nor an earlier search decision makes flexible work irreversible.
2. Keep every original EV goal, withdrawal, measured reserve obligation and appliance request visible. Seek all required service within current authority. Compare placements and EV commands with full joint allocation. A later goal already covered by credible stock needs no new delivery. If further charging requires a fresh reference, separate that blocked work from authorized completion. Unknown stock limits verification to supported work.
3. Preserve service before [reserve recovery](ESS.md#reserve-recovery-and-refill), then apply ordinary preferences to remaining choices. When full service is proved impossible under the applicable limits, seek useful verified partial delivery within them. Protect the best demonstrated required EV delivery before allocating resources to reserve restoration, even if a target is missed, within choices that preserve other required service. This priority applies against recovery alone. For comparable outcomes preserve each requirement's achieved service. A service improvement may be selected automatically when it causes no loss to another requirement and needs no new permission. A missed target remains a shortfall even if later service succeeds. A readiness term must not make a missed target hard again.
4. Never choose whose service to sacrifice by resource type, deadline order, solver order, identifier, cost or reserve benefit. Actual deadlines still constrain feasibility. If improving one requirement harms another, reconsider joint alternatives and apply the conflict rules below. Deterministic tie-breaking is allowed only for functionally equivalent outcomes.

### Service and proof outcomes

Record service, proof scope and operating eligibility separately. For each requirement show identity and revision, original deadline and quantity or finish, achieved forecast, shortfall or unknown extent, restrictions, reason, and affected work and permission references. Distinguish forecast delivery from measured progress. Keep each named optional contribution and its reason separate.

| Evidence | Permitted conclusion and action |
|---|---|
| Independently verified full service | Eligible for normal admission within live authority. Stop escalation. |
| Verified partial service | Show achieved quantities and original shortfalls. A guarded best-effort substitution requires proof that full service is impossible in scope. Without that proof preserve independently permissible progress and leave full feasibility unresolved. Claim maximal delivery only within a proved domain. |
| Proven incompatibility under specified constraints | Identify the conflicting scope and binding conditions. Evaluate verified changes under the original deadline. A proof under current caps alone says nothing about physical impossibility at higher caps. |
| Restricted failure, missing proof, timeout or failed verification | Broader feasibility remains unresolved. Keep the specific cause. No conflict or additional authority follows. Retain independently checked candidates subject to admission and timing. |
| Missing inputs, unknown segment or invalid reference | Identify unsupported scope. Continue independently valid work. Never substitute zero or infer infeasibility. |
| Hypothetical alternative or pending consent | Evidence only. A change requires the applicable user action, current validation and admission before use. |
| Rejected, cancelled, expired before authorization or superseded result | Keep its actual disposition. No activation. Distinguish a [delayed commit reply](PERSISTENCE.md#decision-evidence-and-activation). Apply [rejection and admission rules](#rejection-retry-and-escalation). |

### Conflicts and pending decisions

Distinguish a need for a fresh measurement or reference from incompatible requests. Establish a genuine impasse only with a [covering proof](OPTIMIZATION_MODEL.md#service-proof-scope) after accounting for all remaining flexibility. A queue conflict requires an eligible unstarted request. For each resolution, vary only the stated terms and independently verify the whole resulting schedule. Show the affected tasks, changes, remaining shortfalls, timing, costs and peak consequences. Options may include delay, a changed deadline or a necessary scoped increase. A higher-cap option must also pass the [authority gate](ECONOMICS.md#collective-certification). Failure to find one option cannot establish that another is mandatory.

Send a [phone conflict notice](FRONTEND.md#notifications) for a proven impasse with the verified options available. If none verifies, state that limitation without inventing a remedy. Preserve the original requests and their actual deadlines. Keep a contested choice pending until it is resolved or no longer applicable. A response changes only its stated scope. Revalidate against current revisions and progress. Reassess verified options as time passes, including changes in remaining slack, latest viable starts, deadlines, measured progress, availability and authority. Reverify affected alternatives or withdraw them. Show what further waiting would foreclose and the resulting delay or shortfall where known. Recheck before acting on an answer. Silence, urgency and loss of an option never select a remedy or create a priority.

If measured progress changes before publication or while a choice is pending, retain the unexpired question for the same work in Diagnostics as rechecking. Withhold approval until a current result replaces the stale evidence. Keep stale choices out of execution and phone actions. Use the existing planning queue for one coalesced follow-up. If measurements also move during that follow-up, wait for the next ordinary planning trigger or explicit recalculation. Never chain recalculations on every sample. Remove expired, superseded or resolved choices and require fresh evidence after restart.

While unresolved, pending or refused, continue independently permissible work that preserves outstanding choices. Check the effect of the next action on remaining time, stock, starts and quarter budgets. Where alternatives depend on those resources, establish that a proposed action preserves the alternatives, for example by showing unaffected resources or compatible continuations. Withhold an unsupported contested action. Do not silently drop a queued run, consume a disputed allocation, or freeze the entire household because one choice is pending. Preserve live protection, mandatory commitments and still-applicable instructions. A refusal gives no new permission.

## Logical work and handover

An EV connection episode can carry original work/reference windows, actual start, causal delivery credit and active charger state. New plan IDs and a rolling horizon do not renew quantities, original readiness windows or acknowledged transition clocks. Use actual observations and stable work evidence to join compatible continuations. A deliberate pause or real availability boundary remains visible. Starting work does not prohibit later stopping when valid and justified. The separate historical task visualization question is tracked under [ARCH-035](../BACKLOG.md#arch-035--persistent-task-history).

Calculate from the initial partial period. Project still-valid prior instructions, unavoidable responses and holds during calculation. Keep expected delivery in the frozen forecast. Record the previous execution identity, observation times, actual handover instant and first remaining instruction separately. Do not book predicted pre-adoption energy as delivered or assume a pending operation succeeded. If an alternative assumes a zero-delivery preparation period, derive it from the same frozen charger evidence, retain the original deadline and show the change. It cannot suppress actual pending effects or establish infeasibility for other choices.

At handover skip elapsed commands and starts. Select the half-open segment containing the actual instant and use only its remaining time. Apply coincident checkpoints and withdrawals once. Reconcile measured stock, work credit, phase, confirmed dwell, pending writes, dose, appliance status and quarter prefix. Carry an acknowledged transition from its actual stage even if a plan ID changes. A delayed acknowledgement requires current reconciliation. Never backdate a start, replay a missed instruction or manufacture dwell. No appointment or whole-slot wait applies. If control begins later than final validation, account for the intervening measured use and recheck the segment and applicable guards at that later instant.

Check actual remaining [ESS allowances](ESS.md#planned-dispatch-and-delivery), service commitments and live permissions. Normal drift goes into the next snapshot. An unsafe transition, lost evidence or inapplicable grant cannot be excused as drift. Preserve the frozen comparison and record any difference. Do not refit economics or silently change the waveform at handover. If the necessary continuation cannot be supported, withhold dependent actions and apply the relevant disposition below.

### Publication mapping

Publish a candidate with its original and effective identities, execution protocol, ordered physical events, exact elapsed spans, work and instruction identities, powers, quantities, applicable scopes and expiry. Preserve the audited chronology for the full horizon even where only a suffix can operate. An output row number has no authority.

Independently reconstruct the [time mapping](#time-representations) from frozen inputs, actual proposed EV commands and replay, resolved appliance profiles and dispatch. Check coverage from start to end with no holes or positive overlaps. At the union of input, candidate and publication boundaries verify rates, direction, eligibility, event order, assignments, integrated energy, trajectory, prefix, quarter, tariff, service and permissions. Include interrupted work, each profile's tail and standby once. Preserve point events and source evidence even when dispatch remains constant. A split or merge may represent the same instructions without changing effective decisions, rights or clocks. Reject shifted events, changed quantities, missing boundaries or mismatched digests even if aggregate totals match.

## Rejection, retry and escalation

When validation or admission gives a current candidate a rejected disposition, retain the frozen result, disposition, timestamp and actual rejection reasons in decision history where storage is available. Keep a persisted planning attention item separate from permission proposals. Its first rejection immediately shows the reason and starts one automatic recalculation. A failed retry escalates to `attention_required` and sends a deduplicated configured-phone notice. Further failures update evidence without a new immediate rejection retry or repeatedly sending a delivered notice. Preserve the same incident identity and retry state across ordinary revisions and restart. Confirmed acceptance clears the item and records recovery. An internal trial failure, admission staging or notification cannot clear it. With no phone destination mark the outcome local-only. Retry failed delivery through the [shared queue](FRONTEND.md#notifications) independently of the calculation retry. Keep only still-valid previous instructions while the issue is open.

Use the [persisted incident](PERSISTENCE.md#incident-continuity) for the retry and escalation. The automatic recalculation is one fresh request with its own deadline. Coalesce replacements without starting another retry for that incident. Once escalated, normal scheduled, structural and manual requests remain available. Distinguish application rejection from a search that returned no verified schedule, a hypothetical alternative and an unresolved proof.

A rejected peak check grants no permission and creates no approval request by itself. A pending [peak proposal](ECONOMICS.md#collective-certification) requires independent, physically useful scoped evidence. Keep its identity and deduplication separate from a rejected-plan incident.

Archive structural supersession and recalculate for the current revision. If required evidence is unavailable, wait for validated inputs. Different update times alone leave a usable observation eligible for snapshot creation and admission. Record each failed calculation, including failures before the solver starts, in [decision history](DIAGNOSTICS.md#schedule-downloads) where storage permits. Preserve the latest reason across input refreshes, restarts and retries until successful acceptance. Keep the attempt in history after recovery. Keep this failure evidence separate from retry and notification state. Snapshot or worker errors and overrun update an already open retry incident. With no open incident these failures retain their own status. A worker exit also triggers worker replacement and a fresh calculation if no newer request is pending. Storage loss or unconfirmed activation have separate recovery paths. Preserve their error/status evidence. Ordinary measurement or forecast drift is not a rejection.

## Admission and recovery

For every operating route, including authorized partial work, apply these gates in order. A review, diagnostic or hypothetical grant cannot cross them.

1. **Verify the frozen result.** Require the [independent audit](OPTIMIZATION_MODEL.md#independent-checks-and-proof-domains) and [publication mapping](#publication-mapping). Check original and effective input identities, all declared differences and the matching [current EV protocol](EV.md#planning-forecast). Preserve the attested charger state throughout. A derived result cannot replace it.
2. **Stage and acknowledge.** Record the candidate under a distinct identity linked to this result. The application must observe successful archive acknowledgement for this still-current request before its original deadline. A write that eventually succeeds without timely acknowledgement is evidence only.
3. **Check current applicability after acknowledgement.** Recheck time, generation, epoch, configuration, revisions, forecast and measurement freshness, connection, known stock status, physical ranges, faults, acknowledgements and remaining horizon. Reject a clock before the snapshot, an elapsed horizon, unavailable or unusably stale inputs, invalid physical observations and unsupported changes to connection or stock availability. Distinct source timestamps alone do not fail this check. Apply [handover checks](#logical-work-and-handover). Check every dependent [EV estimate and counter segment](EV.md#delivered-energy-return-stock-and-reconciliation), reserve event, committed and queued run, pending conflict decision and [conditional certificate](ECONOMICS.md#consent-and-certificate-lifecycle) against current evidence. Include actual imports, expiry, consent revision and remaining support. No unapproved alternative, stale user answer, spent quantity or invalidated excess may pass. Preserve independently valid work only under its own verified authority.
4. **Authorize activation.** Finish current validation before authorization. Inside the activation transaction recheck request authority and the original deadline immediately before committing. Require [atomic acceptance and recovery reference](PERSISTENCE.md#decision-evidence-and-activation). Resolve uncertain acknowledgement by durable identity. Recheck current applicability before first use and under [live control](LIVE_CONTROL.md#independent-dispatch) thereafter.

If staging, validation or activation fails, preserve only still-valid prior authority. A late archive cannot replace it. A timely authorized commit with a delayed reply requires reconciliation, never a new deadline. Apply [rejection and recovery](#rejection-retry-and-escalation) by actual cause. [Startup](LIVE_CONTROL.md#startup-shutdown-and-recovery) requires a compatible, durably activated result and fresh runtime evidence.

Keep dispositions, checked route, usable/proposed service, counted effort time, missing inputs, scope limitations and price/stock/preference components inspectable. A candidate, approved scope, committed activation and observed execution are distinct records.
