# Predicting how much battery a drive will use

Status: Deferred

[ARCH-003](../BACKLOG.md#arch-003--trip-energy-calibration) continues from [Phase 1](../specifications/EV.md#passive-consumption-learning). The initial Ford pilot had a narrow winter temperature range. A lower average error could coincide with larger underestimates. Neither weather correction nor planner use is qualified.

## Phase 2 · Deferred planner integration

Freeze one versioned estimate per occurrence and planning snapshot. Use it consistently in readiness, withdrawal, capacity warnings, replay and the UI. Keep [explicit SoC goals and checkpoint rules](../specifications/EV.md#readiness-travel-and-availability). Initially retain the configured kilometre reserve at the fixed rate and show its kWh equivalent. This preserves today's buffer but may buy fewer kilometres in winter. Test a weather-adjusted reserve separately. Deduct only expected driving energy. Show an error range from comparable past forecasts without adding a second buffer.

**Illustration.** At 18 kWh/100 km, an 80 km drive plus 30 km reserve requires 19.8 kWh. If the cold drive is predicted to use 17 kWh, require 22.4 kWh and deduct 17 kWh. The 5.4 kWh reserve stays aboard.

Run in shadow mode. Score each forecast before learning from the outcome. Compare fixed, personal-average, temperature-only and full models on the same matched outings using inputs available when planning. Track missed kilometres, distance errors, mean absolute kWh error, bias, 90th-percentile underprediction and projected reserve shortfalls by weather, length and forecast lead time.

Proposed first review after 50 reliable matched outings. Prefer the simplest model cutting mean absolute error by at least 10% versus fixed without worsening large underestimates or reserve shortfalls. Keep untested conditions on fallback. Require separate approval before activation.

## Further experiments

### Candidate inputs

| Input | Use and reason |
|---|---|
| Distance | Use entered kilometres or the existing resolved distance for planning. Learn from odometer differences even when the driver chose another route. |
| Outside temperature | Use departure air temperature from the [existing Open-Meteo forecast](../specifications/FORECASTING.md). Check against fresh Ford readings. Home weather is a weaker proxy far away. |
| Cold starts | Heating the cabin can cost more per km on short drives. Test parking time and starting battery temperature where known. Use typical conditions for unknown future starts. |
| Driving time and speed | Optional later experiment. Test actual elapsed driving intervals first. Only test previously resolved calendar duration as a weak predictor if it improves future predictions. Ignore it with distance overrides. Never substitute appointment time, unplugged time or instantaneous speed for journey speed. |

[Real-world measurements](https://doi.org/10.1016/j.energy.2021.122028) link cold weather and short journeys to higher consumption. Speed also matters. In [one summer Puma Gen-E test](https://www.autoreview.nl/autotests/id/36442/elektrische-ford-puma-gen-e-2025-actieradius-gemeten-bij-100-en-130-kmh), the car displayed 13 and 23 kWh/100 km at 100 and 130 km/h respectively. Those figures illustrate sensitivity. A route average cannot reveal actual cruising speed.

For a sense of scale, [EV Database's 2024–25 Puma estimates](https://ev-database.org/car/3073/Ford-Puma-Gen-E) imply 13.6 kWh/100 km in mild mixed driving and 19.0 in cold mixed driving. Over 80 km that is a 4.3 kWh difference. These are contrasting scenarios at 23 °C without A/C and −10 °C with heating, a plausibility check only. Applying their full difference to an already season-averaged setting could count winter losses twice.

### Estimator

`drive kWh = km × temperature-adjusted personal kWh/km + temperature-dependent start kWh`

Start with one personal rate. Fit cold and hot slopes around a mild band and a start cost jointly on total consumption. Use regularization to shrink weak effects toward zero and the personal rate toward the configured rate. The distance term includes typical climate use while driving. Only separate climate power from it if reliable driving times add predictive value. Leave driving style and route variability in the personal average and error range.

For distinct scheduled legs allow a second warm-up after hours parked. Use a distance-and-temperature model fitted to whole outings when the number of starts is unknown. Fall back to the configured rate for unsupported conditions or missing weather.

Compare whole outings and separate legs, including missed stops, stationary drift and away charging. Validate remaining energy units, rounding and temperature drift against independent evidence. Preserve the existing routing schedule without new requests. Keep automatic departures and trip diaries outside scope.
