import {essDisplayPower} from './display.js';

// Only the current visible range can repaint the charts. Older requests may finish later.
export class GraphHistory {
  constructor(api, changed, cache = new Map()) {
    this.api = api;
    this.changed = changed;
    this.cache = cache;
    this.requests = new Map();
    this.key = null;
    this.data = null;
    this.dataRange = null;
    this.error = null;
    this.loading = false;
    this.disposed = false;
    this.scope = null;
  }

  load(start, end, now, scope = '') {
    if (this.disposed) return;
    if (scope !== this.scope) {
      this.scope = scope;
      this.key = this.data = this.dataRange = null;
    }
    start = Math.floor(start / 60000) * 60000;
    end = Math.ceil(Math.min(end, now) / 60000) * 60000;
    const key = `${scope}/${start}/${end}`;
    if (this.key !== key) {
      this.key = key;
      // A rolling minute boundary must not remove the archive while its replacement loads.
      if (!this.dataRange || start >= this.dataRange[1] || end <= this.dataRange[0]) {
        this.data = null;
        this.dataRange = null;
      }
      this.error = null;
    }
    if (end <= start) {
      this.data = {series: {}, sample_count: 0};
      this.dataRange = null;
      this.loading = false;
      return;
    }
    const cached = this.cache.get(key);
    // Prime a remounted chart while revalidating an expired or rolling range.
    const previous = cached?.data ? cached : !this.data && [...this.cache.values()].reverse().find(item =>
      item.data && item.scope === scope && item.start < end && item.end > start &&
      Math.abs(item.start - start) <= 60000 && Math.abs(item.end - end) <= 60000);
    if (previous && Date.now() - previous.saved < 60000) {
      this.data = previous.data;
      this.dataRange = [previous.start, previous.end];
    }
    if (cached && Date.now() - cached.saved < 30000) {
      this.error = cached.error || null;
      this.loading = false;
      return;
    }
    this.loading = true;
    if (this.requests.has(key)) return;
    const query = new URLSearchParams({start: new Date(start).toISOString(),
      end: new Date(end).toISOString(), points: '1200'});
    let entry = cached;
    if (!entry?.pending) {
      entry = {scope, start, end};
      entry.pending = this.api(`history?${query}`).then(data => {
        entry.data = data;
      }).catch(error => {
        entry.error = error.message;
      }).finally(() => {
        entry.saved = Date.now();
        delete entry.pending;
      });
      this.cache.delete(key);
      this.cache.set(key, entry);
      if (this.cache.size > 6) this.cache.delete(this.cache.keys().next().value);
    }
    const request = entry.pending.then(() => {
      this.requests.delete(key);
      if (!this.disposed && this.key === key) {
        if (entry.data) {
          this.data = entry.data;
          this.dataRange = [start, end];
        }
        this.error = entry.error || null;
        this.loading = false;
        this.changed();
      }
    });
    this.requests.set(key, request);
  }

  get status() {
    if (this.error) return `Archive history unavailable · ${this.data ? 'retaining loaded history' : 'recent samples only'} · ${this.error}`;
    if (this.loading && !this.data) return 'Loading recorded graph history…';
    if (!this.data?.sample_count) return 'No archived measurements in this period. Missing history remains blank.';
    const detail = Math.ceil(this.data.bucket_seconds);
    return `Recorded history · up to ${detail}s detail · gaps indicate missing data${
      this.data.capacity_fallback ? ' · older battery percentages use current configured capacities' : ''}`;
  }

  dispose() {
    this.disposed = true;
  }
}

export function observedPoints(state, archive, name, soc = false) {
  const series = soc ? `${name}_soc` : name;
  const recent = new Map();
  for (const sample of state.observed) {
    const at = Date.parse(sample.at);
    if (!Number.isFinite(at)) continue;
    const valid = name === 'monthly_peak' ? !state.demo && (sample.monthly_peak_valid ?? sample.quality === 'measured') :
      sample.quality === (state.demo ? 'SYNTHETIC' : 'measured');
    if (recent.get(at)?.valid) continue;
    const independent = !state.demo && !!sample.graph_values;
    let value = null;
    if (independent) {
      value = sample.graph_values[series] ?? null;
      if (name === 'ess' && !soc) value = essDisplayPower(value);
    } else if (name === 'grid' && !state.demo && Object.hasOwn(sample, 'grid_import_kw')) {
      if (Number.isFinite(sample.grid_import_kw) && Number.isFinite(sample.grid_export_kw))
        value = (sample.grid_import_kw - sample.grid_export_kw) * 1000;
    } else if (valid && name === 'monthly_peak') {
      value = Number.isFinite(sample.monthly_peak_kw) && sample.monthly_peak_kw >= 0 ? sample.monthly_peak_kw * 1000 : null;
    } else if (valid && soc) {
      const capacity = sample[`${name}_capacity_kwh`] ?? state.capabilities[`${name}_capacity_kwh`];
      const energy = sample[`${name}_kwh`];
      if ((name !== 'ev' || sample.ev_state_known !== false) && Number.isFinite(energy) &&
          energy >= 0 && capacity > 0 && energy <= capacity) value = energy / capacity * 100;
    } else if (valid) {
      value = {grid: sample.house_kw + sample.ev_power_kw - sample.pv_ac_kw - sample.ess_power_kw,
        ess: sample.ess_power_kw, solar: sample.pv_ac_kw + sample.pv_dc_kw,
        house: sample.house_kw, ev: sample.ev_power_kw}[name];
      if (name === 'ess') value = essDisplayPower(value);
      value = Number.isFinite(value) ? value * 1000 : null;
    }
    recent.set(at, {valid: value !== null, independent, value});
  }
  const samples = [...recent].sort((a, b) => a[0] - b[0]);
  const cutoff = archive ? samples.find(([, reading]) => reading.independent || reading.valid)?.[0] ?? Infinity :
    samples[0]?.[0] ?? Infinity;
  const points = (archive?.series?.[series] || []).filter(point => point[0] < cutoff)
    .map(([at, value]) => [at, name === 'ess' && !soc ? essDisplayPower(value) : value]);
  const maxAge = state.policy.measurement_max_age_seconds * 1000;
  let previous = points.at(-1)?.[1] !== null ? points.at(-1)?.[0] ?? null : null;
  for (const [at, reading] of samples) {
    if (archive && at < cutoff) continue;
    if (previous !== null && at - previous > maxAge) points.push([previous + maxAge, null]);
    points.push([at, reading.value]);
    previous = at;
  }
  if (previous !== null && Date.parse(state.now) - previous > maxAge) points.push([previous + maxAge, null]);
  return points;
}

export function recordedSources(state, archive, at, name, soc) {
  const series = soc ? name + '_soc' : name;
  for (let index = state.observed.length - 1; index >= 0; index--) {
    const point = state.observed[index];
    if (point.graph_sources && Date.parse(point.at) <= at) return point.graph_sources[series] ?? [];
  }
  const changes = archive?.source_changes ?? [];
  for (let index = changes.length - 1; index >= 0; index--) {
    if (changes[index][0] <= at) return changes[index][1][series] ?? [];
  }
  return [];
}

// Duplicate the old value at each boundary so SVG and clipping preserve held values.
export function stepPoints(points) {
  const result = [];
  let previous = null;
  for (const [at, value] of points) {
    if (previous !== null) result.push([at, previous]);
    result.push([at, value]);
    previous = value;
  }
  return result;
}
