# Forecasting

**Approved V6 target · [F6 closed 15 December 2026](../research/V6_PACKAGE_4.md).** The published [V5 contracts](https://github.com/Nxt-1/EnergyManager/tree/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications) remain in force. Implementation and verification are pending.

Read [Inputs](INPUTS.md) for source quality and [Appliances](APPLIANCES.md) when changing demand separation.
[Planning](PLANNING.md) owns capture, admission and recalculation.

## Default measured background

The issued default household baseline is a measured constant over a rolling seven days,
refreshed every 30 minutes. With Bosch enabled, pair successful dedicated-meter and
household reads within 15 seconds and subtract the full dishwasher power, including
standby. Actual total-house observations stay unchanged. Persist matching/source/quality
evidence; missing or mismatched readings are not zero. Reuse old raw load samples only
where retained dedicated measurements establish the same entity's contribution. Never
infer idle solely from a missing meter or stretch samples across unsupported gaps.

For an active [profiled wash](APPLIANCES.md#washer-demand-and-reserve), subtract
its matched reading from newly learned background and near-term household correction,
bounded at zero. Preserve raw house, dedicated dishwasher and cumulative grid readings.
Capture adds the remaining mean once to the worker's house series. The separate
allowance carries no forecast consumption. Old background samples are unchanged.

Initial eligibility requires 13 distinct five-minute bins and 3,600 supported seconds. Adjacent
retained points may be joined for at most 315 seconds. Report samples, covered duration,
gaps, seven-day window fraction and source identity. This is an engineering bootstrap,
not a validated representative week. Without a mapped Bosch meter the estimate is
explicitly unseparated. A meter change invalidates a previously mixed forecast. Current
matched observations also separate dishwasher draw from forecast corrections
when idle is confirmed or a [timed profile](APPLIANCES.md#bosch-feedback-and-capture) covers the cycle.

The [appliance contract](APPLIANCES.md#guarded-bosch-execution) owns explicit profile and standby accounting.

## Recovered source and PV installation

The original PV parameters and calibration were recovered from the archived
V4 promotion sources. The [restoration report](../research/forecast-restoration-verification.json)
preserves original source SHA256 checksums and parity measurements. Locate the source
files using the external storage-migration inventory in [Verification](../VERIFICATION.md).

Weather comes from `https://api.open-meteo.com/v1/forecast`, model `knmi_seamless`.
Latitude and longitude come from Home Assistant's existing `zone.home` attributes.
Each plane requests tilted irradiance, temperature, cloud cover and direct/diffuse
radiation, using the original Europe/Brussels timezone and these exact parameters:

| Plane | Peak power | Tilt | Open-Meteo azimuth | Temperature coefficient | Planner channel |
|---|---:|---:|---:|---:|---|
| Front roof | 3,280 Wp | 38° | 50° | −0.0034 / °C | AC |
| Rear roof | 1,640 Wp | 46° | −130° | −0.0034 / °C | AC |
| Rear flat roof | 820 Wp | 13° | −130° | −0.0034 / °C | AC |
| Shed | 6,180 Wp | 9.5° | −40° | −0.0029 / °C | DC |

The original physical model remains:
`cell_temperature = ambient_temperature + 0.0275 × irradiance`;
`power = peak_Wp × max(0, irradiance)/1000 × max(0, 1 + coefficient × (cell_temperature − 25))`.
Ambient temperature is the mean of the previous/current front-roof hourly temperatures,
with the first available temperature used for the first record, as before.

Original empirical calibration version: **2026-10-03-seed**. The archived source describes
front/rear history from 20 August to 3 October 2026; that is preserved historical evidence,
not a newly validated installation measurement. The shed has no empirical adjustment.

| Local ending hour | Front factor | Rear day 239 | Rear day 254 | Rear day 269 |
|---|---:|---:|---:|---:|
| 08–10 | 0.68 | 0.93 | 0.91 | 0.82 |
| 11–12 | 0.81 | 0.93 | 0.88 | 0.91 |
| 13–14 | 0.98 | 0.76 | 0.71 | 0.63 |
| 15–18 | 1.00 | 0.57 | 0.61 | 0.50 |
| 19–20 | 0.57 | 0.54 | 0.45 | 0.52 |

Other hours use factor 1. Rear factors interpolate linearly by day of year and clamp
outside the anchor range, matching the original seasonal behavior. Rear irradiance is
weighted by its 1,640/820 Wp planes. Both corrections blend toward 1 under weak irradiance:
`strength = clamp((irradiance − 75)/275, 0, 1)`;
`applied_factor = 1 − strength × (1 − base_factor)`.

## Time coverage and issuance

Hourly solar values describe the preceding hour. New requests use Unix timestamps so
both occurrences of the autumn clock-change hour remain distinct. Calibration still
uses Brussels local time. Nine calendar weather days provide a buffer for the complete
rolling 168-hour plan, including late-evening starts. This changes coverage handling,
not the selected source, installation parameters or model formulas.

[Open-Meteo's KNMI documentation](https://open-meteo.com/en/docs/knmi-api) describes
KNMI Seamless with ECMWF continuation up to 15 days and preceding-hour solar averages.
The client rejects null/nonfinite required values, duplicate/gapped/misaligned hours,
missing home coordinates and incomplete coverage. Missing production is never filled
with zero or extrapolated.

Retain native time support, including preceding-hour solar averages, constant background or quarter-hour household values as applicable. Preserve original timestamps, units, method and issuance. Check the entire [elapsed horizon](PLANNING.md#horizon-and-events) for contiguous positive-length coverage of each required component and applicable purchase and export rates. A fixed contract rate can cover many periods. Reject stale or future issues, conflicting or missing coverage, nonfinite values and negative demand or production forecasts. Allow valid negative tariffs.

Use elapsed overlap to integrate the represented values. Subdividing an average supplies no finer observation. Preserve actual changes, including changes within five minutes, and keep the original and corrected forecast identities linked. Use the normal forecast throughout. Keep source refresh, household training bins and correction windows independent of LP interval widths.

Weather refresh runs in its own task every 30 minutes, with a 60 s retry after failure. HTTP runs independently of [pushed HA inputs](INPUTS.md#live-input-source) and control. Failed refreshes may use
cached weather only within the configured freshness/coverage limits; the old issuance
timestamp is preserved. Default forecast freshness remains 2 h. Fresh measured ESS
balancing stays available independently of forecast-dependent purchases.

## Comparison model and stored provenance

The recovered **2026-10-04-baseline** time-of-day learner uses up to 35 days of measured
five-minute household evidence. For each local quarter it prefers at least two same-weekday
samples, then three weekday/weekend matches, then three samples for that quarter from any
day. If history is insufficient, use the median of the latest three hours of measured inputs.
This is a comparison model. The rolling seven-day measured constant above is the issued
default. A shortage of usable history is explicit in configured operation.

Persist raw and corrected PV values, plane metadata, load samples, methods and sources,
coverage and issue times. Forecast status exposes freshness, sample support and errors.
[Decision evidence](PERSISTENCE.md#decision-evidence-and-activation) records exactly what
the calculation used. Historical parity and the public provider probe do not establish
live installation forecast accuracy.

## Near-term planning correction

Fresh observations are integrated over a covered 15-minute window against the issued
forecast, separately for house, AC PV and DC PV. A changed net-AC/DC bias of 500 W and
0.1 kWh is material evidence. Queue that measured mean bias for the next periodic
snapshot. Apply it over the first 30 minutes and fade it to zero by one hour. Forecast
estimates are bounded below by zero; raw sensor values, historical learner samples and
weather generation remain unchanged. Decision snapshots/provenance record corrected
assumptions; forecast_bias events record component biases, coverage and queued status.

A constant bias is deduplicated, with at least 15 minutes between corrections. A new
issued forecast resets coverage and rebases the existing correction against the changed
baseline; any bias already represented by that forecast is removed. An unchanged
baseline must not rediscover the same load every weather refresh. Completed power
excursions do not prepare a correction when the current residual has recovered. Read
gaps exceeding the measurement watchdog or invalid readings cannot contribute
covered evidence; gaps clear corrections, which require a fresh successful read.
This correction is provisional short-term persistence, not appliance prediction or
PV calibration.

When no usable dishwasher curve covers uncertain consumption, use measured
household demand for the near-term correction. This includes missing operation
feedback, an unknown start, an exhausted curve and unresolved interruptions.
Remove only the standby counted separately at capture. Without a standby
measurement the full demand remains in the household observation. Never record
a missing reading as zero. A missing dedicated meter does not invalidate a
measured house total. The same coverage, persistence and fade rules apply.

Keep the separately metered correction current where observations match. Switch
back as soon as idle with known standby or a timed cycle is confirmed, even
before the next forecast read. The seven-day background still requires matched
readings and excludes the mapped meter.

New issuances and corrections alone do not request a calculation, cancel work, change
the control revision or invalidate accepted ESS/EV/conditional authority. The next
periodic calculation uses fresh observations, the latest forecast and its supported
correction. Existing manual, structural-event and genuine input-recovery handling
remains. forecast_updated events identify new issuances queued for planning.

Corrected snapshots have a correction-scoped forecast identity. The accepted plan keeps
its original identity and permission scope until replaced; preparing corrected inputs
does not retarget it. A new demonstrated strategy needs its own applicable permission.
Polling, snapshot creation and permission review use the same identity for that new
strategy. Issued raw data remains unchanged; already-corrected snapshots are never
corrected twice. Live ESS balancing and EV power modulation continue under the accepted
plan's existing physical/source/peak/input/charger guards. See
[Planning](PLANNING.md#requests-and-prior-authority).
