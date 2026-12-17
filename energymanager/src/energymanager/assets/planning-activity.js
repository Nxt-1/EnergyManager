const activeStates = new Set(['requested', 'restarting', 'calculating', 'checking']);

function stageLabel(stage = '') {
  if (/cautious_deadline/.test(stage)) return 'Checking EV deadline';
  if (/continuity|single_session|steady_grid|operational_polish|coherent_grid_reference/.test(stage)) return 'Smoothing charging';
  if (/minimum_necessary/.test(stage)) return 'Checking energy';
  if (/exceptional|replacement|health_constrained/.test(stage)) return 'Checking solar';
  if (/normal_ceiling|peak_precharge|solar_capture/.test(stage)) return 'Optimizing energy';
  if (/required|permission/.test(stage)) return 'Finding a plan';
  if (/rolling_window/.test(stage)) return 'Refining plan';
  return 'Preparing';
}

export function planningActivityModel(activity = {}, state = {}) {
  const {accepted: plan, plan_recovery: recovery, plan_authority: authority} = state;
  const busy = activeStates.has(activity.state);
  const elapsed = Math.max(0, Math.floor(Number(activity.elapsed_seconds) || 0));
  const timer = `${Math.floor(elapsed / 60)}:${String(elapsed % 60).padStart(2, '0')}`;
  const accepted = plan && state.plan_accepted_at ? new Date(state.plan_accepted_at).toLocaleString('en-GB', {
    timeZone: state.policy.timezone, day: '2-digit', month: 'short',
    hour: '2-digit', minute: '2-digit', second: '2-digit', timeZoneName: 'shortOffset'
  }) : '';
  const previous = accepted ? `Previous plan accepted at ${accepted}` : '';
  if (busy) {
    const label = {requested: 'Starting', restarting: 'Restarting', checking: 'Validating'}[activity.state]
      || stageLabel(activity.stage);
    return {busy, tone: 'busy', label, elapsed: activity.started_at ? timer : '', detail: previous};
  }
  const issue = state.issues?.find(item => item.kind === 'planning');
  const failure = {error: 'Calculation failed',
    unresolved: state.status === 'planning_overrun' ? 'Planning time limit reached' : 'No verified plan found',
    cutoff: 'Planning time limit reached', expired: 'Calculation expired', conflict: 'Conflicting requirements'
  }[activity.state];
  if (failure || issue || (activity.finished_at && activity.state !== 'ready')) {
    return {tone: 'error', label: failure || 'Plan update failed', detail: issue?.reason || state.error || previous};
  }
  if (activity.state === 'waiting' || recovery?.state === 'waiting' ||
      (!plan && (!state.status || state.status === 'starting'))) {
    return {tone: 'waiting', label: 'Waiting for inputs', detail: recovery?.reason || state.error};
  }
  if (!plan || recovery?.state === 'incompatible' || (authority && !authority.ev && !authority.ess) ||
      Date.parse(plan.intervals?.at(-1)?.end) <= Date.parse(state.now)) {
    return {tone: 'error', label: 'No usable plan',
      detail: state.error || (recovery?.state === 'incompatible' ? recovery.reason : '')};
  }
  const duration = Number.isFinite(plan.seconds) ? `Calculation took ${plan.seconds.toFixed(1)} s` : '';
  return {tone: 'ready', label: recovery?.state === 'restored' ? 'Saved plan restored' : 'Plan accepted',
    detail: [accepted, duration].filter(Boolean).join(' · ')};
}

export class PlanningActivity {
  constructor(root, button, request, locked = () => false) {
    this.root = root;
    this.button = button;
    this.request = request;
    this.locked = locked;
    this.activity = {};
    this.receivedAt = Date.now();
    this.minimumRequestedAt = -Infinity;
    this.requesting = false;
    this.error = null;
    this.icon = root.querySelector('#plan-icon');
    this.label = root.querySelector('[data-planning-label]');
    this.elapsed = root.querySelector('[data-planning-time]');
    this.detail = root.querySelector('[data-planning-detail]');
    this.timer = setInterval(() => {
      if (activeStates.has(this.activity.state)) this.render();
    }, 1000);
  }

  update(state) {
    const activity = state.planning_activity || {};
    // A state fetch started before the POST must not erase its acknowledgement.
    const requestedAt = Date.parse(activity.requested_at);
    if (this.minimumRequestedAt !== -Infinity &&
        (!Number.isFinite(requestedAt) || requestedAt < this.minimumRequestedAt)) return;
    if (this.error && activity.request_id !== this.activity.request_id) this.error = null;
    this.state = state;
    this.activity = activity;
    this.receivedAt = Date.now();
    this.render();
  }

  async recalculate() {
    if (this.requesting) return null;
    this.error = null;
    this.requesting = true;
    this.render(true);
    try {
      const result = await this.request();
      if (result.planning_activity) {
        this.activity = result.planning_activity;
        this.minimumRequestedAt = Date.parse(this.activity.requested_at);
        this.receivedAt = Date.now();
      }
      return result;
    } catch (error) {
      this.error = error.message || 'Recalculation request failed';
      throw error;
    } finally {
      this.requesting = false;
      this.render(true);
    }
  }

  render(force = false) {
    if (this.disposed || (!force && this.locked())) return;
    const activity = {...this.activity};
    if (activeStates.has(activity.state) && activity.started_at)
      activity.elapsed_seconds = (Number(activity.elapsed_seconds) || 0) + (Date.now() - this.receivedAt) / 1000;
    const model = planningActivityModel(activity, this.state);
    const busy = this.requesting || Boolean(model.busy);
    let label = model.label;
    if (this.requesting) label = model.busy ? 'Restarting' : 'Starting';
    if (this.error) label = 'Request failed';
    this.root.dataset.state = this.error ? 'error' : this.requesting ? 'busy' : model.tone;
    this.icon.setAttribute('aria-label', label);
    this.label.textContent = label;
    this.elapsed.textContent = this.requesting || this.error ? '' : model.elapsed || '';
    this.detail.textContent = this.error || model.detail || '';
    this.button.disabled = this.requesting;
    this.button.setAttribute('aria-busy', String(busy));
    this.button.setAttribute('aria-label', busy ? 'Restart calculation' : 'Recalculate');
    this.button.title = busy ? 'Cancel the current calculation and start again with current inputs' : 'Calculate a fresh plan';
    this.button.querySelector('[data-recalculate-label]').textContent = busy ? 'Restart' : 'Recalculate';
  }

  dispose() {
    this.disposed = true;
    clearInterval(this.timer);
  }
}
