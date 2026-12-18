import {previousPlanStatus} from './planning-activity.js';
import {localDateTime, localInstant} from './date-time.js';
import {evIncidentTime, notificationStatus, powerText} from './display.js';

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

export function diagnosticsAttention(state) {
  if (state.planning_failure || state.error || state.ev_incident?.status === 'unresolved') return 'error';
  let tone = '';
  for (const issue of state.display_issues ?? state.issues) {
    if (['collective', 'conflict'].includes(issue.kind)) {
      if (issue.state === 'pending') tone = 'pending';
    } else if (issue.state === 'pending' && issue.proposed_peak_kw) {
      tone = 'pending';
    } else return 'error';
  }
  return tone;
}

export class DiagnosticsPage {
  constructor(root, api, signal, downloadUrl = path => `./api/${path}`) {
    this.root = root;
    this.api = api;
    this.downloadUrl = downloadUrl;
    this.visible = false;
    this.busy = false;
    this.initialized = false;
    root.innerHTML = `<article class="card" id="approval-card" hidden>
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
      <article class="card"><div class="diagnostic-row">
        <div><h2>Planning dataset</h2><small>Export a period of household history as a ZIP.</small></div>
        <button data-check>Analyze full history</button></div>
      <a data-coverage hidden>Download coverage</a>
      <p data-status role="status"></p><p data-included></p><p data-error class="error" role="alert"></p>
      <div data-inventory></div><form data-form>
      <p>End is exclusive. Counts do not prove continuous coverage.</p>
      <p>Completed files remain available for 24 hours or until you remove them.</p>
      <label>Start<input data-start type="datetime-local" required></label>
      <label>End<input data-end type="datetime-local" required></label>
      <button type="button" data-all disabled>All available history</button><p data-range></p>
      <button class="primary" data-prepare>Prepare dataset</button></form>
      <p><button data-cancel hidden>Cancel</button> <a data-download hidden>Download dataset</a>
      <button data-delete hidden>Remove export artifacts</button></p><div data-retained></div><div data-warnings></div></article>
      <small>Downloads contain household data. Keep them private.</small>`;
    this.$ = name => root.querySelector(`[data-${name}]`);
    this.$('trace').href = this.downloadUrl('diagnostics/recent');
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
      const range = this.range();
      if (range) this.perform(() => api('diagnostics/dataset', 'POST', range));
    };
    this.$('all').onclick = () => this.setRange(true);
    for (const name of ['start', 'end']) {
      this.$(name).oninput = () => { this.edited = true; if (this.exactRange) delete this.exactRange[name]; this.resolve(); };
    }
    this.$('cancel').onclick = () => this.perform(() => api(`diagnostics/${this.job.id}/cancel`, 'POST', {}));
    this.$('delete').onclick = () => this.perform(() => api(`diagnostics/${this.job.id}/delete`, 'POST', {}));
    this.timer = setInterval(() => { if (this.visible) this.poll(); }, 1500);
    signal.addEventListener('abort', () => clearInterval(this.timer), {once: true});
  }

  setVisible(visible, state) {
    if (visible) this.zone = state.policy.timezone;
    if (visible && !this.visible) this.poll(true);
    if (!visible && this.visible) {
      this.$('record').hidden = this.$('log').hidden = true;
      this.$('quick').hidden = false;
    }
    this.visible = visible;
    if (!visible) return;
    const plan = state.accepted;
    const incident = state.issues.find(item => item.kind === 'planning');
    const issue = state.planning_failure || incident;
    this.timezone = state.policy.timezone;
    const start = plan?.intervals?.[0]?.start;
    this.$('plan-time').textContent = plan
      ? (start ? 'Plan from ' + evIncidentTime(start, this.timezone) : 'Accepted') + duration(plan.seconds)
      : 'No accepted schedule available.';
    this.$('schedule').hidden = this.$('contents').hidden = !plan;
    if (plan) this.$('schedule').href = this.decisionUrl(plan.id);
    else this.$('schedule').removeAttribute('href');
    this.$('failure').hidden = !issue;
    if (issue) {
      this.$('failed-at').textContent = evIncidentTime(issue.last_at || issue.first_at, this.timezone) + ' · Update failed';
      const cause = incident?.reason === issue.reason ? incident.text || issue.reason : issue.reason;
      this.$('reason').textContent = powerText(cause) + ' · ' + previousPlanStatus(state) +
        (incident?.first_at && incident.first_at !== issue.last_at ? ' · Since ' + evIncidentTime(incident.first_at, this.timezone) : '') +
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
        const stamp = evIncidentTime(row.at, this.timezone);
        label.textContent = calculationLabel(row, this.currentId);
        this.labels.set(label, row);
        item.querySelector('small').textContent = stamp + duration(row.seconds);
        item.querySelector('span').textContent = powerText(row.reason || row.status);
        link.href = this.decisionUrl(row.id);
        link.setAttribute('aria-label', `Download ${row.disposition} JSON, ${stamp}`);
        const summary = item.querySelector('button');
        summary.onclick = () => {
          this.$('log').hidden = true;
          this.$('record').hidden = false;
          this.$('outcome').textContent = calculationLabel(row, this.currentId);
          this.labels.set(this.$('outcome'), row);
          this.$('result').textContent = powerText(row.reason || row.status);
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

  async loadDates() {
    try {
      const dates = await this.api('diagnostics/dates');
      this.dates = dates;
      this.$('all').disabled = !dates.first;
      this.$('inventory').textContent = dates.first
        ? 'Available history ' + this.stamp(dates.first) + ' → ' + this.stamp(dates.last)
        : 'No dated history is available.';
      if (!this.initialized && !this.edited && dates.first) {
        this.setRange();
        this.initialized = true;
      }
    } catch (error) {
      this.$('inventory').textContent = 'Could not load available dates. You can still enter a period.';
    }
  }

  async poll(opening = false) {
    if (!this.busy) await this.perform(() => this.api('diagnostics'));
    if (opening) await this.loadDates();
  }

  async perform(operation) {
    // Serialize mutations behind an in-flight status poll; never drop a human click.
    const next = (this.pending || Promise.resolve()).then(async () => {
      this.busy = true;
      try {
        const result = await operation();
        this.$('error').textContent = '';
        this.zone = result.timezone;
        this.job = result.job;
        this.artifacts = result.artifacts || [];
        this.render();
      } catch (error) {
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
    const first = Date.parse(this.dates.first), last = Date.parse(this.dates.last) + 1;
    if (!Number.isFinite(first) || !Number.isFinite(last)) return;
    const start = all ? first : Math.max(first, last - 7 * 86400000);
    this.exactRange = {start: new Date(start).toISOString(), end: new Date(last).toISOString()};
    this.$('start').value = localDateTime(start, this.zone);
    this.$('end').value = localDateTime(last, this.zone);
    this.resolve();
  }

  range() {
    if (this.exactRange?.start && this.exactRange.end) return this.exactRange;
    const range = {};
    for (const name of ['start', 'end']) {
      range[name] = this.exactRange?.[name] || localInstant(this.$(name).value, this.zone);
      if (!range[name]) return null;
    }
    return Date.parse(range.start) < Date.parse(range.end) ? range : null;
  }

  stamp(value) {
    return new Date(value).toLocaleString('en-GB', {timeZone: this.zone, hourCycle: 'h23'});
  }

  resolve() {
    const range = this.range();
    this.$('prepare').disabled = !range || this.job?.state === 'running';
    this.$('range').textContent = range ?
      `${this.stamp(range.start)} → ${this.stamp(range.end)} · ${((Date.parse(range.end)-Date.parse(range.start))/3600000).toFixed(3)} hours` :
      'Select a start before end. Nonexistent local times are invalid.';
  }

  link(name, member) {
    const anchor = this.$(name);
    anchor.href = this.downloadUrl(`diagnostics/${this.job.id}/download/${member}`);
    anchor.download = `energymanager-${member}.${member === 'dataset' ? 'zip' : 'json'}`;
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
    if (ready) progress.push(job.bytes.toLocaleString() + ' bytes', 'expires ' + this.stamp(job.expires_at));
    this.$('status').textContent = job ? [job.stage, ...progress].join(' · ') : '';
    this.$('check').disabled = !!running;
    this.$('cancel').hidden = !running;
    this.$('delete').hidden = !ready;
    this.$('coverage').hidden = !ready;
    this.$('download').hidden = !(ready && job.kind === 'dataset');
    this.$('included').textContent = ready && job.kind === 'dataset' ?
      `Dataset interval: ${this.stamp(job.start)} → ${this.stamp(job.end)}. ${Object.values(job.coverage?.omissions || {}).reduce((a,b) => a+b,0)} omissions/validation findings; review completeness details below.` : '';
    if (ready) {
      this.link('coverage', 'coverage');
      if (job.kind === 'dataset') this.link('download', 'dataset');
    }
    if (ready && job.coverage) {
      const changed = this.coverage?.capture.id !== job.coverage.capture.id;
      this.coverage = job.coverage;
      if (changed) {
        const details = document.createElement('details'), summary = document.createElement('summary'), pre = document.createElement('pre');
        summary.textContent = 'Counts, gaps and omissions for ' + (job.coverage.scope || 'full history');
        pre.textContent = JSON.stringify({event_kinds: this.coverage.event_kinds,
          decision_dispositions: this.coverage.decision_dispositions, series: this.coverage.series,
          omissions: this.coverage.omissions, excluded_tables: this.coverage.excluded_tables},
          (_, value) => typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d.*(Z|[+-]\d\d:\d\d)$/.test(value)
            ? this.stamp(value) : value, 2);
        pre.style.whiteSpace = 'pre-wrap';
        details.append(summary, pre);
        this.$('warnings').replaceChildren(details);
        const note = document.createElement('p');
        note.textContent = this.coverage.limitations.join(' ');
        this.$('warnings').prepend(note);
      }
      if (!this.initialized && !this.edited && job.kind === 'dataset' && job.start && job.end) {
        this.exactRange = {start: job.start, end: job.end};
        this.$('start').value = localDateTime(job.start, this.zone);
        this.$('end').value = localDateTime(job.end, this.zone);
        this.initialized = true;
      }
    }
    this.$('retained').replaceChildren();
    for (const artifact of this.artifacts || []) {
      if (artifact.id === job?.id) continue;
      const row = document.createElement('p'), link = document.createElement('a'), remove = document.createElement('button');
      const member = artifact.kind === 'dataset' ? 'dataset' : 'coverage';
      link.href = this.downloadUrl(`diagnostics/${artifact.id}/download/${member}`);
      link.textContent = `Earlier ${member} · ${artifact.bytes.toLocaleString()} bytes · expires ${this.stamp(artifact.expires_at)}`;
      link.download = `energymanager-${member}.${member === 'dataset' ? 'zip' : 'json'}`;
      remove.textContent = 'Remove';
      remove.onclick = () => this.perform(() => this.api(`diagnostics/${artifact.id}/delete`, 'POST', {}));
      row.append(link, ' ', remove);
      this.$('retained').append(row);
    }
    this.resolve();
  }
}
