# Optimization model

**Approved V6 target · [F6 closed 15 December 2026](../research/V6_PACKAGE_4.md).** The published [V5 contracts](https://github.com/Nxt-1/EnergyManager/tree/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications) remain in force. Implementation and verification are pending.

For V6 use continuous LPs with external discrete choices and full-horizon joint allocation under the [frozen request](PLANNING.md#immutable-inputs-and-time). The physical and timing contracts below apply to all routes. [Economics](ECONOMICS.md) owns valuation and permissions.

## Quantities and conservation

Reconstruct the physical timeline independently from frozen inputs, selected starts and [EV replay](#ev-event-representation-and-audit). Use actual hours `h`, powers in kW and battery-side stock in kWh. Integrate over every constant-power segment and split at all [material boundaries](PLANNING.md#horizon-and-events). Apply point withdrawals once in [checkpoint order](EV.md#readiness-travel-and-availability). Check stocks on both sides. Retain the identity and order of events even when no time separates them.

For each local billing quarter add the measured prefix once to the integral of positive grid import over the future overlap. Export never subtracts from import. Divide by 0.25 h even for partial coverage. Use the applicable month's incurred peak and billing floor as a lower bound together with that month's covered quarter demands. Check the authorized envelope independently of billing.

### Continuous balances and discrete controls

The following nonnegative quantities describe an independently reconstructible physical allocation. Equivalent signed or energy formulations are allowed. Use distinct raw DC PV inputs to storage and inversion. Use AC-side powers for converter input and output. Battery charge and discharge below are measured on the battery side.

```text
PV_AC_used + PV_AC_unused = forecast_AC_PV
DC_store + DC_invert + DC_unused = forecast_DC_PV
AC_out = (DC_invert + battery_discharge) * eta_AC_discharge
battery_charge = AC_in * eta_AC_charge + DC_store * eta_DC
grid_import + PV_AC_used + AC_out = house + EV_delivered + AC_in + grid_export
ESS_end = ESS_start + h * (battery_charge - battery_discharge)
EV_end_before_withdrawal = EV_start + h * EV_delivered * eta_EV
```

Unused PV must be physically permissible. Apply efficiencies once, each in (0, 1]. Include the separated background, active appliance profiles and applicable standby in `house` exactly once. Account separately for uncontrolled measured loads and planned delivery without duplication. Apply the EV equation only to known stock. Reconstruct actual source, destination and meter effects needed for permissions. The [single ESS stock](ESS.md#stock-and-operating-limits) carries no historical source partition.

Check each import and export magnitude against its connection limit and check AC input, shared AC output including converted DC, direct DC charging, combined battery charge, discharge, stock and device bounds separately. Never pair positive import with export, converter AC input with output, or battery charge with discharge in a physical segment. Converter and battery directions are independent. Permitted AC and DC charging may coexist. Ordinary positive discharge must start above and finish at or above the automatic floor. An initially lower measured stock can remain idle or charge.

For variable durations bound segment energy by the corresponding power limit times the segment's own hours. Check the attained rates as well as energy residuals. At each event require known EV stock to lie between zero and physical capacity. Allow planned delivery only during eligible connection intervals. A relaxed direction, an interval mean or a feasible aggregate quarter cannot certify instantaneous legality. For each changed schedule reopen joint allocation, including ESS. Test the full noninterruptible curve, heating peaks, tail and applicable permissions on actual overlap. Independently reconstruct flows, losses, trajectories, limits and meter effects from the candidate and original evidence.

### Meter effects

Reconstruct positive import from the physical grid exchange on each attained segment. For a controllable AC demand `d` and signed exchange `g` (import positive), the fixed-other-dispatch import effect in kW is `max(0,g) − max(0,g−d)`. This includes direct purchases and the induced import from displacing local supply. Identify direct supply, displaced supply and any uncertainty from the actual allocation. Treat direct DC capture separately.

Apply the contrast individually to EV, positive AC converter input and controlled profiles and jointly to their combined AC demand. Integrate over actual durations. Individual effects can overlap. Use the combined effect for the group and the meter total once for billing and permissions. An active routing indicator with zero realized power has zero attributable demand. Neither a source label nor this contrast proves that a higher peak was necessary. Check the [service ceiling](ECONOMICS.md#cumulative-ev-charging-ceiling) independently of the supply mix.

## Required work and objective

### Selection order

1. Enforce the physical model, irreversible commitments, device limits, stock protections and actual permissions. A hypothetical change has its own labelled domain and no operating authority.
2. Seek all [required service](PLANNING.md#concurrent-obligations). Keep a result for each original requirement, including each deadline. Preserve achieved service when comparing partial alternatives. A service gain without loss elsewhere may prevail. Incomparable material losses require joint reconsideration and the [conflict policy](PLANNING.md#conflicts-and-pending-decisions). Never settle them by weighted shortfall, chronological accounting, priority-ordered locks, identifiers or search order.
3. For equivalent service apply [measured recovery priority](#recovery-priority-proof) within and across schedules. Keep each attained priority result while optimizing the remaining choices. Partial required EV delivery takes precedence over recovery alone.
4. For equivalent service and recovery, maximize the total retained forecast allowance in kWh. Sum passive load requests per quarter. Retain between zero and that sum in each quarter, subject to measured prefix plus planned imports plus retained energy fitting the existing applicable cap. No allowance grants extra capacity or changes a peak proof, billing, physical flows or actual stock. Check the full amount first. If infeasible, maximize feasible retention within the same higher-priority constraints and preserve it in financial allocation. Reconstruct retention from each audited quarter’s available headroom capped at the requested amount. Compare the total to nine decimal places in kWh. With no request the ordinary comparison is unchanged.
5. Only then minimize the [ordinary score](ECONOMICS.md#ordinary-selection) on comparable eligible alternatives. Include preferences in decisions where the relevant freedom exists. Evidence of their effect may come from joint LP allocation, timing or comparison of independently checked alternatives. Merely evaluating the winner is insufficient. Neither guidance nor a large coefficient replaces a constraint or proof.

Keep service locks specific to the outcome being evaluated. Prove any guarded substitution separately. A complete candidate, a useful partial result, a pending resolution and a diagnostic probe are distinct even if their numeric scores coincide.

### Work and readiness

Within a known segment, for opening EV stock `E0`, checkpoint targets `T[k]` and cumulative withdrawals strictly before each checkpoint `W[k]`, use battery-side kWh.

```text
L[0] = 0
L[k] = max(L[k-1], T[k] + W[k] - E0)
Q[k] = L[k] - L[k-1]
C[k](t) = clip(S(t) - L[k-1], 0, Q[k])
```

At original capture each positive increment is a tranche. Duplicate or lower cumulative needs add none. Preserve its work identity, original energy range, release and reference deadline through [compatible handover](PLANNING.md#logical-work-and-handover). Reconcile revisions with current obligations. A split retains its original references. Retired entitlement cannot be reissued by changing the plan ID. Record the origin of genuinely new work. Compute current physical need separately from current stock and live targets. Never subtract measured credit again from that stock or use a score reference as [charging permission](ECONOMICS.md#cumulative-ev-charging-ceiling).

For scoring, use the retained tranche coordinates. `S(t)` counts eligible cumulative battery charging from that origin, including measured credit once and forecast additions from the boundary onward. Exclude opening inventory and travel. Attribute each increment once in chronological order. Equivalently, start new delivery at zero and use residual tranche widths after measured credit. Reconcile history and remaining quantities before relying on them. Unknown history cannot create credit.

For each logical work window sum the time integrals of `C[k](t) − C[k](start)` over the remaining eligible portion of each tranche, divided individually by its original release-to-reference-deadline hours and by total original work in kWh for the window. Here `start` is the calculation boundary. End credit at the earlier of the applicable and reference deadlines. Keep the original normalization across continuations. Skip empty windows. The resulting fraction is bounded by one. Partial progress earns proportional credit. No reward accrues for optional energy or outside the known window. Integrate on actual power segments split at releases, deadlines, withdrawals and each credit onset and saturation.

**Desired completion lead.** Freeze `completion_margin_minutes` (starter 15) with the request. Measure elapsed minutes back from each retained reference deadline, never from a rolling horizon or row edge. Report the actual forecast completion margin to the applicable goal deadline separately, including when completion is unknown. A missed preference cannot change service status, quantity, permissions, peak proof or the real deadline.

A provisional way to use the setting within the same bounded readiness reward is to blend each tranche's normalized integral above with its incremental credited fraction at the desired instant. Let `H` be the original window length in minutes, `m` the configured lead and `u = reference deadline − m`. For a checkpoint in the eligible reference window use `(1−w) × integral contribution + w × (C[k](u)−C[k](start)) / total original work`, with `w = m/(H+m)`. Use preceding delivery at the checkpoint. Zero lead recovers the integral. If the desired instant precedes the original release or falls after the applicable scoring deadline, use the integral alone. Once the checkpoint has passed, retain its original weight where applicable and omit the already fixed checkpoint contribution from further gains. Never move it to the replan boundary. Split the score calculation at this instant without imposing a command or hard target. Apply the same clipped-credit safeguard to both parts.

### Partial-service readiness safeguard

A missed earlier tranche still occupies its original energy range. For an offset `a` and width `q`, the LP reward rows `0 ≤ z ≤ q` and `z ≤ S − a` are safe only where the domain already guarantees `S ≥ a` and the objective or other valid constraints give the intended credit. Otherwise even zero credit could force delivery of expired work. The delayed onset of the clipped reward is generally nonconcave. Omit an unsafe term from guidance or represent its valid regimes explicitly without excluding legal service. An exact concave LP representation requires nonincreasing marginal rewards and agreement with the clipped function throughout the represented domain. Always recompute the clipped score on executable delivery, even where guidance omitted it. Never promote a guide bound to an executable score bound without proof.

## EV event representation and audit

Select OFF or a supported phase and integer current within capability limits outside the LP. Steady requested AC kW is `phases × volts × amps / 1000`. Use the shared [protocol 4 forecast](EV.md#planning-forecast) for actual predicted delivery, including partial initial intervals, holds, pending writes, acknowledged ramp steps, stops, readiness and startups. A forecast does not confirm execution.

Within a selected order and timing regime optimize eligible request times and dispatch jointly, respecting fixed commitments and any fixed witness. Five-minute proposal windows and local timing coordinates are provisional algorithms. A request can move within its legal domain and delivery may span several windows. No arbitrary minimum duration, clock offset or rounding allowance derived from row size applies.

Within an event order, constrain routine OFF and the next same-phase force-start by the [forecast contacts](EV.md#planning-forecast). Evaluate alternative orders at material boundaries. Screen immediate draw through forecast stop response with the measured or jointly solved prefix and the protected load for each affected quarter. Keep this alternative separate from nominal service, cost and stock. Include remaining carry-in, manual authority, connection and grant boundaries, and reject missing horizon coverage. Rebuild and check the exposure on decoded commands. Suppress new starts without any delivery. These guards do not restrict a covering relaxation.

### Native and executable timing

1. **Native solution.** Audit native durations, request domains, affine event guards, individual energy columns, directions, rates, stock, service, permissions and objective on the LP clock. For positive duration recover power by dividing native energy by native hours. Check against the forecast. Distinguish a valid closed LP boundary from an executable instruction. A failed native check cannot be repaired by silently projecting the candidate.
2. **Executable chronology.** Independently replay decoded commands and hardware state. A due acknowledgement and a new write at the same instant retain their distinct meanings. Check legal order, request bounds, hardware state across each contact and the full waveform. The last applicable target owns the next positive span. Remove genuinely empty subdivisions structurally. An absent span may retain a point event, never electrical energy or an unexplained stock change. A positive native period that disappears cannot simply be deleted.
3. **Unchanged physical regime.** For corresponding positive periods preserve signed grid, converter and battery power. Integrate over executable durations using authoritative replay EV power. From measured opening stocks rebuild losses, checkpoints, quarter totals, peaks, service, permissions and objective. Verify both clocks and their energy, quarter and objective discrepancies independently. Never divide native energy by rounded hours or weaken checks near zero.
4. **Attained equalities.** If a collision changes chronology or the attained waveform needs redispatch, preserve the rejected evidence. Establish the attained hardware state and exact contacts first. Fix contacts with fixed anchors, tie related movable events, omit absent periods and retain unrelated request domains, order, guards and commitments. Allow at most one joint correction solve for remaining times and full dispatch under the same authority. Reapply both audits, including relevant priority checks, with no further correction. A fixed witness must retain its waveform. If verification fails or the clock is unrepresentable, keep a valid incumbent or leave the attempt unresolved.
5. **Proof scope.** Report native objective, bound and gap for the original regime separately from the executable outcome and any bound for the attained regime and selected directions. Keep each bound within its proven domain. Retain the relevant rejected-period evidence including event identities, native and decoded times, affine boundaries, request bounds, duration, individual energies and solver residuals. Where a collective certificate requires agreement with a relaxation, require both native and executable gaps within the applicable tolerance for that witness. After correction, confirm the authorization proof applies to the attained witness and its actual envelope. A physically verified correction cannot inherit an inapplicable collective certificate. If the necessary proof is unavailable, the additional authority remains unresolved. Do not run another correction solve.

### Canonical results and seed hints

Requirement: ARCH-038

Keep the native vector immutable. Audit it and any canonical form separately against every effective row and column bound at the declared solver tolerance, including attained directions, quarter prefixes and valid grants. Check legal external choices separately. Record changed columns, residuals and context. Reject an invalid native vector. Canonicalization must preserve the physical decisions and permissions. If it fails, keep the matrix-checked native vector for independent verification. Neither representation bypasses the [timing audit](#native-and-executable-timing).

Initialize another solve only with unchanged native values of matching meaning on the same frozen inputs. Match resource, physical interval, quarter and prefix, grant, work tranche and objective context as applicable. For commands match interval, phase and current to the same decision. Omit ambiguous or graph-local columns. Basis reuse requires structural compatibility. A hint confers neither a restriction nor feasibility. Retain a verified eligible seed independently of the solver. An [uncapped manual seed](EV.md#joint-manual-completion) remains evidence only.

## Search and outcomes

Use the same frozen request and full seven-day joint LP contract for ordinary and elevated authority, including concurrent manual, reserve, EV and appliance obligations. Collective certification establishes permission evidence. It does not select a different household model. Preserve stated changes and gates for [manual completion and advisory](EV.md#joint-manual-completion) and for review alternatives.

### Joint search contract

- Represent discrete choices outside the continuous LP. Identify each trial's appliance starts, EV commands, timing order and contacts, converter, battery and meter directions, recovery crossings, applicable limits and other branch assumptions. Distinguish unavoidable commitments, proved restrictions and temporary search choices. Restore the parent domain, rows, bounds, objective and locks before testing a sibling, or rebuild it. Never leak a trial restriction into the request or a covering proof.
- For each executable proposal reopen the joint PV, grid, converter, ESS and EV allocation across the horizon. Optimize remaining legal timing and dispatch together. A direction relaxation may guide selection. For a chosen direction prohibit the opposing flow, preserving a legal zero where allowed. Check converter and battery choices separately even when DC production coexists with AC flow. Require exact physical directions in the witness. Changing a start, waveform, direction or attained timing requires checking all affected service, reserve, authorization and score evidence afresh. Do not repair feasibility by freezing earlier ESS dispatch or discarding energy.
- Seek and retain the first independently verified eligible candidate before optional improvements. Keep it outside mutable solver state. Replace it only with a fully checked preferable candidate for the same decision under the [selection order](#selection-order). Compare only under matching effective assumptions and authority. Preserve distinct alternatives and authority witnesses. An economic attempt that fails to serve the request does not eliminate the required-service assessment.
- Share the [request deadline](PLANNING.md#requests-and-prior-authority). Leave time to return the incumbent, finish validation and obtain admission. A failed trial, rejected hint, optional cutoff or unresolved gap cannot erase a checked result. A local solver limit can return a useful checked candidate. A cancelled, late or superseded request cannot activate it. Respect tighter route limits. No global optimum is required.

### Provisional search sequence

When uncertainty ends before the first EV deadline, also try a steady start at
the end of the last reserved quarter before exploring dense forecast edges.
Keep original release opportunities, obligations, timing checks and budgets.

The following stages describe a starting algorithm. Equivalent searches must meet the same verification, preference and proof obligations. Stage names, candidate windows, heuristic weights, direction search and budget splits carry no functional authority.

1. **LP0 and LP1 guidance.** Use finance and forecast preferences for ON or OFF based on PV, tariffs, availability and required work. From LP0 derive soft operating ranges and phase preferences for LP1. Smooth adjacent ON-preferred intervals within a run. Keep genuine edges. Continuous trickle or a value between supported ranges is guidance only.
2. **Physical proposals.** Compare legal OFF, supported phase and adjacent whole-current choices using cumulative signed battery-charge error, actual entered state and threatened checkpoints. Exclude initial stock and withdrawals from delivered charge. Generate eligible appliance placements and replay the shared charger forecast through holds, starts, phase work and ramps.
3. **Feasibility and LP2.** During bounded, noncycling proposal generation, shorten suitable charging for a first capacity excess or extend it before a threatened departure. Reconsider commands and placements where needed. Replay the entire changed chronology. Stock feasibility alone is insufficient. Evaluate the selected regime by variable-duration joint LP and the independent audit. A failed LP2 trial leaves the bounded search free to restore a parent domain, reconsider placements, commands or directions and evaluate another physical proposal. Reopen joint allocation for each. Never compensate procedurally with ESS commands or cycle through downstream energy repairs. Allow [one attained-regime correction](#native-and-executable-timing) for the affected evaluation. Relabelling the same failed correction cannot renew that allowance.
4. **Optional block comparison.** Identify contiguous constant LP1-power blocks using numerical tolerance only. Respect actual profile changes, phase, availability, interruptions, departures and protected boundaries. For a compatible same-phase bracket compare the incumbent with lower-then-higher and higher-then-lower current. Target the energy delivered **inside that block by the currently retained feasible schedule**. Refresh the target before each block. Evaluate actual switch times and effects beyond the block, including ramps, by full replay and joint LP. Rank by executable outcomes. A smoother sequence or smaller tracking error alone cannot displace the incumbent.
5. **EV interruptions.** After securing service, use the [replayed interruption count](ECONOMICS.md#behavior-required) to explore continuous alternatives for required, optional and mixed delivery. Include an active opening and charging through the horizon end. Keep commitments, availability and stock knowledge intact. Fit the retained battery delivery through every departure and the horizon end with the shared charger forecast. Recheck all intervening targets. Never sacrifice achieved partial service to improve continuity.
6. **Placement and proof.** Compare price and solar opportunities, appliance boundaries or eligible alternative starts, entered work, recovery and the end of shared support. Reopen joint dispatch and repeat the independent checks. Preserve the manual refinement limit. Under existing permissions check actual expiry. For a new conditional witness rebuild the proof for changed orders and require the same decision scope. Keep review-only evidence separate from executable alternatives. The current search tries up to three additional joint evaluations per request, charging two against that allowance for a new collective certificate. These search limits and the local three-hour grouping window impose no minimum run or maximum pause.
7. **After certification.** Variant A provisionally keeps the [collective witness](#collective-witness) commands, waveform, starts and timing while reopening electrical dispatch under the certified caps. No new LP0 or LP1 sequence is required. Recheck service, measured recovery priority and the applicability of the proof and grants under the resulting allocation. Preserve the witness separately even if it is review-only. B–D remain research capabilities.

**Bounded export comparison.** Retain the first verified schedule and preserve primary and continuity search order. For an eligible ordinary constant opening with no active or pending start, conditional authority or appliance placement, reserve at most one measured trial duration. Rank eligible extensions of later charging into lower-priced exports by gross transferable energy before clipping. Limit the shift by actual export, available time, separation, capacity, required checkpoints and earned surplus at configured completion margins. A checkpoint already behind permits no transfer across it. Use whole phase × ampere × microsecond quantities representable at both powers. Recompute from the current winner if it changed and try at most one alternative before the existing cutoff. Apply the full joint checks and unchanged score.

**Conditional timing proposal.** For the first eligible mobile peak guide with a repeated adjacent-current tail and projected deficit above 10⁻¹⁰ and at most 10⁻⁹ kWh, try extending up to three distinct earlier stops by one microsecond each within their windows. Replace the tail with a single switch, flooring required-only amp-time above the low current. Reject excess quantity or capacity, and recheck all trips and withdrawals. This proposal requires fresh peak and fixed excess solves, dual verification, executable replay, independent inspection and a new ledger. The thresholds select proposals only. Preserve the original route on a miss while time remains and keep independent partial service separate from any review.

### Independent checks and proof domains

Audit the candidate against the effective inputs and reconcile it to the original request. Independently reconstruct command chronology and attained power, flows, directions, instantaneous limits, stock transitions, withdrawals, complete appliance profiles, service and manual quantities, reserve trajectory and priority evidence, quarter overlaps, permissions, certificates, bill and each score component. Check required evidence for completeness and consistency. Solver status, derived indicators and the candidate's own totals cannot substitute for reconstruction. Reject unsupported claims. Keep native, executable, permission and admission results separate.

| Evidence | Permitted inference |
|---|---|
| Covering relaxation | Establish that every eligible trajectory maps into the domain. For minimization a valid lower bound also requires a matching or provably optimistic objective. Reverse the bound direction for maximization. Feasible relaxed flows need not be executable. |
| Restricted optimum or bound | Applies only to its stated restrictions. A relaxation inside a fixed sequence can bound that sequence. A penalty guide or a different service lock changes the comparison. |
| Verified witness | Establishes attainability in its verified scope and an upper bound for matching minimization. A witness under increased authority alone cannot prove necessity. |
| Necessity or incompatibility | Require a valid contradiction or separating bound covering the relevant alternatives under the tested limits. Check tolerance, objective sense and scope. A conditional excess certificate answers a different question. |
| Interrupted, rejected or incomplete search | Apply [service outcomes](PLANNING.md#service-and-proof-outcomes). Retain verified results and their scope. Unsupported broader claims remain unresolved. |

Report objective, units, direction, assumptions, restrictions, native residuals, numerical tolerances and applicable bounds. Quote a gap only between comparable values with a justified domain relationship. Separate native and attained-regime bounds. A financial-only lower bound cannot certify a preference-adjusted result without accounting for all adjustments. After timing correction recheck the [collective proof](#collective-witness) against the attained chronology. Withhold unsupported uplift even when the corrected physical audit passes.

### Candidate evidence

Keep replayable evidence for accepted schedules, user-facing alternatives, authority witnesses and selected partial service. Include frozen inputs and effective differences, revisions, commitments, restrictions, commands and attained dispatch, per-requirement results, proof domains and bounds, caps and certificate identity, priority evidence, native and independent checks, score components, decisive comparison, timing and disposition. Preserve the best checked incumbent while searching. Retention gives no authority to operate.

If nothing qualifies, preserve the most informative failure evidence and a promising failed candidate when identifiable. Do not manufacture a ranking or candidate. Aggregate routine trial counts, rejection causes and errors. Keep relevant [rejected timing details](#native-and-executable-timing). Exhaustive trial logs are optional. Preserve [decision history and archive acknowledgement](PERSISTENCE.md#decision-evidence-and-activation) for actual admission attempts.

### Service proof scope

State the obligation set, effective bounds, admissible controls, horizon and assumptions of each proof. A contradiction in an optimistic bound covering all eligible schedules can prove incompatibility. Examples include an earliest legal mean finish after the deadline, or maximum possible delivery below the target even with all available supply. A forced start can establish unavoidable load. For a flexible job cover every eligible start or use a valid bound for their union. Cover interruptible charging, alternative appliance placements, joint storage and generation, and off-grid timing wherever permitted.

Distinguish a feasible witness from necessity evidence. Failure in a selected sequence, placement, direction or time regime excludes at most that regime. A failed manual refinement, reserve proof, verification error, timeout or exhausted search cannot license an alternative or prove that a pause, sacrifice or higher cap is necessary. A feasible relaxation alone cannot qualify for execution.

### Recovery priority proof

For an active [measured recovery](ESS.md#reserve-recovery-and-refill), first protect the service outcome under comparison, including verified partial delivery. Keep physical and authorization constraints throughout. Do not impose full targets in a partial-service regime. For each selected physical schedule:

1. Maximize eligible PV restoration through the original cutoff, capped by the outstanding battery-side deficit. Split at the cutoff and at restoration. For positive battery gain in a segment, subtract the [AC converter import effect](#meter-effects) times charge efficiency and duration to find the portion available from PV. Credit at most the actual increase in recovery and never less than zero. This includes eligible direct DC charging. Attribute the remaining refill to grid. Do not count ordinary stock above restoration or a later redraw as another recovery.
2. Preserve that PV result and maximize cumulative restoration at successive recovery checkpoints, earliest first, through completion or horizon end. Include every opportunity to change the decision, rate, supply or authorized capacity in the represented schedule. Freeze attained priority values, leaving unrelated allocation free. Keep remaining deficit explicit when blocked.
3. Record the checkpoints, feasible trajectory, priority bounds, attainment and assumptions. Independently recompute PV, grid, deficit and prefix values. A legal trajectory alone does not establish priority. A shortcut needs a matching attainable upper bound. Re-establish affected evidence after timing changes or retain another verified candidate.

Compare EV and appliance alternatives with equivalent service on a common elapsed timeline using the cutoff PV credit then the recovery prefixes before ordinary economics. Include relevant boundaries from both schedules. A coarse comparison cannot prove priority over omitted opportunities. Search may be bounded. Require demonstrated priority within the selected schedule without claiming global earliest recovery.

### Collective witness

For [collective certification](ECONOMICS.md#collective-certification) distinguish the unrestricted necessity test from the following conditional calculation. With the verified required EV path, appliance starts and fixed commitments, hold the attained peak increase and absolute monthly peaks as upper limits. Reoptimize all electrical dispatch. For existing quarter limits `B[q]` and total import `I[q]` in kWh, minimize `sum(max(0, I[q] − B[q]))` over the covered quarters. Exclude cash, terminal value, optional consumption and preference rewards. ESS precharging may move between equivalent opportunities. No individual charge needs a separate indispensability proof.

Require a verified executable witness with exact directions whose native and replayed excess agree with the corresponding relaxation lower bound within the applicable tolerances. Agreement establishes minimum total excess for that schedule and ceilings. A gap outside tolerance leaves certification unresolved. The certificate establishes neither a unique allocation nor a globally minimal physical peak. Preserve the witness and the quarter vector through economic work. Variant A, retaining its waveform and reopening dispatch, is provisional. Any alternative must pass the same service, recovery, timing and authorization checks. Do not transfer a bound to a different proof domain.

Use the [original readiness clock](#work-and-readiness) for economic comparison only. A desired lead cannot justify uplift.
