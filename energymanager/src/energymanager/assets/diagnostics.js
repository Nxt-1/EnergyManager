import {previousPlanStatus} from './planning-activity.js';
import {historyReading} from './ha-history.js';
import {publication} from './market.js';
import {dayFirst, localDateTime, localInstant, localRange, localStamp, localText, parseDayFirst, validLocal} from './date-time.js';
import {notificationStatus, userMessage} from './display.js';

const duration = seconds => Number.isFinite(seconds) ? ` · ${seconds.toFixed(1)} s` : '';

export function calculationLabel(row, currentId) {
  switch (row.disposition) {
    case 'accepted': return row.id === currentId ? 'Current schedule' : 'Accepted';
    case 'adoption_candidate': return 'Candidate';
    case 'expired_candidate': return 'Expired candidate';
    case 'rejected': return 'Rejected';
    case 'rejected_stale': return 'Superseded';
    case 'expired': return 'Expired';
    default: return (row.disposition || 'Unknown').replaceAll('_', ' ').replace(/^./, c => c.toUpperCase());
  }
}

export function decisionActions(issue, esc) {
  const peak = issue.kind === 'collective';
  const label = peak ? 'Allow higher peak' : 'Accept new deadline';
  if (issue.state === 'rechecking') {
    return `<p role="status">Rechecking against current measurements…</p><button disabled>${label}</button>`;
  }
  if (issue.state !== 'pending') return esc(issue.state);
  const id = esc(issue.goal_id);
  return `<button data-approve="${id}">${label}</button>` +
    (peak ? ` <button data-reject="${id}">Refuse</button>` : '');
}

export function diagnosticsAttention(state) {
  if (state.planning_failure || state.error || state.ev_incident?.status === 'unresolved') return 'error';
  let tone = '';
  for (const issue of state.display_issues ?? state.issues) {
    if (['collective', 'conflict'].includes(issue.kind)) {
      if (['pending', 'rechecking'].includes(issue.state)) tone = 'pending';
    } else if (issue.state === 'pending' && issue.proposed_peak_kw) {
      tone = 'pending';
    } else return 'error';
  }
  return tone;
}

const seriesLabel = name => ({
  load_samples: 'load', background_samples: 'background', measurement: 'measurement', observed: 'observation'
})[name] || name;

export function coverageWarnings(coverage, dataset) {
  if (!coverage) return 'Coverage information is unavailable.';
  const {omissions = {}, boundary = {}, series = {}} = coverage;
  const warnings = new Set();
  if (dataset && coverage.selected_records === 0) warnings.add('No records in this period. Choose another period.');
  const decisions = omissions.corrupt_sensitive_or_unsupported_decision;
  if (decisions) warnings.add(decisions === 1 ? '1 decision was omitted.' : `${decisions} decisions were omitted.`);
  if (omissions.unresolved_predecessor) warnings.add('An earlier decision is missing from this export.');
  if (omissions.accepted_baseline_unavailable || (boundary.applicable && !boundary.accepted_decision_included)) {
    warnings.add('The accepted schedule before the start is unavailable.');
  }
  if (boundary.applicable) {
    for (const kind of boundary.missing_observation_context || []) {
      warnings.add(`No ${seriesLabel(kind)} before the start.`);
    }
  }
  const gaps = Object.entries(series).filter(([, stats]) => (dataset ? stats.selected_gap_count : stats.gap_count) > 0);
  if (gaps.length) {
    const names = new Intl.ListFormat('en').format(gaps.map(([name]) => seriesLabel(name)));
    warnings.add(`Sampling gaps over 5 minutes occurred in ${names} history.`);
  }
  for (const [key, count] of Object.entries(omissions)) {
    if (!count) continue;
    const [reason, source] = key.split(':');
    switch (reason) {
      case 'unsupported_event_field':
      case 'corrupt_sensitive_or_unsupported_decision':
      case 'unresolved_predecessor':
      case 'accepted_baseline_unavailable': break;
      case 'missing_or_unsupported_table': warnings.add(`No usable ${seriesLabel(source)} history.`); break;
      case 'sensitive_or_invalid_sample': warnings.add(`Some ${seriesLabel(source)} samples were omitted.`); break;
      case 'invalid_timestamp':
      case 'invalid_observation_timestamp': warnings.add('Some records have invalid timestamps.'); break;
      case 'excluded_event_kind':
      case 'invalid_event_json':
      case 'sensitive_or_unsupported_event': warnings.add('Some events were excluded. See Download coverage.'); break;
      default: warnings.add('Coverage is incomplete. See Download coverage.');
    }
  }
  return [...warnings].join(' ');
}

function fileSize(bytes) {
  if (bytes < 1000) return `${bytes} bytes`;
  return bytes < 1000000 ? `${(bytes / 1000).toFixed(1)} kB` : `${(bytes / 1000000).toFixed(1)} MB`;
}

// The archive keeps microseconds. Date.parse alone can collapse distinct boundaries.
function micros(value) {
  const fraction = value.match(/\.(\d+)/)?.[1] || '';
  return Date.parse(value) * 1000 + Number(fraction.padEnd(6, '0').slice(3, 6));
}

function elapsed(microseconds) {
  const parts = [];
  for (const [unit, scale] of [['day', 86400], ['hour', 3600], ['minute', 60]]) {
    const count = Math.floor(microseconds / (scale * 1e6));
    if (count) parts.push(count + ' ' + unit + (count === 1 ? '' : 's'));
    microseconds %= scale * 1e6;
  }
  if (microseconds) parts.push(microseconds / 1e6 + ' s');
  return parts.join(' ');
}

export function periodLabel({start, end}, zone) {
  const seconds = [start, end].some(at => micros(at) % 60000000);
  return `${localRange(start, end, zone, seconds)} · ${elapsed(micros(end) - micros(start))}`;
}

const meterLabels = {
  grid_import_kwh: 'P1 · Grid import', grid_export_kwh: 'P1 · Grid export', ev_total_kwh: 'go-e · Charger total',
  heat_pump_indoor_kw: 'Heat pump · Indoor unit', heat_pump_outdoor_kw: 'Heat pump · Outdoor unit'
};

export function collectionSummary(market, now, zone) {
  const today = localDateTime(now, 'Europe/Brussels').slice(0, 10);
  const feeds = ['price', 'load', 'solar', 'wind'].map(key => market['current_' + key]);
  const current = feeds.filter(row => row?.day === today && row.last_success && !row.error &&
    ['complete', 'partial', 'checking'].includes(row.state));
  const latest = feeds.map(row => row?.last_success).filter(Boolean).sort().at(-1);
  const next = new Date(Date.parse(today) + 86400000).toISOString().slice(0, 10);
  const row = market.current_tomorrow;
  const state = row?.day === next || row?.failed_day === next ? row.state : null;
  const gaps = market.history_price?.coverage?.missing;
  const partial = current.filter(row => row.state === 'partial').length;
  return [current.length + ' of 4 Elia feeds current' + (partial ? ' · ' + partial + ' partial' : ''),
    latest ? 'Updated ' + localStamp(latest, zone, true) : 'Awaiting update',
    publication(state, now, row?.missing),
    gaps == null ? 'History unavailable' : gaps + ' historical price gap' + (gaps === 1 ? '' : 's')];
}

export function marketSummary(market, zone) {
  const stamp = at => at ? localStamp(at, zone, true) : 'pending';
  const lines = [];
  if (market.archive_bytes) lines.push('Market archive ' + fileSize(market.archive_bytes));
  const names = {price: 'Prices', tomorrow: 'Tomorrow’s prices', load: 'Demand', solar: 'Solar', wind: 'Wind'};
  for (const [key, name] of Object.entries(names)) {
    for (const group of ['current', 'history']) {
      const row = market[group + '_' + key];
      if (!row) continue;
      const label = name + (group === 'history' ? ' history' : '');
      lines.push('', label + ' · ' + row.state + (row.dataset ? ' · ' + row.dataset : ''));
      if (row.day) lines.push('Delivery day ' + dayFirst(row.day));
      if (row.failed_day) lines.push('Failed delivery day ' + dayFirst(row.failed_day));
      lines.push('Last attempt ' + stamp(row.attempt) + ' · Last success ' + stamp(row.last_success));
      if (row.error) lines.push(localText(row.error, zone, true) + ' · Retry ' + stamp(row.retry_at));
      const span = row.coverage;
      if (span) {
        lines.push(span.earliest && span.latest ? localRange(span.earliest, span.latest, zone) :
          stamp(span.earliest) + ' – ' + stamp(span.latest));
        lines.push(span.checked + ' of ' + span.days + ' days checked · ' + span.missing + ' missing intervals');
        if (row.deferred_days) lines.push(row.deferred_days + ' days awaiting retry');
      } else if (row.missing && row.state !== 'awaiting publication') {
        lines.push(row.missing + ' missing intervals');
      }
      if (span?.anomalies || row.anomalies) lines.push((span?.anomalies || row.anomalies) + ' rejected timestamps');
    }
  }
  return lines.join('\n').trim();
}

function historySummary(coverage, zone) {
  const total = group => Object.values(group).reduce((sum, row) => sum + row.stored, 0).toLocaleString();
  const {first, last, database_bytes, event_kinds, decision_dispositions, capture} = coverage;
  const period = first ? localRange(first, last, zone) : 'No dated history';
  return [period, total(event_kinds) + ' events', total(decision_dispositions) + ' decisions',
    fileSize(database_bytes) + ' source', 'Captured ' + localStamp(capture.backup_completed_at, zone, true)].join(' · ');
}

export function consumptionSummary(data) {
  const {journeys = 0, km = 0, kwh = 0, lower_confidence = 0, with_air = 0, errors = {}, excluded = {}} = data;
  const capacity = Number.isFinite(data.capacity_kwh) ? ` at ${data.capacity_kwh} kWh usable capacity` : '';
  const progress = journeys
    ? `${journeys} drives · ${km.toFixed(1)} km · ${(100 * kwh / km).toFixed(1)} kWh/100 km estimated from SoC${capacity}`
    : 'No eligible drives yet';
  const reasons = Object.entries(excluded).map(([reason, count]) => `${reason} (${count})`).join(' · ');
  let quality = `${lower_confidence} lower confidence · ${with_air} with outside temperature` +
    (reasons ? ` · Excluded — ${reasons}` : '') +
    (data.legacy_fit ? ' · Older drives contribute an approximation to the models if capacity settings varied.' : '');
  const scores = [];
  for (const [key, label] of [['forecast', 'Before departure'], ['actual_distance', 'Forecast at actual distance'],
    ['retrospective', 'Retrospective · recorded distance and temperature']]) {
    const row = errors[key];
    if (!row?.count) continue;
    const values = ['fixed', 'personal', 'weather'].map(name => (row[name].absolute / row.count).toFixed(2));
    scores.push(`${label} (${row.count}) — ${values.join(' / ')} kWh`);
  }
  if (journeys && !scores.length) {
    quality += ' · Learning retained. Waiting for the first eligible drive in this comparison.';
  }
  return {progress, quality, scores};
}

export class DiagnosticsPage {
  constructor(root, api, signal, picker, downloadUrl = path => `./api/${path}`, native = false) {
    this.native = native;
    this.root = root;
    this.api = api;
    this.downloadUrl = downloadUrl;
    this.visible = false;
    this.busy = false;
    this.initialized = false;
    root.innerHTML = `<p class="muted">PostgreSQL connected</p>
    <article class="card" id="approval-card" hidden>
      <h2>Needs attention</h2><div id="approvals"></div>
    </article>
    <article class="card">
      <section data-quick>
        <div class="diagnostic-row"><div><h2>Current schedule</h2><small data-plan-time></small></div>
          <a data-schedule class="decision-file primary" download hidden>Download schedule JSON</a></div>
        <p data-contents class="muted" hidden>Full inputs, schedule and available ESS evidence</p>
        <div class="diagnostic-row calculation" data-failure hidden>
          <div><strong class="error" data-failed-at></strong><small data-reason></small></div>
          <a data-attempt class="decision-file" download>Download attempt JSON</a></div>
        <div class="diagnostic-row">
          <button data-recent class="diagnostic-nav">Recent calculations →</button>
          <a data-trace class="decision-file" download>Download recent diagnostics</a>
        </div>
        <small>Includes planning events and errors from the last 30 minutes.</small>
      </section>
      <section data-log hidden>
        <button data-back class="diagnostic-nav">← Diagnostics</button>
        <h2>Recent calculations</h2>
        <p role="status" data-log-status></p><div data-rows></div>
      </section>
      <section data-record hidden>
        <button data-return class="diagnostic-nav">← Recent calculations</button>
        <h2 data-outcome></h2><p data-result></p><p data-recorded></p><p data-identity></p>
        <a data-archive class="decision-file primary" download>Download JSON</a>
      </section></article>
      <article class="card" data-learning hidden>
        <div class="diagnostic-row"><h2>EV consumption</h2><small>Shadow estimates only</small></div>
        <small data-learning-status></small>
        <p data-learning-progress></p>
        <small data-learning-quality></small>
        <div data-learning-accuracy hidden>
          <p>Mean absolute error · fixed / personal / weather</p>
          <small>Only drives scored in the current comparison count. Changing usable EV capacity starts a new comparison.</small>
          <div data-learning-scores></div>
          <small>Weather uses the fixed rate outside the observed range or without a forecast.</small>
        </div>
        <button data-learning-reset class="diagnostic-nav" hidden>Reset learning</button>
      </article>
      <article class="card" data-collection hidden>
        <div class="diagnostic-row"><h2>Data collection</h2>
          <button data-details class="diagnostic-nav">Details →</button></div>
        <div class="collection-row" data-feeds></div>
        <div class="collection-row"><span>Local meters</span><span data-count></span></div>
      </article>
      <section data-collection-detail hidden>
        <button data-close-collection class="diagnostic-nav">← Diagnostics</button>
        <article class="card"><div class="diagnostic-row"><h2>Local meters</h2><small>Last saved in PostgreSQL</small></div>
          <div data-meters></div></article>
        <article class="card"><h2>Elia archive</h2>
          <p>The exact EPEX price reference is unverified. Missing intervals remain open.</p>
          <div data-publications></div></article>
      </section>
      <article class="card"><div class="diagnostic-row">
        <div><h2>Planning dataset</h2><small>Export a period of household history as a ZIP.</small></div>
        <button data-check>Analyze full history</button></div>
      <p data-error class="error" role="alert"></p>
      <p data-inventory></p>
      <form data-form novalidate>
        <div class="diagnostic-period">
          <div><label for="dataset-start">Start</label>
            <div class="diagnostic-entry"><input id="dataset-start" data-start required placeholder="DD/MM/YYYY HH:mm"
              aria-describedby="dataset-range"></div></div>
          <div><label for="dataset-end">End</label>
            <div class="diagnostic-entry"><input id="dataset-end" data-end required placeholder="DD/MM/YYYY HH:mm"
              aria-describedby="dataset-hint dataset-range"></div><small id="dataset-hint">End time excluded</small></div>
        </div>
        <p data-range id="dataset-range" role="status"></p>
        <div class="diagnostic-actions">
          <button type="button" data-all disabled>All available history</button>
          <button class="primary" data-prepare disabled>Prepare dataset</button>
          <button type="button" data-cancel hidden>Cancel</button>
        </div>
      </form>
      <p data-status role="status"></p>
      <section data-ready class="diagnostic-export" hidden>
        <strong data-title role="status"></strong><p data-included></p>
        <div class="diagnostic-actions">
          <a data-download class="decision-file primary" download hidden>Download dataset</a>
          <a data-coverage download>Download coverage</a>
          <button data-delete>Remove export</button>
        </div>
        <p data-warnings></p><small data-expiry></small>
      </section>
      <div data-retained></div></article>
      <small>Downloads contain household data. Keep them private.</small>`;
    this.$ = name => root.querySelector(`[data-${name}]`);
    this.$('trace').href = this.downloadUrl('diagnostics/recent');
    this.$('learning-reset').onclick = () => {
      if (confirm('Clear EV learning and scores? Only new drives will count. Charging settings stay unchanged.')) {
        this.perform(() => api('diagnostics/ev-learning/reset', 'POST', {confirm: true}));
      }
    };
    this.$('details').onclick = () => {
      this.root.classList.add('collection-open');
      this.$('collection-detail').hidden = false;
      this.$('close-collection').focus();
      this.loadMeters();
    };
    this.$('close-collection').onclick = () => {
      this.closeCollection();
      this.$('details').focus();
    };
    this.$('recent').onclick = () => this.showCalculations();
    this.$('back').onclick = () => {
      this.$('log').hidden = true;
      this.$('quick').hidden = false;
      this.$('rows').replaceChildren();
      this.labels.clear();
      this.$('recent').focus();
    };
    this.$('check').onclick = () => this.perform(() => api('diagnostics/coverage', 'POST', {}));
    this.$('form').onsubmit = event => {
      event.preventDefault();
      const range = this.resolve();
      if (range) this.perform(() => api('diagnostics/dataset', 'POST', range));
    };
    this.$('all').onclick = () => { this.edited = true; this.setRange(true); };
    this.picker = picker;
    for (const name of ['start', 'end']) {
      const field = this.$(name);
      picker.bind(field, name === 'start' ? 'Start' : 'End', false, {inline: true});
      field.oninput = () => {
        this.edited = true;
        const saved = field.dataset.instant;
        if (saved && localDateTime(saved, this.zone) !== parseDayFirst(field.value)) field.dataset.instant = '';
        this.resolve();
      };
    }
    this.$('cancel').onclick = () => {
      const id = this.job.id;
      this.perform(() => api(`diagnostics/${id}/cancel`, 'POST', {}));
    };
    this.timer = setInterval(() => { if (this.visible) this.poll(); }, 1500);
    signal.addEventListener('abort', () => clearInterval(this.timer), {once: true});
  }

  setVisible(visible, state) {
    if (visible) {
      this.zone = state.policy.timezone;
      this.now = state.now;
    }
    if (visible && !this.visible) this.poll(true);
    if (!visible && this.visible) {
      this.closeCollection();
      this.nextMeters = 0;
      this.$('record').hidden = this.$('log').hidden = true;
      this.$('quick').hidden = false;
    }
    this.visible = visible;
    if (!visible) return;
    const plan = state.accepted;
    const incident = state.issues.find(item => item.kind === 'planning');
    const issue = state.planning_failure || incident;
    const start = plan?.intervals?.[0]?.start;
    this.$('plan-time').textContent = plan
      ? (start ? 'Plan from ' + localStamp(start, this.zone) : 'Accepted') + duration(plan.seconds)
      : 'No accepted schedule available.';
    this.$('schedule').hidden = this.$('contents').hidden = !plan;
    if (plan) this.$('schedule').href = this.decisionUrl(plan.id);
    else this.$('schedule').removeAttribute('href');
    this.$('failure').hidden = !issue;
    if (issue) {
      this.$('failed-at').textContent = localStamp(issue.last_at || issue.first_at, this.zone, true) + ' · Update failed';
      const cause = localText(userMessage(issue.reason, 'Check the calculation details.'), this.zone, true);
      const retry = incident?.reason === issue.reason ? localText(incident.text, this.zone) : '';
      this.$('reason').textContent = [cause, retry, previousPlanStatus(state)].filter(Boolean).join(' · ') +
        (incident?.first_at && incident.first_at !== issue.last_at ? ' · Since ' + localStamp(incident.first_at, this.zone, true) : '') +
        (incident?.notification ? ' · ' + notificationStatus(incident.notification) : '');
      this.$('attempt').hidden = !issue.decision_id;
      if (issue.decision_id) this.$('attempt').href = this.decisionUrl(issue.decision_id);
      else this.$('attempt').removeAttribute('href');
    }
    // Keep an open history snapshot stable while the accepted schedule changes.
    if (this.currentId !== plan?.id) {
      this.currentId = plan?.id;
      for (const [label, row] of this.labels || []) label.textContent = calculationLabel(row, this.currentId);
    }
  }

  closeCollection() {
    this.root.classList.remove('collection-open');
    this.$('collection-detail').hidden = true;
  }

  async loadMeters() {
    if (this.readingMeters) return;
    this.readingMeters = true;
    if (!this.$('count').textContent) this.$('count').textContent = 'Checking saved readings…';
    this.nextMeters = Date.now() + 60000;
    const target = this.$('meters'), count = this.$('count');
    try {
      const {meters} = await this.api('diagnostics/meters');
      const saved = meters.filter(m => m.recorded_at).length;
      count.textContent = meters.length ? `${saved} of ${meters.length} configured sensors have saved readings` :
        'No local meters configured';
      target.replaceChildren();
      if (!meters.length) target.textContent = count.textContent;
      for (const {key, entity, recorded_at, reading} of meters) {
        const row = document.createElement('div');
        row.className = 'collection-meter';
        const label = meterLabels[key];
        const value = Number.isFinite(reading?.value) && !reading.error ?
          (reading.unit === 'kW' ? Math.round(reading.value * 1000) + ' W' : reading.value + ' kWh') :
          recorded_at ? 'Unavailable' : 'No saved reading';
        row.innerHTML = `<div></div>${historyReading(value, [entity], {native: this.native, label})}<div></div>`;
        row.firstChild.textContent = label;
        const source = document.createElement('small');
        source.textContent = entity;
        row.firstChild.append(source);
        if (recorded_at) {
          row.lastChild.textContent = 'Saved ' + localStamp(recorded_at, this.zone, true);
          const reported = document.createElement('small');
          reported.textContent = reading.reported_at ? 'Reported ' + localStamp(reading.reported_at, this.zone, true) :
            'No source timestamp';
          row.lastChild.append(reported);
        }
        if (reading?.error) {
          const error = document.createElement('small');
          error.className = 'error';
          error.textContent = localText(reading.error, this.zone, true);
          row.append(error);
        }
        target.append(row);
      }
    } catch {
      count.textContent = target.textContent = 'Saved readings unavailable. Check the PostgreSQL archive.';
    } finally {
      this.readingMeters = false;
    }
  }

  renderCollection(market) {
    this.$('collection').hidden = false;
    const feeds = this.$('feeds');
    const summaries = collectionSummary(market, this.now, this.zone);
    if (feeds.textContent !== summaries.join('')) feeds.replaceChildren(...summaries.map(text => {
      const span = document.createElement('span');
      span.textContent = text;
      return span;
    }));
    if (!this.nextMeters || Date.now() >= this.nextMeters) this.loadMeters();
    const text = marketSummary(market, this.zone);
    const target = this.$('publications');
    if (this.publicationText === text) return;
    this.publicationText = text;
    target.replaceChildren(...text.split('\n\n').filter(Boolean).map(block => {
      const card = document.createElement('div');
      const [heading, ...lines] = block.split('\n');
      const title = document.createElement('strong');
      title.textContent = heading;
      card.append(title, document.createTextNode(lines.length ? '\n' + lines.join('\n') : ''));
      return card;
    }));
  }

  decisionUrl(id) {
    return this.downloadUrl(`decisions/${encodeURIComponent(id)}?download=1`);
  }

  async showCalculations() {
    this.$('quick').hidden = true;
    this.$('log').hidden = false;
    this.$('back').focus();
    const list = this.$('rows'), status = this.$('log-status');
    if (this.loadingHistory) return;
    this.loadingHistory = true;
    list.replaceChildren();
    this.labels = new Map();
    status.textContent = 'Loading calculations…';
    try {
      const rows = await this.api('decisions');
      status.textContent = rows.length ? '' : 'No recorded calculations.';
      for (const row of rows) {
        const item = document.createElement('div');
        item.className = 'diagnostic-row calculation';
        item.innerHTML = `<button class="calculation-summary"><strong></strong><small></small><span></span></button>
          <a class="decision-file" download>JSON</a>`;
        const label = item.querySelector('strong'), link = item.querySelector('a');
        const stamp = localStamp(row.at, this.zone, true);
        label.textContent = calculationLabel(row, this.currentId);
        this.labels.set(label, row);
        item.querySelector('small').textContent = stamp + duration(row.seconds);
        const reason = localText(userMessage(row.reason || row.status, 'See the calculation report.'), this.zone, true);
        item.querySelector('span').textContent = reason;
        link.href = this.decisionUrl(row.id);
        link.setAttribute('aria-label', `Download ${row.disposition} JSON, ${stamp}`);
        const summary = item.querySelector('button');
        summary.onclick = () => {
          this.$('log').hidden = true;
          this.$('record').hidden = false;
          this.$('outcome').textContent = calculationLabel(row, this.currentId);
          this.labels.set(this.$('outcome'), row);
          this.$('result').textContent = reason;
          this.$('recorded').textContent = 'Recorded ' + stamp + duration(row.seconds);
          this.$('identity').textContent = 'Record ID · ' + row.id;
          this.$('archive').href = link.href;
          this.$('return').onclick = () => {
            this.$('record').hidden = true;
            this.$('log').hidden = false;
            summary.focus();
          };
          this.$('return').focus();
        };
        list.append(item);
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      this.loadingHistory = false;
    }
  }

  canInitialize() {
    // A late response can land between focusing a text box and the first input event.
    return !this.initialized && !this.edited && !this.$('form').querySelector('.diagnostic-entry :focus');
  }

  async loadDates() {
    try {
      const dates = await this.api('diagnostics/dates');
      this.dates = dates;
      this.$('all').disabled = !dates.first;
      this.$('inventory').textContent = dates.first
        ? 'Available history ' + localRange(dates.first, dates.last, this.zone)
        : 'No dated history is available.';
      if (dates.first && this.canInitialize()) {
        this.setRange();
      }
    } catch (error) {
      this.$('inventory').textContent = 'Available dates couldn’t load. Enter a period manually.';
    }
  }

  renderLearning(data) {
    const {progress, quality, scores} = consumptionSummary(data);
    this.$('learning').hidden = false;
    this.$('learning-status').textContent = data.message + (Number.isFinite(data.fixed)
      ? ` · Planning stays at ${data.fixed} kWh/100 km` : '');
    this.$('learning-progress').textContent = progress;
    this.$('learning-quality').textContent = quality;
    this.$('learning-accuracy').hidden = !scores.length;
    this.$('learning-scores').replaceChildren(...scores.map(text => {
      const line = document.createElement('div');
      line.textContent = text;
      return line;
    }));
    this.$('learning-reset').hidden = !Number.isFinite(data.fixed);
  }

  async poll(opening = false) {
    if (!this.busy) await this.perform(() => this.api('diagnostics'), true);
    if (opening) await this.loadDates();
  }

  async perform(operation, polling = false) {
    // Serialize mutations behind an in-flight status poll; never drop a human click.
    const next = (this.pending || Promise.resolve()).then(async () => {
      this.busy = true;
      try {
        const result = await operation();
        if (!polling || this.pollError) this.$('error').textContent = '';
        this.pollError = false;
        this.zone = result.timezone;
        if (result.market) this.renderCollection(result.market);
        if (result.ev_learning) this.renderLearning(result.ev_learning);
        this.job = result.job;
        this.artifacts = result.artifacts || [];
        this.render();
      } catch (error) {
        this.pollError = polling;
        if (polling) this.$('feeds').textContent = 'Elia update unavailable';
        this.$('error').textContent = error.message;
      } finally {
        this.busy = false;
      }
    });
    this.pending = next;
    await next;
    if (this.pending === next) this.pending = null;
  }

  setRange(all = false) {
    const {first, last} = this.dates;
    const end = Date.parse(last) + 1;
    const week = end - 7 * 86400000;
    this.fillRange(all || Date.parse(first) >= week ? first : new Date(week).toISOString(), new Date(end).toISOString());
  }

  fillRange(start, end) {
    this.initialized = true;
    this.picker.setValue(this.$('start'), start);
    this.picker.setValue(this.$('end'), end);
    this.resolve();
  }

  resolve() {
    const range = {};
    let error = '';
    for (const name of ['start', 'end']) {
      const field = this.$(name);
      const label = name === 'start' ? 'Start' : 'End';
      const value = parseDayFirst(field.value);
      range[name] = localInstant(value, this.zone, field.dataset.instant);
      let message = '';
      if (!field.value.trim()) message = `Enter ${label} as DD/MM/YYYY HH:mm.`;
      else if (!validLocal(value)) message = `Enter a valid ${label} date and 24-hour time as DD/MM/YYYY HH:mm.`;
      else if (!range[name]) message = `${label} falls in a skipped hour. Choose an existing local time.`;
      else if (name === 'end' && range.start && micros(range.end) <= micros(range.start)) {
        message = 'Choose an End time after Start.';
      }
      field.setAttribute('aria-invalid', String(!!message && !!this.edited));
      error ||= message;
    }
    const job = this.job;
    const matchesPeriod = item => item.kind === 'dataset' && micros(range.start) === micros(item.start)
      && micros(range.end) === micros(item.end);
    const matches = !error && ((job?.state === 'ready' && matchesPeriod(job)) || this.artifacts?.some(matchesPeriod));
    const summary = this.$('range');
    const text = error ? (this.edited ? error : '') : matches ? '' : periodLabel(range, this.zone);
    if (summary.textContent !== text) summary.textContent = text;
    summary.className = error ? 'error' : '';
    this.$('prepare').disabled = !!error || job?.state === 'running';
    return error ? null : range;
  }

  link(anchor, job, member) {
    anchor.href = this.downloadUrl(`diagnostics/${job.id}/download/${member}`);
    anchor.download = `energymanager-${member}.${member === 'dataset' ? 'zip' : 'json'}`;
  }

  showExport(section, job, earlier = false) {
    const field = name => section.querySelector(`[data-${name}]`);
    const dataset = job.kind === 'dataset';
    const title = dataset ? 'Dataset' : 'Full history analysis';
    field('title').textContent = earlier ? 'Earlier ' + title.toLowerCase() : title + ' ready';
    const details = dataset ? periodLabel(job, this.zone) : job.coverage ? historySummary(job.coverage, this.zone) : '';
    field('included').textContent = [details, fileSize(job.bytes)].filter(Boolean).join(' · ');
    field('download').hidden = !dataset;
    if (dataset) this.link(field('download'), job, 'dataset');
    this.link(field('coverage'), job, 'coverage');
    field('delete').onclick = () => this.perform(() => this.api(`diagnostics/${job.id}/delete`, 'POST', {}));
    field('warnings').textContent = earlier ? '' : coverageWarnings(job.coverage, dataset);
    field('expiry').textContent = 'Expires ' + localStamp(job.expires_at, this.zone);
    section.hidden = false;
  }

  render() {
    const job = this.job;
    const running = job?.state === 'running', ready = job?.state === 'ready';
    const progress = [];
    if (running) {
      if (job.records) progress.push(job.records.toLocaleString() + ' records read');
      if (job.identified) progress.push(job.decisions.toLocaleString() + ' of ' + job.identified.toLocaleString() + ' decisions');
      if (job.packed_bytes) progress.push(job.packed_bytes.toLocaleString() + ' bytes processed');
    }
    const status = this.$('status');
    const text = job && !ready ? [job.state === 'failed' ? userMessage(job.stage, 'Export failed. Check Diagnostics.') : job.stage, ...progress].join(' · ') : '';
    if (status.textContent !== text) status.textContent = text;
    status.className = job?.state === 'failed' ? 'error' : '';
    this.$('check').disabled = !!running;
    this.$('cancel').hidden = !running;
    this.$('ready').hidden = !ready;
    if (ready && this.readyId !== job.id) {
      this.showExport(this.$('ready'), job);
      if (job.kind === 'dataset' && this.canInitialize()) this.fillRange(job.start, job.end);
    }
    this.readyId = ready ? job.id : null;
    // Keep focused links in place while status polling returns the same immutable artifacts.
    const earlier = this.artifacts.filter(artifact => artifact.id !== job?.id);
    const ids = earlier.map(artifact => artifact.id).join(',');
    if (ids !== this.retainedIds) {
      this.$('retained').replaceChildren();
      for (const artifact of earlier) {
        const section = this.$('ready').cloneNode(true);
        section.removeAttribute('data-ready');
        this.showExport(section, artifact, true);
        this.$('retained').append(section);
      }
      this.retainedIds = ids;
    }
    this.resolve();
  }
}
