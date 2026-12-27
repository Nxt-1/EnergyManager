import {contextualTime, localText} from './date-time.js';
import {userMessage} from './display.js';

const activeStates = new Set(['requested', 'restarting', 'calculating', 'checking']);

function stageLabel(stage = '') {
  if (stage === 'joint service') return 'Finding a plan';
  if (stage === 'candidate comparison') return 'Comparing schedules';
  if (/cautious_deadline/.test(stage)) return 'Checking EV deadline';
  if (/continuity|single_session|steady_grid|operational_polish|coherent_grid_reference/.test(stage)) return 'Smoothing charging';
  if (/minimum_necessary/.test(stage)) return 'Checking energy';
  if (/exceptional|replacement|health_constrained/.test(stage)) return 'Checking solar';
  if (/normal_ceiling|peak_precharge|solar_capture/.test(stage)) return 'Optimizing energy';
  if (/required|permission/.test(stage)) return 'Finding a plan';
  if (/rolling_window/.test(stage)) return 'Refining plan';
  return 'Preparing';
}

export function previousPlanStatus(state) {
  const plan = state.accepted, authority = state.plan_authority;
  if (!plan) return 'No previous schedule available';
  if (state.plan_recovery?.state === 'incompatible' || state.plan_recovery?.state === 'waiting' ||
      Date.parse(plan.intervals?.at(-1)?.end) <= Date.parse(state.now)) return 'Previous schedule inactive';
  if (!authority) return 'Previous plan status unknown';
  const devices = [authority.ev && 'EV', authority.ess && 'ESS'].filter(Boolean);
  if (!devices.length) return 'Previous schedule inactive';
  const status = 'Previous schedule active for ' + devices.join(' and ');
  return state.control_enabled === false ? status + ' (hardware control off)' : status;
}

export function planningActivityModel(activity = {}, state = {}) {
  const {accepted: plan, plan_recovery: recovery, plan_authority: authority} = state;
  const busy = activeStates.has(activity.state);
  const elapsed = Math.max(0, Math.floor(Number(activity.elapsed_seconds) || 0));
  const timer = `${Math.floor(elapsed / 60)}:${String(elapsed % 60).padStart(2, '0')}`;
  const accepted = plan && state.plan_accepted_at ? contextualTime(state.plan_accepted_at, state.policy.timezone, state.now) : '';
  const previous = accepted ? `Previous plan accepted at ${accepted}` : '';
  const saved = state.planning_failure;
  const reason = saved?.reason || state.issues?.find(item => item.kind === 'planning')?.reason;
  const details = [userMessage(reason || state.error, ''), previousPlanStatus(state), previous].filter(Boolean).join(' · ');
  if (activity.state === 'waiting' && activity.stage === 'quarter_meter') {
    return {tone: 'waiting', label: 'Waiting for the quarter-hour meter reading', detail: previousPlanStatus(state)};
  }
  if (busy) {
    const label = {requested: 'Starting', restarting: 'Restarting', checking: 'Validating'}[activity.state]
      || stageLabel(activity.stage);
    return {busy, tone: 'busy', label, elapsed: activity.started_at ? timer : '', detail: reason ? details : previous};
  }
  const issue = state.issues?.find(item => item.kind === 'planning');
  const failure = {error: 'Calculation failed',
    unresolved: (saved?.status || state.status) === 'planning_overrun' ? 'Planning time limit reached' : 'No new plan confirmed',
    cutoff: 'Planning time limit reached', expired: 'Calculation expired', conflict: 'Conflicting deadlines'
  }[activity.state];
  if (failure || issue || saved || (activity.finished_at && activity.state !== 'ready')) {
    return {tone: 'error', label: failure || 'Plan update failed', detail: details};
  }
  if (activity.state === 'waiting' || recovery?.state === 'waiting' ||
      (!plan && (!state.status || state.status === 'starting'))) {
    return {tone: 'waiting', label: 'Waiting for inputs', detail: userMessage(recovery?.reason || state.error, '')};
  }
  if (!plan || recovery?.state === 'incompatible' || (authority && !authority.ev && !authority.ess) ||
      Date.parse(plan.intervals?.at(-1)?.end) <= Date.parse(state.now)) {
    return {tone: 'error', label: 'No usable plan',
      detail: userMessage(state.error || (recovery?.state === 'incompatible' ? recovery.reason : ''), '')};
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
    this.detail.textContent = localText(this.error || model.detail, this.state?.policy?.timezone);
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
