// Shared by the standalone UI and versioned HA card; installed loaders stay compatible.
import {userMessage} from './display.js';

export function requestError(error, path, method = 'GET') {
  const timedOut = error.name === 'TimeoutError' || error.name === 'AbortError';
  const interrupted = timedOut || error instanceof TypeError || error instanceof SyntaxError;
  const reason = timedOut ? 'EnergyManager didn’t respond within 15 seconds.' :
    error instanceof TypeError ? 'Can’t reach EnergyManager.' :
    error instanceof SyntaxError ? 'Couldn’t read the reply from EnergyManager.' :
    userMessage(error.message, 'Request failed. Check Diagnostics.');
  const uncertain = method !== 'GET' && interrupted ?
    ' The change may already have taken effect. Check before trying again.' : '';
  const result = new Error(reason + uncertain, {cause: error});
  result.details = `${method} ${path.split('?')[0]} · ${error.message || error.name}`;
  result.fields = error.fields;
  return result;
}

// Delay only the plotted plan and its session details. Polling, live data and controls stay current.
export function graphDisplay(current, previous) {
  if (!current.strategic_pending || !current.accepted) return current;
  return {...current, accepted: previous?.accepted ?? null, strategic: previous?.strategic,
    revision: previous?.revision, plan_recovery: previous?.plan_recovery,
    capabilities: previous?.capabilities ?? current.capabilities};
}

// A runtime belongs to one add-on release. Never persist dashboard data in browser storage.
const dashboards = new WeakMap();
export function dashboardCache(runtime, hass) {
  const owner = hass.connection || hass;
  const user = hass.user?.id;
  const cached = dashboards.get(runtime);
  if (cached?.owner === owner && cached.user === user) return cached;
  const cache = {owner, user, history: new Map(), energy: {}};
  dashboards.set(runtime, cache);
  return cache;
}

export class StatePoller {
  constructor(request, cache = {}) {
    this.request = request;
    this.cache = cache;
    this.failures = 0;
    this.retryAt = 0;
  }

  get state() { return this.cache.state; }

  get recent() {
    // Prime the view for up to two polling intervals. Older plans can still be validated by ID.
    return Date.now() - this.cache.saved < 4000 ? this.state : null;
  }

  invalidate() {
    this.cache.saved = undefined;
    this.cache.pending = null;
  }

  async poll(force = false) {
    if (!force && Date.now() < this.retryAt) return null;
    if (this.cache.pending) return this.cache.pending;
    const query = new URLSearchParams({compact: '1'});
    const plan = this.state?.accepted;
    if (plan?.id) query.set('plan_id', plan.id);
    const pending = this.request(`state?${query}`).then(next => {
      if (this.cache.pending !== pending) return null;
      if (next.accepted_unchanged) {
        if (!plan || plan.id !== next.accepted_plan_id)
          throw new Error('The plan has changed. Reload the dashboard.');
        next.accepted = plan;
      }
      this.cache.state = next;
      this.cache.saved = Date.now();
      this.failures = this.retryAt = 0;
      return next;
    }).catch(error => {
      if (this.cache.pending !== pending) return null;
      this.cache.saved = undefined;
      this.failures++;
      this.retryAt = Date.now() + Math.min(30000, 2000 * 2 ** Math.min(this.failures - 1, 4));
      throw error;
    });
    this.cache.pending = pending;
    try {
      return await pending;
    } finally {
      if (this.cache.pending === pending) this.cache.pending = null;
    }
  }
}
