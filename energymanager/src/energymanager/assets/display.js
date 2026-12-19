// Conversion belongs at the UI boundary. API/configuration values retain their units.
export function watts(kilowatts) {
  return kilowatts === null || kilowatts === undefined || !Number.isFinite(Number(kilowatts)) ?
    '—' : String(Math.round(Number(kilowatts) * 1000) || 0);
}

// Internal ESS/HA/archive power stays positive for AC discharge; only the UI reverses it.
export function essDisplayPower(value) {
  if (!Number.isFinite(value)) return null;
  return value === 0 ? 0 : -value;
}

// Display the recorded billing peak, never the tariff floor or a forecast/permission ceiling.
export function monthlyPeakWatts(state) {
  const reading = state.demo ? null : state.live_inputs?.readings?.monthly_peak_kw;
  const age = (Date.parse(state.now) - Date.parse(state.observation?.at)) / 1000;
  const demoCurrent = state.demo && age >= -5 && age <= (state.policy?.measurement_max_age_seconds ?? 30);
  const value = state.demo ? demoCurrent ? state.observation?.monthly_peak_kw : null :
    reading && (reading.display_current || !reading.issue) ? reading.value : null;
  return value !== null && value !== undefined && String(value).trim() !== '' && Number.isFinite(Number(value)) && Number(value) >= 0 ?
    Number(value) * 1000 : null;
}

export function powerText(text) {
  return String(text ?? '').replace(/(-?\d+(?:\.\d+)?)\s*kW\b/g,
    (_, value) => `${watts(value)} W`);
}

// Keep raw readings and exceptions in evidence. Only format the text shown on screen.
export function userMessage(value, fallback = 'Something went wrong. Check Diagnostics.') {
  const text = String(value ?? '').trim();
  if (!text) return fallback;
  if (/^Forecast (unavailable|rejected):/.test(text)) return 'Forecast unavailable. Check the forecast sources.';
  if (/actuator unavailable:/i.test(text)) return 'Device control unavailable. Check the connection in Home Assistant.';
  if (/^Daily energy unavailable:/.test(text)) return 'Daily totals unavailable.';
  if (/^Archive history unavailable:/.test(text)) return 'Couldn’t load older readings.';
  if (/^(.+?): .+ \(state=.*read_at=/.test(text)) {
    const sensor = text.split(':')[0].split(' ').at(-1);
    const reason = text.includes('watchdog limit') ? 'Reading out of date' : 'Reading unavailable';
    return `${reason}. Check ${sensor} in Home Assistant.`;
  }
  if (/^(\w*(Error|Exception)|StorageUnavailable|Traceback|HTTP \d{3})\b|^<(!doctype|html)|^['"]\w+['"]$/i.test(text)
      || /[A-Z]:\\|https?:\/\/|\/(?:config|data|usr|tmp)\/|sqlite3\.|JSON object|invalid JSON/i.test(text)) return fallback;
  return powerText(text);
}

export function dailyEnergyRows(summary, key, state) {
  const {now, policy: {timezone}} = state;
  const date = new Intl.DateTimeFormat('en-CA', {timeZone: timezone,
    year: 'numeric', month: '2-digit', day: '2-digit'}).format(new Date(now));
  const current = summary?.date === date && summary.timezone === timezone && !!summary.demo === !!state.demo;
  const estimate = state.daily_estimate;
  const baseline = estimate?.date === date && estimate.timezone === timezone && !!estimate.demo === !!state.demo ? estimate : null;
  const prediction = baseline?.kwh;
  const capture = baseline ? `${baseline.kind === 'midnight' ? 'Fixed midnight estimate' : 'First available estimate'}; captured ${evIncidentTime(baseline.captured_at, timezone)}.${baseline.partial ? ' Based on partial recorded coverage.' : ''}` : 'Daily estimate not yet available.';
  const definitions = {
    grid: [['→', 'import', 'Grid import'], ['←', 'export', 'Grid export']],
    solar: [['∿', 'solar_ac', 'AC solar'], ['⎓', 'solar_dc', 'DC solar']],
    ess: [['→', 'ess_charge', 'ESS AC charge'], ['←', 'ess_discharge', 'ESS AC discharge']],
    house: [['', 'house', 'Household energy']], ev: [['', 'ev', 'EV charging energy']]
  };
  const number = value => Number.isFinite(value) ? value.toFixed(2) : '—';
  return definitions[key].map(([symbol, name, label]) => ({symbol, label, name,
    actual: number(current ? summary.kwh?.[name] : null), predicted: number(prediction?.[name]),
    partial: current && !!(summary.channels?.[name]?.partial ?? summary.partial), capture,
    source: current ? summary.channels?.[name]?.source ?? summary.power_source ?? summary.source : '',
    error: current ? summary.channels?.[name]?.error ?? (key === 'grid' ? '' : summary.power_error ?? '') : '',
    recordedAt: current ? summary.channels?.[name]?.as_of ?? summary.as_of : null}));
}

export function connectionIcon(connected) {
  const label = connected === true ? 'Connected' : connected === false ? 'Disconnected' : 'Connection unknown';
  const mark = connected === false ? '<path d="M3 3L21 21"/>' : connected !== true ?
    '<text x="16" y="9" stroke="none" fill="currentColor" font-size="10">?</text>' : '';
  const status = connected === true ? 'connected' : connected === false ? 'disconnected' : 'unknown';
  return `<svg class="connection-icon ${status}" viewBox="0 0 24 24" role="img" aria-label="${label}"><title>${label}</title><g fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M8 3v5m8-5v5M6 8h12v3a6 6 0 0 1-12 0zm6 9v4"/>${mark}</g></svg>`;
}

export function evIncidentTime(value, timezone) {
  return new Date(value).toLocaleString('en-GB', {timeZone: timezone,
    day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit'});
}

export function notificationStatus(value) {
  return {delivered: 'Phone alert sent to Home Assistant',
    local_only: 'No phone set up for alerts',
    retrying: 'Retrying phone alert',
    waiting_for_retry: 'Phone alert if recalculation fails'}[value] || '';
}

export function evFaultText(incident, timezone) {
  if (!incident || ['recovered', 'acknowledged'].includes(incident.status)) return '';
  const at = evIncidentTime(incident.detected_at, timezone);
  const status = {pending: 'EV charging stopped', rebooting: 'Waiting for the charger to restart',
    verifying: 'Checking whether charging resumed', unresolved: 'EV charging stopped · check the charger'}[incident.status];
  return `${status || 'EV incident'} · ${at} · ${userMessage(incident.reason, 'Check the charger.')}`;
}

export function entityState(entity) {
  if (entity.unit === 'kW' && entity.state !== '' && Number.isFinite(Number(entity.state)))
    return `${watts(entity.state)} W`;
  return `${entity.state || ''}${entity.unit ? ' ' + entity.unit : ''}`;
}

export function settingScale(field) {
  if (!['number', 'integer'].includes(field.kind)) return 1;
  if (field.path.endsWith('_kw')) return 1000;
  if (field.path === 'policy.capacity_eur_kw_month') return 0.001;
  return 1;
}

export function settingLabel(field) {
  return settingScale(field) === 1 ? field.label : field.label.replace(/kW\b/g, 'W');
}

export function displaySetting(field, value) {
  return value === null || value === undefined || value === '' ? '' : scaleDecimal(value, settingScale(field));
}

export function storedSetting(field, value) {
  return value.trim() === '' ? null : scaleDecimal(value, 1 / settingScale(field));
}

function scaleDecimal(value, scale) {
  // Shift the decimal exponent to avoid showing e.g. 0.0045000000000000005.
  const places = scale === 1000 ? 3 : scale === 0.001 ? -3 : 0;
  const [coefficient, exponent = '0'] = String(value).toLowerCase().split('e');
  return Number(`${coefficient}e${Number(exponent) + places}`);
}


export function goalStatus(goal, now) {
  if (goal.status === 'reference_required') return 'Update Manual SoC';
  if (goal.kind === 'trip' && Date.parse(goal.deadline) <= Date.parse(now)) {
    return goal.return_at && Date.parse(goal.return_at) > Date.parse(now) ? 'Underway' : 'Awaiting return';
  }
  return goal.shortfall_kwh > .001 ? 'Shortfall' : goal.status === 'met' ? 'Scheduled' :
    goal.status === 'unknown' ? 'EV SoC unknown' :
    goal.status === 'progress_unavailable' ? 'Progress unavailable' : 'Waiting';
}

export function journeyEnergyKwh(goal, policy) {
  return goal.distance_km * policy.consumption_kwh_per_100km / 100;
}
