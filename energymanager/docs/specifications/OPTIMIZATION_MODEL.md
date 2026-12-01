# Optimization model

The ordinary V5 solver is a joint MILP using the immutable inputs and request deadline in [Planning](PLANNING.md). The [Economics](ECONOMICS.md) specification owns financial valuation and eligibility. Read [EV](EV.md#ev-a015-setpoint-driven-ev-actuator), [ESS](ESS.md) and [Appliances](APPLIANCES.md) when changing physical flexibility.

## Quantities and conservation

Let each interval have actual length `h[t]` in hours. Nonnegative directional routes are in kW and EV/ESS stock in battery-side kWh. Multiply power by duration before adding to stock or a billing quarter. Use separate positive import and export, positive charge and discharge carriers, and the applicable AC/DC conversion efficiencies.

- Allocate available AC solar and converted DC solar to household demand, EV, ESS, export or curtailment. Route DC capture to the battery or the inverter within their respective limits. Count input DC once. Track both conversion losses and the inverter's shared route limits.
- Household demand equals its grid, direct-PV and ESS supply, with the frozen appliance profile added only when applicable. ESS supplies household, EV or export through accounted discharge routes. EV charging equals its direct PV, grid and ESS contributions. Grid import adds household, EV and ESS purchases. Export includes permitted PV and stored-energy output.
- EV stock advances by `EV_efficiency * delivered_EV_AC_kWh - boundary_withdrawal_kWh`. Check the required target at its checkpoint before any associated travel withdrawal. Mark unknown stock until a usable input establishes a new state. Travel and device constraints bound availability independently of goals.
- For each ESS source stock, advance by its AC/DC charge input times charge efficiency, minus its AC delivered output divided by discharge efficiency. Respect starting usable stock, physical/operating minima where applicable, capacity, device and shared limits. Source labels remain reconcilable to the total stock and cannot authorize a flow.
- Grid direction and ESS direction prevent simultaneous opposing flows. Check connection and inverter limits in each actual power segment. Enforce discrete EV current/phase constraints and complete non-interruptible appliance curves. A nameplate or average alone cannot prove a timed action fits.
- In each billing quarter, total import is the measured prefix plus the sum of future import power integrated over interval overlap. Divide by 0.25 h for quarter demand. The monthly variable is at least that month's incurred/floor baseline and every covered quarter demand. Keep the higher future-quarter permission constraints separate from this billing calculation.

### Continuous balances and discrete controls

The following names denote actual interval-average kW. The independent validator
reconstructs these equalities from exposed flows.

```text
AC_STORE = pv_store + grid_store
AC_SUPPLY = solar_dis_ev + grid_dis_ev + solar_dis_house + grid_dis_house
          + solar_dis_export + grid_dis_export
DC_TO_AC = dc_invert * eta_AC_discharge
CHARGE = AC_STORE * eta_AC_charge + dc_store * eta_DC
DISCHARGE = AC_SUPPLY / eta_AC_discharge

H = pv_house + grid_house + solar_dis_house + grid_dis_house
EV_AC = pv_ev + grid_ev + solar_dis_ev + grid_dis_ev
pv_ev + pv_house + pv_store + export + curtail
      = forecast_AC_PV + DC_TO_AC + solar_dis_export + grid_dis_export
dc_store + dc_invert <= forecast_DC_PV

ESS_solar[t+1] = ESS_solar[t] + h[t] * (
    pv_store * eta_AC_charge + dc_store * eta_DC
    - (solar_dis_ev + solar_dis_house + solar_dis_export) / eta_AC_discharge)
ESS_grid[t+1] = ESS_grid[t] + h[t] * (
    grid_store * eta_AC_charge
    - (grid_dis_ev + grid_dis_house + grid_dis_export) / eta_AC_discharge)
```

Include converted DC in the AC inverter output limit and allow either converter input
or output in an interval. Bound DC charge and total battery-side charge/discharge
separately. A charging battery may accept allowed DC and AC together, subject to
its combined rate. ESS source trajectories are nonnegative usable stocks above the
snapshot's stock origin. The sum plus origin gives total stock. At positive planned
discharge, check the resulting ordinary SoC floor. Starting below the floor keeps
the measured stock and allows recovery charge, subject to [ESS limits](ESS.md#stock-and-operating-limits).

Use mutually exclusive active one-phase and three-phase modes with integer current.
For each mode, bind current between configured minimum and maximum times activity.
The steady requested AC kW is `phase_count * voltage * amps / 1000`. Predicted
delivered power can differ through command transitions. A plan's start-curve decision
is discrete. Convolve the reviewed Bosch profile with each eligible start by exact
time overlap and guard the entire affected period against the run's peak ceiling.
Check the full profile even if duration used for the user's deadline is shorter.

The V5 joint route includes grid-origin ESS support for EV and eligible export from ESS. Reconcile meter causality independently of dispatch names. The implementation attributes EV metered demand to direct grid-to-EV plus the induced portion `min(PV_to_EV, grid_to_house)` where applicable. Where that contribution is positive, cap EV stock at the higher of the configured normal SoC and the applicable known required target in its eligible charging window. Check the analogous induced ESS quantity for quarter protection and distinguish PV allocation from extra meter import. The independent validator reconstructs these contributions, checks each quarter envelope and verifies any scoped grant against its causal service. See [permissions](ECONOMICS.md#peak-authority).

## Required work and objective

With known initial EV stock `E0`, targets `T[k]` and cumulative known prior withdrawals `W[k]`, the cumulative required-charge envelope is `L[k] = max(0, max(T[i]+W[i]-E0 for i<=k))`. Let `Q[k] = L[k] - L[k-1]` with initial envelope zero. Later or duplicate targets only add work if they increase the envelope. Physical feasibility still depends on routes, rates, availability and permissions.

Use cumulative battery-side delivered charge `S(t)`, including eligible measured credit. Each tranche receives `clip(S(t)-L[k-1], 0, Q[k])`. Encode the piecewise linear cap and saturation separately from dispatch flows. Attribute delivery once, in earliest required order. Unknown connection/stock boundaries and goal revisions follow the inputs and work continuity rules. A credit or source label grants no permission.

The ordinary search minimizes financial comparison plus a continuity term and a battery-care term, less the bounded required-readiness reward. Weights and policy meanings are in [Economics](ECONOMICS.md#v5-preference-terms).

- **Continuity.** Count a new active segment after a waiting gap within the same valid availability episode after earlier work. Include confirmed phase-transition work as active. Unknown or away states break the accounting episode. Preserve actual entered activity at handover.
- **Readiness.** Integrate each credited tranche over its fixed reference duration, normalizing by total original work and that tranche's reference window. Endpoint trapezoids supply the solver coefficients. With initial measured work `S0`, current objective preference is based on additional credited work over the starting constant. Only legitimately attributable required work contributes. Original release and deadline references persist across recalculations. Partial progress earns partial credit.
- **Battery care.** With `s` the fraction of known EV capacity and `b` the knee weight, use `g(s) = (max(0,s-0.80) + b*max(0,s-0.95))/(0.20+0.05*b)`. For applicable required-target fraction `r`, the exposure rate is `lambda * (g(s) - (1-ratio)*g(min(s,r)))`. Derive the reachable required cap backwards within the known segment without crossing an intervening withdrawal. Use piecewise-linear epigraph rows, trapezoids on pre-withdrawal stock and elapsed days for integration. The event audit splits around changes in actual predicted charge and curve boundaries. The two score views retain their attribution and time basis.

The model charges neither a generic monetary wear cost nor a separate strict scarcity proof for ordinary V5. Meter/source limits and hard required goals remain binding.

## EV event representation and audit

Build legal command paths over the interval grid. Carry the [shared EV forecast](EV.md#planning-forecast) through partial intervals, phase transitions, same-phase restarts, expected delivery startup and pending commands. Use zero delivery while stopped. Link ordinary V5 command choices to exact forecast power integrals and local overlap fractions, including elapsed energy during a downward ramp. The compatibility search uses the same phase clock and reconciles each negotiated profile's ramp and quantity endpoint within its original budget. Validate source, stock, connection and converter limits at relevant subsegments. The separate chronological audit verifies power, energy and local overlap against the frozen evidence.

A restricted EV prefix, predicted phase choice or approximate initialization can produce evidence only for its scope. Never reuse its bound as a global proof. Validate each feasible seed against the intended full execution contract before retaining it. Checked continuation seeds follow the last required work increment and prefer matching currently selected phase where feasible. For a large cold start with required work due late, a bounded continuation seed fixes EV commands over the full grid and uses the ordinary score with ESS routes available. When an idle-ESS continuation yields no checked candidate, retry its EV commands with ESS routes available within the same seed budget. The primary model searches without the seed restrictions. Limits for local proof/seed attempts share the whole request deadline.

## Search and outcomes

Compile the joint model and, where ESS reserve recovery is active, establish the earliest feasible constrained refill prefix before the ordinary score. See [due refill](ESS.md#reserve-recovery-and-refill). Preparation, bounded seed candidates, primary HiGHS search and final validation share one deadline. The primary score combines all ordinary terms. There are no separate ordinary solves to improve solar opportunity, current/phase pattern, continuity or care after the primary. The solver and independently evaluated score must agree within their respective tolerances. Compare score and bound only in the same units and objective scope.

On large grids without forecast solar in the wait window, a bounded seed can certify grid refill by attaining the physical and authorized quarter upper bounds at every prefix endpoint through full recovery. Check the seed on the full horizon with the original required goals and independently validate its trajectory. If it cannot certify the prefix, keep the staged refill search. A certified seed remains available during the ordinary search, whose EV commands and other storage allocations remain open within the certified refill limits.

Check matrix feasibility, variable bounds/integrality, then independently check route/stock conservation, subinterval device power, authorization, quarter totals, required service, and score calculations. Preserve best independently checked incumbents and scope. Full exact-model infeasibility can trigger the compatibility routes in [Planning](PLANNING.md#route-selection). Restricted feasibility search failure, missing data, time limit and an independently rejected result each have separate meanings. A checked incumbent may be usable with an unresolved gap. Absence of such a candidate leaves only still-usable prior authority under the application admission rules.

### Canonical results and seed hints

Requirement: ARCH-038

Canonicalization preserves the physical decisions and their feasibility. For the V5 EV quarter indicator, integrate direct and induced purchases with the actual interval hours. For the ESS indicator, include direct purchase energy and the interval guard for house import while the PV-to-ESS mode is active, even if the realised PV-to-ESS flow is zero. The measured prefix belongs to the ceiling rows. Keep the feasible scoped grant choices from the solver.

Check both the native and canonical seed against every effective seed row, column bound and integrality declaration at the solver's feasibility tolerance. Record changed columns and residuals. Reject a native vector that fails this check. If a canonical adjustment fails it, retain the matrix-checked native vector for the independent trajectory checks.

Construct a primary hint from unmodified native values with matching semantic identities on the frozen inputs. Match interval, resource, quarter, scoped grant and score-tranche context as applicable. Include a command only when its interval and phase/current identify the same decision in both graphs. Omit ambiguous columns and graph-local arcs without an established match. The hint supplies initialization to the unrestricted primary. Its submission or acceptance does not establish a checked plan. Keep the independently checked seed available within the original request deadline if the hint or primary search produces no better checked plan.

## Compatibility audit

Use the [compatibility source and permission policy](ECONOMICS.md#v4-compatibility-policy) for the guarded calculation. Its zero-delivery readiness prefix comes from the same frozen EV forecast as ordinary V5. Keep the exact effective snapshot and candidate context for every comparison.

### Causal grid purchase and optional capture

At each known required deadline `k`, let `B[k] = target[k] + withdrawals_before[k] - initial_EV` and `S[k]` be cumulative eligible non-grid EV battery energy through that checkpoint. Total direct EV grid battery energy is at most `max(0, max_k(B[k] - S[k]))` plus the final integer dose when there is a positive causal deficit. No positive deficit means zero rounding allowance. The allowance is minimum supported phase count × voltage × minimum current × EV efficiency × longest interval hours / 1000. A sub-tolerance deficit cannot unlock a full increment. Independently audit that causal limit using each candidate's own source ledger and effective service targets. Later PV cannot justify unused direct grid purchases.

The above-normal solar probe uses the checked normal ceiling or required reference stock, whichever is higher, through the tested opportunity. The later replacement witness can then use the physical maximum. Require at least the candidate's terminal EV, ESS-solar and ESS-grid stocks and no more aggregate grid import on the same frozen horizon. Permit the exceptional window only after the applicable later replacement problem proves infeasible. Retain the accepted service, required-reference quarter ceilings and rolling audit when adopting or refining a checked candidate. Recheck all affected rolling origins after a bounded repair, including any newly violated origin within the same deadline.

### Continuity and source certification

Use one configured whole-plan comparison and cash allowance (starter EUR 0.02) against the selected economic reference for continuity work. Carry the reference across windows and retries. Preserve required outcomes, original constraints and previously checked window bounds. A running-task correction prefers changing the finish, then changing current from the tail. Try a different phase for the required task only after same-phase required service is proved infeasible. Retain the known authorized remainder on an unresolved search if it still passes live guards. The legacy operational score weights starts at 10, phase changes at 5 and absolute power variation at 0.1. An active phase switch also counts as a restart. Preserve the earlier useful required-delivery preference where it does not trade away service or physical, permission or economic benefits.

The bounded minimum-grid certificate holds the selected modes, applicable non-grid/storage allocations and quarter import limits. Preserve readiness and checked continuity/transition scores. Independently validate all retained candidates, including after certification. A scoped optimum establishes only its stated scope. An unfinished continuity review or restricted failed candidate can be archived without invalidating a checked plan or proving that a pause is necessary.

### Cautious deadline evidence

Use the full issued forecast for nominal economics. For the next known required deadline, build a separate witness that credits only 80% of remaining usable future PV. Apply the haircut once before conversion/storage. Existing measured delivery and known stock retain their ordinary credit. Preserve separately conserved protected future household stock with zero initial quantity. It serves household demand and protected reserves without becoming EV stock. Respect actual availability, supported current and phase, held commands, intermediate requirements/withdrawals, measured quarter prefix, accepted appliance timing and causal source/peak limits. Audit nominal and cautious candidates in their own contexts.

Keep checked fallback activation, progress and reservations scoped to the requirement. Live control may select that fallback using measured progress and the stored authority. First activation requests an ordinary recalculation. A prior fallback can survive an unverified refresh only with matching scope, capabilities, policy and appliance context, usable forecast and repeated audit. A timeout or restricted-prefix failure does not establish a margin shortfall. Where the full cautious model proves a margin-only shortfall and nominal service is feasible, keep the current permitted peak and warn in-app. Send one deduplicated phone notice per goal, deadline and destination. Retry failed delivery, and clear the warning when service margin returns or the goal is fulfilled or removed. Nominal shortfall retains the normal permission process.

The configurable desired completion lead time (starter 15 minutes) is a readiness preference and diagnostic. It neither increases the required quantity nor replaces the 20% cautious-PV test.
