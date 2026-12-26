# Economics

**Approved V6 target · [F6 closed 15 December 2026](../research/V6_PACKAGE_4.md).** The published [V5 contracts](https://github.com/Nxt-1/EnergyManager/tree/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications) remain in force. Implementation and verification are pending.

This document owns comparison, permissions and the financial meaning of planned energy. Read [Optimization model](OPTIMIZATION_MODEL.md) for constraint encoding, [Inputs](INPUTS.md) for metering and [Live control](LIVE_CONTROL.md) for enforcement.

## Financial comparison

Compare alternatives on the same frozen context and feasible service. The predicted cash bill is imported energy at the applicable tariff minus export income plus incremental capacity charges. The stock-adjusted comparison adds the useful value of initial EV and ESS stock and subtracts the useful value of terminal stock. Use the existing explicit stock values representing future grid purchases avoided after losses. Unknown post-travel EV stock carries no invented credit. Retain the financial comparison, predicted cash and preference terms separately. None is measured savings. Charging from direct PV may still cost foregone export income.

Apply losses at the source/physical boundaries in the model. Respect the known or provided tariff intervals. Changes to contract selection, prices or dynamic pricing policy are deferred under [ARCH-016](../BACKLOG.md#arch-016--dynamic-tariff-comparison).

Integrate forecast import and export at their own signed rates over actual future overlaps. Negative prices retain their sign. For each installation-local month let `B` be the [established baseline](#existing-quarter-limits) in kW and `P` the greatest covered quarter demand including any measured prefix. Apply the applicable capacity rate to `max(0, P − B)` once per month. Do not rebill elapsed energy, charge for unused permission or count forecast peak costs again in stock valuation. Preserve the frozen rates, stock values, quantities, units and separate components for independent reconstruction.

## Informational import estimate

[Market](FRONTEND.md#market) uses the current editable preset for every delivery date, including historical dates. Keep earlier saves with their timestamps and reject stale edits. No automatic expiry or SMR3 prerequisite. The estimate has no authority over live rates, exports, planning, forecasts or control. Full contract comparison remains deferred under [ARCH-016](../BACKLOG.md#arch-016--dynamic-tariff-comparison).

The December 2026 Energie.be Elektriciteit dynamisch online preset for Fluvius Antwerpen uses wholesale `p` in c€/kWh (archived EUR/MWh divided by 10). Apply 6% VAT only to the supplier term. The remaining variable charges already include VAT.

`(1.02 × p + 0.49) × 1.06 + 1.17 GSC + 0.39 WKK + 4.4732 excise + 0 energy contribution + 5.35 network = 1.0812 × p + 11.9026`

Show the €15/year supplier fee, €18.92/year data management and €52.37/kW/year capacity rate separately. Exclude them from the chart, daily metrics and period ranking.

## Peak authority

Use the genuine incurred monthly peak and the configured billing floor (starter 2.5 kW) as the sunk-cost baseline. Reset the billing period in installation local time. A projected peak remains forecast evidence until it is actually recorded. Quarter demand comes from imported energy divided by the fixed quarter duration. Instantaneous connection/device limits are separate. At publication and execution retain the measured current-quarter prefix.

Establish authority before comparing economic use. The configured automatic ceiling (4,000 W starter, 3,500 W in installation discussions) sets an upper limit on eligible automatic increases. It supplies no discretionary budget.

### Existing quarter limits

Use total imported kWh, including the measured prefix once. For each local quarter compute the following limits, subject throughout to the physical connection and instantaneous limits.

- **Established monthly baseline** is the greater of the applicable billing floor and actual recorded peak for that month. Convert kW to quarter kWh by multiplying by 0.25. Neither a projected rise nor a previous month's high enters the next month.
- **Passive exception** covers the prefix plus remaining passive household imports. Integrate the positive part of background demand less available AC PV and deliverable converted DC PV on each segment, respecting conversion limits. Derive this before adding controlled work. A managed cycle, including its irreversible remainder, cannot manufacture passive headroom. The exception stays local to the quarter.
- **Existing cap** starts at the greater of those two values. Include still-valid certified permissions only within their matching quarters and scope. Preserve the prefix even when it consumes all remaining capacity. Never add overlapping allowances.
- **Automatic comparison limit** is the greater of that existing cap and the configured automatic ceiling expressed in quarter kWh, clipped to the connection. Test this limit for necessity. Only the certified part of an increase may actually be used.

### Collective certification

1. Seek required service under existing caps, including a required-only assessment if an economic attempt misses. Remove optional work and ordinary preference trade-offs from the necessity test. Preserve physical limits, unavoidable prefixes, mandatory checkpoints, remaining quantities, valid manual scope and complete appliance profiles. Allow all applicable timing, placement and joint electrical choices in the proof domain. No uplift for earlier charging, optional consumption, reserve recovery, arbitrage or a preferred schedule.
2. Establish that additional authority is necessary with a [covering proof](OPTIMIZATION_MODEL.md#service-proof-scope). Record the continuous lower bound on required peak increase and a replayed physical upper bound for the same scope. An infeasible covering relaxation at existing caps or a valid strictly positive lower bound can establish need. An infeasible connection-wide relaxation rules out solving that requirement by a higher cap. A nonzero gap between sound lower and upper peak bounds need not prevent certification if necessity is established. Inconsistent bounds or missing necessity evidence leave authority unresolved. Do not equate an attainable peak with the globally necessary peak.
3. Obtain a physically verified required-service witness. For a required-only EV witness count unavoidable committed energy once, then allow at most the largest positive remaining cumulative deficit at a known checkpoint after crediting only commitments delivered by that checkpoint. Check every deadline and withdrawal. Hold the witnessed physical schedule, attained uplift and absolute monthly peak ceilings for the [collective proof](OPTIMIZATION_MODEL.md#collective-witness). Keep electrical allocation joint. Neither an optional final plan nor an isolated ESS action establishes need.
4. For each quarter take the greater of its existing cap and **certified witness import**, limited by the physical connection. No uplift transfers to another quarter. Preserve the verified witness during economic comparison. Require the final schedule to retain the supported service and satisfy every cap, including the prefix. Other loads may share the resulting capacity only while its justification remains valid. Check the planned completion times as well as actual progress. Do not rely on residual conditional authority after earlier completion. Economic reallocation cannot enlarge, prolong or replace the justification.
5. For automatic operation intersect the certified caps with the automatic comparison limits and verify the actual candidate under that intersection. An unused hypothetical excess grants nothing. For any proposed increase beyond those limits also prove the supported service cannot be met under the automatic limits and verify that the stated extension remedies the identified shortfall. Retain the verified lower-authority alternative where available and state any unresolved or unserved work. Without that proof the excess is unresolved. With it the proposal is **review only** until valid consent and fresh admission. Even a verified witness cannot bypass [live headroom checks](LIVE_CONTROL.md#quarter-hour-protection).

### Consent and certificate lifecycle

Record the frozen evidence and effective changes, supporting work identities, revisions, deadlines, remaining service and quantities, exact quarter ledger, prefix, baseline, validity window, bounds, witness, certificate, decision and applicable limits. Distinguish the proof, user consent, admitted plan and measured outcome. Present [verified alternatives](PLANNING.md#conflicts-and-pending-decisions) with the actual change, consequence and remaining limitations. An explicit grant must match the proposal, scope and revision and remain within the physical connection. Intersect the live consent limit with the certified quarter caps. A smaller approved limit requires verification under that limit. A larger response cannot expand the certificate.

Identify the operator's question by revision, supporting work, affected quarter limits, ceiling and expiry. Deduplicate identical notices across recalculations. Accept answers only for the current verified proposal ID and limit. Replan on response and require fresh proof and admission before any increase.

Group approval interactions where possible while keeping independently supported scopes independently selectable and revocable. Use a joint scope when the need is genuinely collective. Show that dependency. A partial selection cannot activate an inseparable proof. For overlapping approvals, use at most the greatest independently applicable cap per quarter, including any valid joint grant. Check combined service against that envelope. If insufficient, require separate evidence for the joint need. Never sum increments, duplicate the prefix or silently transfer a grant.

At planning, admission and use check remaining applicable work, revision, cancellation, expiry, consent and proof validity. Remove invalidated conditional authority immediately upon fulfilment, cancellation, expiry or invalidating revision. A partly served task retains only justified residual scope. Rebuild the envelope for changed requirements or a new measured peak. Check affected evidence against the effective inputs on each replan. Recertify residual work where the previous proof no longer applies. An ordinary forecast update alone follows the [existing refresh rules](PLANNING.md#requests-and-prior-authority). If a member of an inseparable supporting set drops out, withhold the dependent increment until the remaining work has its own applicable proof and consent. Never subtract already metered energy when authority expires. Preserve independent valid grants. Obtain fresh explicit consent for any extension beyond the valid decision. Replanning cannot renew quantities or extend expiry.

If support ends inside a quarter, stop sharing the expired increment at that instant. Recompute the applicable total quarter cap from the remaining independent grounds, including the actual monthly baseline. At most `max(0, cap − imported prefix)` kWh remains for **all** subsequent import together, subject to physical limits and protection of remaining work. Preserve the prefix even if it exceeds the new limit. No retrospective reassignment or credit arises. A projected quarter total cannot establish a measured monthly peak.

While pending or refused, retain [independently permissible work](PLANNING.md#conflicts-and-pending-decisions). A refused increase leaves valid lower permissions intact. Do not repeat a refused proposal on unchanged evidence. A measured monthly increase remains available independently after any conditional scope ends. Never change the configured automatic ceiling through an approval. Keep deduplicated notices for applicable accepted deliberate peak strategies separate from pending proposals and [measured peaks](#measured-monthly-peak-notices).

## Measured monthly peak notices

Monitor the mapped P1 monthly-peak reading independently of planning, control authority and unrelated input failures. Alert in configured operation when the meter first reports a new billable 15-minute monthly import peak in an episode, including a rise caused entirely by household demand. Use the prior measured high for that installation-local billing month or the configured billing floor, whichever is higher. The first valid reading without a persisted baseline initializes it silently. With saved state, detect a rise reported after downtime. On month rollover compare against the new month's floor. Invalid or repeated/out-of-order readings and transient decreases cannot create a new rise or lower the same-month high.

Notify on the first rise, then suppress further rises less than 15 minutes after the preceding billable rise. Each such rise advances the last-increase time. After at least 15 minutes without a rise, a new billable rise starts a new episode. Closing an episode sends no summary. Persist the observed month, high, last rise and pending notice so episode suppression and delivery deduplication survive restart. Retry failed delivery through the existing notification channel. A notice describes the observed rise, independent of advance approval and planned peak protection. Demo creates no measured installation notices. The [graph](FRONTEND.md#graph-history-and-quarter-peaks) displays the raw recorded series rather than the alert baseline.

## Source eligibility and routes

Use the same joint [physical allocation](OPTIMIZATION_MODEL.md#continuous-balances-and-discrete-controls) for every planning context. Permit grid charging of the ESS, ESS support for EV or household use and stored export within operating, device and peak permissions. Use one physical inventory. Keep direct and induced meter effects visible without requiring historical source tracing. No rolling purchase comparator, fixed cash allowance, same-phase proof, minimum-grid certificate or generic discretionary duration gate applies. Preserve actual device, manual dose, service and authorization guards. Use the normal PV forecast throughout.

### Cumulative EV charging ceiling

The configured normal EV ceiling (80% starter) limits purely optional charging from **every** source. For each known service segment use battery-side kWh. Let `E0` be opening stock, `T[k]` each applicable known target and `W[k]` known withdrawals strictly before its checkpoint. Let `W(t)` include withdrawals already applied at the instant being evaluated.

```text
L = max(0, max_k(T[k] + W[k] - E0))
stock_ceiling(t) = min(capacity, max(normal_ceiling, E0 + L - W(t)))
```

With no known target use zero for L. Check both sides of withdrawals and enforce any tighter manual quantity, stock and scope limits. Existing excess may persist without creating replenishment rights. Never count the same measured progress in both opening stock and future delivery.

For each new increment above normal identify a still-applicable target at or after delivery whose cumulative deficit covers cumulative battery delivery through the increment. Retain target, deadline, prior withdrawals, delivery and residual need. Split at the normal crossing where necessary. An expired target, a duplicate, an unknown return or a speculative successor cannot authorize extra charging. A later known goal may justify early solar capture even when later charging is feasible. Compare available choices using joint economics, readiness and battery care. This ceiling neither forces early charging nor establishes a need for additional peak authority.

## Ordinary selection

Apply the [selection order](OPTIMIZATION_MODEL.md#selection-order) before comparing scores. Minimize stock-adjusted financial cost plus continuity, battery-care and quarter-pressure costs, less readiness and the slight EV allocation preference. These signed EUR-equivalent terms express trade-offs. Keep predicted cash, stock adjustment and each physical metric and contribution visible separately. Record the calibration and distinguish LP guide values from the recomputed executable score. Compare across the same elapsed-time domain and applicable context without display rounding. Reconstruct each schedule on its own physical chronology. Use exact overlaps or the union of relevant event times for shared comparisons such as recovery prefixes. Equivalent subdivisions preserve the score. Different row counts are permissible under [F6 D1](PLANNING.md#time-representations).

### Behavior required

- **Readiness.** Favor earlier [required progress](OPTIMIZATION_MODEL.md#work-and-readiness), including partial progress. Apply the desired lead to the original readiness clock within this reward. Allow later delivery for better PV, financial, headroom or care outcomes. No optional reward for readiness, invented earlier deadline or raised target.
- **Continuity.** Discourage genuine extra interruptions, unnecessary phase and current changes, oscillation and brief unjustified high-power bursts. Carry entered work and actual state through replans. Count a restart after a real wait following earlier work in the same known availability episode. Confirmed phase preparation remains active. A same-phase change can contribute to variation without counting as an interruption. Neither an accounting cut nor a change of work label breaks a run. Reset at absence or unknown continuity. Do not penalize the first necessary start or final stop. Permit sustained high power, worthwhile pauses and changes. Only hardware timing limits bind.
- **Battery care.** Discourage unnecessary time at high known EV stock. Discount exposure attributable to genuine required targets. Preserve opportunities to reach full charge early for service, readiness, solar capture or a worthwhile tariff. No added stock or timing restriction. The [normal ceiling](#cumulative-ev-charging-ceiling) remains a separate permission.
- **Optional allocation.** Slightly prefer EV charging when overall benefits are nearly equal. Keep both stores jointly available. Compare losses, future driving, avoided imports, remaining ESS flexibility and peak support, PV utilization and curtailment, prices, export compensation, inventory value and EV care. A stronger household benefit can favor ESS charging.
- **Quarter pressure.** Weakly favor remaining headroom with increasing marginal cost near the applicable authorized quarter cap. Permit full use for service or sufficient economic benefit. Never withhold a margin, raise a limit or use this preference to prove need.

### Provisional formulation and calibration

The following starting values come from the balanced [F5 comparison](../research/V6_PLANNER_RESEARCH.md). Behavior governs acceptance. Coefficients, knees, quadrature and shaping functions are revisable. No cash allowance, same-phase proof, minimum-grid test, duration threshold or interruption quota applies.

| Component | Initial executable comparison |
|---|---|
| Readiness | Subtract €0.012 times the normalized fraction per logical window. |
| Continuity | Add €0.012 per additional interruption, €0.006 per phase change and €0.00035 per ampere of absolute change between active requests within the episode. Add €0.001/kW of excess variation and burst magnitude. |
| Care | Add €0.25 per equivalent optional full day, with required exposure weighted by 0.5. |
| Optional allocation | Subtract €0.0001 per additional battery-side EV kWh for comparable service. A common required quantity contributes only a constant. |
| Headroom | Add €0.012/kWh times the incremental weighted pressure below. |

Coalesce identical delivered power across artificial cuts. Within a complete episode, excess variation is total absolute kW change including zero endpoints less twice maximum power. For a local high plateau use its excess above both neighbors and the minimum active single-phase power, floored at zero, divided by `1 + 12h` for duration `h` in hours. Sum these burst contributions. Use real entered state for continuations. A boundary alone creates no change.

For known stock fraction `s` use `g(s) = (max(0,s−0.80) + 3 max(0,s−0.95)) / 0.35`. Derive the required fraction `r` backwards from applicable reachable targets within known stock, without carrying the discount across a withdrawal. Integrate `g(s) − 0.5 g(min(s,r))` in elapsed days. Split at actual delivery changes, withdrawals, discount and curve crossings. A fixed-cell LP approximation must yield to the event calculation for comparison.

For total quarter import `I`, measured prefix `p` and applicable cap `K`, all in kWh, sum `w × (max(0,I−aK) − max(0,p−aK))` over `(a,w) = (0.60,0.12), (0.85,0.33), (0.95,0.55)`. Use each quarter once. This convex expression charges only prospective pressure, including when a knee was already crossed. Enforce the cap separately.

Forecast errors and empirical risk can support a later policy review. [ARCH-001](../BACKLOG.md#arch-001--forecast-quality-and-horizon), [ARCH-033](../BACKLOG.md#arch-033--deadline-risk-and-paid-readiness) and [ARCH-034](../BACKLOG.md#arch-034--battery-wear-model) track unresolved extensions.
