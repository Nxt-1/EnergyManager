# Verification evidence

[Scope](ARCHITECTURE.md) · [Storage](RUNBOOK.md#local-development-workspace-and-completion-based-cleanup) · `checkpoints/storage-migration-2026-11-13/migration.json`

## Credential migration and isolated exports

[Credential fixtures](../tests/test_credentials.py) exercise migration, failed writes, backup recovery, tampering, acknowledgement and reset. [Diagnostics tests](../tests/test_diagnostics.py) exercise login failure, cancellation and legacy data protection. Run [the contention benchmark](../tools/diagnostics_benchmark.py) with `--events 41040 --large-candidates` on a disposable cluster. A local Windows run exported 77 synthetic decisions with 1,049,104 encoded bytes each in 6.02 s, preserving all candidate bytes. The longest fake actuator interval was 1.015 s against a 1 s period. No replans were attributed to the export. This does not establish the failure mechanism or timing on a live installation.

## 6.2.26

The 1–8 November backup records 20 starts with a 16 A limit after a selector change. The go-e reported at least 100 W on 15 one-phase and three three-phase starts. The other two stopped after 8 and 32 seconds without observed delivery. The earlier controller waited at least 31 seconds between selector and start requests. These observations and the [later 6 A trials](#ford-puma-and-go-e-evidence) do not compare reliability at today's timing.

[Synthetic controller tests](../tests/test_goe.py) check both directions, 6 A before selection, a requested 16 A setting before start, updated targets, failed writes and OFF during a write. [Application tests](../tests/test_v6_application.py) check phase readiness after the setting changes, full rated power at the start guard and the pending restart during plan handover. No installation test.

## 6.2.25

The [synthetic go-e tests](../tests/test_goe.py) interrupt the confirmed stop after 55 s in both directions. Permission, car or charger feedback clears the countdown and planning credit. The selector stays put at 59.999 s after recovery and changes once at 60 s. Tests also cover feedback during the 6 A command, a queued 100 W reading replaced by zero, and transition states 22 and 23 before and after the selector command. The [same-phase tests](../tests/test_ev_same_phase.py) retain the 2 s restart limit.

## 6.2.24

The [scheduled start tests](../tests/test_v6_application.py) leave 5 Wh for a 33 Wh load with the EV idle, both with and without a peak grant. They check a valid start, a missed deadline, explicit ASAP and the connection limit. The [fake Bosch tests](../tests/test_appliance_runs.py) change import, input freshness and elapsed time during the final read. They also restart a queued request with an old fractional curve.

The [recording tests](../tests/test_appliance_profiles.py) save and average a cycle with changes at 5.000001 and 5.000002 seconds, with and without a 0.123456 second trim. They check both edges, integrated energy and planner acceptance. The planner still rejects a submicrosecond edge.

## 6.2.23

The [reserve tests](../tests/test_v6_service.py) start a 10 kWh battery at 19% with a 20% automatic minimum and recovery inactive. At the test prices, no solar or insufficient surplus leaves it idle. A 1.7 kW surplus for 15 minutes stores 0.39525 kWh after losses. The planner uses 0.29525 kWh and keeps 2 kWh. With slower charging, an early high price cannot justify discharge below reserve. After two hours of sun the plan can serve a 3.1 kW household and appliance load on a 2.4 kW connection without a new peak grant. These fixtures use [independent replay](../src/energymanager/v6/replay.py).

The [joint recovery test](../tests/test_v6_service.py) checks that all three EV goals are met with 4 kWh credited. Recovery moves the queued appliance from minute 5 to minute 10 and delays EV charging despite the higher bill. Two verified EV stops nine microseconds apart met the same goals. Fixed commands test their distinct energy totals and the recovery case within 10⁻⁹ kWh, independently of which schedule a timed search retains.

## 6.2.22

The [local Home Assistant test](../tests/test_ha_subscription.py) interrupts the WebSocket heartbeat during active battery discharge. With HTTP still available, the protective 0 W request reaches the fake device before reconnection. Dispatch resumes from fresh measurements. [Writer tests](../tests/test_hardware_settings.py) cover rejected and accepted requests, duplicate suppression, reconnect under the lock, revoked control and blocked charge and discharge targets.

## 6.2.21

The [synthetic P1 test](../tests/test_ess_surplus.py) keeps inverter output at 2 kW with 5 Wh left in the quarter. At 500 W export, 1.5 kW of local demand still requires protection. At 2.2 kW export, 6.2.20 requested 2.5 kW of discharge. The corrected controller requests zero, including when export exactly matches output. The EV import baseline stays at zero.

## Google EV calendar

The [synthetic calendar checks](../tests/test_google_trips.py) use disposable PostgreSQL and a loopback provider. A weekly drive cancelled eight days ahead stayed absent when the date entered the planning window, including after a restart. Incomplete reads retained the previous plan within its original coverage. A complete empty read, a calendar switch and a disconnect withdrew the old requirements without copying drives.

The [editor checks](../tests/test_calendar_http.py) cover Google instances, stale edits, series changes and reverse drives. [Referee checks](../tests/test_referee_calendar.py) cover a missing return, a lost response, restart, retry after outbound departure and Google reminder edits. The [routed application fixture](../tools/offline_e2e.py) produced exactly two drives for one match. Both the 42 km outbound and 47 km return entered the accepted seven-day plan. The standard fixture also passed. No real OAuth, provider, hardware or reminder delivery is exercised.

## 6.2.18

**December replay.** Fresh planning from the 26 December export, with its original charger model, 240-second allowance and no prior schedule, produced all 95 commands of the earlier two-window proposal as the second edit. The comparison used the reference only after generation. The full score fell from 23.95819 to 23.74382 for that edit. Further changes brought the first session forward from 05:40 to 23:25 the night before, kept noon and reduced the full score to 22.93473. Both sessions used one phase at 6 A. The independent 168-hour replay verified in 7.89 seconds on the test PC.

| Forecast for the week | 6.2.17 | 6.2.18 |
|---|---:|---:|
| EV starts | 56 | 7 |
| Required goals met | 7/7 | 7/7 |
| Added EV energy, kWh | 13.62156 | 13.62156 |
| Bill, EUR | 31.35847 | 31.08587 |
| Stock-adjusted cost, EUR | 23.12223 | 22.84963 |
| Highest planned import quarter, kW | 4.072 | 2.165 |

Final EV and ESS energy remained 34.18826 and 15.36 kWh. The already recorded monthly peak did not change. Predicted costs and local timings give no guarantee of installed performance.

**Placement order.** Under the same fixed EV commands, both versions verified the same 56 of 529 legal appliance combinations and agreed on every verified score and bill. Twelve tied for best. The original enumeration reached one at position 342. The new proposal order reached one first in both input orders. This check covers a particular fixed EV schedule, without a claim of global optimality.

**Paired checks.** Across 237 offline comparisons with 6.2.17, verified results increased from 159 to 182. None was lost. Thirteen stayed unresolved. The remaining 42 kept their independent, partial or automatic outcomes. The 140 small cases supplied 17 gains in ESS recovery and eight more in score. The 36 harder cases supplied 19 new verified plans. The other four new results came close to time limits. On the largest winter case 15 seconds failed twice and 30 seconds left less than half a second before the search cutoff. Both 45-second runs verified with room to spare. A failed trial cannot prove infeasibility.

**Trade-offs.** With the December Puma calibration, the previous start at snapshot time preceded handover. At 240 seconds the later 23:25 start passed the remaining delivery check at the same bill and energy, losing 0.000023 on readiness. On a summer week at 30 seconds the 21-start option beat the previous 16-start plan with lower cost and peak. At 15 seconds the previous version had 79 starts. Fewer starts alone do not decide selection.

**Stopping and limits.** On five longer trip replays, moving precharging between visits and stopping repeated current variants reduced mean time from 48.63 to 10.79 seconds with identical commands, costs and energy. Both offline application fixtures passed. Mixed and winter benchmarks verified. The permission benchmark remained unresolved on both versions with the same snapshot at 120 seconds. All 267 V6 and 162 frontend tests passed locally. The complete Python run passed 1,409 of 1,410 tests with no skips. Windows denied the workspace process lookup on both revisions.

**Joint schedules.** [Synthetic controls](../tests/test_v6_search.py) cover fixed and movable cycles, exact deadlines, future starts, calibrated charging, sequential and concurrent requests, retention and cancellation. [Settings tests](../tests/test_settings.py) cover old files, revision conflicts, demo isolation and independent restart requirements. The [search contract](specifications/OPTIMIZATION_MODEL.md#exploring-complete-schedules) preserves full-horizon replay, priorities and authority.

| [F7 cases](research/V6_F7_CASES.md#owners-and-status) | Coverage for this release |
|---|---|
| 01–02 | Calendar, source validity and expiry rules are unchanged. Replay and capture tests cover DST, invalid inputs and historical digests. |
| 03–05 | Each new order uses a fresh joint solve and physical checks. Mixed controls compare both ESS floors, solar priority and time to recover. |
| 06–08 | Trip withdrawals and unknown returns, startup, calibrated delivery, checked handover, worker loss, expiry and cancellation. |
| 09–11 | Manual refinement, permission reviews and partial service keep their own search paths. Service and authority tests check shortfalls, credits and conflicting goals. |
| 12–15 | Continuity, forecast changes and economic reversals compare readiness, care, valuation, headroom and the existing ceiling on optional energy. |
| 16–18 | Four winter limits, conditional grants, fixed and running profiles, movable starts, independent audit and retention after interruption. |
| 19–20 | Explanations still yield to planning. Application and offline fixtures cover both stores, restart, activation, faults, notifications and export. |

## 6.2.17

**P1 boundaries.** The 24 and 27 December exports and calibration trace showed four decreases 5.3–6.2 seconds before a clock boundary at the available sampling resolution. Replaying changes at observation times preserved closing totals of 29.5, 13.25, 9 and 244.25 Wh. The next quarters opened with 1.5, 0, 0 and 8 Wh respectively. The last total then advanced to 11.25 Wh. These times describe the recorded observations. They do not establish the meter's clock offset or a billed peak change.

**EV continuity.** The [27 December incident replay](#6214) reproduced the roughly 90-second stop on 6.2.16. With the same recorded inputs, reconstructed grid updates and accepted plans, 6.2.17 requested 6 A on all 71 decisions, including 51 previously at zero. This comparison checks the command, leaving physical response unverified.

**Synthetic checks.** [Meter, planning and charger tests](../tests/test_p1_meter_control.py) cover missing or inconsistent reset evidence, late totals, connection loss, current readback lag, full rated exposure and a 90-second P1 wait on each phase setting. Both simulated go-e sessions stayed at 6 A without further writes. [Prospective protection](../tests/test_ev_start_coverage.py) also checks the next quarter's remaining budget.

## 6.2.16

**Measured EV power.** The 27 December Puma and go-e traces starting at 13:33:58 and 14:09:00 UTC provide one pass on each phase setting. The first run stopped after capturing all one-phase points. The second supplied all three-phase points. Each integer current from 6 to 16 A contributed nine charger readings in the stable part of the step. The [22 medians](../src/energymanager/ev_power.py) give a mean absolute error of 4.1 W when withholding each of the 198 readings in turn. Rated power gives 328.6 W, a single fitted factor 94.9 W and a factor per phase 42.5 W. These readings measure consistency within one session. Grid voltage, battery conditions and other vehicles can change the result.

**27 December replay.** All four offline plans met seven goals each. The 12:47 capture used its original 240 s budget. Both versions requested 1 phase and 6 A at the start. Across the week, the calibrated forecast allocates about 11 h 26 min of positive power instead of 9 h 39 min to deliver 11.99 kWh to the battery. Applying the measured powers to the original commands predicts only 10.13 kWh. The application independently verified both schedules. All four archived 6.2.12 decisions still validated under their original model and were rejected against calibrated inputs. The [controller tests](../tests/test_ev_power.py) retain full-rated electrical checks during starts and steady operation. The [P1 wait](#6217) was addressed separately.

**Frozen comparison.** The baseline was `5aacb04`, with the same solver as 6.2.14. Frozen input, eligibility, prior state and budgets matched apart from the power model. Each plan had to pass the normal checks. No simulated later battery stock or peak was copied from the original schedule.

| Full run | Results with calibration |
|---|---|
| 003 | Eight goals met and five starts. Comparing continuity before individual blocks also restores five starts at 15 s. |
| 004 | Thirteen goals met, 20 charging blocks versus 18, same nine interruptions. Cash cost rose €0.129. Four deadlines fail if the original commands deliver the measured power. |
| 005 | Eleven goals met at 3.5 and 4 kW with eight starts. At 3.5 kW the quarter peak fell from 3.484 to 3.398 kW, cash cost fell €0.407 and aggregate energy above ordinary caps rose 0.679 kWh. The 2.5 and 3 kW cases kept partial service separate from proposals requiring review. |
| 19 December | Nine goals met. Lower optional EV delivery left 1.397 kWh more in stationary storage. |

**Coverage and limits.** On the [20-case map](research/V6_F7_CASES.md#owners-and-status), cases 01–02 retain calendar and input rules. Cases 03–08 check balances, recovery, trip stock, ramps, worker and handover. Cases 09–15 cover priorities, supplied and generated economic choices and the two partial-service limits. Cases 16–18 cover the four winter ceilings, joint appliance work, certificates and retention at interruption. Cases 19–20 retain strategic ESS diagnostics and application lifecycle. The comparison used 35 matched pairs, plus eight pairs run in alternating order at restricted budgets. Totals include synthetic controls, worker runs and forced interruptions.

At a fixed 6 A, the three 207 Wh requests with 10–11 minutes available correctly returned partial delivery of 176–182 Wh after the start delay. Allowing 7 A met the 11-minute request. A 1.75 kW physical connection with 300 W of house demand still limits the car to 6 A. The 005 automatic plan at 3.5 kW had more total current movement, 134 A versus 39 A across the week. The two-second 003 run missed its cutoff once and passed twice on repeat. The five-second 005 worker retained the first checked plan in the final run and two repeats. Earlier trials missed the cutoff. The 15 s worker found the cheaper plan. None of these timings guarantees live response. The configured and routed synthetic application fixtures passed with local fake endpoints and disposable PostgreSQL databases.

## 6.2.15

[Connection and recovery tests](../tests/test_database_recovery.py) used private PostgreSQL 18.7 databases, loopback HTTP and simulated devices. They blocked a read-only server with saved master On, terminated one connection and suspended all connections to a test database. Both permitted stops ran independently. With EV hands-off only the ESS clear ran. Retry and restart left master Off until explicit enable. [Startup checks](../tests/test_configuration_bootstrap.py) also covered missing, invalid and unreachable logins, redaction and blocked actions.

Local headless Edge loaded the standalone page and native card with simulated HA, saved a file setting and recovered into a private demo. The installed wheel opened an archive written by 6.2.14 without changing saved controls, activation, evidence or events. The [synthetic benchmark](../tools/diagnostics_benchmark.py) exported 2,000,000 events in 52.8 seconds. An independent count matched all selected events. The largest interval between simulated control ticks during export was 1.018 seconds and the export caused no replans. These checks do not qualify installed hardware or production load. See `checkpoints/postgres-6215.md`.

## 6.2.14

The 27 December export from 6.2.12 recorded 70 control decisions with 131 W of import over 121 seconds. The inverter initially supplied 374 W. The requested setting climbed from 500 to 1,840 W. With the recorded device readings, accepted plans and reconstructed P1 updates, 6.2.14 held 500 W across all 70 decisions and requested zero on the next grid reading (2,673 W export). EV requests matched throughout. The 6.2.13 comparison matched the original ESS target at 70 of 71 decisions, with one difference during the brief increase hold. This replay checks control output under fixed inputs. It cannot predict the physical response or establish why the P1 reading stopped changing.

[Synthetic tests](../tests/test_ess_surplus.py) exercise a rising and falling inverter response, both grid directions, the signed charging input, metadata, input recovery, reconnection, the stock floor and independent peak intervention.

## 6.2.13

[Synthetic daily energy checks](../tests/test_daily_energy.py) compare incremental readings to a fresh read across duplicates, late arrivals, midnight and gaps. [Fake P1 checks](../tests/test_grid_energy.py) cover timeout, recovery and invalidation. [Estimate tests](../tests/test_energy_prediction.py) exclude stale readings from new estimates. [Frontend checks](../tools/frontend.test.mjs) cover independent row status and local timestamps. A local browser test on both dashboards retained values across an archive timeout and a failed HTTP request. Successful recovery cleared the warning except for the deliberately missing DC PV reading.

On a local PostgreSQL 18 fixture, 331,200 synthetic readings over 23 hours exceeded the previous five-second deadline. The new reader rebuilt the day in four reads (6.2 s total). Five subsequent 30-second updates read 240 rows each and took 24 ms at the median. A fresh rebuild exactly matched the updated totals and coverage. These are local timings. Evidence in `runs/ui-overhaul/release-6.2.13`.

## 6.2.10

[Synthetic frontend checks](../tools/frontend.test.mjs) cover the Bosch finish clock and native history, midnight and year boundaries, calendar dates, daylight saving changes and exact original evidence. Local browser fixtures exercise both dashboards with US English and Belgian Dutch settings. See `runs/ui-overhaul/release-6.2.10`.

## 6.2.9

[HA](../tests/test_ha_subscription.py)

## 6.2.8

[Alerts](../tests/test_notification_queue.py)

## 6.2.7

[ESS setpoints](../tests/test_hardware_settings.py)

## 6.2.6

[Dishwasher gaps](../tests/test_appliance_runs.py)

## 6.2.5

[Ramps](../tests/test_goe.py) passed without current updates.

## 6.2.4 EV feedback

[Comparisons](research/EV_FEEDBACK_624.md)

## 6.2.3 EV meter timing

26 Dec replay restored 6 A at 43% (`test_ev_start_coverage.py`, `test_v6_application.py`).

## 6.2.0 EV and ESS feedback

24 Dec replay held 8 A through stops (`checkpoints/ess-control-620.md`).

## Washer forecast and quarter reserve

The 6.1.18 offline replay used the 24 accepted washer recordings, 15 minute-spaced
start offsets each and synthetic snapshots every five minutes from measured start.
With each wash withheld, 12.9% of the initial allowance was available for release
with at least five minutes left. Using earlier recordings only, 19 washes gave
13.1%. No tested quarter needed more than its remaining allowance plus spent
positive departures (0.01 Wh tolerance). Offsets repeat the same traces. The
five-minute planner idle interval, solver time and actual consumption can change
what is usable. The development sample has no known dryer overlap. This is neither
a site measurement nor a guarantee against peaks.

Frozen comparisons used the same means on 6.1.17 and the candidate. Only the
candidate interpreted the allowance. Four synthetic winter weeks (Darks 30,
Eco 40, Whites 40 and 60) took 51.31 versus 55.93 seconds combined. Both delivered
26.4 kWh per week with unchanged cash, final stocks and peaks. All four retained
the requested allowance. Largest peak process memory was about 1.1 GiB on both.
Native mean edges still grow with history. For Darks 40 at higher household load
with no initial PV, the baseline search ended unresolved at both 12 and 36 second
budgets. Trying the later steady start produced verified service in 4.5 seconds
with 0.783 kWh protected. A synthetic recovery, appliance and EV conflict left
zero of 150 Wh available. Service, recovery, start and cash matched, while elapsed
time rose from 4.18 to 6.78 seconds. Partial retention needs additional allocation
solves. Timings are individual Windows runs, not stable performance estimates.

[Case coverage](research/V6_F7_CASES.md#owners-and-status) for this change:

- 01–03 and 17 exercise frozen native demand, partial quarters, gaps, aggregation,
  unchanged appliance opportunities and separated measurements.
- 04–05, 09–11 and 13–16 cover service, recovery, available headroom,
  financial ranking and unchanged peak proof. Compare full, partial and zero reserve.
- 06–08, 12 and 18 exercise the later EV start, competing deadlines, restricted
  budgets, independent audit and retention. Trip, protocol, takeover and preference
  rules are unchanged.
- 19–20 retain existing strategic search and lifecycle tests. No new strategy,
  store schema, controller command or planning trigger. The full regression suite
  covers unchanged paths. No separate live or both-store commissioning replay.

See the private development workspace under `runs/washer-reserve/` for
`history.csv`, frozen requests, `baseline-*.json`, `final-*.json` and the
qualification record in `checkpoints/washer-reserve.md`.

## Automatic washer recording

The [ready alert](specifications/APPLIANCES.md#washer-ready-alert) passed synthetic tests for armed and unarmed washes. The running application sent a single HTTP request per wash to a local HA test server, once via a notify entity and once via a phone action. Each arrived 180 seconds after the simulated spin. The armed recording continued to its high-confidence result. The unarmed wash created no recording. [Recorder tests](../tests/test_washer_recording.py) also cover late evidence, a dryer load, measurement gaps, remapping and queued delivery across restart. These checks do not establish live phone delivery or reliable separation of all shared loads.

Offline replay on the washer branch based on 6.1.10 used a disposable SQLite store, a synthetic clock and an idle reading before each exported trace. In chronological order, the recorder consumed raw measurements with the supplied program grouping and thresholds. Saved labels, trims, membership and interruption flags were withheld. For seven short tails, simulated sensor unavailability ended observation after the measured evidence. A service restart closed the remaining unfinished trace.

All 24 usable runs contributed once. The initial split of 14 high, five medium and five fallback matched the retrospective comparison. Run 24 had no final spin and remained excluded. All spin times matched within 0.001 s and initial energies within 0.001 Wh of the comparison. The final median moved one fallback endpoint by about 0.16 s. This is regression evidence from the development set. The export contains neither timed completion beeps nor known dryer overlaps. Synthetic tests exercise those load guards, missed measurements, restarts, correction, deletion and frozen plans. See `checkpoints/washer-recording.md` and the private `runs/washer-recording/` replay.

The 6.1.12 upgrade replay seeded isolated SQLite stores from the same export with synthetic identities, timestamps and sensor mapping. Application startup converted all 22 saved selections (12 high, five medium, five fallback). Total selected duration decreased by 5,535 seconds and energy by 24.7 Wh. Outstanding runs 19 and 25 joined once at high confidence and interrupted run 24 stayed excluded. All five program averages matched the contributing selections. A second path through 6.1.11 preserved a manual correction and a removal. Both paths preserved raw samples and later edits through restart. Synthetic tests also cover partial writes, nonzero starts, unsafe evidence and frozen plans. See `checkpoints/washer-endpoints-6112-launch.md` and the private `runs/washer-endpoints-6112/` replay.

## 6.1.0 EV continuity

In the 6.0.15 offline replay of the December export, the search produced seven Sunday charging starts even without the previous plan. Rounding power requests below the charger's 1.38 kW minimum produced intermittent 6 A commands. The search missed continuous alternatives that the existing scoring rules preferred. All 16 single-run alternatives tested on 20 or 25 December improved the total score while delivering the same EV energy and meeting all nine goals. Only three reduced stock-adjusted cost. See `checkpoints/ev-fragmentation-20261219.md` and `research/ev-fragmentation-20261219/comparisons.json`.

The [interruption comparison](specifications/OPTIMIZATION_MODEL.md#provisional-search-sequence) was tested offline against 6.0.19 at `235e463`. The original three experimental proposals and the adaptive search were separate arms. All three used the same frozen inputs and time limits. The export retained its prior proposal. Reconstructed historical cases 001–004 used 0.93 AC efficiencies and a 4 kW automatic setting.

| Input | Forecast interruptions before / after | EV delivery kWh | Cash change EUR | Stock-adjusted change EUR | Peak kW before / after |
|---|---|---:|---:|---:|---|
| December export | 21 / 3 | 12.970 | −0.666 | −0.030 | 1.31 / 1.31 |
| 001 | 15 / 0 | 11.143 | +0.003 | +0.003 | 5.15 / 3.25 |
| 002 | 62 / 4 | 27.444 | −0.005 | −0.005 | 2.55 / 2.55 |
| 003 | 68 / 4 | 23.134 | −0.002 | −0.002 | 2.37 / 2.37 |
| 004 | 72 / 9 | 94.880 | −0.518 | −0.518 | 1.13 / 1.67 |

Both experimental arms selected the same commands at 30 seconds and the original 120 or 240 seconds. All targets held and scores improved. The export's seven Sunday starts became one. Lower final ESS stock accounted for most of the export's cash difference. Case 001 cost about 0.27 eurocent more. Case 004's higher peak remained within existing authority. At five seconds all five retained verified plans, with continuity improvement on the export only. Under synthetic contention the export also kept its original plan at five seconds.

`tests/test_v6_continuity.py` covers the adaptive choices around running and queued appliances, trip boundaries, partial delivery, recovery order, peak certification and rejection. Two equal-cost merges were found while the tighter fixed deadline retained the split. The one-second recovery comparison still prefers an 18-second offset to 19 seconds despite later full restoration.

In six five-minute rolling comparisons and four extensions there were no additional executed restarts. Two optional solar traces delivered 0.160 and 0.183 kWh more across replans. Forecast cash rose by 3.14 and 2.82 eurocents, with stock-adjusted changes of +0.25 and −0.48 eurocent. Equal delivery in one comparison does not fix later optional purchases. These are synthetic and historical observations. See external `runs/ev-continuity-610/review.md` and `checkpoints/ev-continuity-610.md` for the [20-case](research/V6_F7_CASES.md#owners-and-status) assessment and limits.

## 6.0.15 referee departure reminders

Offline checks covered delayed synchronization, retries, rescheduling and user overrides for outbound referee drives. [CI and publication](https://github.com/Nxt-1/EnergyManager/actions/runs/50309086858) passed at `48f896f`. See `checkpoints/referee-reminder.md` for image provenance and test limits. Live Google notification delivery remains unverified.

## 6.0.2 ESS measurement gaps

`tests/test_ess_gap_budget.py` extends the [directional delivery checks](research/V6_PACKAGE_1.md#f7-implementation-and-verification) with a timed outage, resumed demand, asymmetric AC limits, export, replacement, restart and exhaustion. Check that the gap remains unmeasured, only the affected overlap consumes each budget, and missing history or invalid bounds still block it. These are offline checks.

## 6.0.1 strategic explanation regression

`tests/test_decision_export.py::test_19_nonempty_ess_explanation_survives_restart_and_export` exercises the diagnostic worker after synthetic acceptance, checks the unchanged accepted reference and reopens SQLite. The dashboard summary omits the detailed comparison, which must survive in the decision download with its typed intervention. On 6.0.0 the same case reports `Unknown evidence record Intervention`. The check does not exercise live devices or recover missing reports.

## Qualification history

**16 December 2026 · F7 closed.** [F6](research/V6_PACKAGE_4.md#approval-and-delivery-boundaries) approved the target. [F7](research/V6_F7_CASES.md#final-f7-assessment) verified all 20 cases within representative offline scope. The ledger records intermediate failures, their resolution and the remaining limits. [F5](research/V6_PLANNER_RESEARCH.md#f5-consolidation-assessment) remains research evidence. Release-image identity, actual installation compatibility, recovery and live behavior require the [separate F8 gates](research/V6_F8_WORK_PLAN.md).

## EnergyManager 5.0.0

Published `5fa13cbb` on 29/11/2026. The [main CI run](https://github.com/Nxt-1/EnergyManager/actions/runs/46204582006) passed 999 Python tests, frontend checks, configured/routed offline fixtures, package and container build. [Image publication](https://github.com/Nxt-1/EnergyManager/actions/runs/46204582275) succeeded. The release checkpoint at `runs/v5-release-5.0.0/release-checkpoint.md` carries the bundle/image hashes and isolated wheel identity. Windows full run had 997 passes, a baseline tasklist access denial and one legacy EV progress loop failure that passed focused and ordered reruns. The Linux result is the target-platform release gate.

Configured and routed subscription fixtures on the exact release published in 116.547 and 116.335 s under the 120 s request budget. They used 2,019 and 2,023 intervals, validated accepted plans, exercised fake controls and recovered durable activation. The frozen active-ramp case re-published in 115.430 s. The release correction retained a checked continuation seed while leaving the primary search unrestricted. Coverage includes admission, JSON-safe feedback metadata, ESS source attribution and actual deployment-option bootstrap behavior. These are synthetic runtimes and device events. Installation, migration and realized savings remain unverified.

## Live measurement settling (offline)

Synthetic checks on a draft based on `1f8fafa` interleaved AC Solar, P1, EV and ESS updates through the HA subscription. Both planner routes admitted a pending plan while Solar led P1. The house estimate withheld a −101 W residual, recovered to 0 W at −100 W and left independent EV counter credit and other valid measurements available. Fake actuator and P1 readbacks verified that additional EV headroom required P1 evidence after the measured ESS response. SQLite and an isolated PostgreSQL 18.7 store returned the same source and mixed-gap graph data. The shared dashboard tests exercised recent and archived trace merging and source attribution.

See `checkpoints/live-measurement-settling.md` in the external development workspace for the checkout, actual checks and environment limits. The exercise used synthetic measurements and endpoints.

## P1 quarter rollover

At 00:30 on 2 December 2026 the controller carried 0.664 kWh from the previous quarter across the P1 reset. It used 0.865 kWh while P1 showed 0.201 kWh, triggering a false ESS peak override. The [fix](https://github.com/Nxt-1/EnergyManager/commit/19c7e6775737ee4ff11b6ca4dc7e599920c00803) passed [main CI](https://github.com/Nxt-1/EnergyManager/actions/runs/46908773655) and shipped in 5.0.11. See `checkpoints/p1-quarter-rollover.md` for offline checks and `checkpoints/ev-calendar-cutover.md` for publication evidence.

## V5 seed canonicalization and transfer

The retained commissioning audit on 5.0.2 (`a1cca4b`) found 199 row violations after canonicalization and zero in the native seed. A bounded replay on the same revision and protocol-2 digest reproduced both counts. On HiGHS 1.15.1 the canonical hint was rejected and the raw hint was accepted. Both returned independently valid plans at EUR 82.957269. The original evidence is in external `runs/readiness-warm-start-seed-audit/` and `runs/readiness-warm-start-historical-20261130-221249/`. The repeat is in `runs/arch-038-protocol-2-replay/`.

The 5.0.5 baseline rejects retired protocol 2. Labelled protocol-3 fixtures reproduced the EV induced-purchase, ESS import-guard and scoped-grant defects on that baseline. The candidate passes the complete seed matrix checks for those cases, direct purchases and house-only import with a measured prefix. Regression coverage also exercises raw semantic transfer, completion by an unrestricted HiGHS solve, and checked-seed fallback under missed starts, independent validation failures and the request deadline. See the [seed contract](https://github.com/Nxt-1/EnergyManager/blob/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications/OPTIMIZATION_MODEL.md#canonical-results-and-seed-hints) and external `checkpoints/arch-038-warm-start-correctness.md` for the audit and run evidence.

## V5 acceptance by area

- **PostgreSQL / ARCH-029.** `42b2ea5`, `research/arch-029-recorder/REPORT.md` and `runs/v5-release-5.0.0/postgres-recorder.json`. Isolated real PostgreSQL 18.7/Recorder schema 53 verified separate ownership, source/analysis queries, Recorder cleanup and schema independence, bounded asynchronous writes, app recovery and planning exports. Historical queries used independent connections. The release fixture and `runs/v5-stage3/` also exercised pushed P1, the normal V5 worker and acceptance/reopen on a shared synthetic database. Production capacity, retention, native HA migration and cutover remain open.
- **Pushed HA inputs.** `80b07fb` and `checkpoints/v5-pushed-ha-inputs/`. Authenticated filtered subscription and fake HA cases cover quiet health, state loss and resync, slow EV writes with independent ESS, direct P1 and later meter evidence. Installed latency and inverter fail-safe response remain unknown.
- **V5 joint planner and ESS.** `33bfadd`, `runs/v5-stage3/default-selection-checkpoint.md` and `default-selection-paired-summary.json` in the same directory. Covered ordinary V5, bounded manual/advisory, guarded Bosch and required-peak routes, timed 1 A steps/phase changes, durable activation, refill ordering and retained eligible prior authority. Four equal-input synthetic 168-hour cases produced checked plans on both V4.7.4 and V5. Two historical-derived inputs remained unresolved on both and lacked original readback/final-quarter price context. In active ramp, interruptions fell from six to zero under a loose solver bound. Partial PV improved stock-adjusted comparison about EUR 4.08 with a higher cash bill and more terminal EV stock. No general speed, optimality or real savings claim follows.
- **Diagnostics / ARCH-030.** The 4.7.1 packet at `checkpoints/arch-030/implementation.md` covers the two-million-event synthetic contention target and standalone/native downloads. The user reported an installed SQLite export timing out twice at 30 minutes. Source inspection identified full event passes and uninstrumented archive work but did not establish the bottleneck. CLI export succeeded. No equivalent V5 live timing is established.

## ESS reserve historical screen (ARCH-008)

Saved history was analyzable at 2,792 of 2,846 quarter boundaries. Six observed November peak rises had successful discharge service calls but actual discharge at most 0.010 kW. In a separate trace near 20% SoC, about 1 kW fell to near zero while the requested output continued. Delivery above 2 kW at 22% was also seen. These observations support investigating a native limit near 20% and do not establish its effective configuration or all causes of nonresponse. Three successive observed peak rises would have needed at least 0.818 kWh at the meter (0.861 kWh stored at 95%) to hold the prior peak under the recorded load. This is an energy-only lower bound. Compare delivery timing, power availability and inverter mapping before using the reserve.

## Ford Puma and go-e evidence

The [working envelope](specifications/EV.md#ford-puma--go-e-operating-constraints) reflects 15–16 November user tests. Larger reductions, including 2 A/5 s, caused persistent stops. One-amp reductions passed three 30-minute tests, twice at 30 s intervals and once at 5 s. Phase-only testing had 46 successful transitions and one failed three-phase start. Two mixed runs (~119 min) had 28/28 transitions, 480 one-amp drops and 48 direct 6→16 A increases without reported faults or sampled interruption after startup. Small negative samples preceded all 28 restarts. Five-second sampling could miss shorter interruptions. Three-phase extrapolation and hardware uncertainty remain distinct. Ford app/climate recovery established neither cause nor device recovery policy. See `evidence/ev-error-investigation/`.

15 November logs (whole-second resolution) showed about 1–3 s to confirm stop and 0–1 s between selector and start requests.

In the 16 November mixed runs (`20261116T160113` and `20261116T174202`), successful transitions took about 91–93 s overall with 6 A already configured. The first positive power samples appeared about 25–30 s into the block following the restart request. These traces leave application selector readiness, stopped current preparation and the split after the start request unmeasured. The EV charging errors architecture chat `01a1b5ee-a26d-7481-8cfe-f160c58f7efc` retains the analyses. The test automation is in `research/ev-error-investigation/ev-mixed-test.yaml`.

In the 8 November backup, successful 6 A starts without a recorded selector write took a median 34.9 s on one phase (26 starts) and 35.2 s on three (four starts), measured from force request to first sampled delivery. See [EV forecast defaults](specifications/EV.md#planning-forecast).

The separate incident `c29652d93af042009046da0f4315aff3` showed one-phase charging, a planned stop and failed three-phase 6 A delivery. Recovery did not reboot. Hours later manual acknowledgement preceded successful one-phase charging. It does not establish immediate or same-phase recovery. EV-A015 offline evidence in `checkpoints/ev-a015/implementation.md` uses fake device frames, delayed readback, both phase transitions and independent timing/source audit. No live validation of the delivered protocol follows.

### Same-phase interruptions in December 2026

On 21 December the operator ran supervised Home Assistant tests on a Ford Puma Gen-E and a go-e Gemini flex with EnergyManager EV control disabled. Each run below scheduled eight interrupted starts on one phase at 6 A followed by a ninth start with 120 s of permission. The automation sampled about once per second. It waited from confirmed permission to the stop request and from confirmed stop to the next start request. Permission required force 2 and allowed on. For a confirmed stop the tests required force 1, a new allowed-off reading after the stop request, charger status 4, car state 3 or 4 and absolute power below 100 W. The permission entity's on/off intervals include response and sampling delays.

| Test and local trace start | Waits after permission / stop | HA permission on / off | First reading at or below −10 W relative to stop request | Outcome |
|---|---|---|---|---|
| 6D · 21:59:14 | 10 s / 30 s | 12–13 s / 32–34 s | 6.9–9.0 s before | Passed |
| 6E · 22:21:20 | 2 s / 30 s | 4–5 s / 32–34 s | Within 0.1 s after | Ford fault during eighth pause, no ninth start |
| 6F · 22:33:31 | 5 s / 30 s | 7–8 s / 32–34 s | 2.8–3.9 s before | Passed |
| 6G · 22:54:22 | 5 s / 2 s | 7–8 s / 4–6 s | 1.9–4.0 s before | Passed |
| 6G · 23:24:41 | 5 s / 2 s | 7–8 s / 4–6 s | 3.9–4.9 s before | Passed |

Both 6G traces used identical automation settings. All 16 interruptions completed without a reported fault or measurable counter increase. In each run the ninth start reached 1 kW about 26 s after confirmed permission, stayed above 1 kW for the remaining 94 s and added 30 Wh. The runs were separate, with charging between them. The 6E go-e error code stayed zero. Ford reporting lag prevents identifying the triggering interruption. HA timestamps cannot establish the exact electrical sequence or a causal −10 W threshold.

These trials support the [working limits](specifications/EV.md#ordinary-same-phase-starts-and-stops) for ordinary cycling. They establish neither universal minima nor performance after a fault recovery. The tests exercised the charger through HA independently of the EnergyManager actuator and solver. The EV charging errors architecture chat retains the trace analyses. See `research/ev-error-investigation/ev-test-6g.yaml` in the development workspace.

### Protocol 4 offline checks

The matched comparison against 6.1.16 used 27 local cases and four worker runs per revision. See `runs/ev-start-stop-timing/` in the development workspace for `arms.csv`, `goals.csv`, `caps.csv`, input identities and replay evidence. Original historical inputs retain their recorded identities. Derived timing inputs and synthetic cases have no operating authority.

- 004 retained 13/13 goals and both peak maxima. At 120 s the first daily lead fell from 29.46 to 16.71 minutes, cash improved by €0.0741 and 18 blocks remained. At 5 and 15 s that lead fell from 24.21 to 15.00 minutes, cash improved by €0.0534 and 85 blocks remained.
- 005 retained 11/11 automatic service and eight blocks at 3.5 and 4 kW. Two quarter allowances changed by about +21.47 and −18.71 Wh. The net 2.76 Wh increase depends on a fresh proof. At 4 kW the ESS finished 56.58 Wh lower and cash cost fell €0.01652. At 3.5 kW under a 5 s budget the first retained result took 3.174 s against a 3.333 s search cutoff. The separate worker returned in 4.089 s. The lower 2.5 and 3 kW ceilings retained independent partial service and a proposal requiring review.
- In the synthetic independent-grant loop the following quarter has no spare capacity. Protection requests OFF 30 s before reset. Immediate response delivers 600.3 Wh of a forecast 621 Wh. A 30 s response delivers 621 Wh. Outstanding measured power blocks appliance start. The 31 s screening allowance includes one control tick. Neither timing is a measured device guarantee.

Synthetic 207 Wh deadlines, both tariff choices, interrupted first results, the 10 s load edge, stale permission and reconnect checks are offline evidence. Installed operation remains unverified.

### EV forecast timing consolidation (ARCH-037)

EnergyManager [5.0.4 was published](https://github.com/Nxt-1/EnergyManager/actions/runs/46508741819) at `c62a26b`. All 307 scoped tests passed. The configured and routed synthetic fixtures accepted their first plans in 117.004 s and 115.723 s respectively. See `checkpoints/arch-037-ev-timing.md` for the checks, image provenance and [forecast timing evidence](https://github.com/Nxt-1/EnergyManager/blob/c62a26b46547e5a47edaabd5e4e59f3a5bce7159/energymanager/docs/specifications/EV.md#planning-forecast). These checks did not verify installation or live behavior.

## Retained research and baselines

- The synthetic protocol-1 fixture `runs/ev-a015-legacy-proof.json` was produced on 4.7.3 (`bb782b3`). Its provenance and checksum are in `checkpoints/ev-a015/legacy-proof-provenance.json`. Commit `bcbeebf` retained the 130 s phase-transition calculation for [historical replay and audit](https://github.com/Nxt-1/EnergyManager/blob/c62a26b46547e5a47edaabd5e4e59f3a5bce7159/energymanager/docs/specifications/PERSISTENCE.md#decision-evidence-and-activation) only.
- [Forecast restoration (4.0.5)](research/forecast-restoration-verification.json) preserves original source hashes, parity and timing evidence. Its screenshots are retained in [Git at 51fe8c6](https://github.com/Nxt-1/EnergyManager/tree/51fe8c683d0ddb1157cfc5614f7361401b984506/energymanager/docs/screenshots). The public-provider probe used a Brussels reference location, not installation telemetry.
- [Graph history load (4.2.2)](research/graph-history-load-verification.json) records a synthetic archive of 245,924 rows, 61,481 distinct samples and two concurrent queries with measured control heartbeat. This provides a workload and tail-latency reference, not a production latency guarantee.
- `evidence/planner-datasets/` retains original archives and coverage/hash manifests. For the recorded month, `research/historical-battery-care-frequency-full-2026-11-22/` and `research/historical-battery-care-calibration-2026-11-22/` preserve known-stock coverage, historical selection bias, counterfactual assumptions and checked alternatives. The lower-value long-hold rejection boundary was not established. Use these studies without extrapolating annual frequency or realized bill savings. Retained published-4.7.4 comparison is in `research/planning-ha-474-2026-11-21/REPORT.md`.
- Earlier continuity/stock cases and offline performance evidence are recoverable from Git and the migration inventory. A checked time-limited incumbent establishes feasible evaluated service within its scope, with a separate bound/gap. It does not establish optimality. A restricted result cannot prove full-model infeasibility.

## Historical Git references

The [coordination record at 6.1.5](https://github.com/Nxt-1/EnergyManager/blob/6ba41bb1ba023397d20f384a4e01cbb519c8d98e/energymanager/docs/WORK_STATE.md) preserves earlier release commits, workflow links, registry digests and task ownership. For current status use [Work state](WORK_STATE.md).

[4.7.4 report inventory](https://github.com/Nxt-1/EnergyManager/tree/51fe8c683d0ddb1157cfc5614f7361401b984506/energymanager/docs) contains the former browser, package, CI, benchmark and E2E reports. The [publication replay](https://github.com/Nxt-1/EnergyManager/blob/51fe8c683d0ddb1157cfc5614f7361401b984506/energymanager/docs/publication-replay.json) is a rejected diagnostic, not acceptance. The [pre-V4 candidate](https://github.com/Nxt-1/EnergyManager/tree/1d420848cdbb57e50169b552c178947343a5d494/energymanager/docs/history/standalone-candidate) and [V3 archive](https://github.com/Nxt-1/EnergyManager/tree/1d420848cdbb57e50169b552c178947343a5d494/docs) retain historical evidence. The old V4 design/handoff are recoverable at `fc9768e`.
