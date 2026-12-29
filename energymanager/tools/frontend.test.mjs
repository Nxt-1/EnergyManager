import {breakdown, cheapest, deliverySlots, publication} from '../src/energymanager/assets/market.js';
import {DiagnosticsPage, consumptionSummary, collectionSummary, marketSummary, calculationLabel, decisionActions, diagnosticsAttention, coverageWarnings, periodLabel} from '../src/energymanager/assets/diagnostics.js';
import {sessionContributionMarkup, sessionPowerProfile, plannedPowerProfileMarkup, goalPowerProfileMarkup} from '../src/energymanager/assets/session-details.js';
import assert from 'node:assert/strict';
import test from 'node:test';
import {dailyEnergyRows, incidentPreview, goalStatus, connectionIcon, displaySetting, entityState, evFaultText, evIncidentTime, monthlyPeakWatts, notificationStatus, powerText, settingLabel, storedSetting, userMessage, watts}
  from '../src/energymanager/assets/display.js';
import {clockValue, contextualTime, localClock, localDateTime, localInstant, localInstants, localRange, localStamp,
  monthDays, parseDayFirst, readingTime, validLocal}
  from '../src/energymanager/assets/date-time.js';
import {EVSchedulePage, eventsOnDay, evSchedule, scheduleDays} from '../src/energymanager/assets/ev-schedule.js';
import {TripCalendarPage} from '../src/energymanager/assets/trip-calendar.js';
import {nativeLiveState, phaseSelector} from '../src/energymanager/assets/native-live.js';
import {evControlActivityModel, evDiagnosisMarkup, evHeaderMessage, evMeasuredPower, evStatusModel, evStatusMarkup, progressWarningMarkup} from '../src/energymanager/assets/ev-status.js';
import {PlanningActivity, planningActivityModel} from '../src/energymanager/assets/planning-activity.js';

test('planning activity reports real stages and elapsed time without a fabricated percentage', () => {
  assert.equal(planningActivityModel().tone, 'waiting');
  assert.equal(planningActivityModel({state: 'calculating', stage: 'joint service'}).label, 'Finding a plan');
  assert.equal(planningActivityModel({state: 'calculating', stage: 'candidate comparison'}).label, 'Comparing schedules');
  const model = planningActivityModel({state: 'calculating', stage: 'ev_continuity', started_at: '2026-10-27T12:00Z', elapsed_seconds: 74});
  assert.equal(model.busy, true);
  assert.equal(model.label, 'Smoothing charging');
  assert.equal(planningActivityModel({state: 'calculating', stage: 'coherent_grid_reference'}).label, 'Smoothing charging');
  assert.equal(planningActivityModel({state: 'calculating', stage: 'cautious_deadline'}).label, 'Checking EV deadline');
  assert.equal(model.elapsed, '1:14');
  assert.equal(planningActivityModel({state: 'calculating', stage: 'normal_ceiling_joint'}).label, 'Optimizing energy');
  assert.equal(planningActivityModel({state: 'calculating', stage: 'solar_capture:288'}).label, 'Optimizing energy');
  assert.equal(planningActivityModel({state: 'calculating', stage: 'solar_capture_single_session_allowance'}).label, 'Smoothing charging');
  assert.equal(planningActivityModel({state: 'restarting'}).label, 'Restarting');
  assert.equal(planningActivityModel({state: 'waiting'}).label, 'Waiting for inputs');
  assert.equal(planningActivityModel({state: 'error'}).tone, 'error');
  assert.equal(planningActivityModel({state: 'unresolved'}, {status: 'planning_overrun'}).label, 'Planning time limit reached');
  assert.equal(planningActivityModel({state: 'unresolved'}).label, 'No new plan confirmed');
});

test('plan status stays visible and reports actual acceptance across later requests', () => {
  const state = {accepted: {id: 'p', seconds: 7.57}, plan_accepted_at: '2026-10-25T01:32:18Z',
    policy: {timezone: 'Europe/Brussels'}, plan_authority: {ev: false, ess: true}, status: 'ready'};
  const model = planningActivityModel({state: 'ready', finished_at: '2026-10-25T01:32:19Z'}, state);
  assert.equal(model.tone, 'ready');
  assert.equal(planningActivityModel({state:'ready'}, {...state,now:'2026-10-25T02:00:00Z'}).detail,
    '02:32 · Calculation took 7.6 s');
  assert.match(model.detail, /25\/10\/2026 02:32 · Calculation took 7.6 s/);
  assert.doesNotMatch(model.detail, /GMT|UTC|Brussels/);
  const next = planningActivityModel({state: 'checking'}, state);
  assert.equal(next.tone, 'busy');
  assert.match(next.detail, /Previous plan accepted at 25\/10\/2026 02:32$/);
  assert.equal(planningActivityModel({state: 'error'}, state).tone, 'error');
  assert.equal(planningActivityModel({}, {...state, accepted: null}).tone, 'error');
  assert.equal(planningActivityModel({}, {...state, plan_authority: {ev: false, ess: false}}).tone, 'error');
  assert.equal(planningActivityModel({}, {...state, plan_recovery: {state: 'waiting'}}).tone, 'waiting');
  const saved = planningActivityModel({}, {...state, plan_recovery: {state: 'restored'}, plan_accepted_at: null});
  assert.equal(saved.label, 'Saved plan restored');
  assert.equal(saved.detail, 'Calculation took 7.6 s');
});

function activityElement() {
  const children = new Map(), attributes = new Map(), classes = new Set();
  return {hidden: false, dataset: {}, textContent: '',
    querySelector(selector) {
      if (!children.has(selector)) children.set(selector, activityElement());
      return children.get(selector);
    },
    setAttribute: (name, value) => attributes.set(name, value),
    getAttribute: name => attributes.get(name),
    classList: {toggle: (name, on) => on ? classes.add(name) : classes.delete(name),
      contains: name => classes.has(name)}};
}

test('manual recalculation gives immediate feedback, permits restart and ignores stale state', async () => {
  const root = activityElement(), button = activityElement();
  let resolve, requests = 0, locked = false;
  const view = new PlanningActivity(root, button, () => {
    requests++;
    return new Promise(done => { resolve = done; });
  }, () => locked);
  try {
    const request = view.recalculate();
    assert.equal(root.hidden, false);
    assert.equal(root.querySelector('[data-planning-label]').textContent, 'Starting');
    assert.equal(button.disabled, true);
    assert.equal(await view.recalculate(), null);
    assert.equal(requests, 1); // No duplicate POST while acknowledgement is pending.
    const activity = {request_id: 'newest', state: 'requested', requested_at: '2026-10-27T12:00Z', budget_seconds: 600};
    resolve({requested: true, planning_activity: activity});
    await request;
    assert.equal(button.disabled, false);
    assert.equal(root.querySelector('[data-planning-time]').textContent, '');
    assert.equal(button.querySelector('[data-recalculate-label]').textContent, 'Restart');
    assert.match(button.title, /Cancel the current calculation/);
    view.update({planning_activity: {...activity, state: 'calculating', started_at: activity.requested_at,
      elapsed_seconds: 12, stage: 'required_reference'}});
    assert.equal(root.querySelector('[data-planning-label]').textContent, 'Finding a plan');
    assert.equal(root.querySelector('[data-planning-time]').textContent, '0:12');
    view.update({planning_activity: {state: 'ready', requested_at: '2026-10-27T11:59Z'}});
    view.update({});
    assert.equal(view.activity.request_id, 'newest');
    locked = true;
    view.update({planning_activity: {...activity, state: 'checking'}});
    assert.equal(root.querySelector('[data-planning-label]').textContent, 'Finding a plan');
    locked = false;
    view.render();
    assert.equal(root.querySelector('[data-planning-label]').textContent, 'Validating');
    const restart = view.recalculate();
    assert.equal(root.querySelector('[data-planning-label]').textContent, 'Restarting');
    resolve({requested: true, planning_activity: {...activity, request_id: 'replacement', state: 'restarting'}});
    await restart;
    assert.equal(requests, 2);
    assert.equal(root.querySelector('#plan-icon').getAttribute('aria-label'), 'Restarting');
    const text = root.querySelector('[data-planning-label]').textContent;
    view.dispose();
    view.update({planning_activity: {...activity, state: 'error'}});
    assert.equal(root.querySelector('[data-planning-label]').textContent, text);
  } finally { view.dispose(); }
});

test('a failed recalculation request stays visible and never retries the mutation automatically', async () => {
  const root = activityElement(), button = activityElement();
  let requests = 0;
  const view = new PlanningActivity(root, button, async () => {
    requests++;
    throw new Error('SYNTHETIC request timeout');
  });
  try {
    await assert.rejects(view.recalculate(), /SYNTHETIC request timeout/);
    view.update({planning_activity: {state: 'idle'}});
    assert.equal(root.hidden, false);
    assert.equal(root.dataset.state, 'error');
    assert.equal(button.disabled, false);
    assert.equal(requests, 1);
    assert.match(root.querySelector('[data-planning-detail]').textContent, /SYNTHETIC request timeout/);
  } finally { view.dispose(); }
});

function syntheticEVStatus() {
  const at = '2026-10-25T12:00:00Z';
  return {now: at, revision: 7, demo: false, control_enabled: true,
    policy: {measurement_max_age_seconds: 30, timezone: 'Europe/Brussels'},
    capabilities: {ev_capacity_kwh: 60}, observation: {at, quality: 'measured',
      ev_state_known: true, connected: true, ev_kwh: 27, ev_power_kw: 4.1},
    command: {at, generation: 7, current_a: 6, phases: 3, ev_kw: 4.14, reason: 'SYNTHETIC request'},
    charger: {at, device_at: at, issue: null, waiting: null, control: 'SYNTHETIC control',
      states: {phase: '2', current: '6', force: '2', ev_status: '2', charger_status: '3', charger_error: '0'}}};
}

test('hands-off hides controller text during external charging but keeps faults and read warnings', () => {
  const state = syntheticEVStatus();
  state.ev_control = {requested: false};
  state.command.ev_kw = 0;
  state.observation.ev_power_kw = 1.146;
  state.ev_incident = {status: 'acknowledged'};
  state.charger.control = 'EV fault; stopped';
  assert.equal(evHeaderMessage(state), '');
  assert.equal(evStatusModel(state).status, 'Charging');
  state.charger.states.charger_error = '1';
  assert.equal(evHeaderMessage(state), 'EV charging needs attention');
  state.charger.states.charger_error = '0';
  state.actuator_health = {delivery_fault: true};
  assert.equal(evHeaderMessage(state), 'EV charging needs attention');
  state.actuator_health.delivery_fault = false;
  state.charger.issue = 'go-e read watchdog expired';
  assert.equal(evHeaderMessage(state), state.charger.issue);
  state.charger.issue = null;
  state.ev_control = {requested: true, revision: state.revision + 1};
  assert.equal(evHeaderMessage(state), '');
  state.revision++;
  state.charger.control = 'Preparing charger phase change';
  assert.equal(evHeaderMessage(state), state.charger.control);
  state.control_enabled = false;
  assert.equal(evHeaderMessage(state), '');
});

test('Pending P1 quarter keeps previous plan status visible without a failed calculation', () => {
  const model = planningActivityModel({state:'waiting', stage:'quarter_meter'},
    {accepted:{}, plan_authority:{ev:true, ess:true}});
  assert.equal(model.tone, 'waiting');
  assert.match(model.label, /meter reading/);
  assert.match(model.detail, /active for EV and ESS/);
});

test('Prepared phase shows the controller reason unless there is a fault', () => {
  const state = syntheticEVStatus();
  state.observation.ev_power_kw = 0;
  state.charger.states.force = '1';
  state.charger.control = 'Waiting for P1 confirmation of available grid capacity';
  state.charger.activity = {stage:'idle', label:'Waiting to charge', detail:state.charger.control,
    as_of:state.now, desired:{prepare_phase:true}};
  assert.equal(evHeaderMessage(state), state.charger.control);
  assert.match(evDiagnosisMarkup(state), /Waiting to charge[\s\S]*P1 confirmation/);
  state.charger.states.charger_error = '1';
  assert.doesNotMatch(evDiagnosisMarkup(state), /P1 confirmation/);
});

test('EV diagnosis shows a single planned status only when the measurement and request agree', () => {
  const state = syntheticEVStatus();
  state.ev_plan_valid = true;
  state.command.reason = 'Accepted schedule and measured balancing';
  state.charger.activity = {stage:'charging', label:'Charging', as_of:state.now};
  const text = () => evDiagnosisMarkup(state).replace(/<[^>]+>/g,' ').replace(/\s+/g,' ').trim();
  assert.equal(text(), 'Charging as planned');
  state.charger.states.charger_status = '4';
  state.charger.waiting = 'Charger reports forced stop';
  state.charger.activity = {stage:'idle', label:'Stopped as requested', as_of:state.now, detail:state.command.reason};
  state.observation.ev_power_kw = 0;
  assert.equal(text(), 'Stopped despite charging request');
  state.command.ev_kw = 0;
  state.command.current_a = 0;
  assert.equal(text(), 'Stopped as planned');
  state.ev_plan_valid = false;
  assert.doesNotMatch(text(), /as planned/);
  state.ev_plan_valid = true;
  state.ev_control = {requested:false};
  assert.equal(text(), 'Stopped');
  state.ev_control.requested = true;
  state.charger.activity.as_of = new Date(Date.parse(state.now)-31000).toISOString();
  assert.doesNotMatch(text(), /as planned/);
  state.charger.states.charger_error = '1';
  assert.match(text(), /fault/i);
});

test('EV controller countdown uses the real deadline and never declares charging when it expires', () => {
  const state = syntheticEVStatus();
  state.observation.ev_power_kw = 0;
  state.charger.states.force = '1';
  state.charger.states.charger_status = '4';
  state.charger.activity = {as_of: state.now, stage: 'settling', label: 'Settling before restart',
    detail: 'SYNTHETIC deliberate pause', until: '2026-10-25T12:00:18Z', duration_seconds: 30, timer: 'Restart hold'};
  const model = evControlActivityModel(state, 5);
  assert.equal(model.seconds, 13);
  assert.equal(model.stage, 'settling');
  assert.equal(model.tone, 'active');
  assert.match(evStatusMarkup(state), /<strong>Settling before restart<\/strong>[\s\S]*Restart hold/);
  assert.match(evStatusMarkup(state), /role="timer">Restart hold · 18s/);
  const expired = evControlActivityModel(state, 19);
  assert.equal(expired.seconds, 0);
  assert.equal(expired.timerLabel, 'Awaiting control update');
  assert.equal(expired.stage, 'settling');
  assert.equal(evControlActivityModel(state, 31).label, 'Controller status unavailable');
  state.charger.activity = {...state.charger.activity, stage: 'fault', label: 'Stopped for attention',
    detail: '<script>SYNTHETIC</script>', until: null};
  assert.equal(evControlActivityModel(state).tone, 'error');
  const markup = evStatusMarkup(state);
  assert.match(markup, /&lt;script&gt;SYNTHETIC&lt;\/script&gt;/);
  assert.doesNotMatch(markup, /<script>/);
  assert.equal(evControlActivityModel({...state, demo:true}), null);
  delete state.charger.activity;
  assert.equal(evControlActivityModel(state), null);
});

test('EV visualization distinguishes measured power, command intent and selector settings', () => {
  const state = syntheticEVStatus();
  const model = evStatusModel(state);
  assert.equal(model.status, 'Charging');
  assert.equal(model.soc, 45);
  assert.equal(model.power, 4.1);
  assert.equal(model.requestedPower, 4.14);
  assert.equal(model.phase, 3); // go-e selector code2 means three phases.
  assert.equal(model.current, 6);
  assert.equal(model.flowing, true);
  state.charger.states.phase = '1';
  assert.equal(evStatusModel(state).phase, 1);
  assert.match(evStatusMarkup(state), /Requested phase mode: 3 φ · waiting for confirmation/);
  assert.match(evStatusMarkup(state), /Measured power[\s\S]*4100[\s\S]*Controller request[\s\S]*4140/);
  state.observation.ev_power_kw = 0;
  assert.equal(evStatusModel(state).status, 'Waiting to charge');
  assert.equal(evStatusModel(state).flowing, false);
  state.charger.states.force = '1';
  assert.equal(evStatusModel(state).status, 'Stopped');
  state.charger.states.ev_status = '4';
  assert.equal(evStatusModel(state).status, 'Charging complete');
  state.observation.connected = false;
  assert.equal(evStatusModel(state).status, 'Disconnected');
});

test('actual EV power is independent of request and SoC, preserves signed/zero readings and input availability', () => {
  const state = syntheticEVStatus();
  state.observation.ev_state_known = false;
  state.command.ev_kw = 11.04;
  assert.equal(evMeasuredPower(state), 4.1);
  for (const value of [0, -.035, 4.45]) {
    state.live_inputs = {readings:{ev_kw:{value, received_at:state.now}}, cards:{ev:{label:'Connected'}}};
    assert.equal(evMeasuredPower(state), value);
    assert.equal(evStatusModel(state).power, value);
  }
  state.live_inputs.readings.ev_kw.issue = 'unavailable';
  assert.equal(evMeasuredPower(state), null);
  state.live_inputs.readings.ev_kw = {value:4.45, received_at:'2026-10-25T11:00:00Z'};
  assert.equal(evMeasuredPower(state), null);
  state.live_inputs.readings.ev_kw.display_current = true;
  assert.equal(evMeasuredPower(state), 4.45); // HA's current state is independent of the backend input watchdog.
  state.demo = true;
  assert.equal(evMeasuredPower(state), 4.1);
});

test('native signed EV display uses the actual HA meter while remaining read-only', () => {
  const state = syntheticEVStatus();
  const manifest = {entities:{ev_kw:'sensor.synthetic_ev_power'}};
  const hass = {states:{'sensor.synthetic_ev_power':{state:'-35',attributes:{unit_of_measurement:'W'}}},
    callService:() => assert.fail('A display projection must never write to HA')};
  const projected = nativeLiveState(state,hass,manifest);
  assert.equal(evMeasuredPower(projected), -.035);
  assert.equal(evStatusModel(projected).power, -.035);
  assert.equal(projected.command, state.command);
  assert.equal(projected.charger, state.charger);
});

test('EV visualization does not fabricate zero or verified settings from stale/missing readings', () => {
  const state = syntheticEVStatus();
  state.now = '2026-10-25T12:01:00Z';
  let model = evStatusModel(state);
  assert.equal(model.status, 'Readings unavailable');
  for (const key of ['soc', 'power', 'current', 'phase', 'requestedPower']) assert.equal(model[key], null, key);
  state.now = state.observation.at;
  state.charger.states.phase = '0';
  state.charger.issue = 'Automatic phase selector blocks EV control';
  model = evStatusModel(state);
  assert.equal(model.phase, 'auto');
  assert.equal(model.current, null);
  assert.equal(model.status, 'Readings unavailable');
  state.command.generation = 6;
  assert.equal(evStatusModel(state).requestedPower, null);
  state.charger = null;
  state.observation.ev_state_known = false;
  assert.equal(evStatusModel(state).soc, null);
  assert.match(evStatusMarkup(state), /— <small>W/);
});

test('EV live display can advance independently of stale control inputs without changing authority', () => {
  const state = syntheticEVStatus();
  state.live_inputs = {readings: {ev_kw: {value: 8, issue: 'read watchdog expired', received_at: state.now},
    ev_soc: {value: 88, issue: 'read watchdog expired', received_at: state.now}}, cards: {ev: {label: 'Connected'}}};
  assert.equal(evStatusModel(state).power, null);
  assert.equal(evStatusModel(state).soc, null);
  const manifest = {entities: {ev_kw: 'sensor.power', ev_soc: 'sensor.soc', connected: 'binary_sensor.connected'}};
  const projected = nativeLiveState(state, {states: {
    'sensor.power': {state: '1380', attributes: {unit_of_measurement: 'W'}},
    'sensor.soc': {state: '57', attributes: {unit_of_measurement: '%'}},
    'binary_sensor.connected': {state: 'on'}}}, manifest);
  assert.equal(evStatusModel(projected).power, 1.38);
  assert.equal(evStatusModel(projected).soc, 57);
  assert.equal(projected.live_inputs.readings.ev_kw.issue, 'read watchdog expired');
  assert.equal(projected.command, state.command);
  assert.equal(projected.charger, state.charger);
});

test('EV faults and recovery stay visible above power flow; detail text is escaped', () => {
  const state = syntheticEVStatus();
  state.charger.states.charger_error = '1';
  assert.equal(evStatusModel(state).tone, 'fault');
  state.ev_incident = {status: 'unresolved', detected_at: state.now, reason: '<img src=x onerror=alert(1)>'};
  assert.equal(evStatusModel(state).status, 'Fault · attention needed');
  const markup = evStatusMarkup(state);
  assert.match(markup, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.doesNotMatch(markup, /<img/);
  assert.doesNotMatch(markup, /ev-device-details|<details[^>]*data-ev-diagnosis|per-phase currents unavailable/);
  state.ev_incident.status = 'unresolved';
  assert.equal(evStatusModel(state).status, 'Fault · attention needed');
  state.ev_incident.status = 'acknowledged';
  state.charger.states.charger_error = '0';
  assert.equal(evStatusModel(state).status, 'Charging');
});

test('native phase selector is read-only and offers only guarded fixed options', () => {
  const manifest={phase_selector:'select.synthetic_phase'};
  const hass={states:{'select.synthetic_phase':{state:'1',attributes:{options:['0','1','2']}}},
    callService:()=>{throw new Error('Direct phase writes are forbidden');}};
  assert.deepEqual(phaseSelector(hass,manifest),{entity:'select.synthetic_phase',value:'1',options:['1','2']});
  assert.deepEqual(phaseSelector(hass,{...manifest,demo:true}).options,[]);
  hass.states['select.synthetic_phase'].state='unavailable';
  assert.deepEqual(phaseSelector(hass,manifest).options,[]);
});

test('EV sidebar retains raw diagnostics without the removed details foldout and phase controls use HA readback', () => {
  const state=syntheticEVStatus();
  state.phase_selector={value:'2',options:['0','1','2']};
  state.charger.states.heartbeat='1234';
  state.charger.states.charge_allowed='on';
  let markup=evStatusMarkup(state);
  assert.match(markup,/data-ev-phase="2"[^>]*aria-pressed="true"/);
  assert.match(markup,/data-ev-phase="1"[^>]*aria-pressed="false"/);
  assert.doesNotMatch(markup,/data-ev-phase="0"/);
  assert.match(markup,/Guarded one-time phase change/);
  assert.match(markup,/Allowed \(on\)/);
  assert.match(markup,/Time since last charger status change \(s\)[\s\S]*1234/);
  assert.match(markup,/HA read[\s\S]*Device frame/);
  assert.doesNotMatch(markup,/ev-device-details|per-phase currents unavailable/);
  state.now='2026-10-25T12:01:00Z';
  markup=evStatusMarkup(state,{phaseChanging:true,phaseError:'<SYNTHETIC error>'});
  assert.match(markup,/Unverified · 2/);
  assert.match(markup,/data-ev-phase="2"[^>]*disabled/);
  assert.match(markup,/&lt;SYNTHETIC error&gt;/);
});

test('EV sensor readings expose keyboard-native history buttons using only supplied entity mappings', () => {
  const state = syntheticEVStatus();
  const keys = ['ev_kw','ev_soc','connected','force','current','phase','charge_allowed','ev_status',
    'charger_status','charger_error','heartbeat'];
  const entities = Object.fromEntries(keys.map(key=>[key,'sensor.synthetic_'+key]));
  let markup = evStatusMarkup(state,{entities});
  for (const key of keys) {
    assert.match(markup,new RegExp(`<button type="button" class="entity-reading" data-entity-key="${key}"`));
    assert.ok(markup.includes(`Open ${entities[key]} in Home Assistant`));
  }
  assert.equal((markup.match(/data-ev-history="current-limit"/g)||[]).length,1);
  assert.equal((markup.match(/data-ev-history="current-setting"/g)||[]).length,1);
  assert.match(markup,/EnergyManager command intent; no HA sensor history/);
  assert.match(markup,/EnergyManager input read timestamp; no HA sensor history/);
  assert.match(markup,/EnergyManager validated device frame timestamp; no HA sensor history/);
  assert.doesNotMatch(markup,/data-entity-key="(?:command|request|device_at|at)"/);
  state.now='2026-10-25T12:01:00Z';
  markup=evStatusMarkup(state,{entities});
  assert.match(markup,/Unverified/);
  assert.match(markup,/data-entity-key="charger_error"/); // Unavailable mapped entities still have their own HA history.
});

test('EV history actions are absent in demo/standalone and unmapped readings explain their source', () => {
  const state=syntheticEVStatus();
  assert.doesNotMatch(evStatusMarkup(state),/data-entity-key=/);
  assert.match(evStatusMarkup(state),/Entity history is available in the native Home Assistant dashboard/);
  assert.doesNotMatch(evStatusMarkup(state,{entities:{}}),/data-entity-key=/);
  assert.match(evStatusMarkup(state,{entities:{}}),/No Home Assistant entity is mapped/);
  state.demo=true;
  const markup=evStatusMarkup(state,{entities:{ev_kw:'sensor.installation_power'}});
  assert.doesNotMatch(markup,/data-entity-key=|sensor.installation_power/);
  assert.match(markup,/Synthetic demo reading; no Home Assistant history/);
});

test('EV progress distinguishes the reported vehicle sample and actual total-energy source', () => {
  const state = syntheticEVStatus();
  state.observation.ev_progress = {usable:true,valid_until:state.now,estimated_kwh:23.25,
    counter_kwh:100.125,entity_id:'sensor.synthetic_eto',reported_kwh:22.932,
    vehicle_observed_at:null,counter_at:state.now,credited_kwh:.318,uncertain:true,source:'go-e total energy'};
  let markup = evStatusMarkup(state,{entities:{ev_soc:'sensor.synthetic_soc'}});
  assert.match(markup,/Estimated SoC[\s\S]*23.3 kWh/);
  assert.match(markup,/Charging counter[\s\S]*data-ha-entities="sensor.synthetic_eto"/);
  assert.match(markup,/Vehicle reported[\s\S]*Last EV SoC reading/);
  assert.match(markup,/Energy added so far[\s\S]*0.318 kWh/);
  assert.match(evStatusMarkup(state,{sourcesOpen:true}),/role="dialog" aria-label="Battery sources" >/);
  assert.doesNotMatch(markup,/Progress unavailable/);
  state.now = '2099-01-01T00:00:00Z';
  markup = evStatusMarkup(state);
  assert.match(markup,/Progress unavailable · EV paused/);
  assert.doesNotMatch(markup,/data-ha-entities=/);
});

test('EV demo ignores installation charger faults and live readings', () => {
  const state = syntheticEVStatus();
  state.demo = true;
  state.observation.quality = 'SYNTHETIC';
  state.live_inputs = {readings: {ev_kw: {value: 99, display_current: true}}};
  state.charger.states.charger_error = '1';
  state.actuator_health = {delivery_fault: true};
  state.ev_incident = {status: 'unresolved', reason: 'Installation fault'};
  const model = evStatusModel(state);
  assert.equal(model.power, 4.1);
  assert.equal(model.status, 'Charging');
  assert.equal(model.phase, null);
  assert.equal(model.current, null);
  assert.match(evStatusMarkup(state), /Synthetic demo/);
  assert.doesNotMatch(evStatusMarkup(state), /Installation fault/);
});

test('EV diagnostic colors distinguish a historical incident from current charger health', () => {
  const state = syntheticEVStatus();
  state.ev_incident = {status: 'unresolved', detected_at: state.now, reason: 'Earlier recovery failed'};
  state.charger.states.charge_allowed = 'off';
  state.charger.states.force = '1';
  state.charger.states.ev_status = '3';
  state.charger.states.charger_status = '4';
  const model = evStatusModel(state);
  const fields = Object.fromEntries(model.diagnostics.map(field => [field.key, field]));
  assert.equal(model.tone, 'fault');
  assert.equal(fields.charger_error.tone, 'good');
  assert.equal(fields.charger_error.text, 'None (0)');
  for (const key of ['charge_allowed', 'force', 'ev_status', 'charger_status']) {
    assert.equal(fields[key].tone, 'neutral', key);
  }
  assert.equal(fields.connected.tone, 'good');
  assert.match(evStatusMarkup(state), /data-ev-field="charger_error" class="ev-reading-good"/);
});

test('EV diagnostics color actual errors red, and stale or unknown codes remain unverified', () => {
  const state = syntheticEVStatus();
  state.charger.states.charger_error = '8';
  state.charger.states.ev_status = '5';
  state.charger.states.charger_status = '26';
  let fields = evStatusModel(state).diagnostics;
  for (const key of ['charger_error', 'ev_status', 'charger_status']) {
    assert.equal(fields.find(field => field.key === key).tone, 'error', key);
  }
  state.now = '2026-10-25T12:01:00Z';
  fields = evStatusModel(state).diagnostics;
  for (const field of fields.filter(field => field.key !== 'connected')) {
    assert.equal(field.tone, 'neutral', field.key);
    assert.equal(field.text, 'Unverified', field.key);
  }
  state.now = state.observation.at;
  state.charger.states.charger_status = '255';
  const unknown = evStatusModel(state).diagnostics.find(field => field.key === 'charger_status');
  assert.equal(unknown.text, 'Unknown (255)');
  assert.equal(unknown.tone, 'neutral');
});

test('EV diagnostics separate charging permission, waiting states and selected settings', () => {
  const state = syntheticEVStatus();
  state.charger.states.charge_allowed = 'on';
  state.observation.ev_power_kw = 0;
  state.charger.states.ev_status = '3';
  state.charger.states.charger_status = '23';
  const fields = Object.fromEntries(evStatusModel(state).diagnostics.map(field => [field.key, field]));
  assert.equal(fields.charge_allowed.tone, 'good');
  for (const [raw, text] of [['true','Allowed'], [true,'Allowed'], ['off','Blocked'], ['false','Blocked'],
    [false,'Blocked'], ['unavailable','Unverified']]) {
    state.charger.states.charge_allowed = raw;
    assert.equal(evStatusModel(state).diagnostics.find(field => field.key === 'charge_allowed').text, text);
  }
  assert.equal(fields.ev_status.tone, 'neutral');
  assert.equal(fields.charger_status.text, 'Phase switching (23)');
  assert.equal(fields.charger_status.tone, 'neutral');
  assert.equal(fields.force.tone, 'neutral');
  state.demo = true;
  state.observation.quality = 'SYNTHETIC';
  const demoFields = evStatusModel(state).diagnostics.filter(field => field.key !== 'connected');
  assert.ok(demoFields.every(field => field.tone === 'neutral' && field.text === 'Unverified'));
});

test('Home Assistant errors identify each action even beside an unrelated warning', () => {
  const stop = 'EV stop — Home Assistant denied access (HTTP 403).';
  const battery = 'ESS setpoint — Home Assistant redirected the request (HTTP 302). Execution is unconfirmed.';
  assert.equal(userMessage(stop), stop);
  assert.equal(userMessage(`Forecast unavailable: private | ${stop} | ${battery}`),
    `Forecast unavailable. Check the forecast sources. · ${stop} · ${battery}`);
  assert.equal(userMessage('RuntimeError: private | ' + stop, 'Unavailable'), 'Unavailable · ' + stop);
});

test('power display preserves signs, missing values and energy units', () => {
  assert.equal(watts(1.68), '1680');
  assert.equal(watts(-1.345), '-1345');
  assert.equal(watts(-0.0001), '0');
  assert.equal(watts(0), '0');
  assert.equal(watts(null), '—');
  assert.equal(watts(undefined), '—');
  assert.equal(watts('unavailable'), '—');
  assert.equal(powerText('Peak 4.25 kW; discharge -2.5kW; energy 3.2 kWh'),
    'Peak 4250 W; discharge -2500 W; energy 3.2 kWh');
  assert.equal(entityState({state: '1.68', unit: 'kW'}), '1680 W');
  assert.equal(entityState({state: '1680', unit: 'W'}), '1680 W');
  assert.equal(entityState({state: 'unavailable', unit: 'kW'}), 'unavailable kW');
});

test('Synthetic local dates use the installation clock, keep date-only values and cross midnight', () => {
  const zone = 'Europe/Brussels', start = '2026-12-27T10:56:16+00:00';
  assert.equal(localClock(Date.parse(start), zone), '11:56');
  assert.equal(localClock('2026-07-27T10:56:16Z', zone), '12:56');
  assert.equal(localStamp(0, 'UTC'), '01/01/1970 00:00');
  assert.equal(localStamp(null, zone), 'Unknown time');
  assert.equal(localClock('unavailable', zone), 'Unknown time');
  assert.equal(entityState({state:'2026-07-27 10:56:16+00:00'},zone), '27/07/2026 12:56');
  assert.equal(readingTime('18:01:07',zone,true), '18:01');
  assert.equal(localRange(start, '2026-12-27T12:15:00Z', zone), '27/12/2026 11:56 – 13:15');
  assert.equal(localRange(start, '2026-12-27T10:56:49Z', zone), '27/12/2026 11:56:16 – 11:56:49');
  assert.equal(localRange('2026-12-31T22:30Z', '2026-12-31T23:15Z', zone), '31/12/2026 23:30 – 01/01/2027 00:15');
  assert.equal(contextualTime(start, zone, '2026-12-27T11:00Z'), '11:56');
  assert.equal(entityState({state:start},zone), '27/12/2026 11:56');
  assert.equal(entityState({state:'2026-12-27'},'America/New_York'), '27/12/2026');
  assert.equal(entityState({state:'08:16:10'},zone), '08:16');
  assert.equal(entityState({state:'42',unit:'W'},zone), '42 W');
  for (const bad of [null, 'unavailable', 'unknown', '24:05', '0', '2026-02-31T16:00:00Z'])
    assert.equal(readingTime(bad, zone, true), null);
  const page = Object.assign(Object.create(TripCalendarPage.prototype), {state:{policy:{timezone:zone}}});
  assert.equal(page.eventTime('2026-12-27'), '27/12/2026');
  assert.equal(page.eventRange({start,end:'2026-12-27T11:15Z'}), '27/12/2026 11:56 – 12:15');
  assert.equal(page.eventTime('invalid'), '');
  const exact = '2026-10-25T01:30:18.123456+00:00';
  assert.equal(localInstant(parseDayFirst(localStamp(exact, zone)), zone, exact), exact);
  assert.equal(localInstant(parseDayFirst('29/03/2026 02:15'), zone), undefined);
});

test('Synthetic incident preview formats nested evidence without changing the download', () => {
  const events = [{at:'2026-12-27T10:56:16.125789+00:00', timezone:'Europe/Brussels',
    detail:{text:'Last read 2026-12-27T10:55:03Z', power_w:42}}];
  const before = JSON.stringify(events);
  const preview = incidentPreview(events, 'Europe/Brussels');
  assert.deepEqual(JSON.parse(preview), [{at:'27/12/2026 11:56:16',detail:{text:'Last read 27/12/2026 11:55:03',power_w:42}}]);
  assert.equal(JSON.stringify(events), before);
});

test('EV incident text includes local seconds and recovery phase without offsets', () => {
  const incident = {detected_at: '2026-10-25T12:01:30Z', status:'unresolved', reason:'No delivery'};
  assert.match(evFaultText(incident,'Europe/Brussels'), /stopped · check the charger.*13:01:30 · No delivery/);
  assert.equal(evFaultText(null,'Europe/Brussels'), '');
  assert.equal(evFaultText({...incident,status:'recovered'},'Europe/Brussels'), '');
  for (const instant of ['2026-10-25T00:30Z', '2026-10-25T01:30Z'])
    assert.equal(evIncidentTime(instant,'Europe/Brussels'), '25/10/2026 02:30:00');
});

test('watt settings round-trip power limits and the capacity tariff without changing cost', () => {
  const limit = {kind: 'number', path: 'capabilities.ac_charge_kw', label: 'AC limit (kW)'};
  assert.equal(settingLabel(limit), 'AC limit (W)');
  assert.equal(displaySetting(limit, 2.5), 2500);
  assert.equal(storedSetting(limit, '3100'), 3.1);
  assert.equal(storedSetting(limit, ''), null);
  const tariff = {kind: 'number', path: 'policy.capacity_eur_kw_month', label: 'Capacity tariff (€/kW/month)'};
  assert.equal(settingLabel(tariff), 'Capacity tariff (€/W/month)');
  assert.equal(displaySetting(tariff, 4.254), 0.004254);
  assert.equal(String(displaySetting(tariff, 4.5)), '0.0045');
  assert.equal(storedSetting(tariff, '0.0045'), 4.5);
  assert.equal(storedSetting(limit, '0.1'), 0.0001);
  assert.ok(Math.abs(storedSetting(tariff, '0.004254') - 4.254) < 1e-12);
  assert.ok(Math.abs(displaySetting(tariff, 4.254) * 2500 - 4.254 * 2.5) < 1e-12);
  const energy = {kind: 'number', path: 'capabilities.ev_capacity_kwh', label: 'Capacity (kWh)'};
  assert.equal(displaySetting(energy, 60), 60);
  assert.equal(settingLabel(energy), 'Capacity (kWh)');
});

test('Google calendar pickers render personal titles with fallback and restore selections by ID', async () => {
  const calendars = [
    {id: 'synthetic-home', summary: 'Aanduidingen', summaryOverride: 'SYNTHETIC Home', accessRole: 'owner'},
    {id: 'synthetic-ev&trips', summary: 'Aanduidingen', summaryOverride: 'SYNTHETIC <Trips> & "EV"', accessRole: 'writer'},
    {id: 'synthetic-default', summary: 'SYNTHETIC default', accessRole: 'owner'},
    {id: 'synthetic-empty', summary: 'SYNTHETIC fallback', summaryOverride: '', accessRole: 'writer'},
    {id: 'synthetic-reader', summary: 'Aanduidingen', summaryOverride: 'SYNTHETIC Appointments', accessRole: 'reader'},
  ];
  calendars.push({id: 'synthetic-busy', summary: 'SYNTHETIC busy', accessRole: 'freeBusyReader'});
  const destination = {value: 'synthetic-ev&trips'};
  const dedicated = {value: destination.value, checked: true};
  const referee = {value: 'synthetic-reader', checked: true};
  const list = {innerHTML: '', querySelector: () => destination, querySelectorAll: () => [dedicated, referee]};
  await TripCalendarPage.prototype.listCalendars.call({
    api: async (...args) => {
      assert.deepEqual(args, ['ev/calendar', 'POST', {action: 'calendars'}]);
      return {calendars};
    },
    connectionForm: {querySelector: () => list},
    info: {calendar: destination.value, selected: ['synthetic-home'], referee_selected: [referee.value]},
  });

  const [, writable] = list.innerHTML.match(/<select name="ev_calendar">(.*?)<\/select>/);
  assert.deepEqual(Array.from(writable.matchAll(/<option value="([^"]+)"( selected)?>([^<]*)<\/option>/g), match => match.slice(1)), [
    ['synthetic-home', undefined, 'SYNTHETIC Home'],
    ['synthetic-ev&amp;trips', ' selected', 'SYNTHETIC &lt;Trips&gt; &amp; &quot;EV&quot;'],
    ['synthetic-default', undefined, 'SYNTHETIC default'],
    ['synthetic-empty', undefined, 'SYNTHETIC fallback'],
  ]);
  assert.match(list.innerHTML, /data-visible value="synthetic-home" checked/);
  assert.match(list.innerHTML, /data-visible value="synthetic-reader">/);
  assert.match(list.innerHTML, /data-referee value="synthetic-reader" checked/);
  assert.doesNotMatch(list.innerHTML, /data-referee value="synthetic-busy"/);
  assert.ok(dedicated.disabled && !dedicated.checked && referee.checked);
  destination.value = 'synthetic-default';
  destination.onchange();
  assert.ok(!dedicated.disabled && referee.checked);
});

test('calendar alignment, leap years and invalid dates', () => {
  const february = monthDays(2028, 2);
  assert.equal(february[0], null); // Tuesday 1 February: Monday-first calendar.
  assert.equal(february[1], 1);
  assert.equal(february.filter(day => day !== null).length, 29);
  assert.equal(validLocal('2028-02-29T23:59'), true);
  for (const value of ['2027-02-29T07:00', '2026-10-24T24:00', '', '2026-13-01T12:00'])
    assert.equal(validLocal(value), false, value);
});

test('journey dates use configured timezone, including skipped and repeated DST times', () => {
  const zone = 'Europe/Brussels';
  assert.equal(localDateTime('2026-10-24T05:00:00Z', zone), '2026-10-24T07:00');
  assert.deepEqual(localInstants('2026-10-24T07:00', zone), ['2026-10-24T05:00:00.000Z']);
  assert.deepEqual(localInstants('2026-03-29T02:30', zone), []);
  assert.deepEqual(localInstants('2026-10-25T02:30', zone), [
    '2026-10-25T00:30:00.000Z', '2026-10-25T01:30:00.000Z'
  ]);
  assert.deepEqual(localInstants('2026-10-25T07:00', zone), ['2026-10-25T06:00:00.000Z']);
  assert.deepEqual(localInstants('2026-10-24T07:00', 'Asia/Kolkata'), ['2026-10-24T01:30:00.000Z']);
});

test('clock face selects all 24 hours and exact minutes', () => {
  assert.equal(clockValue(0, -105, 'hour'), 12);
  assert.equal(clockValue(0, -77, 'hour'), 0);
  assert.equal(clockValue(105, 0, 'hour'), 3);
  assert.equal(clockValue(77, 0, 'hour'), 15);
  assert.equal(clockValue(-105, 0, 'hour'), 9);
  const angle = 37 / 60 * Math.PI * 2;
  assert.equal(clockValue(Math.sin(angle) * 100, -Math.cos(angle) * 100, 'minute'), 37);
});

test('EV calendar keeps local days and elapsed time across both clock changes', () => {
  const autumn = scheduleDays(Date.parse('2026-10-24T10:00Z'), Date.parse('2026-10-31T10:00Z'), 'Europe/Brussels');
  assert.equal(autumn.length, 8); // Partial first and last days, seven elapsed days.
  assert.equal(autumn[1].date, '2026-10-25');
  assert.equal((autumn[1].end - autumn[1].start) / 3600000, 25);
  const spring = scheduleDays(Date.parse('2026-03-28T10:00Z'), Date.parse('2026-03-30T10:00Z'), 'Europe/Brussels');
  assert.equal((spring[1].end - spring[1].start) / 3600000, 23);
  const india = scheduleDays(Date.parse('2026-10-24T20:00Z'), Date.parse('2026-10-25T20:00Z'), 'Asia/Kolkata');
  assert.equal(india[0].date, '2026-10-25');
  assert.equal(new Date(india[0].start).toISOString(), '2026-10-24T18:30:00.000Z');
  const midnightShift = scheduleDays(Date.parse('2026-09-06T04:00Z'), Date.parse('2026-09-07T04:00Z'), 'America/Santiago');
  assert.ok(midnightShift.every(day => Number.isFinite(day.start) && day.end > day.start));
});

function syntheticSchedule() {
  return {now: '2026-10-24T10:00Z', revision: 2, ev_plan_valid: true, policy: {timezone: 'Europe/Brussels'},
    schedule_goals: [
      {id: 'overnight', revision: 1, kind: 'trip', title: 'SYNTHETIC overnight',
        deadline: '2026-10-24T20:00Z', return_at: '2026-10-25T08:00Z'},
      {id: 'unknown', revision: 1, kind: 'trip', title: 'SYNTHETIC unknown return',
        deadline: '2026-10-26T06:00Z', return_at: null},
      {id: 'morning', revision: 1, kind: 'daily', deadline: '2026-10-25T06:00Z'}
    ],
    accepted: {revision: 2, intervals: [{end: '2026-10-31T10:00Z'}],
      goals: [{id: 'morning', revision: 1, planned_kwh: 30, status: 'scheduled'}],
      sessions: [
        {id: 'ev-one', resource: 'ev', start: '2026-10-24T23:00Z', end: '2026-10-25T02:00Z'},
        {id: 'ess-one', resource: 'ess', start: '2026-10-24T12:00Z', end: '2026-10-24T13:00Z'}
      ]}};
}

test('EV calendar splits overnight events without duplicating energy or inventing a return', () => {
  const schedule = evSchedule(syntheticSchedule());
  const first = eventsOnDay(schedule.events, schedule.days[0], schedule.start, schedule.end);
  const second = eventsOnDay(schedule.events, schedule.days[1], schedule.start, schedule.end);
  assert.equal(first.find(event => event.type === 'away').right, schedule.days[0].end);
  assert.equal(second.find(event => event.type === 'away').left, schedule.days[1].start);
  assert.equal(second.filter(event => event.type === 'return').length, 1);
  assert.equal(schedule.events.filter(event => event.type === 'return').length, 1);
  assert.equal(schedule.events.find(event => event.type === 'away' && event.goal.id === 'unknown').end, schedule.end);
  assert.deepEqual(schedule.events.filter(event => event.type === 'charge').map(event => event.session.id), ['ev-one']);
  assert.equal(schedule.goals.find(goal => goal.kind === 'daily').planned_kwh, 30);
  assert.equal(schedule.events.filter(event => event.type === 'away').length, 2);
});

test('EV schedule shows requirements without presenting an obsolete plan as current', () => {
  const state = syntheticSchedule();
  state.revision++;
  const obsolete = evSchedule(state);
  assert.equal(obsolete.current, false);
  assert.equal(obsolete.events.some(event => event.type === 'charge'), false);
  assert.equal(obsolete.goals.find(goal => goal.kind === 'daily').planned_kwh, undefined);
  assert.equal(obsolete.events.some(event => event.type === 'daily'), true);
  state.accepted = null;
  assert.equal(evSchedule(state).events.filter(event => event.type === 'away').length, 2);
  const restarted = syntheticSchedule();
  restarted.ev_plan_valid = false;
  assert.equal(evSchedule(restarted).events.some(event => event.type === 'charge'), false);
});

test('a projected referee drive supplies departure, away and return items', () => {
  const state = syntheticSchedule();
  state.schedule_goals = [{id: 'drive-synthetic', revision: 3, kind: 'trip', title: 'Referee · fixture',
    deadline: '2026-10-25T01:00Z', return_at: '2026-10-25T05:00Z', distance_km: 42}];
  state.accepted = null;
  const schedule = evSchedule(state);
  assert.deepEqual(schedule.events.map(event => event.type), ['trip', 'away', 'return']);
  assert.equal(schedule.goals[0].distance_km, 42);
  assert.equal(schedule.events[1].end - schedule.events[1].start, 4 * 3600000);
});

test('EV agenda uses half-open day boundaries for returns and simultaneous targets', () => {
  const day = {start: 100, end: 200};
  const events = [
    {type: 'away', start: 50, end: 100},
    {type: 'return', start: 100, end: 100},
    {type: 'daily', start: 100, end: 100},
    {type: 'manual', start: 100, end: 100},
    {type: 'trip', start: 200, end: 200}
  ];
  assert.deepEqual(eventsOnDay(events, day, 0, 300).map(event => event.type), ['daily', 'manual', 'return']);
  assert.equal(eventsOnDay(events, day, 150, 180).length, 0);
});

test('native live values use HA states without mixing demo measurements', () => {
  const manifest = {demo: false, entities: {ev_soc: 'sensor.car', ess_soc: 'sensor.battery',
    connected: 'binary_sensor.car'}};
  const backend = {accepted: {id: 'unchanged'}, live_inputs: {cards: {ev: {value: 40}}}};
  const hass = {states: {'sensor.car': {state: '55', attributes: {unit_of_measurement: '%'}},
    'binary_sensor.car': {state: 'on'}}};
  const next = nativeLiveState(backend, hass, manifest);
  assert.equal(next.live_inputs.cards.ev.value, 55);
  assert.equal(next.live_inputs.cards.ev.label, 'Connected');
  assert.equal(backend.live_inputs.cards.ev.value, 40);
  assert.equal(next.accepted, backend.accepted);
  hass.states['sensor.car'].state = 'unavailable';
  assert.equal(nativeLiveState(backend, hass, manifest).live_inputs.cards.ev.value, null);
  assert.equal(nativeLiveState(backend, hass, {...manifest, demo: true}), backend);
});

test('native House uses the validated backend cache and stays unknown during its disconnect', () => {
  const entities = {grid_import_kw: 'sensor.p1_import', grid_export_kw: 'sensor.p1_export',
    pv_ac_kw: 'sensor.solar', ess_kw: 'sensor.ess', ev_kw: 'sensor.ev'};
  const states = Object.fromEntries(Object.values(entities).map(id => [id, {
    state: '0', attributes: {unit_of_measurement: 'W'}, last_updated: '2026-10-24T00:00:00Z'
  }]));
  const disconnected = {live_inputs: {connection: {ready: false, issue: 'Subscription unavailable'}, cards: {}}};
  const result = nativeLiveState(disconnected, {states}, {entities}).live_inputs;
  assert.equal(result.cards.house.value, null);
  assert.equal(result.cards.grid.value, 0);
  assert.equal(result.readings.ev_kw.reported_at, states['sensor.ev'].last_updated);
});

test('native live power reconstructs the AC balance and isolates unavailable sources', () => {
  const values = {grid_import_kw: [0, 'W'], grid_export_kw: [600, 'W'], pv_ac_kw: [1000, 'W'],
    pv_dc_kw: [1, 'kW'], ess_kw: [0, 'W'], ev_kw: [0, 'W'], ev_soc: [57, '%'], ess_soc: [50, '%']};
  const manifest = {demo: false, entities: Object.fromEntries(Object.keys(values).map(key => [key, `sensor.${key}`]))};
  const hass = {states: Object.fromEntries(Object.entries(values).map(([key, [value, unit]]) =>
    [`sensor.${key}`, {state: String(value), attributes: {unit_of_measurement: unit}}]))};
  const backend = {observation: {ev_kwh: 20}, hardware_control: {can_enable: false}};
  const result = nativeLiveState(backend, hass, manifest);
  assert.equal(result.live_inputs.cards.grid.value, -0.6);
  assert.equal(result.live_inputs.cards.solar.value, 2);
  assert.equal(result.live_inputs.cards.house.value, 0.4);
  assert.equal(result.hardware_control.can_enable, false);
  assert.equal(result.observation, backend.observation);
  hass.states['sensor.pv_dc_kw'].state = 'unavailable';
  assert.equal(nativeLiveState(backend, hass, manifest).live_inputs.cards.solar.value, null);
  assert.equal(nativeLiveState(backend, hass, manifest).live_inputs.cards.house.value, 0.4);
  hass.states['sensor.ev_soc'].state = ' ';
  assert.equal(nativeLiveState(backend, hass, manifest).live_inputs.cards.ev.value, null);
});

function browserContract() {
  const registry = new Map();
  globalThis.HTMLElement = class {};
  globalThis.customElements = {get: name => registry.get(name), define: (name, element) => registry.set(name, element)};
  globalThis.window = {customStrategies: []};
  globalThis.document = {};
  globalThis.location = {protocol: 'https:'};
}

test('managed strategy generates actual HA cards and adopts new release layout without changing YAML', async () => {
  browserContract();
  const {generateDashboard} = await import('../src/energymanager/assets/native-dashboard.js');
  const manifest = {version: '4.2.0', demo: false, entities: {ev_soc: 'sensor.car', ess_soc: 'sensor.battery'}};
  const config = {type: 'custom:energymanager'};
  const layout = generateDashboard(config, manifest, {addon: 'synthetic_energy_manager', manifest});
  assert.deepEqual(layout.views.map(view => view.path), ['overview', 'ev', 'profiles', 'market', 'diagnostics', 'settings']);
  assert.ok(layout.views.every(view => view.sections.every(section => section.cards.every(card => card.type !== 'tile'))));
  assert.ok(layout.views.every(view => view.sections.every(section => section.cards.every(card => card.type !== 'history-graph'))));
  assert.ok(!JSON.stringify(layout).includes('iframe'));
  const future = {...manifest, version: '4.3.0'};
  const updated = generateDashboard(config, future, {addon: 'synthetic_energy_manager', manifest: future});
  assert.notEqual(layout.views[1].sections[0].cards[0].type, updated.views[1].sections[0].cards[0].type);
  assert.deepEqual(config, {type: 'custom:energymanager'});
  const Card = customElements.get(layout.views[1].sections[0].cards[0].type.slice(7));
  const instance = new Card();
  instance.setConfig({view: 'overview', addon: 'synthetic_energy_manager'});
  let disposed = 0;
  instance.controller = {dispose() { disposed++; }};
  instance.setConfig({view: 'ev', addon: 'synthetic_energy_manager'});
  assert.equal(disposed, 1); // HA may reuse a card while switching views.
  assert.equal(instance.controller, null);
});

test('database diagnostics share one settings view and only retry on request', async t => {
  browserContract();
  document.getElementById = () => null;
  window.addEventListener = () => {};
  const {generateDashboard} = await import('../src/energymanager/assets/native-dashboard.js');
  const manifest = {version: '6.2.15', diagnostic: true, entities: {}};
  const layout = generateDashboard({}, manifest, {addon: 'synthetic_offline', manifest});
  assert.deepEqual(layout.views.map(view => view.path), ['diagnostics']);
  const {mountRecovery} = await import('../src/energymanager/assets/recovery.js');
  const {SettingsPage} = await import('../src/energymanager/assets/settings.js');
  const nodes = {};
  const root = {querySelector: name => nodes[name] ??= {}};
  let settings;
  t.mock.method(SettingsPage.prototype, 'render', function() { settings = this; });
  let reloads = 0;
  window.location = {reload: () => { reloads++; }};
  const calls = [];
  let available = false;
  const api = async (path, method = 'GET') => {
    calls.push([path, method]);
    if (path === 'database/retry' && available) throw new Error('Reply lost during restart');
    if (path === 'database') return {available, error: 'Test connection failed', addon: true};
    return {};
  };
  await mountRecovery(root, api, new AbortController().signal);
  assert.deepEqual(calls, [['database', 'GET'], ['settings', 'GET']]);
  assert.match(nodes['[data-location]'].textContent, /postgres_dsn/);
  const retry = nodes['[data-retry]'];
  settings.dirty = true;
  await retry.onclick();
  assert.equal(calls.length, 2);
  settings.dirty = false;
  await retry.onclick();
  assert.equal(reloads, 0);
  assert.equal(retry.disabled, false);
  assert.match(nodes['[data-status]'].textContent, /Still unavailable/);
  available = true;
  await retry.onclick();
  assert.equal(reloads, 1);
  assert.deepEqual(calls.slice(2), [
    ['database/retry', 'POST'], ['database', 'GET'], ['database/retry', 'POST'], ['database', 'GET']
  ]);
});

test('stable loader uses authenticated HA discovery, versioned assets and safe session renewal', async () => {
  browserContract();
  const {connectDashboard, ingressBase} = await import('../src/energymanager/assets/ha-card.js');
  assert.throws(() => ingressBase('https://outside.test/'), /ingress/);
  assert.throws(() => ingressBase('/api/hassio_ingress/token/../../'), /ingress/);
  const calls = [];
  let sessionCount = 0, version = '4.2.0', expire = false;
  const hass = {connection: {}, user: {is_admin: true}, async callWS(message) {
    calls.push(message);
    if (message.endpoint === '/addons') return {addons: [{slug: 'synthetic_energy_manager'}]};
    if (message.endpoint === '/addons/synthetic_energy_manager/info')
      return {ingress_url: '/api/hassio_ingress/synthetic-token'};
    if (message.endpoint === '/ingress/session') return {session: `synthetic-session-${++sessionCount}`};
    throw new Error('Unexpected Supervisor endpoint');
  }};
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({url, options});
    if (expire) { expire = false; return new Response('{}', {status: 401}); }
    return new Response(JSON.stringify({protocol: 1, version, entities: {}}));
  };
  try {
    const initial = await connectDashboard(hass);
    assert.equal(initial.assets, '/api/hassio_ingress/synthetic-token/frontend/4.2.0/');
    assert.match(document.cookie, /SameSite=Strict;Secure/);
    assert.equal(await connectDashboard(hass), initial);
    expire = true;
    await initial.request('state');
    assert.equal(sessionCount, 2);
    const before = requests.length;
    expire = true;
    await assert.rejects(initial.request('goals', 'POST', {title: 'SYNTHETIC'}));
    assert.equal(requests.length, before + 1); // Never replay a mutation automatically.
    assert.equal(requests.at(-1).options.headers['X-EnergyManager'], '1');
    version = '4.3.0';
    assert.match((await connectDashboard(hass, {}, true)).assets, /frontend\/4.3.0\/$/);
    assert.ok(calls.every(call => call.type === 'supervisor/api'));
    await assert.rejects(connectDashboard({...hass, user: {is_admin: false}}), /administrator/);
  } finally { globalThis.fetch = originalFetch; }
});

test('planning settings save numbers and show the actual restart requirement', async () => {
  browserContract();
  window.addEventListener = () => {};
  const {SettingsPage} = await import('../src/energymanager/assets/settings.js');
  const fields = [
    {path: 'policy.planning_budget_seconds', kind: 'number'},
    {path: 'policy.worker_processes', kind: 'integer'},
  ];
  const requests = [];
  const page = new SettingsPage({}, async (path, method, data) => {
    requests.push({path, method, data});
    return {revision: 'saved', fields, values: data.values, mode: 'configured',
      restart_required: requests.length > 1, backup: 'synthetic-copy'};
  });
  page.document = {fields, values: {}, revision: 'original'};
  page.saveButton = {};
  page.message = {};
  for (const [i, field] of fields.entries()) {
    page.controls.set(field.path, {value: ['30', '2'][i], dataset: {}, removeAttribute() {},
      closest: () => ({querySelector: () => ({})})});
  }
  await page.save();
  assert.deepEqual(requests[0], {path: 'settings', method: 'POST', data: {revision: 'original',
    values: {'policy.planning_budget_seconds': 30, 'policy.worker_processes': 2}}});
  assert.match(page.message.textContent, /No restart is needed/);
  page.controls.get('policy.worker_processes').value = '1';
  await page.save();
  assert.equal(requests[1].data.values['policy.worker_processes'], 1);
  assert.equal(requests[1].data.revision, 'saved');
  assert.match(page.message.textContent, /Restart to apply the remaining installation settings/);
});

test('compact daily energy keeps the frozen baseline across plans and rejects other dates/modes', () => {
  const summary = {date: '2026-10-25', timezone: 'Europe/Brussels', partial: true,
    prediction_revision: 2, prediction_plan_id: 'synthetic',
    kwh: {import: 4, export: 2, ess_charge: 1.5, ess_discharge: 1, solar_ac: 5, solar_dc: 1, house: 3, ev: 2},
    predicted_kwh: {import: 6, export: 3, ess_charge: 2, ess_discharge: 1.5, solar_ac: 7, solar_dc: 2, house: 5, ev: 4}};
  const state = {now: '2026-10-24T23:00:00Z', policy: {timezone: 'Europe/Brussels'}, revision: 2, accepted: {id: 'synthetic'},
    daily_estimate: {date: summary.date, timezone: summary.timezone, kind: 'midnight',
      captured_at: '2026-10-24T22:00:01Z', kwh: summary.predicted_kwh}};
  assert.deepEqual(dailyEnergyRows(summary, 'grid', state).map(row => [row.symbol,row.actual,row.predicted]),
    [['→','4.00','6.00'],['←','2.00','3.00']]);
  assert.deepEqual(dailyEnergyRows(summary, 'solar', state).map(row => row.symbol), ['∿','⎓']);
  assert.ok(dailyEnergyRows(summary, 'ess', state).every(row => row.partial));
  assert.deepEqual(dailyEnergyRows(summary, 'ess', state).map(row => [row.symbol, row.actual]),
    [['→', '1.50'], ['←', '1.00']]);
  assert.equal(dailyEnergyRows(summary, 'house', {...state, revision: 3, accepted: null})[0].predicted, '5.00');
  assert.equal(dailyEnergyRows(null, 'house', state)[0].predicted, '5.00');
  assert.match(dailyEnergyRows(null, 'house', state)[0].capture, /Fixed midnight estimate; captured 00:00\./);
  assert.equal(dailyEnergyRows(summary, 'house', {...state, demo: true})[0].predicted, '—');
  assert.equal(dailyEnergyRows(summary, 'house', {...state, now:'2026-10-25T23:00Z'})[0].predicted, '—');
  assert.equal(dailyEnergyRows(summary, 'house', {...state, now:'2026-10-25T23:00Z'})[0].actual, '—');
  assert.equal(dailyEnergyRows(null, 'ev', state)[0].actual, '—');
  assert.match(connectionIcon(true), /aria-label="Connected"/);
  assert.match(connectionIcon(false), /aria-label="Disconnected"/);
  assert.match(connectionIcon(null), /aria-label="Connection unknown"/);
});

const {GraphCursor, valueAt, clipSeries} = await import('../src/energymanager/assets/graph-cursor.js');
const {dashboardCache, graphDisplay, requestError, StatePoller} = await import('../src/energymanager/assets/dashboard-client.js');
const {hasTextSelection} = await import('../src/energymanager/assets/text-selection.js');

test('request errors keep technical details separate and preserve uncertain action outcomes', () => {
  const timeout = new DOMException('signal timed out', 'TimeoutError');
  assert.match(requestError(timeout, 'state?plan_id=private').message, /didn’t respond within 15 seconds/);
  assert.doesNotMatch(requestError(timeout, 'state?plan_id=private').message, /GET|state|private|may already/);
  assert.match(requestError(timeout, 'goals', 'POST').message, /may already have taken effect.*Check before trying again/);
  assert.match(requestError(new TypeError('Failed to fetch'), 'state').message, /Can’t reach EnergyManager/);
  const diagnostic = requestError(timeout, 'state?plan_id=private');
  assert.match(diagnostic.details, /GET state · signal timed out/);
  assert.doesNotMatch(diagnostic.details, /private/);
  const unreadable = requestError(new SyntaxError('Unexpected token <'), 'control', 'POST');
  assert.match(unreadable.message, /Check before trying again/);
  assert.doesNotMatch(unreadable.message, /token|POST|SyntaxError/);
  assert.equal(requestError(new Error('TypeError: internal details'), 'state').message,
    'Request failed. Check Diagnostics.');
  const invalid = Object.assign(new Error('Invalid settings'), {fields: {power: 'Invalid'}});
  assert.deepEqual(requestError(invalid, 'settings', 'POST').fields, invalid.fields);
  assert.doesNotMatch(requestError(invalid, 'settings', 'POST').message, /may already/);
});

test('state polling reuses only the matching immutable plan and clears removed plans', async () => {
  const plan = {id: 'one', flows: {grid: [1]}};
  const states = [{accepted: plan}, {accepted_unchanged: true, accepted_plan_id: 'one'},
    {accepted: {id: 'two'}}, {accepted: null}, {accepted_unchanged: true, accepted_plan_id: 'unknown'}];
  const paths = [];
  const poller = new StatePoller(async path => {paths.push(path); return states.shift();});
  assert.equal((await poller.poll()).accepted, plan);
  assert.equal((await poller.poll()).accepted, plan);
  assert.match(paths[1], /compact=1&plan_id=one/);
  assert.equal((await poller.poll()).accepted.id, 'two');
  assert.equal((await poller.poll()).accepted, null);
  await assert.rejects(poller.poll(), /plan has changed/);
});

test('native tabs share only same-session state and validate expired snapshots by plan ID', async () => {
  const runtime = {}, hass = {connection:{}, user:{id:'first'}};
  const cache = dashboardCache(runtime, hass);
  const first = {accepted:{id:'one'}, revision:1};
  const overview = new StatePoller(async () => first, cache);
  await overview.poll();
  const planning = new StatePoller(async path => {
    assert.match(path, /plan_id=one/);
    return {accepted_unchanged:true, accepted_plan_id:'one', revision:2};
  }, dashboardCache(runtime, {...hass}));
  assert.equal(planning.recent, first);
  cache.saved -= 5000;
  assert.equal(planning.recent, null);
  assert.equal((await planning.poll()).accepted, first.accepted);
  assert.equal(overview.recent.revision, 2);
  assert.equal(dashboardCache({}, hass).state, undefined);
  assert.equal(dashboardCache(runtime, {...hass, user:{id:'second'}}).state, undefined);
  dashboardCache(runtime, hass).state = first;
  assert.equal(dashboardCache(runtime, {...hass, connection:{}}).state, undefined);
});

test('switches share an in-flight read and a write invalidates late replies across views', async () => {
  const pending = [], cache = {};
  const read = () => new Promise(resolve => pending.push(resolve));
  const a = new StatePoller(read, cache), b = new StatePoller(read, cache);
  const one = a.poll(), two = b.poll();
  assert.equal(pending.length, 1);
  pending.shift()({accepted:{id:'original'}});
  assert.equal(await one, await two);
  const old = b.poll();
  a.invalidate();
  assert.equal(b.recent, null);
  const fresh = a.poll(true);
  pending[1]({accepted:{id:'replacement'}});
  await fresh;
  pending[0]({accepted_unchanged:true, accepted_plan_id:'original'});
  assert.equal(await old, null);
  assert.equal(b.recent.accepted.id, 'replacement');
  await assert.rejects(new StatePoller(async () => { throw Error('offline'); }, cache).poll(), /offline/);
  assert.equal(a.recent, null);
});

test('failed state polls back off, permit explicit refresh and recover without retrying actions', async () => {
  const originalNow = Date.now;
  let now = 0, calls = 0, fail = true;
  Date.now = () => now;
  const poller = new StatePoller(async () => {calls++; if (fail) throw new Error('SYNTHETIC timeout'); return {accepted: null};});
  try {
    await assert.rejects(poller.poll());
    assert.equal(poller.retryAt, 2000);
    assert.equal(await poller.poll(), null);
    assert.equal(calls, 1);
    now = 2000;
    await assert.rejects(poller.poll());
    assert.equal(poller.retryAt, 6000);
    fail = false;
    assert.deepEqual(await poller.poll(true), {accepted: null});
    assert.equal(poller.failures, 0);
    assert.equal(poller.retryAt, 0);
  } finally { Date.now = originalNow; }
});

test('text selection covers shadow text and a document range crossing its host', () => {
  const text = {}, host = {};
  const selection = {isCollapsed: false, anchorNode: text, focusNode: text, rangeCount: 1,
    getRangeAt: () => ({intersectsNode: node => node === host})};
  const root = {host, contains: node => node === text, ownerDocument: {getSelection: () => selection}};
  assert.ok(hasTextSelection(root));
  selection.anchorNode = selection.focusNode = {};
  assert.ok(hasTextSelection(root));
  selection.isCollapsed = true;
  assert.equal(hasTextSelection(root), false);
});
test('graph cursor follows displayed lines and preserves gaps and planned step boundaries', () => {
  const readings = [[0,100],[10,200],[20,null],[30,300]];
  assert.deepEqual(valueAt(readings, 5), {value:150, approximate:true});
  assert.deepEqual(valueAt(readings, 10), {value:200, approximate:false});
  assert.equal(valueAt(readings, -1), null);
  assert.equal(valueAt(readings, 15), null);
  assert.equal(valueAt(readings, 25), null);
  assert.equal(valueAt(readings, 31), null);
  assert.deepEqual(valueAt([[0,100],[10,100],[10,200],[20,200]],10), {value:200,approximate:false});
});

function syntheticGraphPointer(t, names = ['power','soc']) {
  const frames = new Map(), changes = [], controller = new AbortController();
  const originalRequest = globalThis.requestAnimationFrame, originalCancel = globalThis.cancelAnimationFrame;
  let frameID = 0, enabled = true;
  globalThis.requestAnimationFrame = callback => {frames.set(++frameID, callback); return frameID;};
  globalThis.cancelAnimationFrame = id => frames.delete(id);
  t.after(() => {controller.abort(); globalThis.requestAnimationFrame = originalRequest;
    globalThis.cancelAnimationFrame = originalCancel;});
  class Plot extends EventTarget {
    constructor() {super(); this.classes = new Set(); this.capture = null; this.captures = new Set();
      this.classList = {add: value => this.classes.add(value), remove: value => this.classes.delete(value),
        toggle: (value, active) => active ? this.classes.add(value) : this.classes.delete(value)};}
    setAttribute() {}
    focus() {}
    closest() {return null;}
    querySelector(selector) {return selector === 'svg' ? {getBoundingClientRect: () => ({left:0,width:1000})} : null;}
    setPointerCapture(id) {this.captures.add(id); this.capture = id;}
    hasPointerCapture(id) {return this.captures.has(id);}
    releasePointerCapture(id) {this.captures.delete(id); this.capture = [...this.captures].at(-1) ?? null;}
  }
  const plots = Object.fromEntries(names.map(name => [name,new Plot()]));
  const root = {ownerDocument: {getSelection: () => null}, querySelector: selector => {
    const plot = plots[selector.slice(1).split(' ')[0]];
    return selector.endsWith(' svg') ? plot.querySelector('svg') : plot;
  }};
  const cursor = new GraphCursor(root, String, {}, controller.signal,
    {enabled: () => enabled, changed: (range, finished) => changes.push({range,finished})}, names);
  const model = {start:0,end:21600000,width:1000,now:7200000};
  cursor.update(Object.fromEntries(names.map(name => [name,{...model}])));
  const emit = (type, x, y = 50, extra = {}) => {
    const event = new Event(type, {cancelable:true});
    Object.assign(event, {pointerId:1,pointerType:'mouse',button:0,buttons:type === 'pointerup' ? 0 : 1,
      clientX:x,clientY:y,...extra});
    plots[names[0]].dispatchEvent(event);
    return event;
  };
  return {cursor,changes,plots,controller,emit,disable: () => {enabled=false;},
    flush: () => {const pending=[...frames.values()]; frames.clear(); pending.forEach(callback=>callback());}};
}

test('horizontal graph dragging preserves duration, direction and the original pointer anchor', t => {
  const fixture = syntheticGraphPointer(t);
  fixture.emit('pointerdown', 200);
  fixture.emit('pointermove', 292.6, 54);
  fixture.emit('pointermove', 385.2, 52);
  assert.equal(fixture.changes.length, 0); // Multiple moves share one animation frame.
  fixture.flush();
  assert.ok(Math.abs(fixture.changes[0].range[0] + 4320000) < 0.001);
  assert.equal(fixture.changes[0].range[1]-fixture.changes[0].range[0], 21600000);
  assert.equal(fixture.changes[0].finished, false);
  fixture.emit('pointerup', 107.4, 58);
  const final = fixture.changes.at(-1);
  assert.ok(Math.abs(final.range[0] - 2160000) < 0.001);
  assert.equal(final.finished, true);
  assert.equal(fixture.plots.power.capture, null);
  assert.equal(fixture.cursor.pinned, false);
});

test('wheel zoom coalesces a burst, anchors time under the mouse and settles one archive update', async t => {
  const fixture = syntheticGraphPointer(t);
  const wheel = extra => {
    const event = new Event('wheel', {cancelable:true});
    Object.assign(event, {deltaX:0,deltaY:-100,deltaMode:0,clientX:289.5,ctrlKey:false,metaKey:false,...extra});
    fixture.plots.power.dispatchEvent(event);
    return event;
  };
  assert.equal(wheel({ctrlKey:true}).defaultPrevented, false);
  assert.equal(wheel({metaKey:true}).defaultPrevented, false);
  assert.equal(wheel({}).defaultPrevented, true);
  wheel({deltaX:-100,deltaY:0});
  assert.equal(fixture.changes.length, 0);
  fixture.flush();
  const [start,end] = fixture.changes[0].range, duration = end-start;
  assert.ok(Math.abs(duration - 21600000*Math.exp(-0.4)) < 0.001);
  assert.ok(Math.abs(start + 0.25*duration - 0.25*21600000) < 0.001);
  assert.equal(fixture.cursor.interacting, true);
  await new Promise(resolve => setTimeout(resolve, 220));
  assert.equal(fixture.changes.filter(change => change.finished).length, 1);
  assert.equal(fixture.cursor.interacting, false);
});

test('line/page wheel units, zoom bounds and cancellation preserve the final viewport', t => {
  const fixture = syntheticGraphPointer(t);
  const wheel = (deltaY, deltaMode, clientX=521) => {
    const event = new Event('wheel', {cancelable:true});
    Object.assign(event, {deltaX:0,deltaY,deltaMode,clientX}); fixture.plots.power.dispatchEvent(event);
  };
  wheel(1, 2);
  fixture.cursor.finishWheel();
  let [start,end] = fixture.changes.at(-1).range;
  assert.ok(Math.abs(end-start - 21600000*Math.E) < 0.001);
  assert.ok(Math.abs((start+end)/2 - 10800000) < 0.001);
  wheel(-1, 1);
  fixture.cursor.finishWheel();
  [start,end] = fixture.changes.at(-1).range;
  assert.ok(Math.abs(end-start - 21600000*Math.exp(-0.032)) < 0.001);
  for (let n=0;n<20;n++) wheel(-1000,0,58);
  fixture.flush(); [start,end] = fixture.changes.at(-1).range;
  assert.equal(end-start,15*60000);
  assert.ok(Math.abs(start) < 0.001);
  for (let n=0;n<20;n++) wheel(1000,0,58);
  fixture.flush(); [start,end] = fixture.changes.at(-1).range;
  assert.equal(end-start,7*24*3600000);
  const count = fixture.changes.length;
  wheel(120, 0);
  fixture.cursor.cancelNavigation();
  fixture.flush();
  assert.equal(fixture.changes.length, count);
  assert.equal(fixture.cursor.interacting, false);
});

test('two-finger panning preserves duration and ignores vertical centroid movement', t => {
  const fixture = syntheticGraphPointer(t);
  const touch = (type, id, x, y=50) => fixture.emit(type,x,y,{pointerId:id,pointerType:'touch'});
  assert.equal(touch('pointerdown',1,200).defaultPrevented, false);
  assert.equal(touch('pointerdown',2,400).defaultPrevented, true);
  touch('pointermove',1,250,100); touch('pointermove',2,450,100);
  fixture.flush();
  const range = fixture.changes.at(-1).range;
  assert.equal(range[1]-range[0], 21600000);
  assert.ok(Math.abs(range[0] + 50/926*21600000) < 0.001);
  touch('pointerup',1,250,100);
  const count = fixture.changes.length;
  touch('pointermove',2,500,100); touch('pointerup',2,500,100);
  fixture.flush();
  assert.equal(fixture.changes.length, count);
  assert.equal(fixture.cursor.pinned, false);
  assert.equal(fixture.cursor.interacting, false);
  assert.equal(fixture.plots.power.captures.size, 0);
});

test('pinch zoom preserves the midpoint time and has bounded duration', t => {
  const fixture = syntheticGraphPointer(t);
  const touch = (type, id, x) => fixture.emit(type,x,50,{pointerId:id,pointerType:'touch'});
  touch('pointerdown',1,100); touch('pointerdown',2,500);
  touch('pointermove',1,-100); touch('pointermove',2,700);
  fixture.flush();
  let range = fixture.changes.at(-1).range;
  assert.equal(range[1]-range[0], 10800000);
  const fraction = (300-58)/926;
  assert.ok(Math.abs(range[0] + fraction*10800000 - fraction*21600000) < 0.001);
  touch('pointermove',1,299); touch('pointermove',2,300);
  fixture.flush(); range=fixture.changes.at(-1).range;
  assert.equal(range[1]-range[0], 7*24*3600000);
  touch('pointermove',1,-1000000); touch('pointermove',2,1000000);
  fixture.flush(); range=fixture.changes.at(-1).range;
  assert.equal(range[1]-range[0], 15*60000);
});

test('third touch, pointer loss and disposal do not leave queued navigation or captures', t => {
  const fixture = syntheticGraphPointer(t);
  const touch = (type,id,x) => fixture.emit(type,x,50,{pointerId:id,pointerType:'touch'});
  touch('pointerdown',1,200); touch('pointerdown',2,400); touch('pointermove',2,500);
  touch('pointerdown',3,600);
  assert.equal(fixture.changes.filter(change=>change.finished).length, 1);
  const count=fixture.changes.length;
  touch('pointermove',3,700); touch('pointercancel',1,200); touch('pointerup',2,500); touch('pointerup',3,700);
  fixture.flush(); assert.equal(fixture.changes.length,count);
  touch('pointerdown',4,200); touch('pointerdown',5,400); touch('pointermove',5,500);
  fixture.controller.abort(); fixture.flush();
  assert.equal(fixture.changes.length,count);
  assert.equal(fixture.plots.power.captures.size,0);
  assert.equal(fixture.cursor.interacting,false);
});

test('monthly peak uses only a current recorded input, with explicit zero and demo isolation', () => {
  const state = syntheticEVStatus();
  state.observation.monthly_peak_kw = 2.5;
  state.policy.capacity_floor_kw = 2.5;
  state.accepted = {summary:{peak_kw:7}};
  assert.equal(monthlyPeakWatts(state),null);
  state.live_inputs = {readings:{monthly_peak_kw:{value:1.2,issue:null}}};
  assert.equal(monthlyPeakWatts(state),1200);
  const reading=state.live_inputs.readings.monthly_peak_kw;
  for (const value of [null,undefined,'', ' ',NaN,Infinity,-1]) {
    reading.value=value; assert.equal(monthlyPeakWatts(state),null);
  }
  reading.value=0; assert.equal(monthlyPeakWatts(state),0);
  reading.value=3; reading.issue='read watchdog expired'; assert.equal(monthlyPeakWatts(state),null);
  reading.display_current=true; assert.equal(monthlyPeakWatts(state),3000);
  state.demo=true; assert.equal(monthlyPeakWatts(state),2500);
  state.now='2026-10-25T12:01:00Z'; assert.equal(monthlyPeakWatts(state),null);
});

test('native monthly peak converts W and never replaces unavailable values with an old observation', () => {
  const state=syntheticEVStatus(), manifest={entities:{monthly_peak_kw:'sensor.peak'}};
  const hass={states:{'sensor.peak':{state:'3750',attributes:{unit_of_measurement:'W'}}}};
  assert.equal(monthlyPeakWatts(nativeLiveState(state,hass,manifest)),3750);
  hass.states['sensor.peak'].state='unavailable';
  assert.equal(monthlyPeakWatts(nativeLiveState(state,hass,manifest)),null);
});

test('graph clicks pin values and vertical gestures do not pan time', t => {
  const fixture = syntheticGraphPointer(t);
  fixture.emit('pointerdown', 200);
  fixture.emit('pointermove', 203);
  fixture.emit('pointerup', 203);
  assert.equal(fixture.cursor.pinned, true);
  assert.equal(fixture.changes.length, 0);
  fixture.emit('pointerdown', 200);
  fixture.emit('pointermove', 204, 80);
  fixture.emit('pointermove', 400, 85);
  fixture.emit('pointerup', 400, 85);
  fixture.flush();
  assert.equal(fixture.changes.length, 0);
});

test('graph cancellation finalizes once and disposal cancels pending rendering', t => {
  const fixture = syntheticGraphPointer(t);
  fixture.emit('pointerdown', 200);
  fixture.emit('pointermove', 100);
  fixture.emit('pointercancel', 100);
  fixture.emit('lostpointercapture', 100);
  fixture.flush();
  assert.equal(fixture.changes.length, 1);
  assert.equal(fixture.changes[0].finished, true);
  fixture.emit('pointerdown', 200);
  fixture.emit('pointermove', 100);
  fixture.controller.abort();
  fixture.flush();
  assert.equal(fixture.changes.length, 1);
  assert.equal(fixture.plots.power.capture, null);
  assert.equal(fixture.plots.power.classes.has('graph-panning'), false);
});

test('graph panning leaves secondary buttons, touch and disabled views alone', t => {
  const fixture = syntheticGraphPointer(t);
  for (const extra of [{button:2}, {pointerType:'touch'}]) {
    fixture.emit('pointerdown', 200, 50, extra);
    fixture.emit('pointermove', 100, 50, extra);
    fixture.emit('pointerup', 100, 50, extra);
  }
  fixture.disable();
  fixture.emit('pointerdown', 200);
  fixture.emit('pointermove', 100);
  fixture.emit('pointerup', 100);
  fixture.flush();
  assert.equal(fixture.changes.length, 0);
  assert.equal(fixture.plots.power.capture, null);
});

const {essSegments, essLane, essDetail} = await import('../src/energymanager/assets/ess-timeline.js');

function syntheticTimeline() {
  const origin = Date.parse('2026-10-25T00:00:00Z');
  const at = minute => origin + minute * 60000;
  const iso = minute => new Date(at(minute)).toISOString();
  const interval = (from, until) => ({start: iso(from), end: iso(until)});
  const state = {now: iso(0), revision: 1, observed: [], policy: {timezone: 'Europe/Brussels'},
    capabilities: {ess_capacity_kwh: 10}, plan_authority: {ess: true},
    accepted: {id: 'current', revision: 1, valid: true, intervals: [interval(0, 60), interval(60, 120)],
      flows: {ess_kw: [-1, 2], dc_store: [0, 0]}},
    strategic: {status: 'complete', plan_id: 'current', rows: []}};
  const run = (from, until) => essSegments(state, {}, at(from), at(until));
  const keys = segments => segments.map(item => [item.key, (item.start-origin)/60000, (item.end-origin)/60000]);
  return {state, at, iso, interval, run, keys};
}

test('ESS review holds only the plotted plan while compact polling advances, then releases even a failed review', async () => {
  const {state, at, iso, keys} = syntheticTimeline();
  const next = {...state.accepted, id:'next', revision:2, sessions:[{id:'new'}]};
  const pending = {...state, now:iso(1), revision:2, accepted:next, observation:{grid_kw:2}, strategic_pending:true,
    strategic:{plan_id:'next', status:'incomplete', rows:[]}};
  const finished = {...pending, strategic_pending:false, accepted_plan_id:'next', accepted_unchanged:true};
  delete finished.accepted;
  const queue = [state, pending, finished];
  const poller = new StatePoller(async () => queue.shift());
  const first = graphDisplay(await poller.poll());
  const held = graphDisplay(await poller.poll(), first);
  assert.equal(held.accepted, state.accepted);
  assert.equal(held.observation, pending.observation);
  assert.equal(poller.state.accepted, next);
  assert.deepEqual(keys(essSegments(held, {}, at(1), at(60))), [['normal',1,60]]);
  const shown = graphDisplay(await poller.poll(), held);
  assert.equal(shown.accepted, next);
  assert.deepEqual(keys(essSegments(shown, {}, at(1), at(60))), [['unavailable',1,60]]);
  assert.equal(graphDisplay({...pending, accepted:null}, held).accepted, null);
  assert.equal(graphDisplay(pending).accepted, null);
});

test('a superseding review replaces the displayed pair once, including partial results', () => {
  const {state, at, iso, keys} = syntheticTimeline();
  const waiting = id => ({...state, accepted:{...state.accepted,id}, strategic_pending:true,
    strategic:{plan_id:id,status:'incomplete',rows:[]}});
  const latest = waiting('latest');
  const held = graphDisplay(latest, graphDisplay(waiting('superseded'), state));
  assert.equal(held.accepted, state.accepted);
  const shown = graphDisplay({...latest, strategic_pending:false,
    strategic:{...latest.strategic, coverage:[[iso(0),iso(40)]]}}, held);
  assert.equal(shown.accepted, latest.accepted);
  assert.deepEqual(keys(essSegments(shown, {}, at(0), at(60))), [['normal',0,40],['unavailable',40,60]]);
});

test('ESS coverage distinguishes empty reviews, incomplete evidence, holes and stale revisions', () => {
  const {state, interval, run, keys} = syntheticTimeline();
  assert.deepEqual(keys(run(-10, 130)), [['unavailable',-10,0],['normal',0,120],['unavailable',120,130]]);
  state.accepted.intervals[1] = interval(75, 120);
  assert.deepEqual(keys(run(55, 80)), [['normal',55,60],['unavailable',60,75],['normal',75,80]]);
  state.strategic.status = 'incomplete';
  state.strategic.rows = [{...interval(5, 25), purposes: ['measured_deficit_forecast_recovery'], battery_kwh: 1.1}];
  assert.deepEqual(keys(run(0, 30)), [['unavailable',0,5],['recovery',5,25],['unavailable',25,30]]);
  state.strategic.plan_id = 'stale';
  assert.deepEqual(keys(run(5, 25)), [['unavailable',5,25]]);
  state.strategic.plan_id = 'current';
  state.plan_authority.ess = false;
  assert.deepEqual(keys(run(5, 25)), [['unavailable',5,25]]);
  state.plan_authority.ess = true;
  state.revision++;
  assert.equal(run(5, 25)[0].source, undefined);
  state.accepted = null;
  assert.deepEqual(keys(run(10, 15)), [['unavailable',10,15]]);
});

test('ESS partial review limits uncertainty to uncovered periods in the matching plan and history', () => {
  const {state, at, iso, interval, run, keys} = syntheticTimeline();
  state.strategic = {plan_id:'current', status:'incomplete', coverage:[[iso(0),iso(40)],[iso(50),iso(120)]],
    rows:[{...interval(5,15),purposes:['quarter_protection','tariff_shift']}]};
  const segments = run(0,120);
  assert.deepEqual(keys(segments), [['normal',0,5],['preparation',5,15],['normal',15,40],
    ['unavailable',40,50],['normal',50,120]]);
  for (const i of [0,1,2,4]) assert.doesNotMatch(essDetail(state, {}, segments[i]), /Battery strategy unavailable/);
  assert.match(essDetail(state, {}, segments[3]), /Battery strategy unavailable/);
  assert.deepEqual(keys(run(40,50)), [['unavailable',40,50]]);
  const history = {reviews:{old:{status:'incomplete', rows:[], coverage:[[iso(-30),iso(-10)]]}},
    spans:[{start:at(-40), end:at(0), evidence:{mode:'tracking',flow:'supply',plan_id:'old'}}]};
  assert.deepEqual(keys(essSegments(state, history, at(-40), at(4))),
    [['unavailable',-40,-30],['normal',-30,-10],['unavailable',-10,0],['normal',0,4]]);
  state.strategic.rows = [{...interval(35,55), purposes:['measured_deficit_forecast_recovery']}];
  assert.deepEqual(run(35,55).map(s => [s.key,s.incomplete]), [['recovery',false],['recovery',true],['recovery',false]]);
  state.strategic.rows = [];
  assert.deepEqual(keys(run(35,55)), [['normal',35,40],['unavailable',40,50],['normal',50,55]]);
  state.strategic.plan_id = 'stale';
  assert.deepEqual(keys(run(0,120)), [['unavailable',0,120]]);
  state.strategic.plan_id = 'current';
  for (const coverage of [[], null, [[iso(0),iso(40)],['invalid', iso(45)]], [[iso(60),iso(0)]]]) {
    state.strategic.coverage = coverage;
    assert.deepEqual(keys(run(0,120)), [['unavailable',0,120]]);
  }
});

test('ESS lane clips constituent periods, preserves overlapping purposes and reports one quantity per activity', () => {
  const {state, iso, interval, run, keys} = syntheticTimeline();
  state.strategic.rows = [
    {intervention:{periods:[[iso(5),iso(20)],[iso(20),iso(30)],[iso(40),iso(50)]],battery_kwh:3.2},
      purposes:['tariff_shift','anticipatory_quarter_reduction'],financial_eur:123,comparison:'private'},
    {...interval(15,25),purposes:['measured_deficit_forecast_recovery'],battery_kwh:1.5},
    {...interval(50,60),purposes:['quarter_protection']},
    {...interval(60,70),purposes:['forecast_pv_capture'],battery_kwh:2},
    {...interval(70,80),purposes:['preserve_for_later_use'],battery_kwh:3.2}
  ];
  const segments = run(10, 80);
  assert.deepEqual(keys(segments), [['preparation',10,15],['recovery',15,25],['preparation',25,30],
    ['normal',30,40],['preparation',40,50],['preparation',50,60],['headroom',60,70],['preserve',70,80]]);
  const body = i => essDetail(state, {}, segments[i]);
  assert.match(body(1), /^<p[^>]*>Planned · [^<]+<\/p><ul/);
  const items = [...body(1).matchAll(/<li>(.*?)<\/li>/gs)].map(match => match[1]);
  assert.match(items[0], /Reserve recovery.*Restoring 1\.5 kWh/s);
  assert.match(items[1], /Peak preparation.*Storing 3\.2 kWh/s);
  assert.match(items[2], /Economic charging.*Charging at a lower price/s);
  assert.deepEqual([...body(1).matchAll(/ess-swatch ess-(\w+)/g)].map(match => match[1]),
    ['recovery', 'preparation', 'economic']);
  assert.doesNotMatch(body(1), /\balso\b/i);
  assert.match(body(3), /ess-swatch ess-normal/);
  assert.match(body(1), /Economic charging/);
  assert.match(body(1), /Peak preparation/);
  assert.equal(body(1).match(/3.2 kWh/g).length, 1);
  assert.match(body(1), /3.2 kWh in total/);
  assert.doesNotMatch(body(1), /private|financial|123|comparison|counterfactual/);
  assert.match(body(5), /02:50.*02:00/);
  assert.doesNotMatch(body(5), /GMT|UTC|Brussels/);
  assert.match(body(6), /2 kWh from the battery/);
  assert.match(body(7), /Retaining 3.2 kWh/);
  assert.match(body(3), /Routine solar charging/);
  for (const i of segments.keys())
    assert.doesNotMatch(body(i), /Planned power profile|Power levels|<svg|<details|<table/);
  const lane = essLane(segments, state.policy.timezone, String);
  assert.equal(lane.match(/data-ess=/g).length, segments.length);
  assert.match(lane, /aria-label="Peak preparation/);
  assert.doesNotMatch(lane, /ess-key|ess-swatch|legend/);
});

test('ESS recorded interventions override plans, restrict by evidence, and never leak into the future', () => {
  const {state, at, iso, keys} = syntheticTimeline();
  const span = (start, end, mode, flow='supply') =>
    ({start:at(start),end:at(end),evidence:{mode,flow,plan_id:'old'}});
  const history = {reviews:{old:{status:'complete',rows:[
    {periods:[[iso(-30),iso(-10)]],purposes:['tariff_shift']}] }},
    spans:[span(-35,-25,'protection'),span(-25,-20,'tracking','charge'),span(-20,-10,'tracking'),
      span(-10,-8,'paused'),span(-8,-5,'restricted'),span(-5,-1,'unknown'),span(-1,5,'tracking')]};
  const segments = essSegments(state, history, at(-40), at(10));
  assert.deepEqual(keys(segments), [['unavailable',-40,-35],['protection',-35,-30],['protection',-30,-25],
    ['economic',-25,-10],['protection',-10,-8],['unavailable',-8,-5],
    ['unavailable',-5,-1],['normal',-1,0],['normal',0,10]]);
  const body = i => essDetail(state, {series:{ess_soc:[[at(-28), 57]]}}, segments[i]);
  assert.match(body(2), /^<p[^>]*>History · [^<]+<\/p>.*Controller intent.*<ul/);
  assert.match(body(2), /Peak protection.*Recorded charge · 57%<\/p><\/li>.*Planned strategy/s);
  assert.match(body(0), /ess-swatch ess-unavailable/);
  assert.match(body(2), /ess-swatch ess-protection.*Planned strategy.*ess-swatch ess-economic/s);
  assert.equal(body(3).match(/ess-swatch ess-economic/g).length, 1);
  assert.match(body(2), /Planned strategy.*Economic charging/);
  assert.doesNotMatch(body(2), /Planned power profile/);
  assert.match(body(4), /charging pause/);
  assert.match(body(5), /restricted/);
  assert.match(body(6), /No battery strategy/);
  assert.doesNotMatch(body(2) + body(3) + body(4), /meter recorded|measured power|matched|confirmed/i);
  delete history.reviews.old;
  assert.equal(essSegments(state, history, at(-1), at(0))[0].key, 'unavailable');
});

// Synthetic archive transport and measurements; no HA access.
const {GraphHistory, observedPoints, recordedSources} = await import('../src/energymanager/assets/graph-history.js');

test('graph history ignores obsolete responses, caches ranges and exposes archive failure', async () => {
  const pending = [];
  let renders = 0;
  const history = new GraphHistory(path => new Promise((resolve, reject) => pending.push({path, resolve, reject})), () => renders++);
  history.load(0, 3600000, 7200000);
  history.load(0, 3600000, 7200000);
  assert.equal(pending.length, 1);
  history.load(3600000, 7200000, 7200000);
  const old = [...history.requests.values()][0];
  const next = [...history.requests.values()][1];
  pending[1].resolve({sample_count: 2, bucket_seconds: 12, series: {house: [[3600000, 400]]}});
  await next;
  pending[0].resolve({sample_count: 1, series: {house: [[0, 100]]}});
  await old;
  assert.equal(history.data.sample_count, 2);
  assert.equal(renders, 1);
  history.load(0, 3600000, 7200000);
  assert.equal(history.data.sample_count, 1);
  assert.equal(pending.length, 2);
  history.load(7200000, 10800000, 10800000);
  const failure = [...history.requests.values()][0];
  pending[2].reject(new Error('SYNTHETIC archive timeout'));
  await failure;
  assert.match(history.status, /Couldn’t load older readings.*recent samples only.*timeout/);
  history.load(7200000, 10800000, 10800000);
  assert.equal(pending.length, 3); // Back off a failed archive rather than hammering it every state poll.
  history.dispose();
  history.load(0, 3600000, 7200000);
  assert.equal(pending.length, 3);
});

test('rolling graph history retains overlapping data through refresh and failure, clears unrelated ranges', async () => {
  const pending = [];
  const history = new GraphHistory(path => new Promise((resolve, reject) => pending.push({resolve, reject})), () => {});
  history.load(0, 3600000, 3600000);
  const data = {sample_count: 2, series: {house: [[0,100],[3500000,200]]}};
  pending[0].resolve(data);
  await [...history.requests.values()][0];
  history.load(60000, 3660000, 3660000);
  assert.equal(history.data, data);
  assert.ok(history.loading);
  pending[1].reject(new Error('SYNTHETIC timeout'));
  await [...history.requests.values()][0];
  assert.equal(history.data, data);
  assert.match(history.status, /showing previously loaded readings.*timeout/);
  history.load(60000, 3660000, 3660000);
  assert.equal(history.data, data); // Failed range backoff must retain it too.
  history.load(7200000, 10800000, 10800000);
  assert.equal(history.data, null);
  pending[2].resolve({sample_count: 0, series: {}});
  await [...history.requests.values()][0];
  history.dispose();
});

test('native history survives remounts, shares pending requests and revalidates rolling ranges', async () => {
  const storage = new Map(), pending = [];
  const read = () => new Promise(resolve => pending.push(resolve));
  const first = new GraphHistory(read, () => assert.fail('disposed view repainted'), storage);
  const mount = () => new GraphHistory(read, () => {}, storage);
  first.load(0, 3600000, 7200000, 'configured/UTC');
  first.dispose();
  const second = mount();
  second.load(0, 3600000, 7200000, 'configured/UTC');
  assert.equal(pending.length, 1);
  const history = {series:{}, sample_count:42};
  pending.shift()(history);
  await Promise.all([...first.requests.values(), ...second.requests.values()]);
  assert.equal(second.data, history);
  second.dispose();
  const repeated = mount();
  repeated.load(0, 3600000, 7200000, 'configured/UTC');
  assert.equal(repeated.data, history);
  assert.equal(pending.length, 0);
  const rolling = mount();
  rolling.load(60000, 3660000, 7200000, 'configured/UTC');
  assert.equal(rolling.data, history);
  assert.equal(pending.length, 1);
  pending.shift()({series:{}, sample_count:43});
  await Promise.all(rolling.requests.values());
  assert.equal(rolling.data.sample_count, 43);
  const other = mount();
  other.load(60000, 3660000, 7200000, 'demo/UTC');
  assert.equal(other.data, null);
  pending.shift()({series:{}});
  await Promise.all(other.requests.values());
});

test('graph history never retains another operating mode or timezone', async () => {
  const pending = [];
  const history = new GraphHistory(() => new Promise(resolve => pending.push(resolve)), () => {});
  history.load(0, 3600000, 3600000, 'configured/Europe/Brussels');
  pending[0]({sample_count: 1, series: {house: [[0,400]]}});
  await [...history.requests.values()][0];
  history.load(0, 3600000, 3600000, 'demo/Europe/Brussels');
  assert.equal(history.data, null);
  const demoRequest = [...history.requests.values()][0];
  history.load(0, 3600000, 3600000, 'demo/UTC');
  pending[1]({sample_count: 9});
  await demoRequest;
  assert.equal(history.data, null);
  pending[2]({sample_count: 2, series: {}});
  await [...history.requests.values()][0];
  assert.equal(history.data.sample_count, 2);
  history.dispose();
});

test('observed graphs merge older archive with recent snapshots while preserving missing readings', () => {
  const start = Date.parse('2026-10-24T00:00Z');
  const sample = {at: new Date(start).toISOString(), quality: 'measured', house_kw: 0.4,
    pv_ac_kw: 1, pv_dc_kw: 0, ev_power_kw: 0, ess_power_kw: 0, ev_kwh: 24, ess_kwh: 7};
  const state = {demo: false, now: new Date(start + 150000).toISOString(), policy: {measurement_max_age_seconds: 30},
    capabilities: {ev_capacity_kwh: 60, ess_capacity_kwh: 14}, observed: [
      sample, {...sample, quality: 'unknown'}, {...sample, at: new Date(start + 5000).toISOString()},
      {...sample, at: new Date(start + 90000).toISOString(), ev_state_known: false}
    ]};
  const archive = {series: {house: [[start - 3600000, 200], [start, 399]], ev_soc: [[start - 3600000, 40]]}};
  const house = observedPoints(state, archive, 'house');
  assert.deepEqual(house, [[start - 3600000, 200], [start - 3570000, null], [start, 400], [start + 5000, 400],
    [start + 35000, null], [start + 90000, 400], [start + 120000, null]]);
  const ev = observedPoints(state, archive, 'ev', true);
  assert.equal(ev.find(point => point[0] === start)[1], 40);
  assert.equal(ev.find(point => point[0] === start + 90000)[1], null);
  assert.equal(state.observed[0], sample); // Projection does not change backend evidence.
});

test('ESS display reverses raw discharge power across archive and live data without changing evidence or SoC', () => {
  const start = Date.parse('2026-10-29T08:00Z');
  const sample = {at: new Date(start).toISOString(), quality: 'measured',
    house_kw: 2, pv_ac_kw: 1, pv_dc_kw: 0, ev_power_kw: 0, ess_power_kw: 1.5, ess_kwh: 7};
  const state = {demo: false, now: new Date(start + 20000).toISOString(),
    policy: {measurement_max_age_seconds: 30}, capabilities: {ess_capacity_kwh: 14},
    observed: [sample, {...sample, at: new Date(start + 10000).toISOString(), ess_power_kw: -2},
      {...sample, at: new Date(start + 20000).toISOString(), ess_power_kw: null}]};
  const archive = {series: {ess: [[start - 30000, -500], [start - 20000, null],
    [start - 10000, 1500]], ess_soc: [[start - 10000, 50]]}};
  const evidence = structuredClone({state, archive});
  assert.deepEqual(observedPoints(state, archive, 'ess'), [
    [start - 30000, 500], [start - 20000, null], [start - 10000, -1500],
    [start, -1500], [start + 10000, 2000], [start + 20000, null]]);
  assert.equal(observedPoints(state, archive, 'grid').find(([at]) => at === start)[1], -500);
  assert.deepEqual(observedPoints(state, archive, 'ess', true).map(([, value]) => value), [50, 50, 50, 50]);
  assert.deepEqual({state, archive}, evidence);
});

test('a ring of repeated expired snapshots cannot erase the valid archived reading', () => {
  const start = Date.parse('2026-10-24T00:00Z');
  const state = {demo: false, now: new Date(start + 120000).toISOString(),
    capabilities: {ev_capacity_kwh: 60, ess_capacity_kwh: 14}, policy: {measurement_max_age_seconds: 30},
    observed: [{at: new Date(start).toISOString(), quality: 'unknown'}]};
  const archive = {series: {house: [[start, 400], [start + 30000, null]]}};
  assert.deepEqual(observedPoints(state, archive, 'house'), archive.series.house);
});


test('independent recent readings preserve a derived House gap in both dashboard graphs', () => {
  const t = Date.parse('2026-10-24T00:00:00Z');
  const state = {demo: false, now: new Date(t + 10000).toISOString(), policy: {measurement_max_age_seconds: 30},
    observed: [
      {at: new Date(t + 5000).toISOString(), quality: 'unknown', graph_values: {house: null, grid: 600, ess: 500}},
      {at: new Date(t + 10000).toISOString(), quality: 'measured', graph_values: {house: 400, grid: 600, ess: 500}}
    ]};
  state.observed[1].graph_sources = {grid: ['sensor.new_p1']};
  const archive = {series: {house: [[t, 300], [t + 5000, 350]], grid: [[t, 600]]},
    source_changes: [[t, {grid: ['sensor.original_p1']}]]};
  assert.deepEqual(recordedSources(state, archive, t, 'grid', false), ['sensor.original_p1']);
  assert.deepEqual(recordedSources(state, archive, t + 10000, 'grid', false), ['sensor.new_p1']);
  assert.deepEqual(observedPoints(state, archive, 'house'), [[t, 300], [t + 5000, null], [t + 10000, 400]]);
  assert.deepEqual(observedPoints(state, archive, 'grid').map(([, value]) => value), [600, 600, 600]);
  assert.deepEqual(observedPoints(state, archive, 'ess').map(([, value]) => value), [-500, -500]);
  assert.ok(observedPoints({...state, demo: true}, null, 'grid').every(([, value]) => value === null));
});

test('graph window boundaries keep bracketing line values without extrapolating across missing data', () => {
  const clipped = clipSeries([[0,100],[10,100],[10,200],[20,200]], 5, 15);
  assert.deepEqual(valueAt(clipped, 5), {value:100,approximate:true});
  assert.deepEqual(valueAt(clipped, 15), {value:200,approximate:true});
  assert.deepEqual(valueAt(clipped, 10), {value:200,approximate:false});
  assert.deepEqual(clipSeries([[0,100],[10,null],[20,200]], 5, 15), [[10,null]]);
});


test('planning notices distinguish HA handoff, local-only delivery and pending retry', () => {
  assert.equal(notificationStatus('delivered'), 'Phone alert sent to Home Assistant');
  assert.match(notificationStatus('local_only'), /No phone set up/);
  assert.match(notificationStatus('retrying'), /Retrying phone alert/);
  assert.match(notificationStatus('waiting_for_retry'), /if recalculation fails/);
  assert.equal(notificationStatus(null), '');
});


test('past trips show underway or awaiting return rather than waiting for a new plan', () => {
  const now = '2026-10-28T12:00Z';
  const goal = {kind: 'trip', deadline: '2026-10-28T10:00Z', return_at: '2026-10-28T14:00Z'};
  assert.equal(goalStatus(goal, now), 'Underway');
  assert.equal(goalStatus({...goal, return_at: null}, now), 'Awaiting return');
  assert.equal(goalStatus({...goal, return_at: '2026-10-28T11:00Z'}, now), 'Awaiting return');
  assert.equal(goalStatus({...goal, deadline: '2026-10-28T13:00Z'}, now), 'Waiting');
  assert.equal(goalStatus({...goal, deadline: '2026-10-28T13:00Z', status: 'met'}, now), 'Scheduled');
});


test('EV page mounts the trip calendar alongside the EV controls and forecast', () => {
  const scroller = {scrollLeft: 0};
  const calendarRoot = {contains: () => false};
  let mounted;
  const root = {hidden: true, innerHTML: '', addEventListener() {}, contains: () => false,
    getRootNode: () => ({activeElement: null}),
    querySelector: selector => selector === '.ev-calendar-scroll' ? scroller :
      selector === '.ev-status' ? {after(element) { mounted = element; }} : selector === '.ev-layout' ? {} : null};
  const page = new EVSchedulePage(root, {
    entities: {}, tripCalendar: {root: calendarRoot, busy: false, update(){}, dispose(){}}
  });
  const state = {...syntheticEVStatus(), ...syntheticSchedule(), accepted: null};
  Object.assign(state.policy, {arrival_reserve_km: 30, consumption_kwh_per_100km: 18});
  state.schedule_goals = state.schedule_goals.map(goal => ({distance_km: 44, target_soc_percent: 50, ...goal}));
  try {
    page.render(state);
    assert.equal(mounted, calendarRoot);
    assert.match(root.innerHTML, /EV fault history/);
    assert.match(root.innerHTML, /Seven-day calendar/);
    assert.doesNotMatch(root.innerHTML, /data-ev-add|Next requirement|Planned EV charging/);
    const goal = {kind:'manual', title:'Later <goal>', target_soc_percent:85};
    state.schedule_goals.push({...goal,id:'boundary',deadline:'2026-10-31T10:00Z'},
      {...goal,id:'later',deadline:'2026-12-10T11:00Z'}, {...goal,id:'near',deadline:'2026-10-27T11:00Z'});
    page.render(state);
    for (const id of ['boundary','later']) {
      assert.ok(root.innerHTML.includes('data-ev-edit="'+id+'"'));
      assert.ok(root.innerHTML.includes('data-ev-remove="'+id+'"'));
    }
    assert.doesNotMatch(root.innerHTML, /data-ev-edit="near"|Later <goal>/);
    state.trip_calendar = {calendar:'synthetic-ev'};
    page.render(state);
    assert.match(root.innerHTML, /data-ev-edit="near"/);
    assert.match(root.innerHTML, /Later &lt;goal&gt;/);
    assert.doesNotMatch(root.innerHTML, /data-ev-remove="morning"/);
  } finally { page.dispose(); }
});


test('session details name allocated trips, distinguish target support and escape goal text', () => {
  const row = {goal_id:'one', title:'Trip <img src=x> & test', deadline:'2026-10-29T07:00Z',
    kind:'trip', energy_kwh:6, target_kwh:8};
  const markup = sessionContributionMarkup({energy_attribution:{method:'existing_charge_first',
    driving:[row, {...row, title:'Second trip', goal_id:'two', energy_kwh:2}],
    targets:[{...row, energy_kwh:8}], stored_kwh:0, unresolved_kwh:0}}, value => value);
  assert.match(markup, /6.00 kWh driving \/ 8.00 kWh target/);
  assert.match(markup, /2.00 kWh driving/);
  assert.equal((markup.match(/<li>/g) || []).length, 2);
  assert.doesNotMatch(markup, /towards|Planned energy use|Existing battery|not additional energy/);
  assert.match(markup, /Trip &lt;img src=x&gt; &amp; test/);
  assert.doesNotMatch(markup, /<img|Contributes to|shared goals/);
});

test('session details keep only compact target rows and brief unknown or legacy fallbacks', () => {
  assert.match(sessionContributionMarkup({}, value => value), /older plan/);
  const markup = sessionContributionMarkup({energy_attribution:{driving:[], targets:[],
    stored_kwh:3, unresolved_kwh:5}}, value => value);
  assert.equal(markup, '<p>Some contributions are unknown.</p>');
  const row = {goal_id:'morning', title:'Morning minimum', deadline:'29 Oct, 07:00', energy_kwh:2.81, target_kwh:23.4};
  const session = {energy_attribution:{driving:[], targets:[row], stored_kwh:2.9, unresolved_kwh:0}};
  const before = JSON.stringify(session);
  const compact = sessionContributionMarkup(session, value => value);
  assert.match(compact, /Morning minimum<\/strong> · 29 Oct, 07:00 — 2.81 kWh<\/li>/);
  assert.doesNotMatch(compact, /23.40|towards|Stored|stored|No driving|Battery targets supported|Contributes to/);
  assert.equal(JSON.stringify(session), before);
});


test('vehicle fault has its own diagnostic/history source and stale reports remain unverified', () => {
  const state = syntheticEVStatus();
  state.charger.vehicle_charging = {configured: true, state: 'FAULT', read_at: state.now,
    issue: null, error: 'Vehicle reports charging FAULT'};
  let model = evStatusModel(state);
  assert.equal(model.tone, 'fault');
  assert.match(model.reason, /Vehicle reports/);
  assert.equal(model.diagnostics.find(f => f.key === 'vehicle_charging').tone, 'error');
  assert.match(evStatusMarkup(state), /data-ev-field="vehicle_charging"/);
  state.now = '2026-10-25T12:01:00Z';
  model = evStatusModel(state);
  assert.equal(model.diagnostics.find(f => f.key === 'vehicle_charging').text, 'Unverified');
  assert.equal(model.diagnostics.find(f => f.key === 'vehicle_charging').tone, 'neutral');
});


test('a restored schedule is current only with matching backend recovery authority', () => {
  const state = syntheticSchedule();
  state.accepted.id = 'saved-plan';
  state.revision++;
  state.plan_recovery = {state: 'restored', plan_id: 'saved-plan', revision: state.revision};
  assert.equal(evSchedule(state).current, true);
  state.plan_recovery.plan_id = 'other-plan';
  assert.equal(evSchedule(state).current, false);
  state.plan_recovery.plan_id = 'saved-plan';
  state.ev_plan_valid = false;
  assert.equal(evSchedule(state).current, false);
});


import {profileGraph, ApplianceProfilesPage} from '../src/energymanager/assets/appliance-profiles.js';

test('appliance profile graph preserves measured peaks and breaks at invalid readings or polling gaps', () => {
  const graph = profileGraph([{seconds: 0, power_w: 500}, {seconds: 5, power_w: 2400},
    {seconds: 10, power_w: null}, {seconds: 15, power_w: 200}, {seconds: 40, power_w: 300}]);
  assert.match(graph, /2400 W/);
  assert.match(graph, /missing readings leave gaps/);
  const measurementPath = graph.match(/<path d="([^"]+)" fill="none" stroke="#007ac2"/)[1];
  assert.equal((measurementPath.match(/M/g) || []).length, 3);
  assert.equal((measurementPath.match(/H/g) || []).length, 1);
  assert.doesNotMatch(graph, /NaN|Infinity/);
  assert.doesNotMatch(profileGraph([]), /NaN|Infinity/);
});


test('saved appliance profile graph explicitly marks its trimmed selection', () => {
  const graph = profileGraph([{seconds: 0, power_w: 500}, {seconds: 100, power_w: 500}], 15,
    {start_seconds: 20, end_seconds: 80});
  assert.match(graph, /data-profile-shade/);
  assert.match(graph, /data-trim-boundary="start"/);
  assert.match(graph, /data-trim-boundary="end"/);
  assert.match(graph, /translate\(203\.2/);
  assert.match(graph, /translate\(638\.8/);
});


test('local profile saves advance matching forms without clearing drafts or bypassing a stale revision', () => {
  const forms = [{dataset: {revision: '4'}, value: 'SYNTHETIC unsaved text'}, {dataset: {revision: '3'}}];
  const page = {root: {querySelectorAll: () => forms}};
  ApplianceProfilesPage.prototype.advanceRevision.call(page, 4, 5);
  assert.equal(forms[0].dataset.revision, 5);
  assert.equal(forms[0].value, 'SYNTHETIC unsaved text');
  assert.equal(forms[1].dataset.revision, '3');
  ApplianceProfilesPage.prototype.advanceRevision.call(page, 5, 7);
  assert.equal(forms[0].dataset.revision, 5);
});


function syntheticPowerPlan() {
  const start = Date.parse('2026-10-25T00:30:00Z');
  const intervals = Array.from({length: 3}, (_, index) => ({
    start: new Date(start + index * 1800000).toISOString(), end: new Date(start + (index + 1) * 1800000).toISOString()
  }));
  return {now: '2026-10-25T00:30:00Z', revision: 5, ev_plan_valid: true,
    capabilities: {ac_discharge_efficiency: .9}, policy: {timezone: 'Europe/Brussels'},
    accepted: {id: 'SYNTHETIC plan', revision: 5, valid: true, intervals,
      goals: [{id: 'test-goal', revision: 1}],
      flows: {ev_kw:[3.5,0,2],ess_kw:[-2.5,3.45,0],dc_store:[1,0,2]}}};
}

const syntheticPowerTask = {resource: 'ev', start: '2026-10-25T00:45:00Z', end: '2026-10-25T01:45:00Z'};

test('task power profile uses clipped frozen AC input powers, preserving zero pauses and level changes', () => {
  const state = syntheticPowerPlan();
  const rows = sessionPowerProfile(state.accepted, syntheticPowerTask);
  assert.deepEqual(rows.map(row => row.ac_w), [3500, 0, 2000]);
  assert.equal(rows[0].start, Date.parse(syntheticPowerTask.start));
  assert.equal(rows.at(-1).end, Date.parse(syntheticPowerTask.end));
  const energy = rows.reduce((total, row) => total + row.ac_w * (row.end - row.start) / 3600000000, 0);
  assert.equal(energy, 1.375); // AC input; no battery-efficiency conversion or session-average reconstruction.
  const markup = plannedPowerProfileMarkup(state, syntheticPowerTask);
  assert.match(markup, /3500 W/);
  assert.match(markup, /0 W/);
  assert.match(markup, /AC charging input/);
  assert.match(markup, /02:45/);
  assert.doesNotMatch(markup, /GMT|UTC|Brussels/);
  assert.doesNotMatch(markup, /NaN|Infinity/);
});

test('ESS profile separates signed AC flow from direct DC solar charging', () => {
  const state = syntheticPowerPlan();
  const task = {...syntheticPowerTask, resource: 'ess'};
  const rows = sessionPowerProfile(state.accepted, task, state.capabilities);
  assert.deepEqual(rows.map(row => row.ac_w), [2500, -3450, 0]);
  assert.deepEqual(rows.map(row => row.dc_w), [1000, 0, 2000]);
  const markup = plannedPowerProfileMarkup(state, task);
  assert.match(markup, /Direct DC solar charge/);
  assert.match(markup, /-3450 W/);
  assert.match(markup, /positive for charging and negative for supply/);
});

test('missing task powers leave gaps and do not become fabricated zero or session-average values', () => {
  const state = syntheticPowerPlan();
  delete state.accepted.flows.ev_kw[1];
  const rows = sessionPowerProfile(state.accepted, syntheticPowerTask);
  assert.equal(rows[1].ac_w, null);
  const markup = plannedPowerProfileMarkup(state, syntheticPowerTask);
  assert.match(markup, /Unknown/);
  const paths = [...markup.matchAll(/<path d="([^"]*)"/g)];
  assert.equal((paths[1][1].match(/M/g) || []).length, 2);
  delete state.accepted.flows;
  assert.match(plannedPowerProfileMarkup(state, syntheticPowerTask), /unavailable/);
});

test('outdated task profiles are withheld while a matching restored plan remains inspectable', () => {
  const state = syntheticPowerPlan();
  state.revision++;
  assert.match(plannedPowerProfileMarkup(state, syntheticPowerTask), /unavailable/);
  state.plan_recovery = {state: 'restored', plan_id: state.accepted.id, revision: state.revision};
  assert.match(plannedPowerProfileMarkup(state, syntheticPowerTask), /<svg/);
  state.ev_plan_valid = false;
  assert.match(plannedPowerProfileMarkup(state, syntheticPowerTask), /unavailable/);
  state.ev_plan_valid = true;
  state.now = '2026-10-25T03:00:00Z';
  assert.match(plannedPowerProfileMarkup(state, syntheticPowerTask), /unavailable/);
});

test('goal profile shows shared EV power only through its matching saved deadline', () => {
  const state = syntheticPowerPlan();
  const goal = {id: 'test-goal', revision: 1, deadline: '2026-10-25T01:15:00Z'};
  const markup = goalPowerProfileMarkup(state, goal);
  assert.match(markup, /Shared EV charging plan/);
  assert.match(markup, /3500 W/);
  assert.doesNotMatch(markup, /2000 W/);
  goal.revision++;
  assert.match(goalPowerProfileMarkup(state, goal), /No power profile/);
});

test('profile detail text is escaped, equal levels merge, and missing intervals are never joined', () => {
  const state = syntheticPowerPlan();
  state.accepted.flows.ev_kw = [1, 1, 1];
  const task = {...syntheticPowerTask, start: state.accepted.intervals[0].start, end: state.accepted.intervals.at(-1).end};
  assert.equal(sessionPowerProfile(state.accepted, task).length, 1);
  state.accepted.intervals.splice(1, 1);
  assert.equal(sessionPowerProfile(state.accepted, task).length, 2);
  const markup = plannedPowerProfileMarkup(state, task, {title: '<img src=x onerror=bad>', note: '<script>bad</script>'});
  assert.doesNotMatch(markup, /<img|<script>/);
  assert.match(markup, /&lt;script&gt;/);
});


test('task power levels preserve seconds in partial interval boundaries', () => {
  const state = syntheticPowerPlan();
  const task = {resource: 'ev', start: '2026-10-25T00:45:07Z', end: '2026-10-25T00:46:23Z'};
  const markup = plannedPowerProfileMarkup(state, task);
  assert.match(markup, /02:45:07/);
  assert.match(markup, /02:46:23/);
  assert.doesNotMatch(markup, /GMT|UTC|Brussels/);
});

test('daily readings keep individual gaps, last good times and estimates separate from refresh errors', () => {
  const state = {now:'2026-12-27T11:40:00Z', policy:{timezone:'Europe/Brussels'},
    daily_estimate:{date:'2026-12-27',timezone:'Europe/Brussels',kind:'midnight',
      captured_at:'2026-12-26T23:00:00Z',kwh:{house:19.22}}};
  const summary = {date:'2026-12-27', timezone:'Europe/Brussels', partial:true, as_of:state.now,
    kwh:{import:11.77, house:8.1, solar_ac:0, solar_dc:null},
    channels:{import:{partial:false,as_of:state.now},house:{partial:true,as_of:'2026-12-27T11:39:10Z'},
      solar_ac:{partial:false,as_of:state.now},solar_dc:{partial:true,as_of:null}}};
  const [ac,dc] = dailyEnergyRows(summary,'solar',state);
  assert.deepEqual([ac.actual,ac.partial,dc.actual,dc.partial,dc.recordedAt],['0.00',false,'—',true,null]);
  assert.match(dailyEnergyRows(summary,'house',state)[0].status,/12:39:10.*missing/);
  const stale = {...summary,power_error:'TimeoutError: SYNTHETIC archive timeout'};
  const [house] = dailyEnergyRows(stale,'house',state);
  assert.deepEqual([house.actual,house.predicted,house.partial],['8.10','19.22',true]);
  assert.equal(house.status,'Power readings through 12:39:10. Update timed out. Retrying.');
  assert.equal(dailyEnergyRows(stale,'solar',state)[0].partial,true);
  const [grid] = dailyEnergyRows(stale,'grid',state);
  assert.deepEqual([grid.actual,grid.partial,grid.error],['11.77',false,'']);
  const [offline] = dailyEnergyRows({...summary,refreshFailed:true},'grid',state);
  assert.equal(offline.actual,grid.actual);
  assert.match(offline.status,/12:40:00.*Update failed/);
  const [tomorrow] = dailyEnergyRows(stale,'house',{...state,now:'2026-12-27T23:00:00Z'});
  assert.deepEqual([tomorrow.actual,tomorrow.partial,tomorrow.status],['—',false,'']);
});

test('P1 energy rows keep independent meter availability, provenance and coverage', () => {
  const state = {now:'2026-10-31T12:00:00Z', demo:false, policy:{timezone:'Europe/Brussels'}};
  const summary = {date:'2026-10-31', timezone:'Europe/Brussels', demo:false,
    as_of:state.now, partial:true, source:'Recorded power integration',
    kwh:{import:2.5, export:null, house:.5},
    channels:{import:{partial:false,source:'P1 cumulative energy counter',as_of:state.now},
      export:{partial:false,source:'P1 cumulative energy counter',error:'Missing midnight reading',as_of:state.now}}};
  const rows = dailyEnergyRows(summary,'grid',state);
  assert.deepEqual(rows.map(row => [row.actual,row.partial]), [['2.50',false],['—',false]]);
  assert.equal(rows[0].source,'P1 cumulative energy counter');
  assert.equal(rows[1].error,'Missing midnight reading');
  assert.equal(rows[0].recordedAt,state.now);
  assert.equal(dailyEnergyRows(summary,'house',state)[0].partial,true);
});

import {profileSeries, profileRange, trimBoundary} from '../src/energymanager/assets/profile-chart.js';

test('recording cursor uses sample holds, exact changes and explicit gaps', () => {
  const points = profileSeries([{seconds:0,power_w:1000},{seconds:5,power_w:2000},
    {seconds:10,power_w:null},{seconds:15,power_w:500},{seconds:40,power_w:100}]);
  assert.deepEqual(valueAt(points,2500,true),{value:1000,approximate:true});
  assert.deepEqual(valueAt(points,5000,true),{value:2000,approximate:false});
  assert.equal(valueAt(points,7500,true),null);
  assert.equal(valueAt(points,20000,true),null);
  assert.equal(valueAt(points,41000,true),null);
});

test('recording zoom stays within capture bounds and trim handles cannot cross', () => {
  assert.deepEqual(profileRange([-10,50],100),[0,60]);
  assert.deepEqual(profileRange([70,130],100),[40,100]);
  assert.deepEqual(profileRange([10,1000],100),[0,100]);
  assert.deepEqual(profileRange([50,50.01],100),[50,51]);
  assert.deepEqual(profileRange([0,.1],.3),[0,.3]);
  const selection = {start_seconds:20,end_seconds:80};
  assert.equal(trimBoundary(selection,'start',-10,100).start_seconds,0);
  assert.equal(trimBoundary(selection,'start',99,100).start_seconds,79.999);
  assert.equal(trimBoundary(selection,'end',5,100).end_seconds,20.001);
  assert.equal(trimBoundary(selection,'end',200,100).end_seconds,100);
  const markup = profileGraph([{seconds:0,power_w:10},{seconds:100,power_w:10}],15,selection,[10,90],true);
  assert.equal((markup.match(/role="slider"/g)||[]).length,2);
  assert.match(markup,/stroke-width="1.2"/);
});

test('single appliance plot reuses cursor, wheel and pinch with a one-second zoom limit', t => {
  const fixture = syntheticGraphPointer(t,['profile-power']);
  fixture.cursor.pan.limits = () => ({minimum:1000,maximum:60000});
  fixture.cursor.update({'profile-power':{start:0,end:60000,width:1000,now:0}});
  fixture.emit('wheel',500,50,{deltaX:0,deltaY:-900,deltaMode:0});
  fixture.flush();
  const range = fixture.changes.at(-1).range;
  assert.ok(range[1]-range[0] >= 1000 && range[1]-range[0] < 60000);
  fixture.cursor.finishWheel();
  fixture.plots['profile-power'].dispatchEvent(Object.assign(new Event('keydown',{cancelable:true}),
    {key:'ArrowRight'}));
  assert.equal(fixture.cursor.active,'profile-power');
  assert.ok(fixture.cursor.at > 0);
  fixture.emit('pointerdown',300,50,{pointerType:'touch',pointerId:1});
  fixture.emit('pointerdown',700,50,{pointerType:'touch',pointerId:2});
  fixture.emit('pointermove',900,50,{pointerType:'touch',pointerId:2});
  fixture.flush();
  const pinch = fixture.changes.at(-1).range;
  assert.equal(pinch[1]-pinch[0],40000);
  fixture.emit('pointerup',900,50,{pointerType:'touch',pointerId:2});
});

test('trim grips are labelled HTML sliders above the SVG, with separate start and end controls', () => {
  const markup = profileGraph([{seconds:0,power_w:1000},{seconds:10,power_w:1000}],15,
    {start_seconds:1,end_seconds:9},null,true);
  const svgEnd = markup.indexOf('</svg>');
  assert.ok(markup.indexOf('<button type="button"') > svgEnd);
  assert.equal((markup.match(/class="profile-trim-handle"/g)||[]).length,2);
  assert.match(markup,/aria-label="Selection start"/);
  assert.match(markup,/aria-label="Selection end"/);
  assert.match(markup,/aria-valuenow="1"/);
  assert.match(markup,/aria-valuenow="9"/);
});

test('an already saved recording opens editable trim controls and uses the returned save revision', async () => {
  const recording = {id:'synthetic-saved',machine:'dishwasher',program:'eco',status:'saved',
    notes:'SYNTHETIC saved cycle',entity_id:'sensor.synthetic',points:[{seconds:0,power_w:1000},{seconds:20,power_w:0}],
    summary:{start_seconds:2,end_seconds:15}};
  const panel = {hidden:true,innerHTML:'',querySelector:()=>({}),scrollIntoView:()=>{}};
  let editable = false;
  const page = {api:async()=>recording,signal:{aborted:false},previewGeneration:0,
    library:{revision:12,programs:{dishwasher:{eco:'Eco'}}},root:{querySelector:()=>panel},
    mountChart:(row,selection,canEdit)=>{editable=canEdit;assert.equal(selection.start_seconds,2);},
    syncTrim:()=>{},renderRecordings:()=>{},closeReview(){this.reviewGeneration=(this.reviewGeneration||0)+1;}};
  await ApplianceProfilesPage.prototype.review.call(page,'synthetic-saved',14);
  assert.equal(editable,true);
  assert.equal(panel.hidden,false);
  assert.match(panel.innerHTML,/data-profile-form="revise"/);
  assert.match(panel.innerHTML,/data-revision="14"/);
  assert.match(panel.innerHTML,/Save revised trim/);
  assert.match(panel.innerHTML,/name="start_seconds"/);
  assert.match(panel.innerHTML,/name="end_seconds"/);
  recording.source = 'bosch';
  await ApplianceProfilesPage.prototype.review.call(page,recording.id);
  assert.match(panel.innerHTML,/Inspect .*<details><summary>Adjust trim<\/summary>.*data-profile-form="revise"/s);
  recording.status = 'review';
  recording.interrupted = true;
  delete recording.summary;
  page.mountChart = (row,selection,canEdit) => assert.equal(canEdit,false);
  await ApplianceProfilesPage.prototype.review.call(page,recording.id);
  assert.match(panel.innerHTML,/Excluded from the program average/);
  assert.doesNotMatch(panel.innerHTML,/name="reviewed"|Save and add/);
});


test('appliance cards expand in place, opening another collapses the previous one', () => {
  const cards = ['dishwasher','washing_machine','mazak'].map(machine => {
    const detail = {hidden:true}, button = {setAttribute(key,value){this[key]=value;}};
    return {dataset:{applianceCard:machine},detail,button,
      classList:{toggle(name,value){this.expanded=value;}},
      querySelector(selector){return selector === '[data-appliance-detail]' ? detail : button;}};
  });
  const review = {hidden:true};
  const page = {root:{querySelectorAll:()=>cards,querySelector:()=>review}};
  ApplianceProfilesPage.prototype.expand.call(page,'dishwasher');
  assert.deepEqual(cards.map(card=>card.detail.hidden),[false,true,true]);
  assert.equal(cards[0].button['aria-expanded'],'true');
  ApplianceProfilesPage.prototype.expand.call(page,'washing_machine');
  assert.deepEqual(cards.map(card=>card.detail.hidden),[true,false,true]);
  ApplianceProfilesPage.prototype.expand.call(page,'washing_machine');
  assert.ok(cards.every(card=>card.detail.hidden));
});

test('An unprofiled running dishwasher shows household accounting instead of a start prompt', () => {
  const elements = {};
  const root = {querySelector: key => elements[key] ??= {}};
  const managed = {run:null, unprofiled_running:true};
  const page = {root, library:{managed, profiles:{}}, deadlinePicker:{value:'synthetic'}};
  ApplianceProfilesPage.prototype.renderManaged.call(page);
  const warning = elements['[data-managed-warning]'];
  assert.match(warning.textContent, /dishwasher.*household use.*no usable power profile/i);
  assert.doesNotMatch(warning.textContent, /running|finished|start now/i);
  assert.equal(elements['[data-profile-command="run-ready"]'].disabled, true);
  managed.unprofiled_running = false;
  ApplianceProfilesPage.prototype.renderManaged.call(page);
  assert.match(warning.textContent, /Start now and record/);
});

test('Synthetic Bosch status shows the local finish clock and preserves the native history action', () => {
  const elements = new Map(), zone = 'Europe/Brussels', raw = '2026-12-27T10:56:16+00:00';
  const root = {querySelector(key) {
    if (!elements.has(key)) elements.set(key, {...root, closest: () => ({})});
    return elements.get(key);
  }, querySelectorAll: () => []};
  const finish = {state:raw, entity_id:'sensor.synthetic_finish'};
  const readings = {operation:{state:'run'},progress:{state:'2',unit:'%'}, meter:{power_w:57}, finish};
  const bosch = {enabled:true,at:raw,readings,fields:{extra_dry:{},half_load:{},vario_speed:{}}};
  const page = Object.assign(Object.create(ApplianceProfilesPage.prototype), {root,library:{timezone:zone,bosch}});
  const status = root.querySelector('[data-bosch-status]');
  for (const native of [true,false]) {
    page.interaction = {native};
    page.renderBosch();
    const visible = status.innerHTML.replace(/<span class="history-label">[^<]*<\/span>/g, '').replace(/<[^>]*>/g, '');
    assert.equal(visible, 'Run · 57 W · 2% · 11:56');
    assert.equal(status.innerHTML.includes('data-ha-entities="sensor.synthetic_finish"'), native);
    assert.equal(status.title, 'Read 27/12/2026 11:56:16');
    assert.equal(finish.state, raw);
  }
  finish.state = 'unknown';
  page.renderBosch();
  assert.match(status.innerHTML.replace(/<[^>]*>/g,''), / · Unavailable$/);
  const deadline = Object.assign(Object.create(ApplianceDeadline.prototype), {root,zone});
  deadline.setValue(raw);
  assert.equal(root.querySelector('[data-finish-summary]').textContent,'27/12/2026 11:56');
  assert.equal(deadline.value, raw);
  assert.equal(page.managedTime('2026-12-27T11:00:45Z',raw),'12:00');
  assert.equal(page.managedTime('2026-12-27T23:01Z',raw),'28/12/2026 00:01');
});

test('Synthetic appliance setup displays a sensor timestamp without changing its entity ID', async () => {
  const list = {}, page = Object.assign(Object.create(ApplianceProfilesPage.prototype), {
    signal:{}, timezone:'Europe/Brussels', root:{querySelector:selector => list[selector] ??= {}},
    api:async () => ({entities:[{entity_id:'sensor.synthetic_finish',name:'Finish',state:'2026-12-27T23:14:30Z'}]})
  });
  await page.command({dataset:{profileCommand:'entities'}});
  assert.equal(list['#profile-ha-entities'].innerHTML,
    '<option value="sensor.synthetic_finish">Finish · 28/12/2026 00:14</option>');
});

test('Bosch refresh retains an explicit choice, adopts device changes and never sends commands', () => {
  const elements = new Map();
  const root = {querySelector(selector) {
    if (!elements.has(selector)) elements.set(selector,{value:'',innerHTML:'',textContent:'',disabled:false});
    return elements.get(selector);
  }};
  const dishwasher = root.querySelector('[data-appliance-detail="dishwasher"]');
  dishwasher.querySelector = root.querySelector;
  const inputs = ['start_threshold_w','idle_timeout_minutes'].map(name => {
    const input = dishwasher.querySelector(`[name="${name}"]`);
    const label = {};
    input.closest = () => label;
    return input;
  });
  const readings = {operation:{state:'ready'},selected_program:{state:'synthetic_eco_50',
    options:['synthetic_eco_50','synthetic_intensive_70']},active_program:{state:'synthetic_eco_50'}};
  const page = {root,library:{bosch:{enabled:true,readings,fields:{extra_dry:{label:'Extra dry'},
    half_load:{label:'Half load'},vario_speed:{label:'Vario speed+'}}}}};
  Object.setPrototypeOf(page,ApplianceProfilesPage.prototype);
  ApplianceProfilesPage.prototype.renderBosch.call(page);
  const select = root.querySelector('[data-bosch-program]');
  assert.equal(select.value,'synthetic_eco_50');
  select.value = 'synthetic_intensive_70';
  ApplianceProfilesPage.prototype.renderBosch.call(page);
  assert.equal(select.value,'synthetic_intensive_70');
  readings.selected_program.state = 'synthetic_intensive_70';
  select.value = 'synthetic_eco_50';
  ApplianceProfilesPage.prototype.renderBosch.call(page);
  assert.equal(select.value,'synthetic_intensive_70');
  assert.equal(root.querySelector('[data-dishwasher-arm]').hidden,true);
  assert.ok(inputs.every(input => input.disabled && input.closest('label').hidden));
  page.library.bosch.enabled = false;
  page.renderBosch();
  assert.ok(inputs.every(input => !input.disabled && !input.closest('label').hidden));
});

test('Start now is a single explicit Bosch request; it never arms or invents a running capture', async () => {
  const requests = [];
  const page = {root:{querySelector:()=>({value:'synthetic_eco_50'})},
    api:async(...args)=>{requests.push(args);},refresh:async()=>{},message:()=>{}};
  await ApplianceProfilesPage.prototype.command.call(page,{dataset:{profileCommand:'bosch-start'}});
  assert.deepEqual(requests,[['profiles/bosch-command','POST',{command:'start',program:'synthetic_eco_50'}]]);
  assert.equal(page.reviewed,undefined);
});


test('unapplied program choice survives recreation only for the same mapped appliance and unchanged device choice', t => {
  const previous = Object.getOwnPropertyDescriptor(globalThis,'localStorage');
  const saved = new Map();
  Object.defineProperty(globalThis,'localStorage',{configurable:true,value:{
    getItem:key=>saved.get(key) ?? null,setItem:(key,value)=>saved.set(key,value)}});
  t.after(()=>{if(previous) Object.defineProperty(globalThis,'localStorage',previous); else delete globalThis.localStorage;});
  const first = {library:{mode:'configured',bosch:{config:{selected_program:'select.synthetic_a'}}},actualProgram:'eco'};
  Object.setPrototypeOf(first,ApplianceProfilesPage.prototype);
  ApplianceProfilesPage.prototype.rememberProgram.call(first,'intensive');
  const recreated = Object.assign(Object.create(ApplianceProfilesPage.prototype),{library:first.library});
  assert.equal(ApplianceProfilesPage.prototype.restoreProgram.call(recreated,'eco',['eco','intensive']),'intensive');
  assert.equal(ApplianceProfilesPage.prototype.restoreProgram.call(recreated,'intensive',['eco','intensive']),'intensive');
  assert.equal(ApplianceProfilesPage.prototype.restoreProgram.call(recreated,'eco',['eco']),'eco');
  const other = {library:{mode:'demo',bosch:{config:{selected_program:'select.synthetic_a'}}}};
  Object.setPrototypeOf(other,ApplianceProfilesPage.prototype);
  assert.equal(ApplianceProfilesPage.prototype.restoreProgram.call(other,'eco',['eco','intensive']),'eco');
  other.library.mode = 'configured'; other.library.bosch.config.selected_program = 'select.synthetic_b';
  assert.equal(ApplianceProfilesPage.prototype.restoreProgram.call(other,'eco',['eco','intensive']),'eco');
});


import {ApplianceDeadline,rollingDates,tomorrowFinish} from '../src/energymanager/assets/appliance-deadline.js';
test('appliance deadline presets use the next local calendar date across DST and show eight rolling dates',()=>{
  for(const now of ['2026-10-24T23:30:00Z','2026-03-28T23:30:00Z']){
    const dates=rollingDates(now,'Europe/Brussels');assert.equal(dates.length,8);
    assert.equal(new Set(dates).size,8);
    assert.equal(localDateTime(tomorrowFinish(now,'Europe/Brussels',12),'Europe/Brussels'),dates[1]+'T12:00');
    assert.equal(localDateTime(tomorrowFinish(now,'Europe/Brussels',18),'Europe/Brussels'),dates[1]+'T18:00');
  }
});



test('folded program headers retain average/count summaries and recording entries remain compact', () => {
  const panel={hidden:true},container={dataset:{profileRecordings:'dishwasher'},innerHTML:'',contains:()=>false,querySelector:()=>null};
  const page={library:{programs:{dishwasher:{eco:'Eco',heavy:'Heavy'}},profiles:{'dishwasher/eco':{
    recording_count:1,summary:{mean_duration_seconds:3600,energy_kwh:1.2}}},recordings:[{
      id:'synthetic-one',machine:'dishwasher',program:'eco',status:'saved',included:true,armed_at:'2026-11-08T12:00Z',
      notes:'SYNTHETIC <script>',entity_id:'sensor.synthetic',sample_count:20,last_power_w:0,
      summary:{duration_seconds:3600,energy_kwh:1.2}}]},
    root:{querySelector:()=>panel,querySelectorAll:()=>[container],getRootNode:()=>({activeElement:null}),append:()=>{}}};
  ApplianceProfilesPage.prototype.renderRecordings.call(page);
  assert.match(container.innerHTML,/1 recording · 1 included · 60.0 min mean · 1.200 kWh mean/);
  assert.match(container.innerHTML,/profile-program-recordings" hidden/);
  assert.equal((container.innerHTML.match(/data-recording="synthetic-one"/g)||[]).length,1);
  assert.match(container.innerHTML,/data-recording-editor="synthetic-one" hidden/);
  assert.match(container.innerHTML,/SYNTHETIC &lt;script&gt;/);
  page.openPrograms.add('dishwasher/eco');
  ApplianceProfilesPage.prototype.renderRecordings.call(page);
  assert.match(container.innerHTML,/profile-program-recordings" >/);
});


test('washer confidence is diagnostic and excluded cycles have no save or review prompt',async () => {
  const panel={scrollIntoView(){},querySelector:()=>({})};
  const container={dataset:{profileRecordings:'washing_machine'},contains:()=>false,querySelector:()=>null};
  const base={machine:'washing_machine',program:'white',source:'washer',armed_at:'2026-11-08T12:00Z',
    points:[{seconds:0,power_w:20},{seconds:3000,power_w:3}],sample_count:2,entity_id:'sensor.synthetic'};
  const recordings=[{...base,id:'a',status:'excluded',error:'Possible <dryer> overlap'},
    {...base,id:'b',status:'saved',included:true,summary:{duration_seconds:2500,energy_kwh:0.4,start_seconds:0,end_seconds:2500},
      detection:{confidence:'fallback',reason:'Learned delay',spin_seconds:2440,end_seconds:2500}}];
  const page={library:{revision:7,programs:{washing_machine:{white:'Synthetic'}},profiles:{},recordings},
    signal:{aborted:false},api:async path=>recordings.find(r=>path.endsWith(r.id)),closeReview(){},
    root:{querySelector:()=>panel,querySelectorAll:()=>[container],getRootNode:()=>({activeElement:null}),append(){}},
    renderRecordings(){},mountChart(){},syncTrim(){}};
  assert.equal(recorderFeedback(page.library,'washing_machine'),null);
  ApplianceProfilesPage.prototype.renderRecordings.call(page);
  assert.match(container.innerHTML,/Included .* Estimated/);
  assert.match(container.innerHTML,/Remove from average/);
  assert.match(container.innerHTML,/Possible &lt;dryer&gt; overlap/);
  await ApplianceProfilesPage.prototype.review.call(page,'a');
  assert.match(panel.innerHTML,/Excluded from the program average/);
  assert.doesNotMatch(panel.innerHTML,/data-profile-trim|Save and add|Finish the recording/);
  await ApplianceProfilesPage.prototype.review.call(page,'b');
  assert.match(panel.innerHTML,/Learned delay.*2440.0 s.*2500.0 s/);
  assert.match(panel.innerHTML,/Adjust trim/);
  assert.match(panel.innerHTML,/data-profile-form="revise"/);
});

test('monthly peak history holds exact values through rises and resets, breaking at missing readings', async () => {
  const {stepPoints} = await import('../src/energymanager/assets/graph-history.js');
  const start = Date.parse('2026-11-01T00:00Z');
  const archive = {series:{monthly_peak:[[start-20000,3500],[start-10000,4000]]}};
  const state = {demo:false, now:new Date(start+30000).toISOString(), capabilities:{},
    policy:{measurement_max_age_seconds:30}, observed:[
      {at:new Date(start).toISOString(),quality:'measured',monthly_peak_kw:0},
      {at:new Date(start+10000).toISOString(),quality:'unknown',monthly_peak_valid:true,monthly_peak_kw:1.2},
      {at:new Date(start+20000).toISOString(),quality:'unknown',monthly_peak_valid:false},
      {at:new Date(start+30000).toISOString(),quality:'measured',monthly_peak_kw:2.7}]};
  const points = stepPoints(observedPoints(state, archive, 'monthly_peak'));
  assert.equal(valueAt(points,start-15000,true).value,3500);
  assert.equal(valueAt(points,start-5000,true).value,4000);
  assert.equal(valueAt(points,start+5000,true).value,0);
  assert.equal(valueAt(points,start+15000,true).value,1200);
  assert.equal(valueAt(points,start+25000,true),null);
  assert.equal(valueAt(points,start+30000,true).value,2700);
  state.demo=true;
  assert.ok(observedPoints(state,null,'monthly_peak').every(([,v])=>v===null));
});



test('manual programme names update the recording selector and review verbatim while preserving selection', () => {
  const arm={innerHTML:'old',value:'whites_60',matches:()=>false};
  const title={textContent:''};
  const page={library:{programs:{washing_machine:{whites_60:'Exact_Name30 & silk',new_id:'New <program>'}}},
    reviewed:{machine:'washing_machine',program:'whites_60'},root:{querySelectorAll:()=>[arm],querySelector:()=>title}};
  ApplianceProfilesPage.prototype.renderManualPrograms.call(page);
  assert.equal(arm.value,'whites_60');
  assert.match(arm.innerHTML,/New &lt;program&gt;/);
  assert.equal(title.textContent,'Review · Washing machine · Exact_Name30 & silk');
  // Browser serialization need not retain the same HTML entity spelling.
  arm.innerHTML='browser-normalized option markup';
  ApplianceProfilesPage.prototype.renderManualPrograms.call(page);
  assert.equal(arm.innerHTML,'browser-normalized option markup');
});


test('a profile poll started before a metadata edit cannot replace the newer catalogue', async () => {
  const current={revision:8,programs:{washing_machine:{id:'New name'}}};
  const page={signal:{aborted:false},loading:false,library:current,api:async()=>({revision:7}),
    renderManualPrograms:()=>assert.fail('Obsolete poll must not render')};
  await ApplianceProfilesPage.prototype.refresh.call(page);
  assert.equal(page.library,current);assert.equal(page.loading,false);
});

import {peakDisplay, quarterMeasurement, quarterStart, quarterBands} from '../src/energymanager/assets/peak-display.js';

function peakFixture(now='2026-11-08T12:07:00Z') {
  const origin=quarterStart(Date.parse(now),'Europe/Brussels');
  const intervals=Array.from({length:9},(_,t)=>({start:new Date(origin+t*300000).toISOString(),end:new Date(origin+(t+1)*300000).toISOString()}));
  return {now,demo:false,policy:{timezone:'Europe/Brussels',measurement_max_age_seconds:30,forecast_max_age_seconds:3600},
    observation:{at:now,house_kw:12,monthly_peak_kw:2.5},observed:[],ev_plan_valid:true,
    plan_authority:{ev:true,ess:true,conditional:true},
    live_inputs:{readings:{monthly_peak_kw:{value:2.5,issue:null}},quarter:{at:new Date(Date.parse(now)-10000).toISOString(),energy_kwh:.25,issue:null}},
    accepted:{valid:true,forecast_at:now,intervals,flows:{...Object.fromEntries(['one','three','amps_one','amps_three','ac_in','ac_out','dc_store','dc_invert'].map(name=>[name,Array(9).fill(0)])),ev_kw:[3,3,1,6,6,6,1,1,1],import_kw:[3,3,1,6,6,6,1,1,1],export_kw:Array(9).fill(99)}}};
}

test('peak forecast uses measured prefix plus clipped remaining gross import and never follows falling power',()=>{
  const state=peakFixture(),frozen=JSON.stringify(state),display=peakDisplay(state);
  assert.equal(display.quarter.measuredWatts,1000);
  assert.ok(Math.abs(display.quarter.projectedWatts-1966.6666667)<.001);
  assert.equal(valueAt(display.predicted,Date.parse('2026-11-08T12:20Z'),true).value,2500);
  assert.equal(valueAt(display.predicted,Date.parse('2026-11-08T12:35Z'),true).value,6000);
  assert.equal(display.predicted.at(-1)[1],6000);
  state.accepted.peak_permissions=[{peak_kw:20}];
  assert.equal(peakDisplay(state).predicted.at(-1)[1],6000);
  assert.equal(JSON.stringify({...state,accepted:{...state.accepted,peak_permissions:undefined}}),frozen);
  assert.equal(display.quarter.secondsLeft,480);
});

test('zero quarter readings remain zero and missing, stale or previous-quarter inputs are unavailable',()=>{
  const state=peakFixture();state.live_inputs.quarter.energy_kwh=0;
  assert.equal(quarterMeasurement(state).measuredWatts,0);
  for(const override of [{energy_kwh:null},{energy_kwh:NaN},{issue:'failed read'},{at:'2026-11-08T12:06Z'},{at:'2026-11-08T11:59:59Z'}]){
    const changed=structuredClone(state);Object.assign(changed.live_inputs.quarter,override);
    assert.equal(quarterMeasurement(changed).measuredWatts,null);
    assert.equal(peakDisplay(changed).predicted.length,0);
  }
  state.now='2026-11-08T12:15:00Z';
  assert.equal(quarterMeasurement(state).measuredWatts,null);
  state.live_inputs.quarter={at:state.now,energy_kwh:0,issue:null};
  assert.equal(quarterMeasurement(state).measuredWatts,0);
});

test('absent, expired, revoked or incomplete plans cannot invent a peak forecast or quarter projection',()=>{
  for(const change of [state=>state.accepted=null,state=>state.ev_plan_valid=false,
    state=>state.accepted.forecast_at='2026-11-08T10:00Z',state=>state.accepted.intervals=state.accepted.intervals.slice(2),
    state=>state.accepted.flows.import_kw[1]=null]){
    const state=peakFixture();change(state);const display=peakDisplay(state);
    assert.equal(display.quarter.measuredWatts,1000);assert.equal(display.quarter.projectedWatts,null);
    assert.equal(display.predicted.length,0);assert.ok(display.reason);
  }
  const state=peakFixture();state.live_inputs.readings.monthly_peak_kw.value=null;
  assert.equal(peakDisplay(state).predicted.length,0);
  assert.ok(peakDisplay(state).quarter.projectedWatts>0);
});

test('monthly prediction resets at installation-local midnight without inventing recorded history',()=>{
  const state=peakFixture('2026-11-30T22:55:00Z');state.live_inputs.readings.monthly_peak_kw.value=7;
  state.accepted.flows.import_kw=Array(9).fill(1);
  const display=peakDisplay(state),reset=Date.parse('2026-11-30T23:00:00Z');
  assert.equal(valueAt(display.predicted,reset-1,true).value,7000);
  assert.equal(valueAt(display.predicted,reset,true).value,0);
  assert.equal(valueAt(display.predicted,reset+900000,true).value,1000);
  assert.deepEqual(state.observed,[]);
});

test('quarter backgrounds stay clock-aligned and alternate across DST, pan and clipped edges',()=>{
  const start=Date.parse('2026-10-25T00:50Z'),end=Date.parse('2026-10-25T02:10Z'),now=Date.parse('2026-10-25T01:02Z');
  const bands=quarterBands(start,end,now,'Europe/Brussels');
  assert.equal(quarterStart(now,'Europe/Brussels'),Date.parse('2026-10-25T01:00Z'));
  assert.equal(bands[0].start,start);assert.equal(bands.at(-1).end,end);
  assert.equal(bands.filter(b=>b.active).length,1);
  assert.ok(bands.slice(1).every((b,t)=>b.alternate!==bands[t].alternate && b.start===bands[t].end));
  assert.ok(quarterBands(start-86400000,start-3600000,now,'Europe/Brussels').every(b=>!b.active));
  assert.deepEqual(clipSeries([[0,7000],[10,0],[20,1000]],5,15,true),[[5,7000,true],[10,0],[15,0,true]]);
});

test('EV-disabled joint household/ESS instructions retain an independent grid projection',()=>{
  const state=peakFixture();state.ev_plan_valid=false;state.plan_authority.ev=false;
  for(const name of ['ev_kw','one','three','amps_one','amps_three']) state.accepted.flows[name].fill(0);
  state.accepted.flows.import_kw.fill(2);state.accepted.flows.ac_in.fill(.5);
  const frozen=JSON.stringify(state), display=peakDisplay(state);
  assert.ok(display.quarter.projectedWatts>1000);assert.ok(display.predicted.length);
  assert.equal(JSON.stringify(state),frozen);
  state.plan_authority.ess=false;
  assert.equal(peakDisplay(state).quarter.projectedWatts,null);
  assert.match(peakDisplay(state).reason,/ESS instructions/);
  state.accepted.flows.ac_in.fill(0);
  assert.ok(peakDisplay(state).quarter.projectedWatts>1000); // No ESS instructions need authority.
  state.accepted.flows.ev_kw[1]=.2;
  assert.equal(peakDisplay(state).quarter.projectedWatts,null); // Never subtract the revoked EV flow.
  assert.match(peakDisplay(state).reason,/EV instructions/);
});

test('a revoked later resource stops prediction at its coverage boundary without hiding the current marker',()=>{
  const state=peakFixture();state.plan_authority.ev=false;
  state.accepted.flows.ev_kw.fill(0);state.accepted.flows.import_kw.fill(2);
  state.accepted.flows.ev_kw[4]=3;
  const display=peakDisplay(state);
  assert.ok(display.quarter.projectedWatts>0);
  assert.ok(display.predicted.at(-1)[0]<=Date.parse('2026-11-08T12:15Z'));
  assert.match(display.reason,/EV instructions/);
});

test('conditional authority is explicit and missing resource evidence never implies zero flow',()=>{
  const state=peakFixture();state.plan_authority.conditional=false;
  state.accepted.grants=[{expiry:'2026-11-08T12:15Z',caps:[['2026-11-08T12:00Z',5]]}];
  assert.equal(peakDisplay(state).quarter.projectedWatts,null);
  assert.match(peakDisplay(state).reason,/Conditional instructions/);
  state.accepted.grants=[];
  assert.ok(peakDisplay(state).quarter.projectedWatts>0);
  delete state.accepted.flows.ac_in;
  assert.equal(peakDisplay(state).quarter.projectedWatts,null);
  assert.match(peakDisplay(state).reason,/Device plan data missing/);
  const noAuthority=peakFixture();delete noAuthority.plan_authority;
  assert.equal(peakDisplay(noAuthority).quarter.projectedWatts,null);
  noAuthority.plan_authority={ev:1,ess:true,conditional:true};
  assert.equal(peakDisplay(noAuthority).quarter.projectedWatts,null);
});

test('projection uses the admitted chronology and ignores obsolete execution overlays',()=>{
  const state=peakFixture();
  const result=peakDisplay(state);
  state.accepted.execution_handover={until:'2026-11-08T12:10Z',plan:{}};
  state.deadline_execution={active:true};
  assert.deepEqual(peakDisplay(state),result);
  state.accepted.intervals[1].start='2026-11-08T12:07Z';
  assert.equal(peakDisplay(state).quarter.projectedWatts,null);
});

test('shared progress details distinguish repeated daily titles and expose only genuine native sources',()=>{
  const state=peakFixture(),issue={id:'ev-progress:counter_unavailable:sensor.actual',title:'EV progress unavailable',
    action:'Restore the selected counter.',text:'EV paused; ESS independent.',entity_id:'sensor.actual',
    source_issue:'<SYNTHETIC unavailable>',affected_goals:[
      {id:'daily-1',revision:1,title:'Morning minimum',deadline:'2026-11-09T06:00Z'},
      {id:'daily-2',revision:2,title:'Morning minimum',deadline:'2026-11-10T06:00Z'}]};
  const native=progressWarningMarkup(issue,state,{native:true});
  assert.equal((native.match(/data-shared-progress=/g)||[]).length,1);
  assert.match(native,/Upcoming goals \(2\)/);assert.match(native,/data-goal-id="daily-1"/);
  assert.match(native,/data-goal-id="daily-2" data-goal-revision="2"/);
  assert.match(native,/09\/11\/2026 \d\d:00<\/time>/);
  assert.match(native,/2026-11-09T06:00Z/);assert.match(native,/2026-11-10T06:00Z/);
  assert.match(native,/data-ha-entities="sensor.actual"/);assert.match(native,/&lt;SYNTHETIC unavailable&gt;/);
  assert.doesNotMatch(native,/Awaiting measured reconnection/);
  assert.doesNotMatch(progressWarningMarkup(issue,state),/data-ha-entities=/);
});

test('joint appliance demand needs matching executable evidence; measured idle needs no start authority',()=>{
  const state=peakFixture();state.revision=2;
  state.accepted.intervals[1].dishwasher_kw=.8;
  state.accepted.appliance={id:'run',revision:3,planned_start:'2026-11-08T12:05Z',accounting_end:'2026-11-08T12:15Z'};
  assert.equal(peakDisplay(state).quarter.projectedWatts,null);
  assert.match(peakDisplay(state).reason,/Appliance schedule/);
  state.accepted.id='p';state.accepted.revision=2;
  state.appliance_run={run:{id:'run',revision:3,phase:'queued',plan_id:'p',planned_start:'2026-11-08T12:05Z'}};
  assert.ok(peakDisplay(state).quarter.projectedWatts>0);
  state.appliance_run.run.blocked='SYNTHETIC revoked permission';
  assert.equal(peakDisplay(state).quarter.projectedWatts,null);
  state.accepted.appliance={id:null}; // Known idle is an uncontrolled household component.
  assert.ok(peakDisplay(state).quarter.projectedWatts>0);
});


import {historySources, historyReading, genuineEntities} from '../src/energymanager/assets/ha-history.js';

test('HA history uses genuine configured sources, including composites and normalized quarter displays',()=>{
  const entities={quarter_import_kwh:'sensor.actual_quarter',pv_ac_kw:'sensor.ac',pv_dc_kw:'sensor.dc'};
  assert.deepEqual(historySources('solar',entities),['sensor.ac','sensor.dc']);
  assert.deepEqual(historySources('house',entities,{house:['sensor.dedicated_house']}),['sensor.dedicated_house']);
  assert.deepEqual(genuineEntities(['sensor.ac','sensor.ac','',null,'sensor.fake \" onload=bad']),['sensor.ac']);
  const html=historyReading('800 W',historySources('quarter_import_kwh',entities),
    {native:true,label:'Quarter meter',key:'quarter_import_kwh',className:'grid-quarter'});
  assert.match(html,/<button type="button"/);assert.match(html,/data-ha-entities="sensor.actual_quarter"/);
  assert.match(html,/data-entity-key="quarter_import_kwh"/);assert.doesNotMatch(html,/sensor.actual_quarter_w/);
  assert.match(html,/<span class="history-label">Quarter meter: <\/span>800 W/);
  assert.doesNotMatch(html,/aria-label=/); // Preserve the visible value in the accessible button name.
  const composite=historyReading('2.4 kWh',['sensor.ac','sensor.dc'],{native:true,label:'Solar energy'});
  assert.match(composite,/data-ha-entities="sensor.ac sensor.dc"/);
});

test('standalone, demo and missing mappings never advertise a native sensor action',()=>{
  for(const options of [{native:false},{native:true,demo:true}]){
    const html=historyReading('0 W',['sensor.real'],options);
    assert.doesNotMatch(html,/<button|data-ha-entities/);assert.match(html,/data-history-unavailable/);
  }
  const missing=historyReading('— W',[],{native:true,label:'Missing'});
  assert.match(missing,/HA source not mapped/);assert.doesNotMatch(missing,/<button/);
});


function manualProgramEditor() {
  const select = {value:'whites_60',focus(){this.focused=true;}};
  const name = {value:'',focus(){this.focused=true;}};
  const notes = {value:'Keep my recording notes'};
  const selector = {hidden:false}, editor = {hidden:true}, record = {disabled:false};
  const form = {elements:{program:select,program_name:name,notes},
    querySelector:key=>({'[data-program-selector]':selector,'[data-program-editor]':editor,'[data-profile-arm]':record}[key])};
  const page = Object.create(ApplianceProfilesPage.prototype);
  Object.assign(page, {library:{revision:12,programs:{washing_machine:{whites_60:'Whites 60°C'}}},
    root:{querySelectorAll:()=>[]}, message(){}, renderManualPrograms(){},
    renderRecordings(){this.rendered=true;}, reviewed:{id:'original',start_seconds:2,end_seconds:9},
    api:()=>assert.fail('Opening/cancelling an editor must never call an endpoint')});
  return {page,form,select,name,notes,selector,editor,record};
}

test('inline rename targets the selected identity; add is blank and cancel changes no metadata or drafts', () => {
  const {page,form,select,name,notes,selector,editor,record} = manualProgramEditor();
  const original = page.library;
  page.editProgram('rename',form);
  assert.deepEqual(page.programEdit,{action:'rename',program:'whites_60',revision:12});
  assert.equal(name.value,'Whites 60°C');
  assert.ok(selector.hidden && !editor.hidden && select.disabled && record.disabled && name.focused);
  name.value='Unsaved name';
  page.editProgram('cancel',form);
  assert.equal(page.library,original);
  assert.equal(select.value,'whites_60');
  assert.equal(notes.value,'Keep my recording notes');
  assert.deepEqual(page.reviewed,{id:'original',start_seconds:2,end_seconds:9});
  assert.ok(!selector.hidden && editor.hidden && !record.disabled && name.disabled && select.focused);
  page.editProgram('create',form);
  assert.equal(name.value,'');
});

test('inline metadata save selects the returned ID, preserves other drafts and only calls the metadata API', async () => {
  for (const action of ['create','rename']) {
    const {page,form,select,name,notes,record} = manualProgramEditor();
    const review = page.reviewed;
    page.editProgram(action,form);
    name.value='Delicates 30°C';
    const id = action==='create' ? 'stable_new_id' : 'whites_60';
    const calls = [];
    page.api=async (...args)=>{
      calls.push(args);
      return {program:{id,name:name.value},library:{revision:13,programs:{washing_machine:{[id]:name.value}}}};
    };
    await page.saveProgram(form);
    assert.deepEqual(calls,[[`profiles/program-${action}`,'POST',{
      revision:12,machine:'washing_machine',name:'Delicates 30°C',...(action==='rename'?{program:'whites_60'}:{})}]]);
    assert.equal(select.value,id);
    assert.equal(page.programEdit,null);
    assert.ok(!record.disabled && page.rendered);
    assert.equal(notes.value,'Keep my recording notes');
    assert.equal(page.reviewed,review);
  }
});

test('metadata errors retain typed names and original conflict revision across a newer catalogue poll', async () => {
  const {page,form,name,record} = manualProgramEditor();
  page.editProgram('rename',form);
  name.value='Typed draft';
  page.library={...page.library,revision:15};
  page.api=async (endpoint,method,body)=>{assert.equal(body.revision,12);throw new Error('Profiles changed');};
  await assert.rejects(page.saveProgram(form),/Profiles changed/);
  assert.equal(name.value,'Typed draft');
  assert.equal(page.programEdit.revision,12);
  assert.ok(record.disabled && !name.disabled);
  assert.equal(page.library.revision,15);
});


import {recorderFeedback} from '../src/energymanager/assets/appliance-profiles.js';

function recorderFixture(changes = {}) {
  return {now:'2026-11-09T12:00:10Z',maximum_gap_seconds:15,bosch:{enabled:false},
    programs:{washing_machine:{whites_60:'Whites 60°C',darks_40:'Darks 40°C'}},
    recordings:[{id:'synthetic-active',machine:'washing_machine',program:'whites_60',status:'armed',
      idle_seen:false,last_at:null,last_power_w:null,error:null,...changes}]};
}

test('manual recorder feedback follows the actual capture through waiting, idle and recording with real zero watts', () => {
  const library = recorderFixture();
  assert.match(recorderFeedback(library,'washing_machine').text,/Whites 60°C · Waiting for idle · Power unavailable/);
  Object.assign(library.recordings[0],{last_at:library.now,last_power_w:1500});
  assert.match(recorderFeedback(library,'washing_machine').text,/Waiting for idle · 1500 W/);
  Object.assign(library.recordings[0],{last_power_w:0,idle_seen:true});
  const ready = recorderFeedback(library,'washing_machine');
  assert.equal(ready.state,'ready');
  assert.match(ready.text,/Ready to record · Idle detected — start the machine · 0 W/);
  Object.assign(library.recordings[0],{status:'recording',last_power_w:1800});
  assert.match(recorderFeedback(library,'washing_machine').text,/Whites 60°C · Recording · 1800 W/);
  assert.equal(recorderFeedback(library,'dishwasher'),null);
});

test('missing, failed, stale and restarted recorder evidence never shows ready or fabricates zero', () => {
  const changes = [
    {last_power_w:null}, {last_power_w:'0'}, {last_power_w:NaN}, {last_at:null},
    {last_at:'2026-11-09T11:59:00Z'}, {last_at:'2026-11-09T12:01:00Z'},
    {error:'Power read failed'}, {status:undefined}, {idle_seen:false,last_at:null,error:'Service restarted while armed'},
  ];
  for (const change of changes) {
    const feedback = recorderFeedback(recorderFixture({last_at:'2026-11-09T12:00:10Z',last_power_w:0,idle_seen:true,...change}),'washing_machine');
    assert.equal(feedback.state,'unavailable');
    assert.doesNotMatch(feedback.text,/Ready|0 W/);
    assert.match(feedback.text,/unavailable/);
  }
  const good = recorderFixture({last_at:'2026-11-09T12:00:10Z',last_power_w:5,idle_seen:true});
  assert.equal(recorderFeedback(good,'washing_machine',15).state,'ready');
  assert.equal(recorderFeedback(good,'washing_machine',15.01).state,'unavailable');
  assert.equal(recorderFeedback(good,'washing_machine',0,false).state,'unavailable');
  assert.equal(recorderFeedback({...good,sampler_error:'Recorder stopped'},'washing_machine').state,'unavailable');
  assert.equal(recorderFeedback({...good,now:null},'washing_machine').state,'unavailable');
  assert.equal(recorderFeedback({...good,recordings:undefined},'washing_machine').state,'unavailable');
  // A successful current read is enough; unchanged historical HA report metadata adds no gate or dwell.
  Object.assign(good.recordings[0],{last_changed:'2020-01-01',last_reported:'2020-01-01'});
  assert.equal(recorderFeedback(good,'washing_machine').state,'ready');
});

test('completed captures and Bosch automatic runs have no manual recorder indicator', () => {
  for (const status of ['review','saved','cancelled','discarded']) {
    assert.equal(recorderFeedback(recorderFixture({status}),'washing_machine'),null);
  }
  assert.equal(recorderFeedback(recorderFixture({source:'bosch'}),'washing_machine'),null);
  assert.equal(recorderFeedback({bosch:{enabled:true}},'dishwasher'),null);
});

test('recorder status failure and recovery update only the indicator while preserving drafts and review', async t => {
  const indicator = {dataset:{recorderStatus:'washing_machine'},textContent:'',hidden:true};
  const message = {textContent:''};
  const draft = {name:'Unsubmitted program',notes:'Keep notes',start:1,end:9};
  const page = Object.create(ApplianceProfilesPage.prototype);
  Object.assign(page,{library:recorderFixture({last_at:'2026-11-09T12:00:10Z',last_power_w:0,idle_seen:true}),
    libraryObservedAt:performance.now(),mounted:true,signal:{aborted:false},
    root:{querySelectorAll:()=>[indicator],querySelector:()=>message},reviewed:draft,
    renderManualPrograms(){},renderRecordings(){},renderBosch(){},
    api:async()=>{throw new Error('Synthetic status failure');}});
  page.renderRecorderStatus();
  assert.equal(indicator.dataset.state,'ready');
  await page.refresh();
  assert.match(indicator.textContent,/Recorder status unavailable/);
  page.api=async()=>page.library;
  await page.refresh();
  assert.equal(indicator.dataset.state,'ready');
  assert.equal(page.reviewed,draft);
  assert.deepEqual(draft,{name:'Unsubmitted program',notes:'Keep notes',start:1,end:9});
  assert.equal(message.textContent,'');
  page.api=async()=>({...page.library,sampler_error:'Synthetic recorder stopped'});
  await page.refresh();
  assert.equal(indicator.dataset.state,'unavailable');
  page.api=async()=>({...page.library,sampler_error:null});
  await page.refresh();
  assert.equal(indicator.dataset.state,'ready');
  assert.equal(message.textContent,'');
  let clock = 10000;
  t.mock.method(performance,'now',()=>clock);
  page.api=async()=>{clock+=16000;return page.library;};
  await page.refresh();
  assert.equal(indicator.dataset.state,'unavailable');
});


test('An uncertain vehicle report leaves measured charging and hands-off control visible', () => {
  const state = syntheticEVStatus();
  state.ev_control = {requested: true};
  state.observation.ev_progress = {source: 'go-e total energy', usable: true, uncertain: true,
    valid_until: '2026-10-25T12:00:30Z'};
  state.display_issues = [{kind: 'ev_progress', id: 'synthetic', paused: false, title: 'Vehicle SoC unavailable',
    text: 'Using the charging estimate. ESS is unaffected.', action: 'Check the SoC sensor.'}];
  for (const requested of [true, false]) {
    state.ev_control.requested = requested;
    const html = evStatusMarkup(state);
    assert.match(html, /EV hardware control/);
    assert.match(html, /<strong>Charging<\/strong>/);
    assert.match(html, /Vehicle SoC unavailable/);
    assert.match(html, /go-e total energy/);
    assert.doesNotMatch(html, /Manual SoC|data-ev-manual|EV paused|charging paused/i);
    const warning = progressWarningMarkup(state.display_issues[0], state);
    assert.match(warning, /Using the charging estimate/);
    assert.doesNotMatch(warning, /charging paused/i);
  }
  state.charger.states.charger_error = '1';
  assert.match(evStatusMarkup(state), /EV charging fault/);
});

test('EV pause gives one explanation, preserving a pending stop and independent faults', () => {
  const state = syntheticEVStatus();
  state.observation.ev_power_kw = 0;
  state.charger.states.charger_status = '4';
  state.charger.waiting = 'Charger reports forced stop';
  state.charger.activity = {stage:'idle', as_of:state.now, label:'Stopped as requested',
    detail:'EV paused: charging progress unavailable'};
  state.display_issues = [{kind:'ev_progress', paused:true, title:'Waiting for updated EV SoC',
    action:'Check the SoC sensor in Home Assistant.'}];
  const html = evStatusMarkup(state);
  assert.match(html, /<strong>Waiting for updated EV SoC<\/strong>\s*<p>Check the SoC sensor/);
  assert.doesNotMatch(html, /Stopped as requested|Charger reports forced stop|reconciliation|EV paused:/);
  state.observation.ev_power_kw = 2;
  assert.match(evStatusMarkup(state), /Stop requested<\/strong>\s*<p>Power is still flowing/);
  state.observation.ev_power_kw = 0;
  state.charger.activity = {stage:'fault', as_of:state.now, label:'Stopped', detail:'Charger fault'};
  assert.match(evStatusMarkup(state), /Charger fault/);
});

test('one full beside-sensors diagnosis retains independent evidence and real countdowns without duplicate fault cards', () => {
  const state=syntheticEVStatus();
  state.ev_incident={id:'synthetic-fault',status:'unresolved',reason:'SYNTHETIC delivery stopped',
    detected_at:state.now,started_at:state.now,notification:'delivered'};
  state.charger.activity={stage:'fault',as_of:state.now,label:'Delivery fault',detail:'SYNTHETIC delivery stopped'};
  state.display_issues=[{kind:'ev_progress',title:'SYNTHETIC independent feedback fault',action:'Restore actual SoC',text:'ESS continues'}];
  let html=evStatusMarkup(state);
  assert.equal((html.match(/SYNTHETIC delivery stopped/g)||[]).length,1);
  assert.match(html,/ev-sensor-side[\s\S]*aria-label="EV diagnosis"[\s\S]*ev-diagnostic-readings/);
  assert.match(html,/SYNTHETIC independent feedback fault/);
  assert.doesNotMatch(html,/ev-state-label|ev-status-verdict|ev-controller-error|<details[^>]*diagnosis/);
  state.charger.activity={stage:'settling',as_of:state.now,label:'Restart hold',detail:'Wait before starting',
    until:new Date(Date.parse(state.now)+30000).toISOString(),duration_seconds:30,timer:'Hold'};
  html=evStatusMarkup(state);
  assert.match(html, /Restart hold[\s\S]*role="timer">Hold · 30s/);
  assert.doesNotMatch(html, /ev-controller|Restart sequence/);
});


test('Diagnostics keeps a rechecking choice visible without a usable action', () => {
  for (const kind of ['collective','conflict']) {
    const issue = {kind, state:'rechecking', goal_id:'new-proof'};
    const html = decisionActions(issue, String);
    assert.equal(diagnosticsAttention({issues:[issue]}), 'pending');
    assert.match(html, /Rechecking.*button disabled/);
    assert.doesNotMatch(html, /data-approve|data-reject/);
    const ready = decisionActions({...issue, state:'pending'}, String);
    assert.match(ready, /data-approve="new-proof"/);
    assert.equal(ready.includes('data-reject'), kind === 'collective');
  }
});

test('Diagnostics marks pending choices, prioritizes active errors and clears resolved items', () => {
  const choice = {kind: 'collective', state: 'pending'};
  const failure = {kind: 'planning', state: 'attention_required'};
  assert.equal(diagnosticsAttention({issues: []}), '');
  assert.equal(diagnosticsAttention({issues: [choice]}), 'pending');
  assert.equal(diagnosticsAttention({issues: [{kind: 'conflict', state: 'pending'}]}), 'pending');
  assert.equal(diagnosticsAttention({issues: [choice, failure]}), 'error');
  assert.equal(diagnosticsAttention({issues: [choice], error: 'Unavailable'}), 'error');
  assert.equal(diagnosticsAttention({issues: [], display_issues: [{kind: 'ev_progress'}]}), 'error');
  assert.equal(diagnosticsAttention({issues: [choice], display_issues: []}), '');
  assert.equal(diagnosticsAttention({issues: [{...choice, state: 'refused'}]}), '');
  assert.equal(diagnosticsAttention({issues: [], ev_incident: {status: 'unresolved'}}), 'error');
  assert.equal(diagnosticsAttention({issues: [], ev_incident: {status: 'acknowledged'}}), '');
});

function diagnosticPeriod(start, end) {
  const page = Object.create(DiagnosticsPage.prototype);
  const fields = {};
  page.$ = name => fields[name] ??= {dataset: {}, setAttribute(key, value) { this[key] = value; }};
  page.zone = 'Europe/Brussels';
  page.edited = true;
  page.$('start').value = start;
  page.$('end').value = end;
  return page;
}

test('Diagnostics validates both local fields and keeps the completed period separate from new edits', () => {
  const page = diagnosticPeriod('18/12/2026 13:29', '18/12/2026 13:45');
  const range = page.resolve();
  assert.deepEqual(range, {start: '2026-12-18T12:29:00.000Z', end: '2026-12-18T12:45:00.000Z'});
  const label = '18/12/2026 13:29 – 13:45 · 16 minutes';
  assert.equal(page.$('range').textContent, label);
  page.job = {state: 'ready', kind: 'dataset', ...range, end: '2026-12-18T12:45:00+00:00'};
  page.resolve();
  assert.equal(page.$('range').textContent, '');
  page.artifacts = [page.job];
  page.job = {kind: 'coverage', state: 'running'};
  page.resolve();
  assert.equal(page.$('range').textContent, '');
  assert.equal(page.$('prepare').disabled, true);
  page.job = page.artifacts[0];
  page.$('end').value = '18/12/2026 13:46';
  page.resolve();
  assert.match(page.$('range').textContent, /17 minutes/);
  assert.equal(periodLabel(page.job, page.zone), label);
  for (const [name, value, reason] of [
    ['end', '', /Enter End/], ['end', '18/12/2026 13:29', /End time after Start/],
    ['end', '17/12/2026 13:45', /End time after Start/], ['start', '', /Enter Start/],
    ['start', '31/02/2026 13:29', /valid Start/], ['start', '18/12/2026 24:00', /24-hour/],
    ['start', '29/03/2026 02:30', /skipped hour/], ['start', '12/18/2026 13:29', /DD\/MM/]
  ]) {
    page.$(name).value = value;
    assert.equal(page.resolve(), null);
    assert.equal(page.$('prepare').disabled, true);
    assert.equal(page.$(name)['aria-invalid'], 'true');
    assert.match(page.$('range').textContent, reason);
  }
});

test('Local entries use the earlier match and preserve untouched repeated times and microseconds', () => {
  const page = diagnosticPeriod('25/10/2026 02:30', '25/10/2026 04:00');
  const saved = '2026-10-25T01:30:12.123456+00:00';
  assert.equal(localInstant('2026-10-25T02:30', page.zone, saved), saved);
  assert.equal(localInstant('2026-10-25T02:31', page.zone, saved), '2026-10-25T00:31:00.000Z');
  assert.deepEqual(page.resolve(), {start: '2026-10-25T00:30:00.000Z', end: '2026-10-25T03:00:00.000Z'});
  page.$('start').dataset.instant = saved;
  page.$('end').value = '25/10/2026 04:01';
  assert.deepEqual(page.resolve(), {start: saved, end: '2026-10-25T03:01:00.000Z'});
  page.$('end').value = '25/10/2026 02:30';
  page.$('end').dataset.instant = '2026-10-25T01:30:12.123457+00:00';
  assert.equal(page.resolve().start, saved);
});

test('Diagnostics separates field exclusions, omitted decisions, unavailable context and gaps by scope', () => {
  const omissions = {};
  for (const [kind, fields, records] of [['measurement', 4, 1582], ['command_intent', 2, 764]]) {
    for (let i = 0; i < fields; i++) omissions[`unsupported_event_field:${kind}:synthetic${i}`] = records;
  }
  assert.equal(Object.values(omissions).reduce((a,b) => a+b), 7856);
  assert.equal(coverageWarnings({omissions}, true), '');
  const series = {load_samples: {selected_gap_count: 3}, background_samples: {selected_gap_count: 2},
    measurement: {selected_gap_count: 0, gap_count: 4}};
  assert.equal(coverageWarnings({omissions, series}, true), 'Sampling gaps over 5 minutes occurred in load and background history.');
  assert.equal(coverageWarnings({omissions, series}, false), 'Sampling gaps over 5 minutes occurred in measurement history.');
  omissions.corrupt_sensitive_or_unsupported_decision = 1;
  const boundary = {applicable: true, missing_accepted_baseline: true, missing_observation_context: ['observed']};
  const text = coverageWarnings({omissions, series, boundary}, true);
  assert.match(text, /1 decision was omitted/);
  assert.match(text, /accepted schedule before the start/);
  assert.match(text, /No observation/);
  assert.doesNotMatch(text, /7,?85|measurement/);
  assert.equal(coverageWarnings({boundary: {...boundary, applicable: false}}, false), '');
  assert.match(coverageWarnings({omissions: {invalid_timestamp: 1}}, true), /invalid timestamps/);
  assert.match(coverageWarnings({omissions: {unresolved_predecessor: 1}}, true), /earlier decision/);
  assert.match(coverageWarnings(null, true), /unavailable/);
});

test('Diagnostics only offers the accepted schedule and the open issue without reading the archive', () => {
  const controls = new Map();
  const page = Object.assign(Object.create(DiagnosticsPage.prototype), {
    $: key => {
      if (!controls.has(key)) controls.set(key, {removeAttribute(name) { delete this[name]; }});
      return controls.get(key);
    },
    downloadUrl: path => '/ingress/synthetic/api/' + path,
    poll() {},
    api() { assert.fail('Unexpected history request'); }
  });
  const state = {policy: {timezone: 'Europe/Brussels'}, accepted: {id: 'plan+1', seconds: 4.12},
    issues: [{kind: 'planning', last_at: '2026-10-25T01:00:00Z', reason: 'Rejected', decision_id: 'failed'}]};
  page.setVisible(true, state);
  assert.equal(page.$('schedule').href, '/ingress/synthetic/api/decisions/plan%2B1?download=1');
  assert.equal(page.$('attempt').href, '/ingress/synthetic/api/decisions/failed?download=1');
  assert.equal(page.$('failure').hidden, false);
  assert.match(page.$('plan-time').textContent, /4\.1 s/);
  page.setVisible(true, {...state, accepted: null, issues: []});
  assert.equal(page.$('failure').hidden, true);
  assert.equal(page.$('schedule').hidden, true);
  assert.equal(page.$('schedule').href, undefined);
});

test('Calculation history distinguishes recorded outcomes from the current schedule', () => {
  const label = (disposition, id = 'a') => calculationLabel({id, disposition}, 'a');
  assert.equal(label('accepted'), 'Current schedule');
  assert.equal(label('accepted', 'b'), 'Accepted');
  assert.equal(label('adoption_candidate'), 'Candidate');
  assert.equal(label('rejected'), 'Rejected');
  assert.equal(label('rejected_stale'), 'Superseded');
  assert.equal(label('expired_candidate'), 'Expired candidate');
  assert.equal(label('unresolved'), 'Unresolved');
});

test('Diagnostics preserves exact captured boundaries and uses discovered ingress download paths', () => {
  const exactRange = {start: '2026-10-23T00:00:00.123Z', end: '2026-10-24T00:00:00.124Z'};
  const page = diagnosticPeriod('23/10/2026 02:00', '24/10/2026 02:00');
  for (const name of ['start', 'end']) page.$(name).dataset.instant = exactRange[name];
  assert.deepEqual(page.resolve(), exactRange);
  const anchor = {};
  DiagnosticsPage.prototype.link.call({
    downloadUrl: path => `/api/hassio_ingress/synthetic/${path}`}, anchor, {id: 'opaque'}, 'dataset');
  assert.equal(anchor.href, '/api/hassio_ingress/synthetic/diagnostics/opaque/download/dataset');
  assert.equal(anchor.download, 'energymanager-dataset.zip');
});

test('Diagnostics renders cancellation, expiry and failure without starting another scan', () => {
  for (const state of ['cancelled', 'expired', 'failed', 'interrupted']) {
    const controls = new Map();
    const $ = key => {
      if (!controls.has(key)) controls.set(key, {textContent: '', hidden: false, disabled: false, replaceChildren() {}});
      return controls.get(key);
    };
    DiagnosticsPage.prototype.render.call({job: {state, stage: `Synthetic ${state}`}, artifacts: [], $, resolve() {}});
    assert.equal($('status').textContent, `Synthetic ${state}`);
    assert.equal($('ready').hidden, true);
    assert.equal($('cancel').hidden, true);
    assert.equal($('check').disabled, false);
  }
});

test('Diagnostics keeps an export request error visible through routine status refreshes', async () => {
  const error = {};
  const page = Object.assign(Object.create(DiagnosticsPage.prototype), {$: () => error, render() {}});
  await page.perform(async () => { throw new Error('Remove an earlier export'); });
  await page.perform(async () => ({timezone: 'UTC', job: null}), true);
  assert.equal(error.textContent, 'Remove an earlier export');
  await page.perform(async () => ({timezone: 'UTC', job: {state: 'running'}}));
  assert.equal(error.textContent, '');
});

test('Diagnostics never drops a human action while status polling is in flight', async () => {
  let release;
  const calls = [], error = {};
  const page = {$: () => error, render() {}};
  const first = DiagnosticsPage.prototype.perform.call(page, () => new Promise(resolve => {
    calls.push('poll'); release = () => resolve({timezone: 'UTC', job: null});
  }));
  await Promise.resolve();
  const second = DiagnosticsPage.prototype.perform.call(page, async () => {
    calls.push('human'); return {timezone: 'UTC', job: {state: 'running'}};
  });
  assert.deepEqual(calls, ['poll']);
  release();
  await Promise.all([first, second]);
  assert.deepEqual(calls, ['poll', 'human']);
  assert.equal(page.job.state, 'running');
});

test('calendar outages show confirmed coverage and disable creating and moving drives', async () => {
  const page = Object.create(TripCalendarPage.prototype);
  const status = {}, button = {};
  page.state = {now: '2026-12-17T10:00:00Z', policy: {timezone: 'Europe/Brussels'}};
  page.root = {querySelector: () => button, querySelectorAll: () => [status]};
  page.info = {sync: 'unavailable', calendar: 'ev', editable: false,
    last_read: '2026-12-17T09:00:00Z', until: '2026-12-24T09:00:00Z'};
  page.renderStatus();
  assert.equal(button.disabled, true);
  assert.match(status.textContent, /Last refreshed 17\/12\/2026 10:00.*24\/12\/2026 10:00/);
  page.open();
  assert.equal(page.current, undefined);
  page.editor = page.connection = {};
  page.events = new Map([['drive', {drive: {id: 'drive'}}]]);
  let reverted = false;
  await page.move({event: {id: 'drive'}, revert: () => { reverted = true; }});
  assert.ok(reverted);
  page.state.now = page.info.until;
  page.renderStatus();
  assert.match(status.textContent, /Trip readiness unknown/);
  page.info = {calendar: '', editable: false};
  page.renderStatus();
  assert.match(status.textContent, /Connect Google Calendar/);
  assert.doesNotMatch(status.textContent, /confirmed drives|pending/);
});

test('calendar change disables the open editor and dragging targets the displayed Google instance', async () => {
  const page = Object.create(TripCalendarPage.prototype);
  const submit = {}, message = {};
  page.root = {querySelector: () => ({}), querySelectorAll: () => []};
  page.form = {querySelector: () => message, querySelectorAll: () => [submit]};
  page.info = {editable: true, calendar: 'first', sync: 'synchronized'};
  page.calendar = {};
  page.editor = {open: true};
  page.connection = {};
  page.target = {calendar: 'first'};
  await page.update({trip_calendar: {...page.info, calendar: 'second'}});
  assert.equal(submit.disabled, true);
  assert.match(message.textContent, /changed/);
  assert.equal(page.target.calendar, 'first');

  page.editor.open = false;
  const drive = {id: 'extra', event_id: 'google-instance', revision: '"etag"'};
  page.events = new Map([[drive.id, {drive}]]);
  page.info = page.state.trip_calendar;
  const calls = [];
  page.api = async (...args) => { calls.push(args); };
  page.reload = async () => {};
  const start = new Date('2026-12-29T09:00:00Z'), end = new Date('2026-12-29T10:00:00Z');
  await page.move({event: {id: drive.id, start, end}, revert() {assert.fail('Move rejected');}});
  assert.deepEqual(calls, [['ev/drives/extra', 'POST', {
    calendar: 'second', event_id: drive.event_id, revision: drive.revision,
    start: start.toISOString(), end: end.toISOString(), timing: 'fixed'
  }]]);
});

test('match details distinguish retry, expiry, partial writes and optional Places results in local time', () => {
  const page = Object.create(TripCalendarPage.prototype);
  page.state = {policy: {timezone: 'Europe/Brussels'}};
  const match = {error: 'unknown', projected_legs: [], retry_at: '2026-12-17T13:05:00Z'};
  const legacy = page.matchDetails(match, true);
  assert.match(legacy, /The cause wasn’t recorded/);
  assert.match(legacy, /Last attempt unknown/);
  assert.match(legacy, /No trip estimate/);
  assert.match(page.matchDetails({incomplete: 'back', projected_legs: ['outbound']}, true),
    /Only the outbound.*Regenerate drives/);
  assert.ok(legacy.includes('Next retry 17/12/2026 14:05.'));
  assert.doesNotMatch(page.matchDetails({...match, expired: true}, true), /Next retry/);
  const warning = page.matchDetails({
    projected_legs: ['outbound', 'return'], last_attempt: '2026-12-17T13:00:00Z',
    place_warning: {stage: 'places', leg: 'outbound', code: 'access_denied', http_status: 403}
  }, true);
  assert.match(warning, /Places .*HTTP 403.*Access denied/);
  assert.match(warning, /Both drives have trip estimates/);
  assert.match(warning, /No retry scheduled for the optional name lookup/);
});

test('referee expiry refreshes open details and leaves independent issues on hidden calendars', () => {
  const page = Object.create(TripCalendarPage.prototype);
  const elements = {};
  const element = key => elements[key] ??= {contains: () => false, setAttribute() {}, querySelector: element};
  page.root = {getRootNode: () => ({}), querySelector: element, querySelectorAll: () => []};
  page.calendar = {batchRendering: render => render(), removeAllEvents() {}, addEvent() {}};
  page.display = {referee: {visible: false}, drives: {visible: false}};
  page.state = {policy: {timezone: 'Europe/Brussels'}};
  page.showIssues = true;
  const legacy = day => ({
    id: String(day), error: 'unknown', expired: true,
    event: {title: 'Synthetic match ' + day, start: '2026-12-' + day + 'T09:00:00Z', calendars: ['referee']}
  });
  const info = page.info = {calendar: 'drives', referee_selected: ['referee'], selected: [], resolved: {},
    matches: [legacy('05'), legacy('12')], trips: [], notices: [], editable: true};
  const toggle = element('[data-issues-toggle]');
  const list = element('[data-issues-list]');
  const detail = element('[data-event-detail]');
  page.renderEvents();
  assert.equal(toggle.textContent, 'Issues');
  assert.match(list.innerHTML, /No outstanding issues/);
  page.detailId = 'match:05:referee';
  page.renderReview();
  assert.match(detail.innerHTML, /cause was not recorded/);
  assert.match(detail.innerHTML, /three-hour limit after kickoff has passed/);
  assert.doesNotMatch(detail.innerHTML, /fresh attempt|Regenerate drives/);

  const match = {...legacy('17'), expired: false, last_attempt: '2026-12-17T08:30:00Z',
    failure: {leg: 'return', stage: 'routes', code: 'provider', http_status: 503}};
  info.matches.push(match, {...legacy('20'), expired: false});
  page.renderEvents();
  assert.equal(toggle.textContent, 'Issues (2)');
  assert.match(list.innerHTML, /Try again later/);
  page.detailId = 'match:17';
  page.detailSnapshot = page.events.get(page.detailId);
  match.expired = true;
  page.renderEvents();
  assert.equal(toggle.textContent, 'Issues (1)');
  assert.match(list.innerHTML, /Synthetic match 20/);
  assert.doesNotMatch(list.innerHTML, /Synthetic match 17/);
  assert.match(detail.innerHTML, /Return .*Routes .*HTTP 503.*Service unavailable/);
  assert.ok(detail.innerHTML.includes(page.eventTime(match.last_attempt)));
  assert.match(detail.innerHTML, /No trip estimate/);
  assert.doesNotMatch(detail.innerHTML, /Try again|Next retry|Regenerate drives/);

  info.notices.push({kind: 'match_changed', trip: '17', key: 'change'});
  info.matches[1].missing = true;
  info.trips.push({id: 'drive', title: 'Synthetic drive', source: '17'});
  info.matches.push({...legacy('21'), expired: false, error: null, incomplete: 'back'});
  page.renderEvents();
  assert.equal(toggle.textContent, 'Issues (4)');
  assert.match(list.innerHTML, /Source match missing/);
  assert.match(list.innerHTML, /Return drive unconfirmed/);
  assert.match(list.innerHTML, /Match updated/);
  assert.match(detail.innerHTML, /Dismiss/);
  assert.match(detail.innerHTML, /HTTP 503/);
  assert.doesNotMatch(detail.innerHTML, /Couldn’t calculate the route|Try again/);
});

test('ESS strategy changes bridge the archive cache without extending expiry or changing the future', () => {
  const {state, at, keys} = syntheticTimeline();
  const intent = (start, end, mode, purposes=[], reviewed=true) =>
    ({start:at(start), end:at(end), evidence:{mode, purposes, reviewed}});
  const purposes = ['tariff_shift', 'quarter_protection'];
  const history = {spans:[intent(-20,-8,'tracking',purposes), intent(-8,-2,'tracking')]};
  state.ess_strategies = [intent(-8,-6,'tracking',purposes), intent(-6,-4,'paused',purposes),
    intent(-3,-2,'tracking',[],false), intent(-2,3,'protection')];
  history.spans[0].start += .437;
  state.ess_strategies[0].start += .437;
  const segments = essSegments(state, history, at(-20), at(4));
  assert.deepEqual(keys(segments), [['preparation',-20,-6],['protection',-6,-4],
    ['unavailable',-4,-3],['unavailable',-3,-2],['protection',-2,0],['normal',0,4]]);
  const body = essDetail(state, {}, segments[1]);
  assert.match(body, /Controller intent.*charging pause.*Peak preparation.*Economic charging/s);
  assert.doesNotMatch(body, /meter|recorded charge|confirmed/i);
  assert.match(essDetail(state, {}, segments[3]), /Battery strategy unavailable/);
  assert.match(essLane(segments, 'UTC', String), /aria-label="Peak protection/);
});


test('A later input refresh keeps the failed attempt and shows remaining authority', () => {
  const state = {accepted: {id: 'synthetic'}, planning_failure: {reason: 'Missing forecast'},
    plan_authority: {ev: false, ess: true}, status: 'inputs_ready', error: null, issues: []};
  const failure = planningActivityModel({state: 'error'}, state);
  assert.match(failure.detail, /Missing forecast.*active for ESS/);
  assert.equal(diagnosticsAttention(state), 'error');
  assert.match(planningActivityModel({state: 'calculating'}, state).detail, /Missing forecast/);
  state.plan_authority.ess = false;
  assert.match(planningActivityModel({state: 'error'}, state).detail, /inactive/);
  state.accepted = null;
  assert.match(planningActivityModel({state: 'error'}, state).detail, /No previous schedule/);
});

test('Loading available dates preserves a period edited before the query returned', async () => {
  const page = {edited: true, canInitialize: DiagnosticsPage.prototype.canInitialize, $: () => ({}), zone: 'Europe/Brussels',
    api: async path => {
      assert.equal(path, 'diagnostics/dates');
      return {first: '2026-12-01T05:30:00Z', last: '2026-12-18T07:00:00Z'};
    },
    setRange() { assert.fail('Overwrote period'); }};
  await DiagnosticsPage.prototype.loadDates.call(page);
  assert.ok(page.dates.first);
});

test('Elia diagnostics separate delayed publication, history gaps and retry state', () => {
  const text = marketSummary({
    current_tomorrow: {state: 'awaiting publication', missing: 96},
    current_load: {state: 'retry', error: 'HTTP 503', retry_at: '2026-09-10T09:00:00Z'},
    history_wind: {state: 'partial', coverage: {days: 12, checked: 5, missing: 4, anomalies: 2}}
  }, 'Europe/Brussels');
  assert.match(text, /awaiting publication/);
  assert.doesNotMatch(text, /96 missing/);
  assert.match(text, /HTTP 503.*11:00/);
  assert.match(text, /5 of 12 days checked.*4 missing/);
  assert.match(text, /2 rejected timestamps/);
});

test('Synthetic Energie.be import estimate only taxes the supplier term and excludes annual charges', () => {
  const tariff = {multiplier:1.02, margin:.49, vat:6, gsc:1.17, wkk:.39, excise:4.4732, contribution:0,
    network:5.35, fixed:15, management:18.92, capacity:52.37};
  for (const p of [-25, 0, 18.24]) {
    const bill = breakdown(p, tariff);
    assert.ok(Math.abs(bill.total - (1.0812*p + 11.9026)) < 1e-10);
    assert.equal(bill.total, breakdown(p, {...tariff, capacity:200}).total);
  }
  const days = [{start:'2026-03-28T23:00Z', minutes:15, eur_mwh:[-250, null, 0, 10, 20, 30]}];
  const slots = deliverySlots(days, tariff);
  assert.equal(slots[0].wholesale, -25);
  assert.ok(slots[0].value < 0);
  assert.equal(slots[1].value, null);
  assert.equal(cheapest(slots, 1, 0).start, slots[2].start);
  assert.equal(cheapest(slots, 1, slots[2].start+1), null);
  assert.equal(cheapest(slots, 2, 0), null);
});

test('Synthetic windows span real elapsed hours across midnight, DST and auction cutover', () => {
  const days = [{start:'2025-09-30T21:00Z',minutes:60,eur_mwh:[100]},
    {start:'2025-09-30T22:00Z',minutes:15,eur_mwh:[10,10,10,10]}];
  const slots = deliverySlots(days);
  assert.equal(cheapest(slots,2,0).value,5.5);
  assert.equal(cheapest(slots,1,0).day,1);
  slots.splice(1,1);
  assert.equal(cheapest(slots,2,0),null);
  for (const start of ['2026-03-29T00:00Z','2026-10-25T00:00Z']) {
    const repeated = deliverySlots([{start, minutes:15, eur_mwh:Array(17).fill(-10)}]);
    const best = cheapest(repeated,4,0);
    assert.equal(best.start,Date.parse(start));
    assert.equal(best.end-best.start,14400000);
    assert.equal(best.value,-1);
  }
});

test('Synthetic collection summary distinguishes current publications, retries, missing prices and rollover', () => {
  const now='2026-12-19T13:00Z';
  const market={current_price:{day:'2026-12-19',state:'complete',last_success:now},
    current_tomorrow:{day:'2026-12-20',state:'awaiting publication',missing:96},
    history_price:{coverage:{missing:3}}};
  assert.deepEqual(collectionSummary(market,now,'Europe/Brussels'),['1 of 4 Elia feeds current',
    'Updated 19/12/2026 14:00:00','Tomorrow · awaiting publication','3 historical price gaps']);
  assert.equal(collectionSummary(market,'2026-12-19T23:01Z','Europe/Brussels')[2],'Tomorrow unavailable');
  assert.match(publication('retry',now,96),/retry/);
  assert.equal(publication('complete',now,0),'Tomorrow published');
  assert.match(publication('partial',now,1),/1 missing/);
});

test('Synthetic publication timing follows Brussels in winter and summer regardless of display zone', () => {
  for (const [day,hour] of [['2026-12-19',12],['2026-06-19',11]]) {
    const row = {day:day.slice(0,8)+'20',state:'awaiting publication',missing:96};
    const summary = time => collectionSummary({current_tomorrow:row},day+'T'+hour+time+'Z','America/New_York')[2];
    assert.equal(summary(':29:59'),'Tomorrow · expected at 13:00');
    assert.equal(summary(':30:00'),'Tomorrow · awaiting publication');
    row.state = 'complete';
    assert.equal(summary(':25:00'),'Tomorrow published');
    row.state = 'retry';
    assert.equal(summary(':25:00'),'Tomorrow · retry pending');
    row.state = 'checking';
    assert.equal(summary(':25:00'),'Tomorrow unavailable');
  }
});

test('EV Diagnostics separates retrospective errors from matched shadow forecasts', () => {
  const empty = consumptionSummary({});
  assert.equal(empty.progress, 'No eligible drives yet');
  assert.deepEqual(empty.scores, []);
  assert.doesNotMatch(empty.quality, /approximation/);
  const migrated = consumptionSummary({journeys: 2, km: 12, kwh: 2.18, capacity_kwh: 43.6, legacy_fit: true});
  assert.match(migrated.progress, /18.2 kWh\/100 km estimated from SoC at 43.6 kWh usable capacity/);
  assert.match(migrated.quality, /approximation .*capacity settings varied/);
  assert.match(migrated.quality, /Learning retained/);
  assert.deepEqual(migrated.scores, []);
  const error = {fixed: {absolute: 2}, personal: {absolute: 1}, weather: {absolute: 3}};
  const result = consumptionSummary({journeys: 4, km: 50, kwh: 9, with_air: 3, lower_confidence: 1,
    errors: {forecast: {count: 2, ...error}, retrospective: {count: 4, ...error}},
    excluded: {'Possible charging': 2}});
  assert.match(result.progress, /18.0 kWh\/100 km estimated from SoC/);
  assert.match(result.quality, /1 lower confidence .*3 with outside temperature .*Possible charging \(2\)/);
  assert.doesNotMatch(result.quality, /Learning retained/);
  assert.match(result.scores[0], /Before departure .*1.00 \/ 0.50 \/ 1.50 kWh/);
  assert.match(result.scores[1], /Retrospective .*0.50 \/ 0.25 \/ 0.75 kWh/);
});
