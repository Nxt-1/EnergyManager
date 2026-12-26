# EV feedback verification for 6.2.4

Compared the [vehicle SoC rules](../specifications/EV.md#vehicle-soc-warnings) against [published 6.2.3](https://github.com/Nxt-1/EnergyManager/commit/088b6dcd76d889609314d2114cdcbc774b9bdbd3) using local fixtures. There was no connection to a vehicle, charger or live Home Assistant instance.

## Charging and recovery

In the December 26 synthetic replay, a five-second outage followed by the same 43% report blocked EV service in 6.2.3. The new version kept permission, counted each go-e increment once and cleared the warning. At 1.38 kW for 85 minutes with 90% efficiency, 43% became an estimated 46.76% on 46.8 kWh. The unchanged vehicle reading produced a warning. A real disconnect followed by missing SoC still withheld EV work. The original December 26 recorded schedule separately replayed at 6 A on both versions. An upgrade from a 6.2.3 synthetic store preserved measured progress and verified an ordinary saved plan.

## Planner comparisons

Against 6.2.3, the [V6 cases](V6_F7_CASES.md#owners-and-status) retain the automatic model, limits and scoring. Cases 02, 06, 08 and 20 cover sensor loss, return, handover and restart. Case 09's override and hypothetical successor were retired. Old overrides cannot authorize execution. Cases 05, 16, 17 and 18 exercise joint service, reserve recovery, grants and verification with automatic or unknown stock. The other cases retain their existing automatic criteria. See `test_ev_feedback.py`, `test_ev_progress.py`, `test_plan_recovery.py` and the V6 suites.

Of 31 paired historical and synthetic runs, 30 returned identical dispatch and outcomes. Only the five-second 005 worker missed its search cutoff on 6.2.3. Two further runs per version returned identical automatic schedules. The narrow timing margin remains. Full 004 retained 18 charging blocks and score −16.825290. Both versions kept the two lower 005 ceiling cases under review and automatic service at 3.5 and 4 kW. This is offline evidence.

For repeatability, the historical cases were 001, 003, 004, 005 and December 19. Both sides used the same saved requests apart from the monotonic start, with the current protocol and the same reconstructed 6 A setting in 001. Other inputs covered tight deadlines, tariff changes, solar, partial service, reserve recovery and interruptions. Comparison excluded the clock-dependent request and schedule identifiers. The initial paired suite took 118.08 and 118.51 seconds in aggregate with peak memory of approximately 152 MB in both. Timing here measures local execution only.
