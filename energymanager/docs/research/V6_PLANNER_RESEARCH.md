# EnergyManager V6 — planner research record

**Status · 16 December 2026.** F5 research closed on 14 December. F6 closed with explicit approval of [all four packages and the integrated target](V6_PACKAGE_4.md), [F6 D1–D5](V6_SPECIFICATION_WORK_PLAN.md#f6-decision-register) and the provisional lead-time blend. No further research requested. Historical experiments remain scoped to their original evidence. [F7 closed](V6_F7_CASES.md#final-f7-assessment) with all 20 cases accepted in representative offline scope. Published 5.0.12 remains in force. [F8](V6_F8_WORK_PLAN.md) is approved for release preparation and synthetic rehearsal only.
**Research record date** 14 December 2026. Closure updated 15 December 2026.
**Purpose:** Persistent reference for Codex and future architecture discussions. Preserve the experiments, decisions and reasons for them so discarded approaches are not rediscovered and the implementation does not lose the intended architecture.

This is a research record, not a replacement for the production specifications or an authorization to change policy. The experiments use an isolated compact LP model, predominantly against a pinned EnergyManager 5.0.7 checkout. Some production requirements were intentionally omitted. A checked compact-model candidate is not yet a production-admissible plan.

## 1. Decisions to carry into V6

- **Abandon MILP as the planning search strategy.** Repeated full and compact MILP experiments were not sufficiently reliable within the available planning budget. Do not return to MILP merely to encode another discrete choice.
- Maintain one joint, seven-day household optimization. EV, ESS, AC/DC PV, grid and supported appliances interact economically and physically. Every candidate must reopen the continuous resource allocations over the full horizon. Do not freeze ESS dispatch or compensate for EV changes with a procedural ESS algorithm.
- Use compact continuous LPs for the household allocation problem, with discrete decisions introduced externally through reversible restrictions and evaluated using joint LP reoptimization. Earlier decisions may be reconsidered. Do not require exhaustive search or global optimality before retaining a usable plan.
- Separate the time horizon, planning refresh cadence and optimization interval length. Keep exact elapsed durations, partial intervals, billing quarters and material event boundaries. Refine the timeline where needed, rather than forcing everything to the finest resolution. The [approved time contract](../specifications/PLANNING.md#time-representations) resolves interval policy.
- Use the existing shared EV execution forecast. Do not invent a second model of charger timing. A planned command is not measured delivery.
- Obtain and retain a verified feasible candidate early. Spend the remaining calculation budget on optional improvements. No unverified or infeasible schedule may be admitted for execution.
- After collective certification, retain the verified required-service witness. Variant A is the provisional elevated-authority economic baseline. It fixes the witness request times and waveform while reopening joint electrical dispatch. B–D remain research comparisons.
- Keep hard physical, service and authorization constraints distinct from economic preferences. Preferences do not grant permission. A failed restricted search or a timeout is not proof of unrestricted infeasibility.
- Preserve the demonstrated mechanisms and their limits. F6 specifies general behavior and acceptance. Further empirical calibration belongs to later operational evaluation.

## 2. Selected planning sequence (end of F4)

```mermaid
flowchart TD
  I[Frozen inputs and variable-duration timeline] --> L0[LP0: financial objective and forecast-derived preferences]
  L0 --> P[Derive ON/OFF, phase and smoothing preferences]
  P --> L1[LP1: joint continuous optimization]
  L1 --> D[Energy-aware discrete EV commands: strategy B]
  D --> F[Shared physical execution forecast and exact time boundaries]
  F --> R[Deterministic stock feasibility recovery]
  R -->|Insufficient| C[Strategy C: bounded command reconsideration]
  R -->|EV checks pass| L2[Joint LP reoptimization and candidate validation]
  C --> L2
  L2 -->|Verified| K[Retain feasible candidate]
  K --> B[Constant-LP1-power blocks: compare both current orderings]
  B --> J[Physical forecast, feasibility checks and joint LP evaluation]
  J -->|Accept verified improvement| K
  J -->|Reject or budget exhausted| O[Keep best verified candidate]
  K -->|No further useful work| O
  O --> V[Final validation and later production admission]
```

This diagram describes the demonstrated EV-oriented research flow, not a fixed sequence for all future resources. F5 may add restrictions, candidate decisions or priority stages where production requirements demand them. An infeasible joint LP evaluation also needs recovery/reconsideration or an unresolved outcome; the diagram is not an exhaustive error-state machine.

### LP0 and LP1: shape the continuous solution before discretization

LP0 uses the financial objective and forecast-derived ON/OFF preferences (experiment A2: PV, tariffs, availability and required energy/deadlines). It is not a discrete charging schedule. LP1 uses LP0-derived preferences for active/idle ranges and phases, and smooths power within LP0-preferred active runs. These are soft LP costs, not hard commitment to LP0's decisions.

Retained provisional calibration:

| Setting | Selected value |
|---|---|
| LP0 forecast preference | A2 |
| LP1 operating-range preference | Solution-derived B, 5 A threshold |
| Range penalty | €0.05/kWh |
| Smoothing | B: consecutive LP0 ON-preferred edges only |
| Smoothing weight | €0.01/kW of absolute power change |
| Phase preference | C1: individual intervals |
| Phase threshold | 3.91 kW at the benchmark configuration |
| Phase penalty | €0.05/kWh |

These values are experimental starting points, not permanent new production settings. Derive actual supported power ranges from the device configuration; do not assume all installations have 230 V or the tested current range.

The reason for preferences is mathematical: the feasible set of a continuous LP is convex. A single continuous variable cannot represent OFF or a disconnected legal charging range exactly, nor can a convex penalty have its minimum across the entire legal range and at OFF while penalizing the intervening gap. For a fixed OFF preference, penalize positive charging. For a fixed ON preference, penalize the deficit below minimum active power. LP1 can still choose otherwise if needed. Avoid universal total-variation penalties across start/stop edges: these encouraged extremely low continuous trickle power in the experiments.

### Discrete EV candidate and physical feasibility

The tested installation supports OFF, 1-phase 6–16 A and 3-phase 6–16 A in whole amps; nominal ranges at 230 V are 1.38–3.68 and 4.14–11.04 kW. An energy-aware rounding algorithm (physical strategy B) chooses legal commands with signed cumulative energy error, deadline and current-state awareness. A bounded reconsideration search (strategy C) is available if simpler recovery fails. This is distinct from the earlier F2/F3 and phase-experiment strategy labels.

Track battery-side cumulative charging over time, not merely final delivered energy. The earlier tracking objective was the time integral of absolute cumulative energy error, `J = integral |E_reference(t) - E_delivered(t)| dt`; it is a useful diagnostic. Do not count trip withdrawals as charging delivery. Respect targets at their chronological checkpoint before any associated withdrawal.

Reuse protocol 3 where applicable: fresh phase switch at 6 A nominally 95 s (3 s stop confirmation, 60 s stopped, 2 s selector/ready, 30 s delivery startup); stopped preparation can overlap dwell. Same-phase start forecasts 35 s after remaining settling; downward changes at most 1 A per acknowledged step, at least 5 s apart; upward changes may be direct. Credit actual pending progress. An OFF safety action is not required to follow an ordinary downward ramp. Refer to `EV.md#planning-forecast` and `VERIFICATION.md` for the actual contract, hardware evidence and its limitations.

Refine timeline boundaries around physical delivery changes, check actual energy and instantaneous power, then reoptimize all continuous household allocations against the fixed candidate delivery. ESS remains a joint decision, not a correction stage.

### Feasibility recovery before optional improvements

Correct the first chronological capacity exceedance by shortening suitable existing charging. Correct a departure shortfall by extending suitable existing charging before its deadline. Calculate the duration using the physical forecast and verify the whole trajectory again. Correcting a capacity excess may create a later shortfall. Intermediate candidates may remain infeasible while violations are being repaired; prevent cycles and bound the work. Use C if duration recovery is insufficient. Retain the first checked feasible joint dispatch. If no verified candidate exists by the deadline, report an unresolved search rather than inventing feasibility.

### Block optimization

Identify contiguous constant LP1-power blocks (method A, numerical tolerance only), respecting phase, availability, interruptions, departures and execution boundaries. Preserve genuine LP1 changes. Do not use the discretized oscillations to decide what the original profile was intended to do. Use the existing strategy for noneligible intervals, including cases outside a compatible same-phase integer bracket.

For each block compare the retained schedule with lower-current-then-higher and higher-then-lower alternatives. Use exact switching times and shared physical forecasting; account for state and ramp effects outside the block. **Target the energy delivered inside the block by the currently retained feasible physical schedule, not the original LP1 target.** Recompute this target before each block. This distinction was essential to prevent undoing feasibility recovery.

Example: a constant ideal 7.5 A for an hour can be delivered using 7 A for half an hour and 8 A for half an hour (ideal instantaneous changes), with only one change instead of alternating every five minutes. Physical timing changes the required split. Neither ordering is universally preferable: compare actual full-horizon economics and feasibility. Evaluate one block at a time; no combinatorial search over all possible orderings. Always preserve the existing checked candidate if an alternative is worse, infeasible or not checked before budget expiry.

## 3. Benchmark context and interpretation

The principal historical cases are commissioning (`4d0e8bb9` in the later prepared representation), November 5 two-tranche (`90034239`) and November 1 late-tranche (`90642e8d`). They are three distinct frozen cases, not nine independent operating conditions when repeated three times. The commissioning case was migrated from execution protocol 2 to 3; the other two are protocol-0, observation-only replays. A fourth, semi-synthetic summer case was added to exercise PV and phase changes.

Later experiments generally compare prepared five-minute and mixed timelines, with 5 s and 30 s budgets. Earlier V5 primary-model comparison uses 120 s. Distinguish solver time, construction-plus-solve time, total time, time to first verified candidate and validation overhead. Several final measurements slightly exceed five seconds even though a checked candidate was obtained before the budget expired. Later recovery benchmarks charge archived LP0/LP1 generation time rather than regenerate it per run; they are not full live application benchmarks. No runtime guarantees follow from these samples.

Financial values are stock-adjusted forecast comparison, not measured savings or necessarily cash bills. Compare on the same case, timeline and modeled requirements. Report a candidate's own feasibility and objective scope; do not compare an infeasible trajectory as though it were a valid cheaper plan.

## 4. Chronological experiments and conclusions

### R01 — Full V5, relaxed V5 and compact LP (v0)

**Test:** Three historical inputs, three repetitions, 120 s each. Compare the isolated full ordinary V5 primary MILP, the same large formulation with integrality relaxed, and a compact continuous EV/household LP followed by downward current rounding. Excludes production seed search, reserve priority, alternate routes, application worker and admission.

**Results:** Full MILP: 0/9 candidates, all time limits. Full LP relaxation: 6/9 optimal, commissioning 3/3 time limits; the other two solve in roughly 5–7 s. Compact LP: 9/9 optimal, total ~0.86–1.38 s. Commissioning original matrix had 746,947 columns and 636,099 rows; compact 40,425 columns and 27,631 rows. Separate seeded V5 evidence did obtain commissioning incumbents, but with a very large unresolved gap; do not confuse that with the isolated primary comparison. Downward rounding did not preserve required delivery or complete audit feasibility.

**Conclusion:** Matrix size matters in addition to integrality. Use compact continuous formulation as the basis. Simple rounding is not sufficient. Compact omissions included legal minimum currents, transitions, instantaneous subinterval limits, some preferences and source/peak policies; do not claim equivalence to V5.

**Evidence:** `README(5).md`, `manifest(9).json`, `results(9).jsonl`; local `runs/lp-historical-01` and `runs/lp-prepared-01`.

### R02 — Transition-aware lookahead tracker (v1)

**Test:** Generate legal commands from v0 reference using signed battery-energy tracking and lookahead windows of 5, 15, 30, 60 and 120 min; account for execution state. Freeze non-EV source allocation and scale/release EV allocation.

**Results:** Fast generation, but zero complete audits in all window configurations (0/9 each). Long lookahead still lost substantial delivery in two historical cases (approximately 20.9 vs 37.5 kWh and 22.5 vs 33.4 kWh battery-side). Legal charge doses were excluded by frozen allocation/headroom. Better local tracking was not sufficient to make the household schedule valid.

**Conclusion:** Retain chronological cumulative-energy tracking as an idea; discard frozen allocation as architecture. The LP must reoptimize ESS, PV and grid jointly. Do not add a procedural ESS repair to compensate for a rounded EV trajectory.

**Evidence:** `README(6).md`, `report(9).md`, `results(10).jsonl`.

### R03 — Compact mode MILP and sensitivity (experiments A and B)

**Test:** A1 OFF/1P/3P with binary activity and continuous current; A2 whole-amp currents. Both exclude transition chronology. B evaluates whether local LP dual prices reliably rank EV trajectory perturbations.

**Results:** At 10 s, A1 solved commissioning in ~3.45 s and returned time-limited candidates on the other two; A2 solved commissioning in ~3.40 s but found no candidate on the other two. Sensitivity: only 9 of 42 tested perturbations feasible; predicted economic direction correct in 4 of those 9. Warm full-horizon evaluations were inexpensive (roughly 70 ms in the reported sensitivity experiment).

**Conclusion:** Discreteness inside even a compact MILP remains problematic. Duals may suggest alternatives but cannot substitute for actual joint reoptimization.

**Evidence:** `report(10).md`, `results(20261201-231010).jsonl`, `sensitivity.jsonl`; `runs/lp-compact-local-01`.

### R04 — Time at current (experiment C)

**Test:** C1 continuous duration share per legal current level, with average resource flows. C2 separate resource flows per level. Both omit the order of levels and physical transition chronology.

**Results:** C1 9/9 optimal; matched compact financial optimum on all cases, total medians 1.16–1.72 s. C2 approximately 810k–813k columns, 471k–473k rows, all nine time limits at 120 s.

**Conclusion:** Continuous time shares can represent average charging energy, not an executable sequence. Duplicating household flows per current is too expensive. Retain duration-based reasoning for local blocks later, not this whole-model formulation.

**Evidence:** `report(20261201-233036).md`; `runs/lp-c-historical-01`.

### R05 — Dynamic programming (experiment D)

**Test:** Discrete state/energy search against fixed LP trajectory with quantization 500, 250, 100, 50 and 25 Wh; three historical cases. Separate small synthetic trace checked search behavior.

**Results:** 15/15 full paths; 12/15 with all departure goals met, but only 3/15 complete reported audits. Runtime rose from ~1.8 s to tens of seconds as quantization tightened. Synthetic 500/50 Wh fixture both passed, but does not establish historical feasibility.

**Conclusion:** Quantized paths did not resolve frozen-source limitations; finer energy resolution was expensive without consistent audit improvement. Do not adopt DP as main planner.

**Evidence:** `report(20261201-232556).md`, `report(20261201-232906).md`; `runs/lp-d-historical-01`.

### R06 — Repeated joint LP reoptimization (experiment E)

**Test:** Cold rebuild, model reuse and warm simplex basis for exact power changes and range restrictions across scopes. Independent and successive candidates; check objective/status agreement.

**Results:** 3,114 solves, 1,038 agreement checks, 216 range-relation checks, zero failures. Representative independent optimal evaluation medians (cold / warm): one interval 1.076 / 0.079 s; hour 0.975 / 0.162 s; session 1.016 / 0.210 s; full scope 0.609 / 0.012 s; range bounds 0.807 / 0.204 s. An infeasible solve may invalidate the basis; state reuse needs safeguards.

**Conclusion:** Select repeated full-horizon joint LP evaluation as the architectural foundation. Reuse models and basis where valid; do not freeze other resources. Benchmark any structural change separately.

**Evidence:** `report(20261202-002215).md`, `summary.json`, `agreement.jsonl`, `range_pairs.jsonl`; `runs/lp-e-historical-01`.

### R07 — F1.1 variable-duration timeline

**Test:** Same frozen commissioning input on prepared five-minute, nominal one-minute and mixed grids. Preserve forecasts/events, split exact boundaries, allow only equivalent coarsening.

| Grid | Intervals | Columns | Solver time | Financial objective |
|---|---:|---:|---:|---:|
| 5 min | 2,021 | 40,425 | 1.219 s | €82.938808 |
| 1 min | 10,083 | 201,665 | 15.916 s | €82.938808 |
| Mixed | 732 | 14,645 | 0.229 s | €82.938808 |

**Conclusion:** Variable durations can dramatically reduce cost. Split at actual events; multiply powers by elapsed durations and respect quarter overlaps. Do not prescribe global one-minute resolution or conflate resolution with recalc cadence. Tested equivalence is for unchanged forecast/state aggregation and compact economics on this case, not arbitrary aggregation or full production policy.

**Evidence:** `report(20261202-143933).md`; `runs/lp-f1-1-historical-01`.

### R08 — F1.2 reversible restriction engine

**Test:** Atomic bound groups, overlapping restrictions, contradictory constraints, candidate rollback, budget handling and model/basis restoration on same timeline.

**Results:** All six cold/warm comparisons agreed. Five-minute EV OFF first 30 min: 0.147 s warm vs 1.290 s cold; ESS restriction 0.067 vs 1.226 s; infeasible trial 0.104 vs 0.114 s. Initial rollback ~0.060 s. Mixed: EV 0.041 s, ESS 0.024 s, rollback 0.023 s.

**Conclusion:** Keep restrictions reversible and resource-independent. An infeasible trial must not poison the retained candidate or remaining search.

**Evidence:** `report(20261202-152512).md`; `runs/lp-f1-2-historical-01`.

### R09 — F1.3 structural timeline changes

**Test:** Single split, localized splits and transition-event insertion, remapping power, energy, stock-at-time and mode restrictions and transferring basis where valid.

**Results:** 12/12 structural warm comparisons matched cold results; all tested restorations successful. Mean cold/warm total ~1.367/0.862 s on five-minute and 0.312/0.223 s mixed. Basis mapping has nontrivial overhead.

**Conclusion:** Selective structural refinement and rollback are viable. Preserve semantic units when transferring restrictions; do not blindly copy interval energy bounds or basis positions. F1 complete.

**Evidence:** `report(20261202-154121).md`; `runs/lp-f1-3-historical-01`.

### R10 — F2 operating-range search

**Test:** A bulk nearest range; B progressive groups; C comparative alternatives; D combined progressive/comparative. OFF/1P/3P ranges, continuous within active mode, no physical transitions yet.

| Method | Complete / 12 | 30 s budget median total (5 min / mixed) |
|---|---:|---:|
| A | 12 | 1.544 / 0.280 s |
| B | 11 | 4.265 / 0.577 s |
| C | 12 | 3.311 / 0.495 s |
| D | 9 | 12.187 / 1.412 s |

**Conclusion:** Simple bulk choices are good seeds; more elaborate search did not justify its cost. Provisional preference A then selective comparison. A synthetic reconsideration case showed earlier choices must remain revisable. F2 demonstrated range restrictions, but this exact search sequence was superseded by later soft preferences.

**Evidence:** `report(20261202-161103).md`; `runs/lp-f2-historical-01`, `runs/lp-f2-verify-01`.

### R11 — F3 integer-current selection

**Test:** A strict fixed modes, B flexible reconsideration of modes, C direct legal current choices. All resource allocation remains joint.

| Method | Complete / 12 | Worst completed financial degradation vs LP |
|---|---:|---:|
| A | 10 | €1.011 |
| B | 12 | €0.124 |
| C | 10 | €0.357 |

**Conclusion:** Select flexible B at this stage; preserve the ability to reopen previous decisions. Hard mode-first layering lost feasible/economic choices. F3 complete for ideal delivery, not physical transitions.

**Evidence:** `report(20261202-163902).md`; `runs/lp-f3-historical-01`.

### R12 — F4.1 physical transition evaluation

**Test:** Apply the existing physical forecast to six fixed F3 schedules, insert transition boundaries, reoptimize joint sources.

**Results:** All six became infeasible; delivery losses 0.385–1.548 kWh AC. Commissioning five-minute lost 0.666 kWh AC and missed a battery-side departure by up to 0.572 kWh. Evaluation total ~0.74–4.17 s.

**Conclusion:** Source reallocation cannot restore service when fixed EV commands fail to deliver enough energy. Must reconsider duration/current/phase or session placement. Transition losses need to be modeled when constructing candidates, not only after optimization. Shared protocol forecast retained.

**Evidence:** `report(20261202-170043).md`, `F4_1_schedule_explorer.html`; `runs/lp-f4-1-historical-01`. The read-only architecture investigation uploaded as `Pasted text(20261202-204543).txt` records the contemporary architectural reasoning.

### R13 — F4.1b continuity and power-shaping screen

**Test:** Financial LP baseline, absolute variation, deadband, relaxed activity, ramp proxies and combinations; compare initial shaping and propagation through F2/F3/F4.

**Results:** Across six comparable historical case/grid references, financial LP had 139 interruptions and 62.65 kWh of unsupported activity; absolute variation reduced interruptions to 14 but increased unsupported activity to about 152.4 kWh. A prominent example became nearly continuous ~226 W trickle. Most shaped trajectories did not survive discrete propagation; ordinary F3 schedules still failed physical transition checks.

**Conclusion:** Minimizing total variation across all edges is not equivalent to charging continuity. Need to shape ON/OFF behavior before same-phase smoothing. V5 continuity penalizes genuine interruptions, not every same-phase current change. Do not introduce symmetric ramp limits or arbitrary minimum session duration as a substitute.

**Evidence:** `report(20261202-192900).md` (screen), `report(20261202-192853).md` (propagation).

### R14 — Compact ON/OFF MILP and bounded session search

**Test:** M1 binary ON/OFF ranges, M2 additionally exact interruption costs. Then bounded non-MILP charging-session search with joint LP evaluation.

**Results:** M1 produced 12/12 candidates (7 optimal); M2 10/12 candidates (2 optimal). Bounded session search returned feasible complete candidates in only 2/12 configurations (commissioning with longer budget).

**Conclusion:** The user explicitly decided to bury MILP. Exhaustive or broad session search also not selected. Seek a cheap inherent LP preference that avoids illegal trickle and most fragmented schedules before applying discrete restrictions.

**Evidence:** `report(20261202-224001).md`, `report(20261202-234906).md`.

### R15 — Thresholds, coarse EV guidance and local session improvement

**Test:** Threshold-based active interval selection (1–6 A), EV-only coarser blocks (15/30/60/120 min), local session modifications with finance plus genuine interruption cost.

**Results:** Threshold approach completed all 12 historical case/grid/budget configurations quickly. Coarse-guidance historical report exists, but deterministic joint-dispatch verification failed (`verification(20261203-063711).json`); do not treat it as validated. Local session improvement could reduce interruptions and economic score but required repeated candidate evaluations, with variable benefit.

**Conclusion:** Prefer shaping the LP's own solution to avoid needing extensive session repairs. Thresholding and local moves remain useful tools, but no mandatory coarse EV block duration was adopted.

**Evidence:** `report(20261203-062955).md` (threshold), `report(20261203-063028).md` (coarse), `report(20261203-062934).md` (local improvement), associated verification files.

### R16 — Soft operating-range preferences

**Test:** A1 forecast-derived PV preference, A2 PV/tariff/availability/deadline preference, B LP-solution-derived preference; compare weighted vs secondary solves and iterative variants.

**Results:** A2 weighted €0.05/kWh reduced historical aggregate interruptions from 139 to 30 and subminimum operation from 110.054 h to 42.767 h. Solution-derived weighted B could remove unsupported power effectively. Additional iterations generally offered little improvement; secondary objectives were less effective than weighted guidance.

**Conclusion:** Combine forecast-informed LP0 and solution-informed LP1 into a cascade. Soft preference is useful because exact unsupported-power minimization is nonconvex; no assertion that the LP itself guarantees legal commands.

**Evidence:** `report(20261203-220522).md`, `results(20261203-220523).json`.

### R17 — Cascaded soft operating-range preferences (work package 92754)

**Test:** A1/A2 → B, thresholds 1–6 A, weights €0.01/0.025/0.05/0.10/0.20 per kWh, weighted/secondary combinations. 864 candidates, 838 checked LP1, 830 optimal within budget. Retain A2 → B, 5 A threshold, €0.05/kWh.

| Aggregate metric, six 30 s historical case/grid schedules | Financial LP | A2 LP0 | Cascade LP1 |
|---|---:|---:|---:|
| Subminimum activity (h) | 110.054 | 42.767 | 0 |
| Genuine interruptions | 139 | 30 | 32 |
| Charging sessions | 151 | 40 | 42 |
| Sessions ≤5 min | 52 | 0 | 1 |
| Sessions ≤15 min | 88 | 2 | 7 |
| Within-session absolute power variation (kW) | 138.791 | 46.832 | 56.341 |

**Results:** All departure targets met in preferred cascade. Financial degradation ~€0.004 commissioning, €0.139–0.140 November 5, €0.0158 November 1. Preferred two-LP total roughly 0.31–1.58 s. No additional modeled capacity cost. The 32 interruptions are across six seven-day schedules, not one week; average ~0.76/day.

**Conclusion:** Adopt the cascade. User considered this interruption frequency satisfactory; no target for further arbitrary reduction. Remaining within-session power variation motivated a separate smoothing study.

**Evidence:** `report(20261203-224236).md`, `results(20261203-224248).json`; `runs/lp-cascaded-soft-ranges-historical-01`.

### R18 — Fixed-session smoothing (92755)

**Test:** Fix the active/idle mask; minimize absolute power changes inside charging periods under financial ceilings of baseline plus €0/0.01/0.05/0.10/0.25.

**Results:** 30/30 optimal. Aggregate within-session variation 56.341 → 2.017 kW at zero additional financial cost; 220 → 11 changes. €0.01 allowance gave 0.271 kW total remaining variation; €0.05 gave flat sessions in these cases. No reason to consume allowance needlessly; prefer financially efficient equivalent candidates.

**Conclusion:** Much of the variation is gratuitous among near-equivalent economic solutions. Integrate smoothing in LP1 rather than impose hard flat sessions or a separate expensive search.

**Evidence:** `report(20261203-233047).md`, `report(20261203-233055).md`; `runs/lp-ev-power-variation-historical-02` is the retained comparison archive.

### R19 — Integrated LP1 smoothing (92756)

**Test:** A penalizes all changes in an availability episode including starts/stops; B only consecutive LP0 ON-preferred edges. Weights €0.0001, 0.0005, 0.001, 0.005, 0.01, 0.05/kW.

**Results:** 144/144 optimal, all departures met. B preserves legal active ranges and 32 aggregate interruptions on historical cases at all tested weights. At €0.01/kW, aggregate variation 1.38 kW with two residual steps; maximum extra cost €0.000916, total around 2.5 s or less in the 30 s runs. A could reintroduce unsupported low-power activity. The strict archived consistency test required no financial worsening within numerical tolerance, so higher B weights did not pass that strict definition; the small extra cost was an accepted trade-off.

**Conclusion:** Retain B with €0.01/kW provisionally. LP0 mask remains soft, not fixed. This is a shaping preference, not the V5 interruption charge or a generic physical current-change cost.

**Evidence:** `report(20261203-234326).md`, `results(20261203-234326).json`.

### R20 — Phase preference and the need for summer evidence (92757)

**Test:** Analyze existing profiles, compare per-interval C1, per-session C2 and previous-phase C3 preferences. Distinguish switches inside active sessions from phase changes across idle periods.

**Results:** Historical winter profiles only exercised one-phase charging and no unsupported phase gap. They could not meaningfully rank the phase policies for high PV operation.

**Conclusion:** Do not optimize against unrepresentative winter-only evidence. Add a summer case. Keep actual phase switches legal and distinguish their timing consequences from an idle-time phase change. No arbitrary additional dwell or switch prohibition.

**Evidence:** `report(20261205-104341).md`; `runs/lp-phase-preferences-historical-01`.

### R21 — Semi-synthetic summer case 004 (92758)

**Test:** Retain case 003 historical household load, initial state and configuration; shift to a July 5–12, 2026 week in Brussels; use installed PV planes with synthetic clear/broken/overcast weather and replace EV travel calendar.

**Scenario:** Five 60 km weekday commutes (07:00–17:30), a 200 km Saturday trip (14:00–20:30), 16 kWh/100 km and 30 km reserve. Weekday daily target 23.4 kWh, Saturday required departure 36.8 kWh. Park unplugged Friday 17:30 to Saturday 10:00. If starting that window at 13.8 kWh, 23 kWh must be added in four hours; maximum one-phase battery delivery 13.248 kWh vs three-phase 39.744 kWh before other limits. Precharging earlier remains possible; no forced phase choice.

**Results:** 168 h, 2,034 prepared intervals; household ~97.35 kWh, PV forecast ~218.17 kWh AC and 278.24 kWh DC, 500 km / 80 kWh drive. Plugged-in surplus opportunities span both charging ranges. Protocol-0 scenario, not measured summer operation.

**Conclusion:** Use as fourth stress case for summer phase behavior and capacity constraints; preserve provenance and avoid claiming actual forecast accuracy.

**Evidence:** `README(7).md`, `case-004.html`, `verification(20261205-115835).json`; `runs/semi-synthetic-case-004`, `runs/readiness-507-four-case-preflight`.

### R22 — Summer cascade phase validation (92759)

**Test:** Preferred A2 → B + integrated smoothing; compare no phase preference, C1 per interval, C2 per session. Threshold 3.91 kW and weight €0.05/kWh.

**Results:** All six optimal, all departures met, 104.57 kWh EV battery charging. C1 removed all 1,800 s of phase-gap power on both timelines with only €0.000012 financial difference from baseline. C2 produced 3,000 s phase-gap activity and more interruptions (9/11 vs C1's 7/9). C1 still had subminimum activity (600 s on five-minute, 21,600 s mixed) and actual phase/current legality remained to be resolved. Both C1 timelines solved in ~1.3–1.65 s; no modeled incremental capacity tariff.

**Conclusion:** Adopt C1 and proceed to physical discretization rather than tune continuous weights further. Zero phase-gap power does not establish a fully executable trajectory.

**Evidence:** `report(20261205-120811).md`; `runs/lp-case-004-cascade-validation-01`.

### R23 — Ideal and physical EV discretization (92760)

**Test:** A nearest command, B signed cumulative energy-aware command selection, C bounded iterative selective refinement. Four cases × two grids × two budgets × ideal/physical × three strategies = 96 configurations. Reoptimize all household allocations against fixed EV candidate delivery.

**Results:** Per budget, ideal A/B/C verified 3/8, 8/8, 8/8 respectively; physical A/B/C verified 1/8, 5/8, 6/8. Physical C solved all historical case/grid combinations. Summer C had no departure shortfall but stock exceedances ~30.9 and 33.8 Wh. Physical B had summer 5-minute 8.78 Wh shortfall and 19.12 Wh excess; mixed 33.78 Wh excess. Commissioning five-minute B missed by 26.28 Wh. Current oscillations remained large (e.g. November 5 five-minute physical B: 127 changes, 129 A total variation, clearly mostly 1 A changes). These counts do not identify the exact amp pair or timestamps.

**Conclusion:** Prefer energy-aware B for initial candidate and C as fallback, rather than nearest rounding. Small stock violations can be corrected by exact duration changes. Alternating adjacent integer commands can track energy accurately but is not desirable when LP1 was constant. Investigate duration-based rounding on constant-power blocks.

**Evidence:** `report(20261205-124257).md`, `results(20261205-124300).json`; `runs/lp-ev-discretization-historical-01`.

### R24 — Block identification and capacity correction (92761)

**Test:** A identical LP1 power within numerical tolerance; B same integer bracket; C within 0.1/0.25/0.5 A tolerance. Both lower/higher orderings evaluated one block at a time using physical delivery and joint LP. Add deterministic shortening for battery capacity excess. 80 configurations.

**Results:** Five of eight case/grid combinations feasible at both budgets. November 5 current changes reduced from archived C 125/40 to 5/6 (five-minute/mixed, 30 s); November 1 from 94/45 to 6/6. Across those four schedules, 304 → 23 changes (~92%). The identification methods gave effectively identical results on feasible winter schedules. Summer and commissioning five-minute remained infeasible, so their identification comparisons were inconclusive. Capacity excess cleared; remaining shortfalls 26.28, 27.90 and 25.14 Wh. Because the starting schedule was infeasible, requiring every individual block change to make the entire schedule feasible prevented progressive repairs.

**Conclusion:** Select A (least assumption about genuine changes); no more identification sweeps. Evaluate both orderings because either can win depending on tariff, load, PV or adjacent current. No combinatorial block-order search. Separate feasibility recovery from optional block optimization. Capacity trimming and departure extension are complementary stock repairs, not reasons to relax hard bounds.

**Evidence:** `report(20261205-151625).md`, `verification(20261205-151617).json`; `runs/lp-block-discretization-historical-01`.

### R25 — Feasibility recovery before block optimization (92762)

**Test:** Initial physical B, deterministic capacity/departure corrections, fallback C if needed, verified LP dispatch retained before method A block work. 16 configurations.

**Results:** 16/16 verified feasible, first feasible within ~4.22 s in all. All stock and departure errors eliminated; no historical/summer case required C (a synthetic verification tests its fallback). Winter 30 s results reduced to 0–9 current changes. Summer still 181/144 changes (five-minute/mixed), despite enough budget to process all blocks. For the 30 s mixed case, 39 block alternatives rejected on stock feasibility, no block accepted. Diagnosis: targeting the original LP1 energy reintroduced energy that recovery had removed.

**Conclusion:** Retain duration recovery and feasibility-first architecture. An infeasible intermediate can help repair multiple problems, but never execute it. Block optimization should target the recovered feasible energy rather than recreate original LP1 errors. Synthetic checks cover capacity trim, extension with startup, sequential repairs and retention on expiry.

**Evidence:** `report(20261205-231909).md`, `verification(20261205-231901).json`, `results(20261205-231910).json`; `runs/lp-feasibility-recovery-historical-01`.

### R26 — Block energy target correction (92763, final F4)

**Test:** Change only block target to the actual retained physical forecast energy, recalculated for each block. Preserve LP1-based method A, two orderings, transition forecast, full-horizon joint LP and chronology checks. Repeat 16 configurations.

**Results:** 16/16 verified feasible; all eight case/grid pairs obtain first feasible plan within five seconds at both budgets. Summer 30 s current changes 181 → 65 and 144 → 55 (63.1% aggregate reduction versus R25); accepted blocks 3 → 12 and 0 → 10. Summer stock-related alternative rejections 32 → 2 and 39 → 1. Interruptions and phase changes unchanged. Small synthetic check confirms that the retained-energy target allows a successful block change where the original LP1 target would violate stock. Financial differences remain below €0.30/week relative to compact LP1.

**Conclusion:** Adopt the corrected approach. F4 research complete; prioritize F5. Summer current variation still greater than winter, and 5 s budgets leave improvement unfinished. These are acceptable residual research limitations, not grounds for more tuning before restoring production requirements.

**Evidence:** `report(20261206-000125).md`, `manifest(20261206-000125).json`, `verification(20261206-000108).json`, `results(20261206-000125).json`. Manifest declares `block_energy_target: retained_forecast`, constant-power A, physical B and fallback C until first feasible. Source hashes are retained for reproducibility.

## 5. Final compact-model benchmark results

R26, 30 s budget. Financial degradation is relative to that case/grid's archived LP1, not the full V5 objective. Time includes the archived LP0/LP1 charge; it is not measured live application admission latency.

| Case | Grid | Current changes | Interruptions | Active / idle phase changes | First feasible (s) | Total (s) | Extra finance (€) |
|---|---|---:|---:|---|---:|---:|---:|
| Commissioning | 5 min | 0 | 3 | 0 / 0 | 4.109 | 4.169 | 0.000105 |
| Commissioning | Mixed | 3 | 3 | 0 / 0 | 1.071 | 1.120 | 0.000105 |
| Nov 5 | 5 min | 6 | 5 | 0 / 1 | 4.170 | 10.338 | 0.001188 |
| Nov 5 | Mixed | 5 | 6 | 0 / 1 | 1.161 | 2.764 | 0.001438 |
| Nov 1 | 5 min | 6 | 7 | 0 / 0 | 3.717 | 14.359 | 0.019079 |
| Nov 1 | Mixed | 7 | 9 | 0 / 0 | 1.106 | 5.357 | 0.116517 |
| Summer | 5 min | 65 | 10 | 3 / 5 | 3.629 | 19.467 | 0.290598 |
| Summer | Mixed | 55 | 13 | 3 / 5 | 2.810 | 15.583 | 0.284731 |

R26, 5 s budget current changes: commissioning 0/3, Nov 5 49/5, Nov 1 91/7, summer 162/117 (five-minute/mixed). All 8 candidates verified within budget. Some final measured totals exceed 5 s by tens of milliseconds; do not advertise a strict 5 s end-to-end guarantee. Under both budgets, reported shortfall, overflow and negative stock are zero to the displayed precision.

## 6. F5 research closure and the F6 handoff

F1 mathematical foundation, F2 ranges, F3 integer currents and F4 EV physical transitions/recovery are research-complete. This does not certify full production behavior.

F5 met its research exit criteria. The [coverage register](V6_REQUIREMENTS_GAP_ANALYSIS.md), [consolidation assessment](#f5-consolidation-assessment) and [F6 approval](V6_PACKAGE_4.md) distinguish experimental evidence, the approved target and open implementation obligations.

| Stage | Scope |
|---|---|
| F5.0 | Compare actual experimental and production implementation against requirements; classify implemented, partial, missing, incompatible or integration-only |
| F5.1 | ESS operating constraints and reserve recovery |
| F5.2 | Single inventory, meter causality, measured reserve recovery and collective peak permissions |
| F5.3 | Required readiness, continuity and battery-care objectives |
| F5.4 | Running and queued appliance scheduling |
| F5.5 | Complete independent validation and combined benchmark |
| F6 | Closed. Integrated target, proof contracts and acceptance criteria approved. |
| F7 | Closed. Production implementation and integration qualified offline within the recorded case scopes. |
| F8 | Approved sequence. Authorization covers gate 1 and synthetic offline gate 2. |

Production obligations requiring explicit attention:

- Keep one physical ESS inventory and the measured origin, including below-floor openings. Enforce signed grid, converter and battery operation, AC/DC limits and the ordinary discharge floor. Preserve the original three-hour PV recovery opportunity and earliest authorized residual recovery.
- Distinguish capacity billing and permission. Preserve measured monthly peak, local floor, quarter prefix, passive household exception and scoped collective grants. Direct and induced metered effects can overlap. Optional energy and recovery cannot justify larger caps.
- Preserve readiness, continuity and high-stock exposure behavior. Historical coefficients are comparison points. Retain measured work credit, availability, handover history, known and unknown stock, financial components and separate preference scores.
- Schedule a queued Bosch run by selecting a permissible start of its entire frozen noninterruptible curve, including heating peaks and longer tail; retain running curve as fixed commitment. No duplicate background/standby load. Check deadline and causal peak scope.
- Independently validate chronological flows, limits, stocks, departures, quarter permissions, scores and appliance obligations. Only a proof covering the relevant alternatives establishes infeasibility. A failed selected regime or deadline expiry leaves the broader question unresolved.
- Apply the same V6 preferences and single inventory on guarded routes. Retire V4 source histories, exceptional purchase and export restrictions, same-phase proof, cash allowance and discretionary duration minimum. Use normal PV throughout.
- Keep the approved single deadline across preparation, search, audit and admission. F7 verifies single-worker execution, cancellation, retained authority, revisions, acknowledged progress and live safety and notification behavior. Recalculation cadence remains separate from grid resolution.

F6 resolved resolution and aggregation, selection and stopping, proof scope and guarded dispositions, and the distinction between guidance and independently reconstructed scores. The earlier stage labels and future-tense questions in historical evidence do not reopen these decisions.

The [production baseline comparison](V6_SPECIFICATION_WORK_PLAN.md#baseline-reconciliation) identifies the published source and sections for F6. Earlier instructions and experimental mechanisms below are retained in chronological context.

## 7. Reproducibility and work process

### Reopened continuous-profile investigation (2026-12-07)

Investigate the origin and purpose of high-power charging, short sessions and large EV power changes before attributing them to rounding or physical execution. Use the F5.2k single-stock signed LP, the five prepared cases, the four case-005 ceilings, mixed intervals and 93% MultiPlus conversion in both directions. Keep this study upstream of EV command selection and physical recovery. It proposes no new charging limits, session durations, preference weights or authority rules.

Compare unshaped, forecast-activity, solution-activity, phase and smoothing stages on the same inputs and constraints. Preserve the ordinary financial hierarchy and the peak-relief minimum-uplift hierarchy. The bounded peak guide has no native forecast LP0 stage. Report exact direction-limited dispatches, relaxed guides and failed searches separately. Test redistribution with joint resource reoptimization. A failed restricted solve does not establish feasibility necessity. Keep a numerical finance ceiling, departure rows, delivered battery energy and measured-prefix monthly peak limits when testing independent max-power and variation objectives. Report the finance-released diagnostic separately.

Require systematic schedule quality diagnostics in subsequent benchmarks that record continuous profiles or compare scheduling strategies. Record maximum EV power, duration-weighted power and charging-energy distributions, charging sessions and idle gaps, total variation, unsupported ranges, ESS throughput, finance, departures, peak scope, and calculation time by stage. Keep exact timestamped trajectories for EV, ESS, forecasts and grid exchange. Identify high-power and short-session windows with their operating context and scope any causal claim to the counterfactual and solver evidence. Include comparative plots and a consolidated anomaly catalogue with tested and untested windows. A detected pattern alone does not establish an operational problem. The implementation and local commands are in the external `research/lp-continuous-profile` folder.

### Context-aware continuous shaping (2026-12-07)

Compare the retained cascade with unshaped finance or minimum uplift, a contextual high-power cost, earlier required delivery, phase excursions screened for energy payback, and the addition of the established activity and within-preferred-session smoothing terms. The context study uses the completed origin investigation and F5.2k on the five prepared cases and four case-005 ceilings. Ordinary stages keep the financial objective and existing authority. Elevated stages keep the projected quarter caps, primary uplift limit and required-energy scope of the existing peak guide. The study ends before command selection.

Build the power reference before each comparison from a frozen available-hours delivery reference, the cumulative required charge envelope after known trips and forecast grid/PV headroom after household demand. The combined variant uses the greater of the required average and indicative headroom. Headroom does not presume ESS compensation or reuse a household exception. Charge a duration-weighted convex penalty only above the reference. Compare a required-average-only alternative. No threshold creates a device or scheduling limit.

Attribute required charge once through positive increments of the cumulative service envelope. Penalize the trapezoidal area of outstanding energy for the current tranche window, normalized to cap the total readiness incentive. Report the exact piecewise-linear area separately. The shared EV phase clock supplies representative same-phase and switching delays. Compare 1P and 3P energy after entry, idle preparation and any forecast return to 1P. Apply a soft one-sided preference only to excursions with no estimated payback. Keep the distinction between an energy comparison and proof of a physically executable phase schedule.

Compare mild and moderate combined strengths, the required-average-only reference, and the retained activity/smoothing weights as a separate E comparison. These settings are sensitivity probes. Record departures, optional energy, phase estimates, throughput and the full continuous profile evidence. Flag excessive early import, later delivery, subminimum operation, extra ESS cycling and suppression of a legacy burst with a certified benefit for review in the joint redispatch results. See external `research/lp-context-profile` for the experiment and commands.

### Combined continuous profile shaping (2026-12-07)

Keep the established A2 forecast LP0 and LP1 activity, interval phase and within-session variation terms at their retained settings. Compare that cascade with the same contextual excessive-power cost in LP0, LP1 or both. Use the context investigation's combined reference and its mild and moderate base slopes of 0.01 and 0.025 EUR/kWh. The new readiness and energetic phase preferences remain outside this comparison.

For peak relief, establish the legacy minimum-uplift envelope before any contextual shaping. Test the contextual cost as a secondary objective on the initial guide, in the subsequent legacy shaping objective, and in both places. Preserve each trial's projected quarter caps, primary uplift limit, required-delivery upper bound and direction pattern across variants. Keep relaxed and exact guides distinguishable. Use the unchanged LP0 or bounded initial guide for the LP1-only comparison, and share the context-shaped guide between the initial-only and both-stage comparisons. Carry forward the systematic diagnostics and test high-power windows with the joint LP counterfactuals. Judge the behavior in cases 001–004 separately from case-005. See external `research/lp-combined-profile` for the experiment and commands.

### Forecast-derived activity in peak relief (2026-12-07)

Use completed combined B mild as the provisional reference. In the archived case-005 connection-limit comparison the guide had 56 sessions and the shaped profile had 64. The earlier required-average-only contextual E had 23 sessions and 176 minutes of subminimum charging in the matching connection-limit case, so session count alone is insufficient. Run the ordinary combined B mild unchanged as a regression reference.

Test the original A2 forecast activity tags and an envelope-aware version at 0.025, 0.05 and 0.075 EUR/kWh. Apply the cost alongside mild contextual power shaping only in the initial guide after establishing the legacy minimum-peak envelope. The original A2 credits nominal ON energy using forecast PV, tariffs and available hours without accounting for the new shared quarter headroom. The adaptation retains its merit order, credits cumulative required battery charge after trips and commitments, budgets nominal nominations against forecast quarter headroom after the measured prefix and household load, and leaves uncertain opportunities neutral. The nomination estimate omits ESS support. The joint LP retains that flexibility. Keep existing solution-derived activity, phase and within-session variation unchanged after the guide.

Report genuine interruptions within known availability episodes separately from session counts. Compare both stages to locate changes. A diagnostic LP can maximize the achievable power floor across a recorded gap while preserving required service, energy, cost and peak limits. A checked supported-range bridge is a scoped witness. A relaxation bound can rule out a supported bridge across the tested window in the modeled trial, and a failed restricted search remains inconclusive. The LP does not impose a bridge on the planning variants or establish physical necessity for an exact sequence of interruptions. See external `research/lp-peak-forecast-activity` for the harness and local commands.

### Physical verification of the selected continuous profile (2026-12-07)

Freeze original A2 activity in ordinary LP0 and the envelope-aware variant C activity in the initial elevated-peak guide. Both use a 0.01 EUR/kWh contextual power penalty and a 0.05 EUR/kWh activity weight. Elevated shaping follows the native minimum-peak solve and keeps its projected quarter caps, primary uplift limit and required EV energy bounds. Continue with the existing LP1 solution-derived activity, C1 phase and within-preferred-session smoothing. The readiness and energetic phase preferences remain outside the experiment.

Feed the selected continuous guides into the retained F5.2k conditional planning process. Keep energy-aware integer current selection, the shared transition forecast, startup compensation, generic duration and energy recovery, exact timeline refinement and signed joint dispatch verification. Call the accepted F4 block pass only after a verified candidate, with the remaining recovery-attempt budget and the same dispatch evaluator. Fit blocks to the currently retained physical delivered energy. Keep the pre-block candidate if smoothing raises the attained uplift. The existing conditional authorization process still determines whether an elevated physical result is eligible for operation.

Run the five prepared cases and four case-005 ceilings at 5 and 30 seconds with mixed intervals and 93% conversion in both directions. Compare to the archived F5.2k waveforms and configuration outcomes. Retain the selected guides, integer and physical replay stages, recovery and block changes, and full checked joint trajectories. Compare reductions in fragmentation and power variation against matched archive scopes. Failures and regressions are evidence for follow-up, and this work package does not change the algorithms in response. See external `research/lp-physical-profile-verify` for verification and local commands.

### Timing-first EV discretization (2026-12-08)

Freeze the selected continuous guides from physical-profile verification. Compare nominal integer command selection, nominal selection with deterministic timing compensation, and timing compensation with deadline-aware residual recovery. Nominal tracking uses the legal phase range closest to the continuous target and neighboring currents, retaining the previous current on a tie. Use the shared transition forecast for startup advance, idle phase preparation and downward ramp timing. Fit eligible duration changes against forecast delivery and preserve chronological stock, existing commitments and departure checkpoints. For residual violations, try existing session and current-command durations first, modest same-phase current edits second, and general F4 reconsideration only when needed. Temporary tracking error alone does not trigger corrections.

Retain signed joint dispatch, exact physical refinement and independent audit for each verified candidate. Preserve the existing operating-eligibility and hypothetical upper-bound distinction. Use the archived ordinary and conditional arms, mixed intervals, 93% conversion in both directions, 5-second and 30-second budgets, and all four case-005 ceilings. Compare against the completed physical-profile verification archive. Record separately when an ordinary candidate came from the existing F4 command fallback. Omit the separate archive block pass from the new arms so it does not mask the effect of the timing and residual stages. See external `research/lp-timing-first-discretization` for the harness and local commands.

For schedule comparisons, use the common offline stage overlay in external `research/ev-stage-overlay`. Show the available continuous guides, nominal and physical stages, timing compensation, residual changes and checked dispatch on a single shared time axis with individual curve toggles, zoom, pan and hover. Encode exact power-change boundaries once per distinct curve. Keep full machine-readable dispatch and anomaly evidence separately. The standard overlay uses no preset ranges, stage combinations or static chart collections.

### Deterministic timing compensation (2026-12-08)

Replace the timing-first experiment's repeated timing fits with a chronological pass driven by the shared EV phase and current forecast. Calculate startup requests from request latency and idle readiness, invert the existing downward ramp's energy integral, and use the steady power difference for same-phase current edges and eligible session-tail durations. Retain the accepted continuous guides and nominal integer selection. Keep fixed charger state, existing commitments, availability, energy checkpoints and exact boundaries. Carry residual discrepancies where local timing has insufficient slack.

Run one independent production replay of each timed seed, then the retained EV audit and signed joint dispatch check. If the seed fails, variant C can use the existing F4 residual correction, whose duration fits and command reconsideration can still make additional forecasts and joint LP calls. Retain the separate physical and authorized statuses. Compare direct B and C against the completed iterative timing-first B and C results on the 32 mixed-grid, 93%-efficiency configurations. Keep incomplete archive counters explicit. See external `research/lp-deterministic-ev-timing` for the local harness.

Use dataset, budget, variant and attempt selectors in the stage overlay. Number stages in execution order within each attempt and combine identical trajectories under one visibility toggle. Keep zoom, pan and hover on that attempt's single time axis. Present other planning attempts separately.

### Deterministic residual EV energy correction (2026-12-08)

Retain the selected continuous guides, nominal discretization, deterministic timing and initial production replay. Replace iterative residual F4 correction with a chronological battery-energy ledger of departure requirements, minimum stock, capacity before withdrawals and explicit stock and delivery bounds. When sufficient total energy is already available, prefer a transfer between existing charging opportunities. Calculate sessions and integer-current boundary changes from local shared-forecast responses before considering current or phase changes. A temporary tracking difference does not trigger a repair.

Apply the proposed changes as a batch, perform one complete shared replay per batch and use the exact audited state for the next decision. Continue only on remaining EV energy violations after verified progress. Preserve signed joint dispatch reoptimization and the distinction between physical feasibility and authority to operate. Local correction slack and greedy allocation can leave unmet rows even when another assignment exists. Compare the 16 mixed-grid configurations against archived deterministic timing variant C and retain residual explanations and attempt-specific chronological overlays. See external `research/lp-deterministic-ev-residual` for the harness and local commands.

### Consolidated planning orchestration (2026-12-08)

Use one shared deadline for every stage, including native LP assembly and solving. Both budgets start with existing-authority LP0 and LP1. Continue to nominal integer selection, deterministic timing, independent physical replay and deterministic residual correction only after complete shaping. Jointly optimize ESS, PV and grid against the fixed physical waveform, then verify the result. Seal the deadline and terminate on complete acceptance. A timeout ends work without using an earlier continuous precursor as the EV guide.

If ordinary planning fails with time remaining, test required service at existing authority. Apply the established required-only envelope-aware LP0 and LP1 when retrying that scope. Resolve continuous lower-bound and soft-ceiling feasibility before escalating physical trials. Stop at an accepted lower tier. A verified elevated physical result remains hypothetical until causal authority and the applicable ceiling pass. Preserve the causal ESS essentiality tests and the required witness's bounds and surplus checks. Fixed-pair and paired-witness redispatch remain necessary when a specific causal audit fails. Their physical replays use the same deadline and correction mechanisms.

Remove archived F4 schedule replay, iterative timing fits and residual search, post-acceptance economics or higher-peak probes, runtime patches and fractional budgets from the active entry point. Keep historical experiments and their defaults for reproducibility. Compare the 16 prepared case/budget combinations with archived residual R. Record chronological stages and native calls, authority escalations, the first budget divergence and separate physical and operating-eligibility milestones. Reuse the attempt overlay. Review whether bounded guides, physical residual repair or causal evidence remain limiting under the shared deadline. See external `research/lp-consolidated-planning` for the harness and local commands.

### Collective causal peak authorization (2026-12-08)

Try established authority first and establish the continuous minimum peak bound before investigating additional authority. Use the independently replayed required-service EV path, its verified peak upper bound, and joint ESS, PV and grid dispatch to construct a quarter-local conditional envelope. A forecast monthly peak cannot create reusable authority. Billing floor and measured monthly authority carry forward according to the existing billing rules. Preserve measured prefixes and the local household exception in the ordinary cap.

With the required physical EV path fixed, retain the attained uplift and absolute monthly peaks as ceilings and minimize total positive kWh above the existing quarter caps in a separate witness solve. The exact-converter witness must match the relaxation lower bound within tolerance. The witness has mandatory deadlines and a required EV energy cap, without tariff or terminal-stock objectives. This collectively tests whether elevated import can be reduced within that scope without testing indispensability of individual ESS charges. Interchangeable ESS precharging remains admissible. A positive certificate gap remains unresolved, and the continuous planning lower bound can differ from the physical peak upper bound across EV command schedules.

Use the larger of the existing cap and the witness import separately in every quarter, limited by the physical connection. Reoptimize with the accepted economic cascade and independent physical checks. Discretionary operation may share an already certified allowance while the final dispatch remains inside it. A changed requirement or measured peak requires a fresh envelope. Above-soft import remains hypothetical, with explicit approval review dependent on the retained necessity evidence. Keep one shared deadline and stop at complete acceptance. Compare the 16 prepared configurations with archived consolidated planning and retain the quarter profiles in the existing attempt overlay. Review whether witness direction gaps, discrete scheduling and economic replay prevent operation under a valid envelope. See external `research/lp-collective-peak` for the harness and local commands.

### Joint LP2 infeasibility diagnostic (2026-12-08)

The completed collective archive `lp-collective-quarter-bounds-20261208-231130` records the quarter-hour EV supply limits and progressive residual correction. Case 005 reported `fixed_EV_joint_infeasible` at all four 30-second ceiling settings after EV recovery. An EV-only energy audit and the optimistic supply bounds cannot establish feasibility of joint dispatch. Which constraints require a change remains an empirical question.

Capture each LP2 attempt with a native infeasibility report and no retained joint dispatch. Save the exact refined input ledger, metered quarter prefixes, envelope, physical EV power and applicable recovery bounds. After planning, project the original LP1 EV power onto the exact LP2 grid as a step function and check it with fixed EV power and free joint dispatch. Report any difference between that LP2 check and the original physical-recovery scope, including committed delivery and additional EV energy bounds.

On the same grid, allow continuous EV power and minimize the duration-weighted absolute change from physical delivery. Keep all LP2 limits, committed physical delivery and the recovery scope. Use the signed outer relaxation as a lower bound and independently audit exact converter-direction dispatches as upper bounds. Restricted failures and deadline expiry leave the result unresolved. A diagnostic witness does not authorize or modify the operating schedule.

Check reduction-only and same-total feasibility and whether an illustrative deadline-serving allocation can be preserved. In the largest removal and addition quarters, test whether the original waveform can be retained while EV timing changes elsewhere. Report binding margins for exact-direction witnesses, with modeled ESS stock and converter power alongside metered import and quarter limits. These margins describe the witnesses. The local counterfactuals test whether a quarter needs an EV change. Neither establishes that a particular ESS operation is indispensable. Export aligned evidence for the entire horizon and add the diagnostic waveform to the corresponding attempt in the existing overlay.

Use the eight mixed-grid 30-second configurations and the agreed 93% conversion efficiencies. Compare only with the archived runs containing both patches. Budget diagnostic solves separately after the planning outcome is recorded. See external `research/lp-joint-infeasibility` for fixtures, commands and output definitions. This implementation was statically inspected and remains runtime-unverified.

### Joint physical EV adjustment recovery (2026-12-09)

The completed joint infeasibility archive `lp-joint-infeasibility-20261208-233536` verified the projected LP1 waveform in all five captured case-005 failures. The continuous minimum absolute adjustment ranged from 0.214 to 0.216 kWh AC, rounded to three decimals. The reduction-only formulation was infeasible in each capture and the same-total formulation had feasible witnesses. This motivates redistributing delivery through physical command edits.

After a native LP2 infeasibility report and failure to retain a verified dispatch, discover legal extensions, trims, moves of existing current boundaries and adjacent same-phase current substitutions using the shared charger state and the deterministic residual window rules. Protect frozen commitments, pending execution and phase preparation. Limit each boundary move to its adjoining refined cell on the chosen side. Offer all retained windows to one duration LP. Each refined cell's edits share its time budget and are packed from their anchors in a fixed order. The selected values are command durations. The LP minimizes absolute EV waveform adjustment within its time-allocation model.

For each template piece, express AC and relaxed DC balances and electrical power bounds in energy units by multiplying each constant rate limit by the selected duration. Sum positive grid import by billing quarter, preserving measured prefixes and the applicable caps. ESS stock, EV stock and recovery constraints remain in the joint model. Piece-level ESS stock floors and ceilings enforce absolute inventory bounds. The rate-dependent discharge reserve remains on the original refined cells in the proposal and is checked on the actual subsegments by fixed LP2.

The local charger model supplies the full-window transitions; allocating a fraction of that template can compress a physical wait or ramp that takes fixed time. Neighboring edits can affect the propagated state. This is a linear proposal using the established signed outer converter relaxation. It is exact for allocated constant-rate template pieces, with exact chronology and electrical verification deferred to the shared replay and fixed LP2. Proposal infeasibility rules out this duration model only. One replay and one fixed-dispatch invocation use the original deadline and caps. The existing required-service and collective authorization checks govern any verified candidate. A failed correction adds no new authority and returns the original failure to the baseline planner.

Compare sixteen mixed-grid runs at 5 and 30 seconds with the linked patched collective and diagnostic archives. A diagnostic lower-bound comparison requires matching the refined LP2 inputs, caps, recovery scope and failed physical waveform. Keep selected durations, predicted and replayed energy, exact rejection evidence and recovered waveforms in the corresponding attempt. See external `research/lp-joint-physical-recovery`. This implementation is runtime-unverified.

### Variable-duration LP proof of concept (2026-12-10)

Keep the mixed LP0 and LP1 grids for future integration. The isolated LP2 experiment uses fixed five-minute windows split by external event boundaries. Each fixture supplies the legal integer-current and phase sequence outside the solver. A given sequence can run through different timing regimes. Neither the duration LP nor this experiment searches the discrete sequence. A seven-day horizon remains the architectural target. The fixtures are short and measure correctness and native size locally.

Compile the retained incremental charger forecast in affine seconds with the production phase clock. Choose the active branches at a supplied reference tape. Constrain them explicitly, including the ordering of command requests relative to external boundaries. If an event happens within the regime, the model uses its actual affine timestamp. There is no independent delay variable for an automatic hardware event. The branch guards cover confirmed-stop credit, restart settling, pending readbacks, sent and queued selectors, fixed readback allowances and elapsed downward-current step spacing. At an exact equality on a previously strict guard, recompile the shared timing code at the decoded solution. Require an identical timed command tape and identical positive physical pieces, then audit the original dispatch against independent replay. Collapsed periods, changed tapes and points outside the closure remain unresolved. The first local run, `lp-variable-duration-20261210-220053`, passed 15 of 17 fixtures. The precharge and quarter-prefix fixtures hit the confirmed-stop dwell saturation at their next fixed boundary. The equality audit addresses that case and remains runtime-unverified.

Each chronological physical period carries the fixed delivery level of its compiled charger state. Its DC and AC flows use energy columns with rate limits proportional to duration. EV stock, ESS stock, DC routing, converter losses, departures, instantaneous connection limits and quarterly import are represented on the actual pieces. Quarter sums start from the measured prefix. Economics uses import, export, terminal stock value and the retained capacity term. Use the signed outer relaxation for a bound, the retained exact direction branches for verification, and the fixed-loss scout only for alternative signs. A failed exact direction or one infeasible timing regime is scoped evidence. Fixed-tape outer infeasibility can prove that the prescribed tape fails.

The proof of concept supports convex tariffs and exogenous site load. The ESS uses a constant lower inventory bound. The existing discharge-dependent reserve for an ESS starting below its automatic floor contains a stock–duration product and is unsupported. Trip withdrawals and switchable appliances are also out of scope. The timing proof is against the frozen successful-operation forecast. Live acknowledgement failures and watchdogs retain their existing control semantics.

Decode the original LP command timestamps at application datetime precision. Independently replay through the shared production trace and compare power levels, event timestamps, under-command waits and EV energy. Reconstruct the EV and ESS stock progression, electrical limits, billed import and finance from the same native flows on those periods. A physically reproduced result needs no redispatch or duration correction. Record native dimensions, LP times, guard evidence and rejection causes. See external `research/lp-variable-duration` for fixtures and execution. This implementation is runtime-unverified.

### Discrete sequence selection for variable-duration LP2 (2026-12-10)

The corrected local PoC run `lp-variable-duration-20261210-220346` passed all 17 checks. It recorded 13 replay-verified regime optima, two fixed-tape infeasibilities, one restricted-regime infeasibility and one correctly unresolved zero-duration boundary. This experiment retains the same physical replay acceptance and LP economics.

Strategy A selects the supported adjacent integer currents bracketing each continuous target. Strategy B merges eligible neighboring cells while a common adjacent pair remains available. A constant integer target can remain a single setting. Availability, protected commands, phase changes and departures delimit blocks. Forecast or five-minute boundaries alone do not require new commands. Split each pair analytically by its target energy. Compare both orders with a chronological comparison of same-phase command changes and the retained integrated absolute battery-energy error. The tracking measure ranks sequence orders before LP2 and remains an evaluation metric afterward.

Assign each interior request to a five-minute window split at external boundaries. If an event aligns exactly with a window edge, the branch witness can lie one datetime tick inside the chosen window. The LP uses the full window subject to exact timing guards. An idle phase change can use the preceding eligible cell for its request while controlling physical delivery to remain zero during the protected idle span. The shared charger forecast defines delivery, startup and ramp events. Preserve the opening command through pending execution and frozen commitments. Status remains unresolved when a selected request or physical period would have to vanish. Timing windows or command order are fixed before the LP, with no replanning after it.

The controlled comparison includes verified witnesses for an alternative sequence and for the same sequence in a different window. Use optimistic independent energy ceilings to distinguish provable physical insufficiency from limits imposed by selected current levels. Preserve separate statuses for window/regime and converter-direction restrictions. A failed restricted scope is not peak authorization evidence.

Evaluate one leading section of the 30-second archived LP1 dispatch per case from `lp-joint-physical-recovery-20261210-215125`. For case 005 use the 4 kW collective-envelope economic guide. Clip at the earlier of the configurable 12-hour endpoint or first trip withdrawal, retaining deadlines through that endpoint. Preserve observed EV and ESS stock, availability, pending state, commitments, measured quarter prefix, archived quarter caps and forecast values. The archive's resolved appliance load is exogenous within the section. The ordinary terminal stock valuation applies at the clipped endpoint. Energy beyond the clip and whole-horizon optimality are outside this comparison. See external `research/lp-duration-sequence` for the runner and explorer. Both strategies are runtime-unverified. Whole-horizon integration remains open.

The local run `lp-duration-sequence-20261210-222808` completed the controlled checks and found genuine unresolved timing boundaries. It rejected archive cases 002–005 before LP2 because their snapshots have no frozen charger metadata. Apply the same observation-only adapter used by the earlier physical replay to those clipped snapshots. Retain the observation and represented legacy commands, and include the source of the opening timing state in the result. A synthetic archive fixture checks that path. The correction remains runtime-unverified.

### Exact timing-boundary handling (2026-12-10)

The completed `lp-duration-sequence-20261210-223000` run recorded 6 verified dispatches, 6 expected infeasibilities and 24 unresolved timing-boundary outcomes. Inspecting the first exact trial of each unresolved configuration found 22 fixed-boundary contacts, including 3 at the opening instant, 7 coincident request pairs at the configuration level, and 9 indications of a non-window hardware timing equality. No first exact trial showed a rounding-only collapse. Twelve had window contact without evidence of a conflicting request or a separate hardware guard. These overlapping counts describe archived timestamps and guards. The archive did not retain the rejected flows needed to certify that a subdivision was redundant.

The constant-fractional strategy B reference puts the 7→8 A request just inside the window opening at 600 seconds. The optimum moves this single request to 900 seconds, removing the 8 A subdivision in the preceding window. The request still executes at 900 seconds. In the equality regime, it belongs to the instruction beginning at that boundary, as in the shared forecast. Strategy A can place a 7→8 A request and the return to 7 A at the same instant, removing the selected 8 A interval. Those two cases need different outcomes.

The LP retains its closed timing constraints and duration-scaled energy bounds. At a candidate boundary, use the same named requests at the solved timestamps. Recompile the shared timing path once and remove only empty mathematical subdivisions. A collapsed physical period must carry zero native energy, with no stock jump under the existing audit tolerance. Retain every positive period's original flows, converter direction and quarter attribution. Independently replay the exactly decoded commands and audit the original electrical dispatch, energy, stocks and economics. No additional dispatch solve occurs in the boundary audit.

That version rejected coincident distinct requests, terminal requests without in-horizon execution, a selected charging episode losing all delivery, and positive intervals erased by datetime rounding. It allowed a hardware subperiod to disappear when the shared equality replay reproduced the retained waveform and stocks. The controlled zero-delivery fixture proves an unattained infimum for its original open continuous timing regime. For general rejected closure optima, another equally priced interior point remains an open question.

Keep the original 17 PoC fixtures and add boundary and zero-flow checks. Repeat the same 36 A/B configurations with comparisons against the completed archive, including checks that the nominal tapes, windows, fixed grid, reference waveform and quarter caps match. Use the existing overlay. The implementation and new cases were statically inspected and remain runtime-unverified. Changes to sequence selection remain a separate work package.

### Full-horizon variable-duration planning integration (2026-12-10)

Use the frozen mixed-grid LP0 and LP1 objectives under the consolidated deadline. Strategy B selects one block-based command tape from the live LP1 result. Variable-duration LP2 jointly selects request times and signed electrical dispatch over the complete seven-day horizon. Its base grid uses five-minute windows split at external forecast changes, execution commitments, exact EV checkpoints, appliance curve boundaries, and measured billing-quarter boundaries. The selected fixed appliance curve is piecewise constant. A trip withdrawal changes EV stock once at the beginning of its fixed cell and the preceding checkpoint still measures stock for departure. A collapsed empty subdivision may carry that represented stock event, but cannot carry electrical energy. Resolved command timestamps are independently replayed and the electrical audit checks the original dispatch on the surviving physical intervals.

The ordinary branch uses existing authority and the accepted financial objective. The elevated required-service branch retains its delivery bound and minimizes the same peak-increase quantity used by the continuous bound. For collective certification, retain the attained monthly caps and minimize elevated import over the same selected tape and hardware timing regime. This reuses the collective secondary objective while allowing EV event times to vary. Issue a certificate only when the independently replayed result matches the restricted outer lower bound and meets the required-service bounds. The economic branch then uses the quarter-local envelope with the existing automatic ceiling and explicit approval rules. Additional peak authorization never follows from a failed discrete tape. The continuous lower bound and physically replayed upper bound remain separate.

The joint LP excludes the old fixed-EV redispatch, iterative timing and energy recovery, and archive fallbacks. For inverted tariffs the outer financial model uses a lower chord on the bounded signed grid range. An exact audit requires an admissible import or export tariff branch. Loss and direction scout results remain evidence of restricted search. The variable-duration LP rejects the inherited power-dependent ESS floor when the opening stock is below the automatic floor and discharge is possible. Expressing that row exactly would multiply the variable duration by a stock term. Genuine command disappearance, a changed shared forecast at equality and unresolved objective gaps remain reportable outcomes. A scoped LP infeasibility does not isolate a unique conflicting constraint or prove full physical infeasibility.

External research entry points in `research/lp-duration-planning` cover seven-day window assignment, travel stock, bounds, meter-prefix preservation and the native financial, peak and collective objectives. The benchmark writes sixteen results across the five prepared cases, the four case-005 ceilings and both shared deadlines. It reads the completed patched collective and joint-recovery archives for comparison. The explorer defaults to the accepted attempt or identifies the relevant unresolved attempt and retains the separate billing-quarter authority view. Full scoped LP2 evidence and replay diagnostics accompany the consolidated results.

The implementation and verification fixtures are runtime-unverified. Historical feasibility, schedule quality, timing and agreement with archived outcomes remain open pending the local benchmark. The mathematical PoC and exact boundary verification remain separate local checks. Production integration and recovery changes remain outside this work package.

### Exact zero-duration command elimination (2026-12-10)

The completed baseline `lp-duration-planning-20261210-231314` includes the case-004 three-phase 7 → 6 → 7 A collision and several case-005 one-phase collisions. The latter include 13 → 11 → 12 A, 12 → 11 → 13 A, 12 → 11 → 8 A, and an 11 A request immediately before a phase switch or stop. Those archived native request times coincide exactly. The baseline case-004 ordinary attempt failed the boundary audit. Its 30-second budget obtained an operating result through the existing-authority required-service branch. Case 005 remained unresolved across the four ceilings in that run.

The existing LP2 closure already permits zero-length slots. At solved equality, drop all zero-length command spans collectively. The shared execution schedule uses the target of the next positive span, so 7 → 6 → 7 A reduces to steady 7 A and a 12 → 11 → 8 A collapse is issued as a direct 8 A target with its normal physical ramp. Redundant timestamps may still serve as accounting and state-audit cuts. Preserve every positive slot and its native dispatch. An empty mathematical slot must have zero energy and must preserve stock apart from its represented trip withdrawal.

Validate the effective phase clock at the instruction entry and the live delivery state at positive interval exits. Check pending readback and phase state, unexpired ramp cooldown, and terminal state when applicable. The independent full production replay has to match the original LP2 power waveform. Recheck EV and ESS stocks, electrical limits, billing-quarter imports including measured prefixes, and the original objective from the retained dispatch. Capture the first mismatching field or waveform interval. A collision caused by timestamp rounding of positive native time remains rejected. An unsuccessful equality audit does not establish that the schedule or authority tier is infeasible.

The focused checks include deterministic native closure vectors and replay of the archived events from the prepared case-004 and case-005 opening states. The archived replay uses the saved geometry and command times. The 16-configuration benchmark is responsible for evaluating new optimized dispatches against the complete acceptance criteria. The benchmark reads the completed baseline and retains its earlier comparisons. Command elimination itself performs no optimization or recovery. The implementation and new cases remain runtime-unverified.

### Unified timing-regime boundary handling (2026-12-11)

The completed baseline `lp-zero-duration-benchmark-20261211-083651` records two distinct discrepancies at transition completion. In the case-004 ordinary attempt at 18:00 on 6 July, the original affine branch models a five-second 3.45 kW ramp segment. The production replay starts directly at 2.99 kW under the next command. In case 005 at 21:20 on 1 February, the delivered wave agrees but the old affine branch reports delivery at the end of the completed wait. The numeric forecast still carries the preceding wait state until it processes the next positive instruction.

The physical trace uses half-open command intervals. Delivery, readback and downward current steps are processed at the start of the positive segment that owns their timestamp. The phase clock additionally distinguishes an acknowledgement due at the boundary from a write scheduled exactly there. Keep the symbolic execution of the retained incremental forecast. At a timing contact, recompile it on the attained datetime clock with equality guards for coincident requests and tied hardware comparisons. Only the last target owns the following positive interval. Check the incremental state immediately before the same command and after the same positive interval, and independently compare the complete waveform with the production trace. Exact-zero and timestamp-rounding checks remain in force.

If delivery is equivalent, retain the native joint dispatch and its original closure bound with that scope. If it differs and the attained replay checks agree, allow one joint LP solve within the existing deadline. Project the original signed energies by overlap for direction selection, recompute forced directions from the new physical power, and run fresh independent verification. Record the optimum of the corrected direction-restricted problem separately. The original relaxation cannot certify the corrected regime. If collective authorization requires a relaxed certificate for that corrected witness, it remains unresolved under the existing policy and one-solve limit.

The local checks require the recompiled archive waveforms and hardware states to agree, exercise commands before, at and after four hardware transitions, and check one changed-waveform dispatch. The sixteen-run benchmark continues to use the established fixtures, budgets and prior comparisons. The implementation and new verification cases remain runtime-unverified.

### Variable-duration LP2 electrical precision (2026-12-13)

In the completed archive `lp-unified-timing-benchmark-20261212-134643`, the case-005 connection-tier trial at 17:25 UTC on 2 February preserves a 5.52 kW EV segment lasting about 2.267138305 ms on the optimized clock. Python datetime represents 2.267 ms. Dividing the original grid energy by this shorter duration overstates import. The old audit also divided EV energy by decoded hours, whereas its period report used the symbolic EV power. Those two residuals therefore differed.

After the existing timing, exact-zero and waveform checks, audit the original energy and stock columns with the LP hours. Decoded labels identify the same fixed cells, trips, quarter prefixes and deadlines. Preserve signed grid, converter and battery power. Integrate these rates and authoritative replay EV power over executable durations starting at measured stocks, applying each trip once. Rebuild losses, metered quarters, monthly peaks, terminal values and costs. Run the signed dispatch and service checks independently on both clocks. Reject a failure on either clock, including native EV power errors even when replay would remove them. Retain the previous cross-clock energy, quarter and objective checks.

The LP relaxation certifies only its native regime. Record the native gap separately from the executable comparison and require both gaps within the existing tolerance for the collective witness certificate. Physical verification alone confers no operating authority. No timing shift, extra solve, scaling change or correction is introduced. Positive periods lost on decoding still fail the existing boundary checks.

The sixteen configurations compare with the completed unified timing run. The archive fixture reconstructs elapsed time from request 37 and the fixed cell start because the predecessor did not retain the hours column. New trial records include both clocks. The new fixtures and benchmark are runtime-unverified. Whether any genuine short-period solver residuals remain is open.

### Supply-aware Strategy B selection (2026-12-13)

The accepted numerical archive `lp-numerical-precision-benchmark-20261213-002023` has 16 physically verified results. Cases 001–004 are operating-eligible. Case 005 obtains collective certification in all eight runs but no operating economic schedule. The 3.5 kW five-second run times out before economic LP2. The four thirty-second economic tapes exceed available supply at 19:30, 19:45 and 20:00 Belgian time on 2 February. The 3.5 kW soft-tier tape has five further conflicts on 2–3 February.

Keep the accepted projection and timing regime. Before LP2, compile the ranked adjacent-current tape using the shared symbolic forecast, frozen opening state, legal commands and original request windows. For each fixed cell use AC PV plus the smaller of converter AC output capacity and discharge efficiency times the sum of maximum battery discharge and available DC PV. Subtract resolved household and appliance power. Adding connection power gives an instantaneous upper bound subject to EV eligibility and device limits. For quarters add only the remaining permitted import energy after the measured prefix. Apply inherited battery-side supply limits once, converting to AC kWh by dividing by EV efficiency. Also integrate optimistic positive meter import so surplus cannot refund a deficit elsewhere.

Collect affine duration coefficients by request before bounding physical energy. Keep single-variable timing guards and relax coupled guards for the screen. A positive minimum time above an instantaneous limit or a quarter minimum above available supply excludes that restricted regime. Accumulate optimistic battery delivery through trips for departure checks. The screen does not allocate ESS energy, prove joint feasibility or establish general physical infeasibility. LP2 retains the coupled guards, exact electrical constraints and final timing decisions.

Keep the existing change-count and cumulative tracking ranking when it passes. On a conflict, compare the opposite ordering of implicated blocks before splitting at relevant supply boundaries. Reintegrate the same LP1 targets within each subdivision, merge equal commands and screen the resulting orders. This is a bounded selection pass without a combinatorial search. A remaining conflict stops that tape before a solve. Recheck the retained witness tape at its certification caps. The benchmark records the comparisons, cuts, supply bounds, errors, dispatch and authorization separately. Coupled timing, converter directions and chronological ESS availability may still make a passing sequence infeasible. The new fixtures and sixteen-run comparison are runtime-unverified.

The first supply check (`lp-supply-aware-verify-20261213-003334`) cleared the quarter conflicts for the 2.5 kW economic tape but left optimistic battery deficits of 37.27 Wh at the airport departure and 45.41 Wh at the following daily deadline. Earlier blocks with ample supply could combine multiple fractional targets into a single switch. For a deficient deadline, also separate distinct LP1 targets within preceding flexible blocks before assigning the same five-minute request windows. Compare partial deadline improvements without introducing new electrical conflicts. Preserve the nominal energy integral and require every final screen to pass. The revised selection and added startup fixture await local verification.

### Offline diagnosis of joint LP2 infeasibility (2026-12-13)

In `lp-supply-aware-benchmark-20261213-003617`, the four case-005 thirty-second economic attempts within the collective envelope pass the supply screen. All four fail in outer B before exact direction selection. This establishes infeasibility of the restricted LPs. It does not identify a unique cause or establish general service infeasibility.

`research/lp2-infeasibility/diagnose.py` reads only those four attempts for investigation. It restores the archived commands and windows using the prepared snapshots, recalculates inherited EV limits from witnessed caps and captures the original outer B builder before solving. Check input and source hashes, fixed data, measured prefixes, caps, departures, energy bounds, physical pieces, guards, supply evidence and model dimensions. Require the original infeasible status before any relaxation. The archive has no native matrix digest. Record a fresh fingerprint, sparse matrix and semantic index for each reconstruction.

The installed highspy 1.15.1 stubs expose getIis. Probe getDualRay at runtime, check multiplier signs, column support and numerical contradiction independently, re-solve a returned subsystem with unrelated bounds removed, and try a row-elastic phase I dual if necessary. A numerical ray is subject to floating-point residuals. No irreducibility claim follows from a subsystem status alone.

Separate LP copies minimize absolute bound or row violations. Units are seconds for request and guard residuals, battery kWh for stock, service and additional EV limits, and AC kWh for quarter allowances. Power tests minimize duration-scaled energy excess and also report implied kW on positive periods. The converter test covers AC and DC terminal rows while retaining the other DC projection constraints. A slack on a zero-time transfer has no physical kW interpretation. ESS conservation slacks measure fictitious additions or removals. Check original unrelaxed sides independently. Test linked pairs and combinations indicated by certificate support. Mixed tests minimize seconds before summed kWh. L1 sums can include overlapping limits and do not measure unique missing energy.

For each departure, maximize stock while dropping its own minimum, then drop other departure minima if the first LP remains infeasible. These are separate optimistic ceilings. Preserve all remaining constraints. The attempt-specific explorer separates the archived reference timing and relaxed witnesses using fixed-cell mean EV power. Native piece times, request windows, grid use, ESS stock, converter output and changes by bound are retained separately. No diagnostic witness is executable, authorized or fed back to planning. Independent diagnostic limits apply outside the planning deadline.

The completed diagnosis `lp2-infeasibility-20261213-105050` found cumulative battery shortfalls even with all departure minima removed. At 19:30 UTC on 2 February and 06:00 UTC on 3 February the respective deficits were 18.23 and 26.37 Wh at both 2.5 and 3 kW, 40.98 and 49.11 Wh at 3.5 kW, and 20.67 and 28.81 Wh at 4 kW. Chronological ESS availability matters. Relaxing request windows and timing guards together still left each restricted LP infeasible. These results rule out the proposed replacement schedules within the tested models. The original verified collective witnesses remain available.

### Feasibility-preserving economic planning (2026-12-13)

The isolated experiment in `research/lp-witness-economics` inherits ordinary planning, required-service guidance, continuous necessity tests, physical peak search and collective normalization from the supply-aware planner. After certification it keeps the original prepared seven-day grid, requests, quiet intervals, affine regime and native electrical branches alongside the independently replayed witness. It audits that dispatch under the derived quarter-local caps before comparing any financial trial. It skips the second economic LP0/LP1 cascade and replacement Strategy B selection. ESS, PV and grid allocation remain joint decisions throughout.

For each financial trial an outer LP supplies a lower bound for that timing closure and proposes converter and inverted-tariff signs. Retain the certified signs on nonzero native converter and applicable grid energies. At exactly zero flow the compatible branches meet, so the financial proposal can choose the sign. Preserve native indexing across collapsed periods. Reoptimize all continuous decisions in one exact-direction LP and apply the existing boundary, independent forecast, native audit and executable projection checks. In the archived experiment a different attained waveform rejected the trial. The original candidate remains available if a trial fails or costs more. A lower bound in one timing closure cannot certify a different command schedule.

| Variant | Economic search space | Question |
|---|---|---|
| A | Pin witness request times in native coordinates, require the same replayed waveform and retain the required delivery cap | What can joint electrical redispatch recover? |
| B | Restore original request domains and keep the required delivery cap | What do variable durations add? |
| C | Retain deadlines, commitments, physical stock limits and the envelope, release the required-only delivery cap | How much optional energy fits the same tape? |
| D | Retain the better verified incumbent from C and the witness, consider one additional session in the idle tail | Is an extra session worth its cost and elapsed time? |

For A–C the witness is a feasible point of the corresponding exact mathematical problem under compatible directions. Numerical tolerances and new boundary solutions still require verification. Duration freedom alone is limited. Independently maximizing the affine battery-energy coefficients over individual request bounds and single-variable timing guards gives optimistic additional delivery of 0.692, 0.692, 0.974 and 0.622 kWh respectively in the four 30-second reference tapes. The previous LP1 guides requested about 17.88 kWh extra, including 13.29 kWh after the last daily deadline. Their scores include different terminal inventories and do not establish achievable savings.

D scans legal constant phase/current choices in available idle cells after existing request domains, trips and deadlines. A contiguous-span comparison estimates terminal EV value less purchase and foregone export costs from forecasts, subject to nominal stock room. It selects at most one positive estimate with fixed external start and stop edges, compiles the new charger chronology and optimizes the full week again. Only the unchanged prefix uses witness-compatible signs. The new suffix uses the financial relaxation. This is a separate candidate with no feasibility guarantee. The estimate neither reserves energy nor creates authority.

Keep the original necessity evidence, physical upper bound and certificate separate from the selected economic dispatch. Compare independently verified candidates within the envelope, prioritizing automatic eligibility and then lower stock-adjusted cost. Check automatically usable caps before acceptance. An above-ceiling result remains hypothetical and requires the existing soft infeasibility evidence for explicit review. Timeout or cancellation can leave verified evidence without operating acceptance. No optimization follows acceptance.

**Decision, 2026-12-13.** Accept witness-preserving planning. Use A provisionally after collective certification, without repeating economic LP0, LP1 or command selection. B isolates duration flexibility, C measures optional delivery on the same tape and D retains the existing extra-session comparison. No further optional charging or required-service peak search is in scope.

The completed `lp-witness-compare-20261213-112358-037` and `lp-witness-full-*` archives support this choice. Across the four elevated ceilings and two budgets, A verified in 8/8 trials, B in 0/8, C in 2/8 and D itself in 0/8. Trial failure left the earlier verified candidate available. These counts do not measure the economic value of timing flexibility.

### Executable timing boundaries (2026-12-13)

The archived case-005 failures include a 10.4 ns OFF interval at period 341 and a request about 22 ps below its lower bound at period 139. Both periods disappeared on the executable clock. The later native records show nonzero grid and meter energy at 341 and nonzero grid, meter and EV energy at 139. Preserve the rejected primal. Neither clipping nor dropping its energy is valid.

In the 30-second A–D comparison, `lp-executable-timing-original-20261213-121827-987` verified 14/16 intended candidates, `lp-executable-timing-local-20261213-122601-276` verified 16/16 and `lp-executable-timing-seconds-20261213-123335-168` verified 3/16. All 13 local corrections succeeded, including C trials inside D. B and C gave essentially the same case-005 cost as A. D saved another €0.179 per horizon. Retain local seconds and variant A provisionally.

All three runs fixed every decoded request during correction. In case 004 the original outer and exact-direction LPs were optimal, but the attained waveform required redispatch and the fixed-clock LP was infeasible. At 30 seconds the local run selected required service at €22.8839. In `lp-witness-full-A-20261213-113902-070` ordinary economics verified at −€19.8181. The sole decoded request change during that successful correction was the 7 July OFF request `request_23`, from 187156.261713 to 187158.761713 seconds. The attained equalities leave this request free. Pinning excluded that solution. The observed 2.5 seconds is evidence, never a prescribed adjustment.

The isolated correction in `research/lp-attained-timing` reuses the shared attained-regime compiler. After verifying the attained hardware state, use decoded instants as local origins. Keep fixed contacts fixed, enforce relative equalities between tied events and retain unrelated request domains and all timing guards. Build only the positive periods of the attained chronology. Jointly optimize the remaining times and full electrical dispatch once using the previous directions as hints. Independently replay and check timing, power-preserving projection, service, physical feasibility and authority. A still requires the certified waveform. Retain the incumbent on failure.

The original relaxation bound belongs to its own closure. The correction can establish an optimum only over the attained regime closure with the selected directions. It provides no unrestricted attained bound or new collective certificate. Above-ceiling approval rules remain unchanged.

The completed archive `runs/lp-attained-timing-local-20261213-181750-035` verified 16/16 intended candidates in the A–D comparison and all 13 corrections. Case 004 returned to ordinary economics at −€19.8181103 under both budgets. The comparison and full A regression summaries report no regressions, missing correction coverage or inconclusive comparisons. These results establish the starting point for the combined work. Keep A provisional and retain B–D for investigations requiring additional flexibility.

### F5.2–F5.5 combined research, 13–14 December 2026

The [current requirements register](V6_REQUIREMENTS_GAP_ANALYSIS.md) supersedes unresolved policy questions in the historical matrix. Preserve the completion, joint, coverage, consolidation and service directories and archives. The external planner retains the pinned 5.0.7 forecast. F5 reviewed production source at `7405be0`. The F6 handoff reconciled published 5.0.12 at `8fde9f4` using the remote commit and comparison.

1. **F5.2 — reserve and permission.** Use one measured ESS inventory. An opening stock below the automatic floor may only stay level or rise until recovery. Enumerate candidate first recovery intervals externally and apply the automatic floor thereafter. Preserve measurements even below the physical minimum. Only confirmed protection use opens priority. Keep its original three-hour cutoff. Within a selected timing, direction and start regime maximize usable reserve PV through that cutoff, then the successive recovery prefixes before completion, then economics. Lock each optimum and audit the attained trajectory. Compare PV credit and recovery on shared checkpoints across EV and appliance choices before comparing cost. The proof covers tested regimes and fixed checkpoints. A changed chronology requiring new priority evidence stays unresolved.
2. **F5.3 — joint preferences.** Compare financial-only, balanced, higher service emphasis and higher care emphasis. Add convex hinges on quarter imports including the measured prefix, subtracting its constant contribution in the score. Balanced incremental slopes add 12%, 33% and 55% of €0.012/kWh at 60%, 85% and 95% of the applicable cap. No headroom is withheld. Reward only incremental required progress over original windows, net of measured credit. Penalize time above 80% and more steeply above 95%, discounting exposure justified by upcoming service. The normal optional ceiling applies across sources, preserving inherited and required stock. A small EV inventory tie-break leaves ESS allocation joint. Score interruptions, phase and current changes, excess delivered variation and brief power spikes across actual availability episodes. Fixed-cell LP quadrature guides timing. Event integration ranks executable candidates. The pure financial relaxation cannot certify this composite score.
3. **F5.4 — placement.** Cross eligible independent starts and EV sequences, retaining running starts. Check mean finish for deadlines and include idle and the complete non-interruptible power tail once. Derive household authority before adding controlled work. Reopen joint variable-duration dispatch for each placement, including the seven-day interaction study. Search cost and selection among a finite set of regimes are experimental limitations.
4. **F5.5 — guarded behavior and audit.** Apply ordinary V6 preferences and single-stock rules to manual, advisory, appliance alternatives and peak review. Preserve live scope, service and feasibility gates. Compare an uncapped manual seed with a capped completion, and check successor windows separately within remaining time up to three seconds. An analytical household-plus-cycle lower bound tests on-time peak review against a later option. An independent connection bound permits a separate priority-ordered shortfall study. Synthetic grant replay is detached. Only the live, unfulfilled matching requirement can support shared certified quarter capacity. A measured monthly peak survives expiry. The automatic setting never changes.

Use the normal PV forecast throughout. The user retired the separate 80% PV scenario, including its fallback and warning path. The EV normal charging ceiling is a separate rule. Purely optional increments from any source stop there. For known obligations, compute the maximum of zero and each target plus preceding known withdrawals less opening stock. Add that cumulative requirement to opening stock and subtract withdrawals as they occur. The larger of this envelope and the normal ceiling, clipped to physical and applicable manual limits, bounds stock. Inherited excess carries forward. Early solar capture for later service can compete on economics, readiness and battery care even if later charging is feasible. Extra peak authorization still requires independent required-service necessity.

Group reserve activity using measured event evidence. For strategic PV headroom, tariff shifting, precharging and holding, compare against a verified restricted dispatch with the same waveform, inputs and starts. Report the comparison, energy, times and overlapping purposes. Differences estimate benefit within the comparison scope. Ordinary actions stay unlabelled. The future ESS task bar remains synchronized, with details on interaction, no graph annotations and no default notifications.

#### First combined evidence

The returned `lp-f5-completion-20261213-205157-574.zip` records six successful suite steps, 54 comparison rows and one row without a selected candidate. All eight historical dispositions and the four applicable collective certificates match attained A. Two elevated cases remain review-only. A remains provisional.

All 24 `combined_week` outer relaxations are infeasible for the same sufficient reason. Charging begins at 95 or 3695 seconds. The selected stop regimes require OFF after 1137 or 4737 seconds. Even their closures require 1042 seconds at 1.84 kW and 90% efficiency, delivering 0.47932 kWh. Opening stock 7.8 kWh and the required 8.25 kWh ceiling allow 0.45 kWh. This excludes those regimes regardless of ESS, jobs or grid dispatch. It does not exclude other timings.

| Case | Terminal EV change kWh | Cash change EUR | Financial change EUR |
|---|---:|---:|---:|
| 002 | −9.680 | −2.757 | +0.529 |
| 003 | −9.344 | −0.408 | +2.765 |
| 004 | −9.360 | +1.858 | +5.035 |

Changes are relative to the 30-second attained A archive. In 004, lost inventory credit explains EUR 3.178. Purchases increased by EUR 2.612 and export revenue by EUR 0.755. Before the 32 kWh withdrawal, the scalar guide ceiling was 37.44 kWh. LP2 permits up to 46.8 kWh because the later 23.4 kWh obligation also counts. The earlier witness reached 46.598 kWh before departure, versus 37.772 kWh in F5. The causal contribution to cash remains unmeasured.

Financial and balanced headroom pressure both measured 0.0625 kWh. Displacing imports through discharge costs about EUR 0.01355/kWh in lost value net of avoided purchases, above the strongest balanced slope. Retain this negative control. The original explanation fixtures used named interventions. The supposed evening hold included 2 kW of AC charging. It cannot establish pure preservation.

#### Joint comparison evidence

1. Before solving, bound the affine delivered energy using individual request guards. For an excluded regime with one movable final OFF request and no trip, propose the target-energy reference from the forecast slope, recompile and rescreen inside unchanged legal bounds. The two references are approximately 1073.261 and 4673.261 seconds. Keep original bounds and guard evidence. Only full LP2 and replay can establish feasibility. The separate generated week starts with no supplied EV commands, considers early and solar opportunities, running and queued appliances and measured reserve depletion. Record the priority winner and the cheapest verified alternative. Coverage remains finite.
2. Apply the LP2 cumulative service limit to each LP0 and LP1 stock endpoint, retaining the physical ceiling. For 002–004 compare the first F5 commands, attained commands stopped at the applicable limit between trips, and the new guide under both financial and balanced dispatch. These detached tests preserve the sealed decision. Report unresolved replays, score, cash, credit, stock and service separately. A verified saving demonstrates an opportunity within the tested set. It cannot establish the unavoidable cost of the new policy.
3. Pair a flexible 15-minute appliance with small and large tariff spreads. Require the balanced preference to buy a pressure reduction only where its value exceeds the premium. Keep the full-cap case. Nominate contiguous ESS episodes from verified dispatch and later demand or solar opportunities, including in ordinary historical plans. Test at most one episode per intervention with the same commands, waveform, starts and caps. Record diagnostic time, negative controls and unresolved comparisons. Benefits are conditional on restricted dispatch alternatives.
4. The archived batch also ran a reduced-PV comparison. Its alternative was rejected before solving. That result gives no departure infeasibility proof. This branch is retired.

I inspected the completed `lp-f5-joint-20261213-233832-304.zip`, including step results, attempts and selected schedules. All seven steps returned zero. Six of 63 rows carried review flags. The two week studies verified 24/24 and 12/12 candidates respectively. All four ordinary dispositions and four collective certificates matched attained A. Case 005 remained review-only at 2.5 and 3 kW and automatic at 3.5 and 4 kW. The small spread moved demand, reducing pressure by 0.0625 kWh at a EUR 0.000233 premium against EUR 0.000750 avoided penalty. The expensive control stayed put.

Case 004 reduced cash cost by EUR 2.29448 from first F5 with unchanged terminal stocks. Versus attained A, cash cost fell EUR 0.43695 and inventory credit fell EUR 3.17782, increasing financial cost EUR 2.74088. At the 11 July departure, 46.58018 kWh less 32 kWh leaves 14.58018 kWh. The next 23.4 kWh target needs another 8.81982 kWh, compared with 17.96 kWh from the 37.44 kWh normal ceiling. Thus all 9.14018 kWh above normal contributes to known work within existing authority. No claim of physical necessity or unique optimality follows. The detached EUR 0.006 difference needs no further search here.

The 28 late reserve proposals failed validation because the 1,750 s reference had a latest time of 1,870 s beyond the 1,800 s horizon. The archived PV alternative shared this defect. Of the early reserve proposals, 24 had an infeasible outer LP and four verified with the appliance starting at 900 s. Quarter one offers 0.50 kWh after household demand. The early EV alone needs at least 0.35/0.90 kWh, leaving less than 0.12/0.93 kWh for full recovery. A complete early cycle uses 0.38 kWh. Delaying both loads fits the quarter energy arithmetic, subject to physical replay and electrical verification.

All four historical no-discharge comparisons verified without establishing PV-room benefit. The supposed holding comparisons banned all grid imports over intervals up to 25 hours, suppressing unrelated supply and leaving all four comparisons infeasible. Synthetic classifications cannot establish historical intent. Separately, both limited case 002 arms failed in the outer LP. Integrating the archived reference gives about 1.3 × 10⁻¹⁰ kWh above the first stock limit. Timestamp rounding is a testable cause, still unproved.

#### Coverage batch and historical rerun

- Intersect fixture windows with the horizon and reject invalid references. Keep normal forecast timing alternatives. Compare reserve recovery with verified competitors for both EV and appliance choices, and preserve unresolved cases. Test paired known-return solar opportunities with and without a later target. Independently link above-normal deliveries to known deadlines, cumulative withdrawals and remaining work. Cut the detached 002 waveform at the last executable microsecond within the stock bound and carry the attained stock.
- Nominate a fully idle quarter with imports, usable stock and later release. Limit the comparison amount by substitutable load, converter and battery capability, stock above the automatic floor and later release. Require that net release and prevent export within the quarter. Reoptimize dispatch with the same EV waveform, jobs and caps. Require evidence of displaced early purchases, later discharge, avoided later cost or peak and a financial advantage. Distinguish no nomination, unresolved comparison, verified comparison without attribution and supported activity.
- Use the common placement and LP2 path for manual completion with metered progress and an isolated successor proposal, including running and queued appliances. Derive guarded eligibility from independent contradictions in time, available supply or forced quarter load. Include a tail spanning two quarters and a negative control where a restricted failure supplies no proof. Keep priority and original entitlements visible during partial service. No analytical proof applies outside its stated assumptions.
- Add running and queued profiles to a detached copy of the historical 004 week. For each eligible placement compare the retained EV sequence with a new LP0/LP1 and Strategy B proposal that includes those loads. Apply original caps and reconstruct appliance demand independently. The sealed historical planner and its acceptance stop are unchanged. This synthetic derivative exercises ordinary weekly generation. Depleted reserve uses a separate finite schedule menu. General joint guarded search, changed recovery chronology, tighter direction coverage, preference calibration, approval lifecycle integration and compatibility remain open.

The partial archive `lp-f5-coverage-20261214-083559-052.zip` contains six successful retained suites, seven fixture groups and all 58 synthetic rows with no comparison flags. The two weeks verified 24/24 and 12/12 candidates. Both nominal PV windows verified. The paired solar control added 0.30 kWh above normal with later service and zero without it. In `reserve_trade`, 29/56 verified. At 12:05 UTC the priority choice restored 0.1200 kWh versus 0.1033 kWh for the cheapest verified option, at a score premium of EUR 0.01395. The EV moved later and the appliance moved earlier. Both recorded comparisons use the same rival, so this demonstrates a joint choice without isolating either load’s causal effect.

The original reporting error was a missing `single_model.TOL` import in `historical.py`. The history-only archive `lp-f5-coverage-20261214-084009-970.zip` contains that sole Python change and all eight final rows. Together the archives have no comparison flags. Cash and financial scores agree with the **joint** run, not necessarily with the earlier attained-timing control. Cases 001–004 retained ordinary economics. Case 005 at 2.5 and 3 kW stayed review-only, while 3.5 and 4 kW retained automatic collective authority. All four certificates matched. A completed review is not an operating permission.

#### F5 consolidation assessment

**Decision, 14 December 2026.** Close F5 on the combined evidence. The verified partial-service regression below satisfies the last research condition. Five passing consolidation assertions alone had missed two false exclusions. The limits below remain obligations for the [F6 specification plan](V6_SPECIFICATION_WORK_PLAN.md). No further optimization study is required for this decision.

| Evidence | What it establishes | Boundary |
|---|---|---|
| Historical balanced planning | Continuous guidance, physical selection, joint variable-duration LP2, independent checks and collective witness A on the historical route | The ordinary branch does not enumerate alternative household schedules or admit a below-floor opening through its default grid. Recording an event score alone cannot change a sealed choice. |
| Weekly and reserve studies | All 18 generated combinations in the consolidation week verified across commands, placements and recovery crossings. The earlier reserve trade showed a small economic sacrifice. | The pulse generator assumes one stopped, uncommitted EV and a single residual need without withdrawals. Weekly LP0/LP1 guides supply another proposal. Crossings, directions and starts are finite. Changed recovery chronology stays unresolved without priority proof. |
| Historical derivatives | Four verified combinations of retained or newly guided commands and two placements over 004. Automatic ESS comparisons on ordinary weeks. | Jobs were synthetic. The 004 comparison took about 20.2 s after selection. Neither these alternatives nor ESS probes competed for operating admission. |
| Manual and advisory | Consolidation replaced the two pairs in `manual_joint` with [one checked seed and capped refinement](../specifications/PLANNING.md) across two screened placements. Only the capped plan was selected. | One active reference with one generated successor. Simultaneous manual and measured reserve priority or several active goals are explicitly unresolved. The manual screen estimates cost before joint optimization. |
| Guarded decisions | Analytical deadline contradiction, forced-start quarter lower bound, mixed EV and appliance review, simulated expiry and optimistic connection bound. | These are sufficient proofs for particular inputs. The flexible-start control stays unresolved. There is no general flexible-job peak certificate, live grant replay or proof of conflicting priority trade-offs. Unknown EV stock limits the verified scope. |

**ESS relevance.** Seven verified historical probes supported two holds. The 001 comparison preserved 0.502 kWh for €0.001065 and 003 preserved 0.261 kWh for €0.000144. Neither changed peak. The archived display experiment kept all ten synthetic groups, including the €0.009 hold, and placed only these two historical holds in detail. It grouped by comparison or measured event, reported each joint benefit once and kept measured reserve restoration, demonstrated peak reduction and additional PV use independently of money. Purely financial effects had to round to at least one cent. This is a proposed display convention. Preserve the audit, distinguish absent nominations, unresolved comparisons, verified comparisons without attribution and supported activities, and never sum overlapping benefits.

The recorded probes added about 1.6–2.2 s per ordinary week. Keep optional comparisons off the admission path. The current generator nominates at most one episode per intervention and tests positive financial gain before most causal checks. It cannot establish recall for cash-neutral protection or other unreported effects. F6 should separate operational evidence from monetary relevance and specify diagnostic limits, grouping and the display rule. F7 owns the synchronized task bar and audit access.

**Completed integration check.** `lp-f5-consolidation-20261214-093409-263.zip` reported five passes and no flags. The source matches the archived manifest. `plan_request` routes prepared historical studies to the collective planner and extended work to the joint evaluator. All five new requests used the extended route from priced snapshots without supplied EV commands, with a shared 60 s research allowance per request. Historical dispositions refer to the coverage build. A shared entry point does not extend the historical certificate search to all request types.

- `binding_manual` verified 3/3. The seed reached 5.38019 kWh. The 0.35 kWh cap limited the selected completion to 5.35 kWh. The separate 5.60 kWh successor advisory retained starts and caps, used the remaining allowance up to three seconds and granted no authority.
- `mixed_peak` verified 6/15. Ignoring EV demand and allowing full AC converter output and PV still forced 0.34 kWh in the first quarter against 0.25 kWh existing. The verified on-time review and simulated grant retained 0.25 kWh in the other quarters. A later plan met the EV goal under existing caps. Fulfillment, cancellation and expiry restored the base caps. `flexible_start` verified 0/4 and correctly made no proposal without a forced-start proof.
- `distinct_deadlines` proved that the 10.6 kWh request exceeded an optimistic physical upper bound of 10.4275 kWh. The 8 A option achieved 10.3979 kWh and satisfied the earlier 10.2 kWh goal. The 7 A option cost less but delivered less service. This supports priority over cost. Both goals can benefit from the same charge. The report checked the winner but missed two failed partial candidates.
- `joint_week` verified 18/18 in 33.63 s. Two placements each used two generated pulses and a placement-specific LP0/LP1 guide across three recovery crossings. The selected later pulse restored 0.10 kWh, including 0.09528 kWh PV. The lowest-score rival used the same placement and pulse with no material priority difference. Evidence for a real sacrifice comes from `reserve_trade`. The separate household supply screen can propose a sequence below the automatic floor. Exact LP2 and replay still enforce protected recovery.

**Corrected partial-service defect.** In `distinct_deadlines`, the all-off and 6 A best-effort attempts both solved the two service stages optimally. Native `exact_D` then returned infeasible. In `preferences.add_terms` the nonnegative readiness credits after the first deadline were bounded by cumulative delivery minus 0.20 kWh of expired work. The stock at that boundary implied only 0 and 0.194925 kWh delivered respectively. Even zero credit violated the row. This deterministic constraint error could eliminate the only useful option under tighter supply.

The isolated `research/lp-f5-service` copy keeps service optima locked in priority order. For best effort, include the LP credit offset only when earlier service locks already imply sufficient cumulative delivery. Otherwise the delayed onset of that reward is nonconcave. Use the existing exact chronological score on verified candidates, with the original tranche boundaries, in those cells. No target, score definition, cap, verification tolerance or ordinary model changes.

**Final regression.** `lp-f5-service-20261214-193310-659.zip` passed both synthetic requests. The original verified 4/4 best-effort candidates, including OFF and 6 A. The 7 A and 8 A results were preserved and 8 A still won at 10.3979 kWh. At a 1.75 kW connection with 0.30 kW passive load, 2/2 verified. The selected 6 A command reached 10.298425 kWh. The 10.6 and 10.2 kWh targets retained shortfalls of 0.301575 and 0.005075 kWh respectively. OFF remained diagnostic. The physical supply bound proved full service impossible in these examples. Failure of an all-off command alone would prove only a fixed-sequence result.

**Evidence and scope.** The two ZIP manifests match all 29 consolidation and 30 service source files in the extracted archives. The service reference matches the SHA-256 of consolidation `evidence/results.json` (`7f9301670bf06b4a3811010983615f9f5da8ff7ee44df041c2fc48ce49282a91`). This was a static review of existing runs. The six retained suites and historical matrix belong to the coverage build. The final change was checked on the two affected requests. No production admission or live behavior has been verified by this research.

**Carry forward.** One contract must cover original service, authority, incumbent retention, independent verification and handover. Concurrent manual completion and reserve recovery, multiple active goals, changing recovery chronology, conflicting partial service and multiple flexible jobs need explicit general rules and acceptance cases. Keep restricted failures unresolved unless independent evidence proves more. Neither a synthetic proof gate nor a detached comparison establishes a general route. F6 owns formal specification and review. F7 owns implementation and verification under separate authorization.

### Local evidence and execution

External development root: `$env:USERPROFILE/.codex/project-data/EnergyManager`. Research worktree used for later compact LP studies: `$env:USERPROFILE/.codex/worktrees/lp-f11-baseline/EnergyManager/energymanager`; use the recorded manifests rather than assuming any worktree is still at its original revision. Python environment: `environments/py313/Scripts/python.exe` beneath the external root. Four prepared input envelopes: `runs/readiness-507-four-case-preflight/inputs/case-001.json` through `case-004.json`. Earlier input preparation: `runs/lp-prepared-01`.

The evidence names in section 4 are the exact uploaded report/log names in the research conversation; they may differ from the original filenames in the local run directories. Keep original `manifest.json`, `report.md`, `results.json`/JSONL, `verification.json`, traces and source hashes. This record summarizes them rather than copying all raw results into the repository. Where an original directory name was not established, use report title/date and the matching manifest; do not invent a path. Early numerical summaries are rounded and some archived strategy labels vary between work packages. Letters A/B/C are local to each experiment, not globally interchangeable.

For this research workflow, Codex work packages were explicitly implementation-only (or analysis-only for F5.0): static inspection permitted; no execution of code, tests, solver or benchmark by Codex. Supply local commands and output locations; user executes and returns evidence. Do not rerun archived MILP or unrelated experiments. Do not poll/wait for CI in chat. Preserve the user's ability to understand and direct material architectural decisions. Use bounded, incremental experiments, record outcomes even when unsuccessful, and update this reference when decisions change.
