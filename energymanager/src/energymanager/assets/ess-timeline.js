import {currentPowerPlan} from './session-details.js';
import {observedPoints} from './graph-history.js';

// Display order only. The controller and plan have their own authority rules.
const labels = {
  protection: 'Peak protection', recovery: 'Reserve recovery', preparation: 'Peak preparation',
  headroom: 'Creating solar headroom', economic: 'Economic charging', preserve: 'Preserving energy',
  normal: 'Normal operation', unavailable: 'Unavailable'
};
const purposeKeys = new Map([
  ['measured_deficit_forecast_recovery', 'recovery'],
  ['anticipatory_quarter_reduction', 'preparation'], ['quarter_protection', 'preparation'],
  ['forecast_pv_capture', 'headroom'], ['tariff_shift', 'economic'], ['preserve_for_later_use', 'preserve']
]);
const reasons = {
  recovery: 'Restoring the battery reserve after a measured shortfall.',
  preparation: 'Charging in advance to reduce a later grid peak.',
  headroom: 'Supplying power now to make room for expected solar production.',
  economic: 'Charging at a lower price for later use.',
  preserve: 'Keeping stored energy for later consumption.',
  normal: 'Routine solar charging, household supply or idle time.'
};

function reviewPeriods(review) {
  const periods = [];
  if (!Array.isArray(review?.rows)) return {periods, coverage: []};
  let valid = review.status === 'complete' || review.status === 'incomplete';
  for (const row of review.rows) {
    const keys = Array.isArray(row?.purposes) ? row.purposes.map(purpose => purposeKeys.get(purpose)) : [];
    if (!keys.length) {
      valid = false;
      continue;
    }
    const ranges = row.intervention?.periods ?? row.periods ?? [[row.start, row.end]];
    if (keys.includes(undefined) || !Array.isArray(ranges) || !ranges.length) {
      valid = false;
      continue;
    }
    for (const period of ranges) {
      const start = Date.parse(period?.[0]), end = Date.parse(period?.[1]);
      if (end > start) periods.push({start, end, keys, row});
      else valid = false;
    }
  }
  const coverage = [];
  if (valid && Array.isArray(review.coverage)) {
    for (const range of review.coverage) {
      if (!Array.isArray(range) || range.length !== 2) return {periods, coverage: []};
      const start = Date.parse(range[0]), end = Date.parse(range[1]);
      if (!(end > start)) return {periods, coverage: []};
      coverage.push({start, end});
    }
  } else if (valid && review.coverage === undefined && review.status === 'complete') {
    // Older completed reviews covered their entire plan. Partial ones had no gap boundaries.
    coverage.push({start: -Infinity, end: Infinity});
  }
  return {periods, coverage};
}

function operation(reviewed, active, evidence) {
  const purposes = new Set(active.flatMap(item => item.keys));
  const keys = Object.keys(labels).filter(key => purposes.has(key));
  const planned = keys[0] || (reviewed ? 'normal' : 'unavailable');
  if (!evidence) return {key: planned, keys};
  const {mode, flow} = evidence;
  if (mode === 'protection' || mode === 'paused') return {key: 'protection', keys};
  if (mode !== 'tracking') return {key: 'unavailable', keys};
  // A plan describes intent. Only show it over measurements consistent with that activity.
  const expected = {recovery: 'charge', preparation: 'charge', headroom: 'supply',
    economic: 'charge', preserve: 'idle'};
  const key = keys.find(key => expected[key] === flow) || (planned === 'normal' ? 'normal' : 'unavailable');
  return {key, keys};
}

export function essSegments(state, history, start, end) {
  const now = Date.parse(state.now), plan = state.accepted;
  const segments = [];
  const reviews = new Map();
  function append(left, right, key, extra = {}) {
    if (right <= left) return;
    const previous = segments.at(-1);
    const segment = {start: left, end: right, key, ...extra};
    if (previous && previous.end === left && previous.key === key && previous.source === segment.source &&
        previous.incomplete === segment.incomplete && previous.issue === segment.issue &&
        previous.evidence?.mode === segment.evidence?.mode &&
        previous.evidence?.plan_id === segment.evidence?.plan_id &&
        previous.rows?.length === segment.rows?.length &&
        (!segment.rows || segment.rows.every((row, i) => row === previous.rows[i]))) {
      previous.end = right;
    } else segments.push(segment);
  }

  function covered(left, right, review, evidence) {
    const overlaps = period => period.start < right && period.end > left;
    const items = review.periods.filter(overlaps);
    const coverage = review.coverage.filter(overlaps);
    const edges = new Set([left, right]);
    for (const item of [...items, ...coverage]) {
      edges.add(Math.max(left, item.start));
      edges.add(Math.min(right, item.end));
    }
    const cuts = [...edges].sort((a, b) => a - b);
    for (let i = 1; i < cuts.length; i++) {
      const active = items.filter(item => item.start < cuts[i] && item.end > cuts[i-1]);
      const reviewed = coverage.some(range => range.start <= cuts[i-1] && range.end >= cuts[i]);
      const {key, keys} = operation(reviewed, active, evidence);
      append(cuts[i-1], cuts[i], key, {keys, rows: active.map(item => item.row),
        source: evidence ? 'history' : 'plan', evidence, incomplete: !reviewed});
    }
  }

  let cursor = start;
  const pastEnd = Math.min(now, end);
  const missing = {issue: history?.unavailable ? 'Battery strategy history could not be loaded.' :
    'There is no confirmed battery activity for this period.'};
  for (const span of history?.spans || []) {
    const left = Math.max(cursor, span.start), right = Math.min(pastEnd, span.end);
    if (!(right > left)) continue;
    append(cursor, left, 'unavailable', missing);
    const id = span.evidence.plan_id;
    if (!reviews.has(id)) reviews.set(id, reviewPeriods(history.reviews?.[id]));
    covered(left, right, reviews.get(id), span.evidence);
    cursor = right;
  }
  append(cursor, pastEnd, 'unavailable', missing);
  cursor = Math.max(start, now);
  const uncovered = {issue: 'No accepted battery plan covers this period.'};
  if (cursor < end && currentPowerPlan(state, 'ess') && state.plan_authority?.ess !== false) {
    const review = reviewPeriods(state.strategic?.plan_id === plan.id ? state.strategic : null);
    // Join adjacent publication slices without bridging holes in the accepted schedule.
    let from = null;
    for (const interval of plan.intervals) {
      const left = Math.max(cursor, Date.parse(interval.start)), right = Math.min(end, Date.parse(interval.end));
      if (!(right > left)) continue;
      if (left > cursor) {
        if (from !== null) covered(from, cursor, review);
        append(cursor, left, 'unavailable', uncovered);
        from = null;
      }
      from ??= left;
      cursor = right;
    }
    if (from !== null) covered(from, cursor, review);
  }
  append(cursor, end, 'unavailable', state.plan_authority?.ess === false && plan ?
    {issue: 'Battery instructions are currently restricted.'} : uncovered);
  return segments;
}

function localClock(zone, seconds = true) {
  return new Intl.DateTimeFormat('en-GB', {timeZone: zone, day: '2-digit', month: 'short',
    hour: '2-digit', minute: '2-digit', second: seconds ? '2-digit' : undefined, timeZoneName: 'shortOffset'});
}

export function essLane(segments, zone, time) {
  const clock = localClock(zone);
  const start = segments[0].start, duration = segments.at(-1).end - start;
  const buttons = segments.map(({key, start: from, end}, index) => {
    const description = `${labels[key]} · ${clock.format(from)} – ${clock.format(end)}`;
    const left = (from - start) / duration * 100, width = (end - from) / duration * 100;
    return `<button class="ess-block ess-${key}" data-ess="${index}" style="left:${left}%;width:${width}%"
      aria-label="${description}" title="${description}"></button>`;
  }).join('');
  return `<div class="timeline-lane"><small>ESS</small>
    <div class="timeline-track ess-track" role="group" aria-label="Battery strategy">${buttons}</div></div>
    <div class="timeline-labels"><span>${time(start)}</span><span>${time(segments.at(-1).end)}</span></div>`;
}

export function essList(segments, zone) {
  const clock = localClock(zone);
  return segments.map(({key, start, end}, index) =>
    `<button class="ess-item" data-ess="${index}"><i class="ess-swatch ess-${key}"></i>
      <strong>${labels[key]}</strong><small>${clock.format(start)} – ${clock.format(end)}</small></button>`).join('');
}

function plannedReason(key, row, start, end) {
  const energy = row?.intervention?.battery_kwh ?? row?.battery_kwh;
  if (!(Number.isFinite(energy) && energy > 0)) return reasons[key];
  const periods = row.intervention?.periods ?? [[row.start, row.end]];
  const partial = periods.some(([a, b]) => Date.parse(a) < start || Date.parse(b) > end);
  const amount = `${energy < .01 ? '&lt;0.01' : Number(energy.toFixed(2))} kWh${partial ? ' in total' : ''}`;
  if (key === 'preserve') return `Retaining ${amount} for later consumption.`;
  if (key === 'headroom') return `Releasing ${amount} from the battery to make room for expected solar production.`;
  if (key === 'recovery') return `Restoring ${amount} of battery reserve after a measured shortfall.`;
  if (key === 'preparation') return `Storing ${amount} in advance to reduce a later grid peak.`;
  return `Storing ${amount} when electricity costs less for use later.`;
}

function strategyList(items) {
  return `<ul class="ess-purposes">${items.map(({key, reason, charge}) =>
    `<li><i class="ess-swatch ess-${key}" aria-hidden="true"></i><h2>${labels[key]}</h2>
      <p>${reason}</p>${charge ? `<p class="muted">${charge}</p>` : ''}</li>`
  ).join('')}</ul>`;
}

export function essDetail(state, archive, segment) {
  const {key, source, start, end, evidence, keys, rows} = segment;
  const clock = localClock(state.policy.timezone, Boolean(start % 60000 || end % 60000));
  // A compact range can hide a clock change, including the repeated autumn hour.
  const offset = at => clock.formatToParts(at).find(part => part.type === 'timeZoneName').value;
  const when = offset(start) === offset(end) ? clock.formatRange(start, end) :
    `${clock.format(start)} – ${clock.format(end)}`;
  const planned = source === 'plan';
  const prefix = planned ? 'Planned · ' : source === 'history' ? 'History · ' : '';
  let body = `<p class="ess-period muted">${prefix}${when}</p>`;
  if (!source) return body + strategyList([{key, reason: segment.issue}]);
  const missingReview = 'The battery strategy review is incomplete or missing.';
  if (planned) {
    const described = new Set();
    const items = keys.map(purpose => {
      const row = rows.find(item => item.purposes.some(value => purposeKeys.get(value) === purpose));
      const reason = described.has(row) ? reasons[purpose] : plannedReason(purpose, row, start, end);
      described.add(row);
      return {key: purpose, reason};
    });
    if (!items.length) items.push({key, reason: reasons[key] ?? missingReview});
    const plan = state.accepted;
    const capacity = state.capabilities.ess_capacity_kwh;
    const energy = plan.flows.ess_energy;
    if (energy?.length === plan.intervals.length + 1 && capacity > 0) {
      const last = plan.intervals.findIndex(interval => Date.parse(interval.end) === end);
      const stock = energy[last + 1];
      if (last >= 0 && Number.isFinite(stock) && stock >= 0 && stock <= capacity)
        items[0].charge = `Planned charge at the end · ${Math.round(stock / capacity * 100)}%`;
    }
    body += strategyList(items);
  } else {
    const messages = {
      protection: 'Peak protection was active. The meter recorded power supplied by the ESS.',
      paused: 'Peak protection restricted charging. The meter recorded zero AC power.',
      restricted: 'The controller restricted battery operation because inputs were unavailable.',
      unconfirmed: 'The controller requested peak protection. The battery response was not confirmed.',
      tracking: key === 'normal' ? 'Recorded battery operation matched routine use.' :
        key === 'unavailable' ? 'The meter recorded power, but the battery strategy could not be confirmed.' :
        'The measured power direction matched the strategy in the plan at the time.'
    };
    const recorded = {key, reason: messages[evidence.mode]};
    const readings = observedPoints(state, archive, 'ess', true).filter(([at, value]) =>
      at >= start && at < end && Number.isFinite(value));
    if (readings.length) recorded.charge = `Recorded charge · ${Math.round(readings[0][1])}%${readings.length > 1 ?
      ' → ' + Math.round(readings.at(-1)[1]) + '%' : ''}`;
    body += strategyList([recorded]);
    const otherPlans = keys.filter(purpose => purpose !== key)
      .map(purpose => ({key: purpose, reason: reasons[purpose]}));
    if (otherPlans.length) body += `<p class="muted">Planned strategy</p>${strategyList(otherPlans)}`;
  }
  if (segment.incomplete && (planned ? key !== 'unavailable' : evidence.plan_id))
    body += `<p class="muted">${missingReview}</p>`;
  return body;
}
