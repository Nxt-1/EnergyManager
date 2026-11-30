import {DiagnosticsPage} from './diagnostics.js';
import {ApplianceProfilesPage} from './appliance-profiles.js';
import {
  SettingsPage
} from './settings.js';
import {
  powerText,
  monthlyPeakWatts,
  essDisplayPower,
  watts,
  dailyEnergyRows,
  connectionIcon,
  evFaultText,
  evIncidentTime,
  notificationStatus,
  goalStatus,
  journeyEnergyKwh
} from './display.js';
import {
  DateTimePicker
} from './datetime-picker.js';
import {
  EVSchedulePage
} from './ev-schedule.js';
import {GraphHistory, historyDayRange, observedPoints, recordedSources, stepPoints} from './graph-history.js';
import {GraphCursor, plotInsets, clipSeries} from './graph-cursor.js';
import {requestError, StatePoller} from './dashboard-client.js';
import {hasTextSelection, clearTextSelection} from './text-selection.js';
import {PlanningActivity} from './planning-activity.js';
import {evMeasuredPower, progressWarningMarkup} from './ev-status.js';
import {historySources, historyReading} from './ha-history.js';
import {peakDisplay, quarterMeasurement, quarterBands} from './peak-display.js';
import {sessionContributionMarkup, plannedPowerProfileMarkup, goalPowerProfileMarkup} from './session-details.js';


export async function mountApplication(root, options = {}) {
  const lifecycle = new AbortController();
  const $ = id => root.querySelector(`#${id}`);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;'
  } [char]));
  let state, backendState, page = options.page || 'overview',
    offset = 0,
    loading = false,
    pointerHeld = false,
    pointerUntil = 0,
    hardwareChanging = false,
    hardwareIntent = false,
    hardwareError = null;
  let dailyEnergy = null, energyRequestedAt = 0, energyDay = null, energyLoading = false;
  const graphModels = {};
  let incidentReport = null;
  let pendingTrip = options.openTrip;
  let selectedRange = null;
  let connectionError = null;
  const statePoller = new StatePoller(api);
  const planningActivity = new PlanningActivity($('planning-activity'), $('refresh'),
    () => api('replan', 'POST', {}), () => viewLocked(), () => root.querySelectorAll('[data-ev-replan]'));
  const graphHistory = new GraphHistory(api, () => {
    if (state && !viewLocked() && ['overview', 'planning'].includes(page)) renderCharts();
  });
  const colors = {
    grid: '#dc2626',
    monthly_peak: '#dc2626',
    ess: '#007ac2',
    solar: '#e4ac19',
    house: '#8c65c8',
    ev: '#16a34a'
  };
  const num = (value, places = 2) => value !== null && value !== undefined && Number.isFinite(Number(value)) ?
    Number(value).toFixed(places) : '—';
  const money = value => `€ ${num(value)}`;
  const notificationText = value => value === 'delivered' ? 'sent to Home Assistant' : value;
  const time = (value, date = true) => new Date(value).toLocaleString('en-GB', {
    timeZone: state?.policy.timezone || 'Europe/Brussels',
    ...(date ? {
      day: '2-digit',
      month: 'short'
    } : {}),
    hour: '2-digit',
    minute: '2-digit'
  });
  async function api(path, method = 'GET', body) {
    try {
      if (options.api) return await options.api(path, method, body);
      const response = await fetch(`./api/${path}`, {
        method,
        signal: AbortSignal.timeout(15000),
        headers: {
          'Content-Type': 'application/json',
          'X-EnergyManager': '1'
        },
        ...(body === undefined ? {} : {
          body: JSON.stringify(body)
        })
      });
      const result = await response.json();
      if (!response.ok) {
        const error = new Error(result.error || `Request failed: ${response.status}`);
        error.fields = result.errors;
        throw error;
      }
      return result;
    } catch (error) {
      throw requestError(error, path, method);
    }
  }
  const sourceIds = key => historySources(key, options.entities, options.historySources);
  const measured = (content, key, label, className = 'history-reading') => historyReading(content, sourceIds(key),
    {native: options.native, demo: state.demo, label, className});
  const profilesPage = new ApplianceProfilesPage($('profiles-panel'), api, lifecycle.signal, {native: options.native});
  const diagnosticsPage = new DiagnosticsPage($('diagnostics-panel'), api, lifecycle.signal, options.downloadUrl);
  const settingsPage = new SettingsPage($('settings-panel'), api, lifecycle.signal);
  const dateTimePicker = new DateTimePicker(() => state.policy.timezone, () => state.now, root);
  const evPage = new EVSchedulePage($('ev-panel'), {
    api,
    dateTimePicker,
    add: kind => openGoal(null, kind),
    edit: id => openGoal(state.goals.find(goal => goal.id === id)),
    goal: id => showGoalDetail(id),
    session: id => showSessionDetail(id),
    remove: async id => {
      await api(`goals/${encodeURIComponent(id)}`, 'DELETE', {});
      pointerUntil = 0;
      await refresh(true);
    },
    settings: () => showPage('settings'),
    manual: async body => {
      await api('ev/manual-soc', 'POST', body);
      pointerUntil = 0;
      await refresh(true);
    },
    evControl: async enabled => {
      const control = await api('ev/control', 'POST', {enabled});
      state = {...state, ev_control: control};
      backendState = {...backendState, ev_control: control};
      evPage.updateStatus(state);
      void refresh(true);
    },
    phase: async option => {
      await api('ev/control/phase', 'POST', {option});
      await refresh(true);
    },
    entities: options.native ? options.entities : null,
    sync: async () => {
      await api('calendars/sync', 'POST', {});
      pointerUntil = 0;
      await refresh(true);
    },
    replan: async () => {
      await planningActivity.recalculate();
      pointerUntil = 0;
      await refresh(true);
    }
  });
  dateTimePicker.bind($('goal-form').elements.deadline, 'Deadline / departure', true);
  dateTimePicker.bind($('goal-form').elements.return_at, 'Return time');
  dateTimePicker.bind($('goal-form').elements.arrival, 'Desired venue arrival');
  dateTimePicker.bind($('goal-form').elements.venue_departure, 'Venue departure');
  const graphCursor = new GraphCursor(root, at => new Date(at).toLocaleString('en-GB', {
    timeZone: state.policy.timezone, day: '2-digit', month: 'short',
    hour: '2-digit', minute: '2-digit', second: '2-digit', timeZoneName: 'shortOffset'
  }), colors, lifecycle.signal, {
    enabled: () => page === 'overview',
    changed: (nextRange, finished) => {
      selectedRange = nextRange;
      $('history-date').value = '';
      if (finished) { pointerHeld = false; pointerUntil = 0; }
      renderTimeRange(finished);
    }
  }, ['power', 'soc'], (name, content, soc, at) => historyReading(
    content, recordedSources(state, graphHistory.data, at, name, soc),
    {native: options.native, demo: state.demo, label: name === 'house' ? 'House estimate' : name}));
  const charts = root.querySelector('.charts');
  charts.style.setProperty('--plot-left', `${plotInsets.left}px`);
  charts.style.setProperty('--plot-right', `${plotInsets.right}px`);
  let chartWidth = 0;
  const resizeObserver = new ResizeObserver(entries => {
    const width = entries[0].contentRect.width;
    if (Math.abs(width - chartWidth) < 0.5) return;
    chartWidth = width;
    if (!lifecycle.signal.aborted && state && !viewLocked() && ['overview', 'planning'].includes(page)) renderCharts();
  });
  resizeObserver.observe(charts);
  lifecycle.signal.addEventListener('abort', () => resizeObserver.disconnect(), {once: true});

  function range() {
    const now = Date.parse(state.now);
    if (page === 'planning') return [state.accepted ? Date.parse(state.accepted.intervals[0].start) : now, state
      .accepted ? Date.parse(state.accepted.intervals.at(-1).end) : now + 168 * 3600000
    ];
    if (selectedRange) return selectedRange;
    return [now - 2 * 3600000 + offset * 3600000, now + 4 * 3600000 + offset * 3600000];
  }

  function points(series, soc = false) {
    const capabilities = state.capabilities;
    const plan = state.accepted;
    const planned = [];
    const essOrigin = plan?.ess_stock_origin_kwh ?? capabilities.ess_min_kwh;
    if (plan) {
      const flows = plan.flows;
      for (const [index, interval] of plan.intervals.entries()) {
        let value;
        if (soc) {
          const evKnown = interval.ev_state_known !== false;
          value = series === 'ev' ?
            (evKnown ? flows.ev_energy[index] / capabilities.ev_capacity_kwh * 100 : null) :
            (flows.ess_solar[index] + flows.ess_grid[index] + essOrigin) / capabilities
            .ess_capacity_kwh * 100;
        } else {
          const powers = {
            grid: flows.grid_ev[index] + flows.grid_house[index] + flows.grid_store[index] - flows.export[
              index],
            ess: flows.solar_dis_ev[index] + flows.solar_dis_house[index] + flows.grid_dis_house[index] -
              flows.pv_store[index] - flows.grid_store[index] +
              (flows.dc_invert?.[index] || 0) * capabilities.ac_discharge_efficiency,
            solar: interval.pv_ac_kw + interval.pv_dc_kw,
            house: interval.house_kw,
            ev: flows.pv_ev[index] + flows.grid_ev[index] + flows.solar_dis_ev[index]
          };
          const power = series === 'ess' ? essDisplayPower(powers.ess) : powers[series];
          value = Number.isFinite(power) ? power * 1000 : null;
        }
        planned.push([Date.parse(interval.start), value]);
        if (!soc) planned.push([Date.parse(interval.end), value]);
      }
      if (soc && plan.intervals.length) {
        const last = plan.intervals.at(-1);
        const value = series === 'ev' ?
          (last.ev_state_known !== false ? flows.ev_energy.at(-1) / capabilities.ev_capacity_kwh * 100 : null) :
          (flows.ess_solar.at(-1) + flows.ess_grid.at(-1) + essOrigin) / capabilities
          .ess_capacity_kwh * 100;
        planned.push([Date.parse(last.end), value]);
      }
    }
    const observed = observedPoints(state, graphHistory.data, series, soc);
    return {
      planned,
      observed
    };
  }

  function chart(soc = false) {
    const [start, end] = range(), names = soc ? ['ess', 'ev'] : ['grid', 'ess', 'solar', 'house', 'ev'];
    const series = names.map(name => ({
      name,
      ...points(name, soc)
    }));
    const peakState = !soc && page === 'overview' ? peakDisplay(state) : null;
    if (peakState) series.push({name: 'monthly_peak', step: true, planned: peakState.predicted,
      observed: stepPoints(observedPoints(state, graphHistory.data, 'monthly_peak'))});
    for (const item of series) for (const kind of ['observed', 'planned'])
      item[kind] = clipSeries(item[kind], start, end, item.step);
    const visible = series.flatMap(s => [...s.planned, ...s.observed]).filter(p => p[0] >= start && p[0] <=
      end && p[1] !== null);
    const peak = !soc && page === 'overview' ? monthlyPeakWatts(state) : null;
    let low = 0, high = soc ? 100 : Math.max(1000, peak ?? 0,
      peakState && peakState.quarter.end >= start && peakState.quarter.end <= end ? peakState.quarter.projectedWatts ?? 0 : 0);
    if (!soc) for (const [, value] of visible) {
      low = Math.min(low, value);
      high = Math.max(high, value);
    }
    if (!soc) {
      low = Math.floor(low);
      high = Math.ceil(high * 1.1 / 100) * 100;
    }
    const width = $(soc ? 'soc' : 'power').clientWidth || 1000,
      height = soc ? 255 : 360;
    const {left, right, top, bottom} = plotInsets;
    graphModels[soc ? 'soc' : 'power'] = {start, end, width, height, low, high, series, now: Date.parse(state.now),
      quarter: peakState?.quarter};
    const x = value => left + (value - start) / (end - start) * (width - left - right);
    const y = value => height - bottom - (value - low) / (high - low) * (height - top - bottom);
    let svg =
      `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${soc?'Battery state of charge':'Power'} chart, ${esc(time(start))} to ${esc(time(end))}">`;
    if (peakState) {
      for (const band of quarterBands(start, end, Date.parse(state.now), state.policy.timezone))
        svg += `<rect class="quarter-band${band.alternate ? ' quarter-alternate' : ''}${band.active ? ' quarter-active' : ''}" x="${x(band.start)}" y="${top}" width="${x(band.end)-x(band.start)}" height="${height-top-bottom}"/>`;
    }
    for (let tick = 0; tick <= 4; tick++) {
      const value = low + (high - low) * tick / 4,
        pos = y(value);
      svg +=
        `<line class="grid" x1="${left}" x2="${width-right}" y1="${pos}" y2="${pos}"/><text class="axis" x="${left-9}" y="${pos+4}" text-anchor="end">${num(value, 0)}</text>`;
    }
    const timeTicks = width < 550 ? 2 : 4;
    for (let tick = 0; tick <= timeTicks; tick++) {
      const at = start + (end - start) * tick / timeTicks;
      svg +=
        `<text class="axis" x="${x(at)}" y="${height-8}" text-anchor="${tick===0?'start':tick===timeTicks?'end':'middle'}">${esc(time(at,page==='planning'))}</text>`;
    }
    for (const s of series)
      for (const kind of ['planned', 'observed']) {
        const data = s[kind].filter(p => p[0] >= start && p[0] <= end);
        if (!data.length) continue;
        let d = '',
          penLifted = true;
        for (const [index, point] of data.entries()) {
          if (point[1] === null) {
            penLifted = true;
            continue;
          }
          if (kind === 'observed' && !s.step && penLifted && data[index + 1]?.[1] == null)
            svg += `<circle cx="${x(point[0])}" cy="${y(point[1])}" r="2" fill="${colors[s.name]}"/>`;
          d += `${penLifted ? 'M' : 'L'}${num(x(point[0]),1)},${num(y(point[1]),1)} `;
          penLifted = false;
        }
        const lineWidth = s.name === 'monthly_peak' ? 3 : soc ? (kind === 'observed' ? 2.8 : 1.8) : (kind === 'observed' ? 1.2 : .9);
        svg +=
          `<path d="${d}" fill="none" stroke="${colors[s.name]}" stroke-width="${lineWidth}" ${s.name==='monthly_peak'?'stroke-dasharray="17 9" stroke-linecap="butt"':''} ${kind==='planned'?`opacity=".6" ${s.name==='monthly_peak'?'':'stroke-dasharray="6 4"'}`:''}><title>${esc(s.name === 'monthly_peak' ? 'Monthly peak · 15-minute average' : s.name)} · ${kind}</title></path>`;
      }
    const now = Date.parse(state.now);
    if (now >= start && now <= end) svg +=
      `<line x1="${x(now)}" x2="${x(now)}" y1="${top}" y2="${height-bottom}" stroke="#718697" stroke-dasharray="3 3"/>`;
    if (!soc && page === 'overview') {
      const quarter = peakState.quarter;
      if (quarter.projectedWatts !== null && quarter.end >= start && quarter.end <= end)
        svg += `<circle class="quarter-projection" cx="${x(quarter.end)}" cy="${y(quarter.projectedWatts)}" r="4.5" stroke="${colors.grid}" stroke-width="2" fill="var(--surface)"><title>Projected quarter: ${Math.round(quarter.projectedWatts)} W</title></circle>`;
      $('monthly-peak-legend').textContent = 'Peak · 15 min' +
        (peakState.reason ? ' · Forecast unavailable' : '');
      $('monthly-peak-legend').title = peakState.reason || 'Recorded / accepted-plan forecast; not a permission limit.';
      const label = peak === null ? 'Monthly peak unavailable' : `Current month peak · ${Math.round(peak)} W`;
      const month = new Intl.DateTimeFormat('en-GB', {timeZone: state.policy.timezone, month: 'short', year: 'numeric'}).format(new Date(state.now));
      const description = peak === null ? 'Current recorded monthly capacity peak unavailable.' :
        `${state.demo ? 'Synthetic demo: ' : ''}Current recorded ${month} grid-import peak: ${Math.round(peak)} W, a 15-minute average, not instantaneous power, forecast peak or permission limit.`;
      svg += `<desc>${esc(description)}</desc>`;
      svg += `<text class="monthly-peak-label" x="${width-right-4}" y="${top+15}" text-anchor="end"><title>${esc(description)}</title>${esc(label)}</text>`;
    }
    return svg + '<g class="cursor-overlay" pointer-events="none"></g></svg><div class="cursor-values" role="status" hidden></div>';
  }

  function viewLocked() {
    const copyField = $('connection-error-copy');
    return $('goal-dialog').open || $('detail-dialog').open || pointerHeld || graphCursor.interacting ||
      Date.now() < pointerUntil || hasTextSelection(root) ||
      (!copyField.hidden && (root.activeElement || document.activeElement) === copyField);
  }

  function renderConnectionError() {
    if (viewLocked()) return;
    const message = $('connection-error-message');
    const text = connectionError ? `${connectionError.at} · ${connectionError.message} Automatic retry will continue.` : '';
    if (message.textContent !== text) {
      message.textContent = text;
      $('copy-connection-error').textContent = 'Copy error';
      $('connection-error-copy').hidden = true;
    }
    $('connection-error').hidden = !connectionError;
    const legacyError = root.querySelector('#native-error');
    if (legacyError) legacyError.textContent = '';
  }

  $('copy-connection-error').onclick = async () => {
    const text = $('connection-error-message').textContent;
    try {
      if (!navigator.clipboard?.writeText) throw new Error('Clipboard requires a secure connection');
      await navigator.clipboard.writeText(text);
      $('copy-connection-error').textContent = 'Copied';
    } catch {
      const field = $('connection-error-copy');
      field.value = text;
      field.hidden = false;
      field.focus();
      field.select();
      $('copy-connection-error').textContent = 'Selected — copy with your device';
    }
  };

  function renderCharts() {
    $('power').innerHTML = chart();
    $('soc').innerHTML = chart(true);
    graphCursor.update(graphModels);
    $('graph-history-status').hidden = !graphHistory.error;
    $('graph-history-status').textContent = graphHistory.error ? 'Archive history unavailable' : '';
    $('graph-history-status').title = graphHistory.error || '';
  }

  function renderTimeRange(loadHistory = true) {
    const [start, end] = range(), plan = state.accepted;
    const minutes = Math.round((end-start)/60000);
    const spanLabel = minutes % 60 ? `${minutes} minutes` : `${minutes/60} ${minutes === 60 ? 'hour' : 'hours'}`;
    $('back').setAttribute('aria-label', `Previous ${spanLabel}`);
    $('forward').setAttribute('aria-label', `Next ${spanLabel}`);
    $('period').textContent = `${time(start)} — ${time(end)}${plan ? ` · Plan ${time(plan.intervals[0].start,false)}` : ''}`;
    $('period').title = `${state.policy.timezone}${plan ? ` · ${plan.summary.intervals} intervals · ${num(plan.seconds,1)} s calculation` : ''}`;
    if (loadHistory) graphHistory.load(start, end, Date.parse(state.now), `${state.demo}/${state.policy.timezone}`);
    renderCharts();
    const sessions = plan?.sessions || [];
    $('timeline').innerHTML = ['ev', 'ess'].map(resource =>
        `<div class="timeline-lane"><small>${resource.toUpperCase()}</small><div class="timeline-track">${sessions.filter(s=>s.resource===resource&&Date.parse(s.end)>start&&Date.parse(s.start)<end).map(s=>{const left=Math.max(start,Date.parse(s.start)),right=Math.min(end,Date.parse(s.end));return `<button class="timeline-run" data-session="${esc(s.id)}" style="background:${colors[resource]};left:${(left-start)/(end-start)*100}%;width:${(right-left)/(end-start)*100}%" title="${esc(s.title)} / ${esc(time(s.start))}" aria-label="${resource.toUpperCase()} session ${esc(time(s.start))}"></button>`}).join('')}</div></div>`
      ).join('') +
      `<div class="timeline-labels"><span>${time(start)}</span><span>${sessions.length} grouped sessions</span><span>${time(end)}</span></div>`;
  }

  function renderHardware() {
    $('hardware-controls').hidden = page !== 'overview';
    const hardware = state.hardware_control;
    $('hardware-toggle').checked = hardwareChanging ? hardwareIntent : !!hardware?.requested;
    $('hardware-toggle').disabled = hardwareChanging || (!hardware?.requested && !hardware?.can_enable);
    $('hardware-status').textContent = hardwareChanging ? 'Applying…' : hardwareError || hardware?.reason ||
      (hardware?.enabled ? 'On' : 'Off');
  }

  function render() {
    if (!state) return;
    renderHardware();
    if (viewLocked()) return;
    const fault = state.ev_incident;
    const charger = state.charger;
    const chargerMessage = charger?.issue || (state.control_enabled &&
      !['EV stopped', 'Charging command confirmed'].includes(charger?.control) ? charger?.control : '');
    $('charger-status').hidden = !chargerMessage || Boolean(evFaultText(fault, state.policy.timezone));
    $('charger-status').textContent = chargerMessage ? `EV · ${chargerMessage}` : '';
    const faultText = evFaultText(fault, state.policy.timezone);
    $('ev-fault-banner').hidden = !faultText;
    $('ev-fault-banner').innerHTML = faultText ? `<strong>${['pending','rebooting','verifying'].includes(fault.status) ? 'EV recovery in progress' : 'EV charging needs attention'}</strong><button data-incident="${esc(fault.id)}">Incident details & logs</button>${fault.status === 'unresolved' ? ` <button data-ack-incident="${esc(fault.id)}">Acknowledge after diagnosis</button>` : ''}` : '';
    $('app-version').textContent = ` ${state.version}`;
    if (!options.native) document.title = `EnergyManager · ${state.version}`;
    $('dashboard').hidden = ['settings', 'ev', 'profiles', 'diagnostics'].includes(page);
    $('diagnostics-panel').hidden = page !== 'diagnostics';
    diagnosticsPage.setVisible(page === 'diagnostics');
    $('profiles-panel').hidden = page !== 'profiles';
    profilesPage.timezone = state.policy.timezone;
    profilesPage.setVisible(page === 'profiles');
    $('ev-panel').hidden = page !== 'ev';
    $('settings-panel').hidden = page !== 'settings';
    $('native-setup').hidden = !!options.native || page !== 'settings';
    for (const name of ['overview', 'planning', 'ev', 'profiles', 'settings', 'diagnostics']) {
      $(name === 'diagnostics' ? 'diagnostics-tab' : name).setAttribute('aria-selected', String(page === name));
    }
    $('connection').textContent = (state.provenance.startsWith('SYNTHETIC') ? 'SYNTHETIC · ' : '') + (state.status === 'planning' ? '● Calculating · control responsive' : state
      .status === 'ready' ? '● Plan ready' : '● ' + state.status);
    root.querySelector('footer').textContent =
      `${state.control_enabled ? 'Hardware control enabled' : 'Hardware control disabled'} / Forecasts and planned costs are estimates.`;
    (options.native ? root.host : document.body).classList.toggle('planning', page === 'planning');
    $('live').hidden = !!options.hideLive;
    if (['settings', 'profiles', 'diagnostics'].includes(page)) return;
    if (page === 'ev') {
      evPage.render(state);
      if (pendingTrip) {
        const intent = pendingTrip;
        pendingTrip = null;
        const drive = state.trip_calendar?.trips.find(item => item.id === intent.id && !item.deleted);
        if (!intent.id || drive) evPage.tripCalendar.open(drive || null);
      }
      planningActivity.render();
      return;
    }
    const o = state.observation,
      c = state.capabilities,
      plan = state.accepted;
    $('page-title').textContent = page === 'overview' ? 'Overview' : 'Planning';
    $('power-title').textContent = page === 'planning' ? '7 days · Power · actual / planned · W' :
      'Power · actual / planned · W';
    $('navigation').hidden = page === 'planning';
    $('monthly-peak-legend').hidden = page !== 'overview';
    renderLive();
    $('status').innerHTML =
      `${!plan ? '<p class="status-line">Waiting for a validated plan.</p>' : ''}${state.error ? `<p class="error">${esc(powerText(state.error))}</p>` : ''}`;
    renderTimeRange();
    const sessions = plan?.sessions || [];
    const goals = [...state.goals.map(g => ({
      ...((plan?.goals || []).find(p => p.id === g.id && p.revision === g.revision) || {}),
      ...g
    })), ...(plan?.goals || []).filter(g => g.kind === 'daily' && Date.parse(g.deadline) > Date.parse(state.now))]
      .sort((a, b) => Date.parse(a.deadline) - Date.parse(b.deadline));
    const nextGoal = goals.find(goal => Date.parse(goal.deadline) > Date.parse(state.now));
    const observationAge = (Date.parse(state.now) - Date.parse(o.at)) / 1000;
    const chargeKnown = o.ev_state_known && observationAge >= 0 &&
      observationAge <= state.policy.measurement_max_age_seconds &&
      !['unknown', 'stale', 'settling'].includes(o.quality);
    const goalCard = goal => {
      const tripEnergy = journeyEnergyKwh(goal, state.policy);
      const target = goal.target_kwh ?? (goal.kind === 'trip' ?
        Math.min(c.ev_capacity_kwh, tripEnergy + state.policy.arrival_reserve_km *
          state.policy.consumption_kwh_per_100km / 100) : c.ev_capacity_kwh * goal.target_soc_percent / 100);
      const requirement = goal.kind === 'trip' ?
        `${num(goal.distance_km, 0)} km total · ${num(tripEnergy)} kWh driving · ${num(target / c.ev_capacity_kwh * 100, 0)}% departure target` :
        `${num(goal.target_soc_percent, 0)}% SoC`;
      const progress = target > 0 ? Math.max(0, Math.min(100, o.ev_kwh / target * 100)) : 100;
      const meter = goal === nextGoal && chargeKnown ?
        `<p class="subtle">${o.ev_progress ? 'Estimated charge' : 'Current charge'} / next goal target: ${measured(num(o.ev_kwh), o.ev_progress ? 'ev_progress' : 'ev_soc', o.ev_progress ? 'Estimated EV charge' : 'Current EV charge')} / ${num(target)} kWh</p>
        <div class="meter" role="progressbar" aria-label="Current charge towards next goal" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${num(progress, 0)}"><i style="width:${progress}%;background:#16a34a"></i></div>` : '';
      return `<section class="goal"><div class="goal-title"><strong>${esc(goal.title)}</strong><span class="badge ${goal.shortfall_kwh === null || goal.shortfall_kwh > 0.001 ? 'warning' : ''}">${goal.status === 'progress_unavailable' && state.ev_progress_usable ? 'Awaiting recalculation' : goalStatus(goal, state.now)}</span></div>
        <p>${time(goal.deadline)} · ${requirement}</p>
        <p>${goal.planned_kwh !== undefined && goal.planned_kwh !== null ? num(goal.planned_kwh / c.ev_capacity_kwh * 100, 1) + '% planned · ' : ''}${goal.shortfall_kwh === null ? 'Goal result unavailable' : goal.shortfall_kwh > .001 ? num(goal.shortfall_kwh) + ' kWh shortfall' : 'One shared battery trajectory'}</p>
        ${goal.completion_margin_minutes !== undefined && goal.completion_margin_minutes !== null ? `<p>${goal.desired_margin_met ? `Ready at least ${state.policy.completion_margin_minutes} min early` : `Limited completion margin / ${num(goal.completion_margin_minutes, 0)} min`}</p>` : ''}
        ${goal.external_charging_required ? '<p class="error">Charging away must be arranged. Return SoC is unknown.</p>' : ''}
        ${meter}<div class="actions"><button data-detail="${esc(goal.id)}">Details</button>${goal.kind !== 'daily' && !goal.calendar ? `<button data-edit="${esc(goal.id)}">Edit</button><button data-delete="${esc(goal.id)}">Remove</button>` : ''}</div></section>`;
    };
    const now = Date.parse(state.now);
    const overviewEnd = now + 24 * 3600000;
    const visibleGoals = page === 'overview' ? goals.filter(goal =>
      Date.parse(goal.deadline) > now && Date.parse(goal.deadline) <= overviewEnd) : goals;
    $('goal-card').hidden = false;
    $('goal-card').querySelector('h2').textContent = page === 'overview' ? 'Goals · next 24 hours' : 'Goals & progress';
    $('goals').innerHTML = visibleGoals.map(goalCard).join('') || (page === 'overview' ?
      '<p class="empty">No goals due in the next 24 hours.</p>' : '<p class="empty">Add a journey or timed SoC goal.</p>');
    $('cost-card').hidden = page !== 'planning';
    const expandedProgress = new Set([...$('approvals').querySelectorAll('[data-progress-warning][open]')].map(item => item.dataset.progressWarning));
    const displayIssues = state.display_issues || state.issues;
    $('approvals').innerHTML = displayIssues.length ? displayIssues.map(i => i.kind === 'ev_progress' ?
      progressWarningMarkup(i, state, options) : i.kind === 'deadline_margin' ?
      `<section class="issue"><strong>${esc(i.title)} · PV safety margin</strong><p>${esc(i.text)}</p><p>${time(i.deadline)} · Permitted peak retained</p><p>${esc(notificationStatus(i.notification))}</p></section>` : i.kind === 'planning' ?
      `<section class="issue"><strong>${esc(i.title)}</strong><p>${esc(powerText(i.text))}</p><p>${time(i.first_at)} · ${i.state === 'retrying' ? 'Recalculating' : 'Attention needed'}${i.notification ? ' · ' + esc(notificationStatus(i.notification)) : ''}</p><button data-decision="${esc(i.decision_id)}">Decision evidence</button></section>` :
      `<section class="issue"><strong>${esc(i.title||goals.find(g=>g.id===i.goal_id)?.title||'EV goal')}</strong><p>${esc(powerText(i.text))}</p><p>${i.kind==='ess_peak'?'Specific forecast peak':i.shortfall_kwh===null?'Vehicle energy reconciliation required':num(i.shortfall_kwh)+' kWh short'} · ${esc(i.state)}</p>${i.notification ? `<p>${esc(notificationStatus(i.notification))}</p>` : ''}${i.proposed_peak_kw && i.state === 'pending'?`<p>Requested ceiling ${watts(i.proposed_peak_kw)} W</p><button data-approve="${esc(i.goal_id)}">Approve</button> <button data-reject="${esc(i.goal_id)}">Reject</button>`:''}</section>`
    ).join('') : '<p class="empty">No pending decisions or planning problems.</p>';
    for (const item of $('approvals').querySelectorAll('[data-progress-warning]')) item.open = expandedProgress.has(item.dataset.progressWarning);
    if (plan) {
      const v = plan.summary;
      $('costs').innerHTML = [
          ['Import electricity', money(v.import_cost_eur)],
          ['Export income', '− ' + money(v.export_income_eur)],
          ['Additional capacity cost', money(v.capacity_cost_eur)],
          ['Predicted bill', money(v.predicted_bill_eur), 'total'],
          ['Stored energy value change', money(v.inventory_change_eur), 'asset'],
          ['Comparison including energy assets', money(v.comparison_eur), 'total']
        ].map(([a, b, cls = '']) => `<div class="money ${cls}"><span>${a}</span><span>${b}</span></div>`).join(
          '') +
        `<p class="subtle">Seven-day forecast. Stored value is an assumption, not realized savings. Peak ${watts(v.peak_kw)} W.</p>`;
    } else $('costs').innerHTML = '<p class="empty">Costs appear after independent plan validation.</p>';
    $('reasons').innerHTML = (plan?.reasons || []).map(r => `<p>${esc(powerText(r.text))}</p>`).join('') ||
      '<p>Required goals establish the charging need. Source and peak permissions remain binding.</p>';
    $('sessions').innerHTML = sessions.map((s, t) =>
      `<div class="session"><button data-session="${esc(s.id)}"><strong>${esc(s.title)} · ${time(s.start)} — ${time(s.end)}</strong><br><small>${num(s.energy_kwh)} kWh battery energy · ${esc(powerText(s.reason))}</small></button>${(() => {const next=sessions.slice(t+1).find(other=>other.resource===s.resource);return next ? `<small>Resumes ${time(next.start)}<br>Pause ${num((Date.parse(next.start)-Date.parse(s.end))/3600000,1)} h</small>` : ''})()}</div>`
    ).join('') || '<p class="empty">No charging sessions selected.</p>';
    $('evidence').innerHTML =
      `<p>${esc(state.provenance)}</p><p>${esc(graphHistory.status)}</p><p>Control response observed locally: ${num(state.control_max_seconds*1000,2)} ms maximum. This is not hardware latency.</p>${plan?`<pre>${esc(JSON.stringify({status:plan.status,stages:plan.stages,input_digest:plan.input_digest},null,2))}</pre>`:''}`;
  }


  function renderLive() {
    const o = state.observation,
      c = state.capabilities;
    const live = [
      ['Grid', o.house_kw + o.ev_power_kw - o.pv_ac_kw - o.ess_power_kw, 'W', 'Quarter-hour import ' + num(o
        .quarter_import_kwh) + ' kWh', 'grid'],
      ['Solar', o.pv_ac_kw + o.pv_dc_kw, 'W', `AC ${watts(o.pv_ac_kw)} W · DC ${watts(o.pv_dc_kw)} W`, 'solar'],
      ['House', o.house_kw, 'W', 'Household demand estimate', 'house'],
      ['ESS', o.ess_kwh / c.ess_capacity_kwh * 100, '%',
        `Automatic ${num(c.ess_automatic_soc_percent ?? c.ess_min_kwh/c.ess_capacity_kwh*100,1)}% · lower ${num(c.ess_lower_soc_percent ?? c.ess_automatic_soc_percent ?? c.ess_min_kwh/c.ess_capacity_kwh*100,1)}% · ${watts(essDisplayPower(o.ess_power_kw))} W`, 'ess'
      ],
      ['EV', o.ev_state_known === false ? null : o.ev_kwh / c.ev_capacity_kwh * 100, '%', o.ev_state_known ===
        false ? 'State unknown / charging held' : o.connected ? 'Connected' : 'Away / disconnected', 'ev'
      ]
    ];
    const measurementAge = (Date.parse(state.now) - Date.parse(o.at)) / 1000;
    const liveKnown = state.demo || o.quality === 'measured' && measurementAge >= -5 &&
      measurementAge <= state.policy.measurement_max_age_seconds;
    $('live').innerHTML = live.map(([name, value, unit, label, key]) => {
      let issues = [];
      if (!state.demo && state.live_inputs) {
        const reading = state.live_inputs.cards[key];
        value = reading?.value ?? null;
        label = reading?.label || 'Waiting for live input';
        issues = reading?.issues || [];
        const inputs = state.live_inputs.readings;
        if (key === 'solar' && inputs.pv_ac_kw && inputs.pv_dc_kw)
          label = `AC ${watts(inputs.pv_ac_kw.value)} W · DC ${watts(inputs.pv_dc_kw.value)} W`;
        if (key === 'ess' && inputs.ess_kw)
          label = `Automatic ${num(c.ess_automatic_soc_percent ?? c.ess_min_kwh/c.ess_capacity_kwh*100,1)}% · lower ${num(c.ess_lower_soc_percent ?? c.ess_automatic_soc_percent ?? c.ess_min_kwh/c.ess_capacity_kwh*100,1)}% · ${watts(essDisplayPower(inputs.ess_kw.value))} W`;
      } else if (!liveKnown) {
        value = null;
        label = 'Waiting for live input';
      }
      let compact = '';
      const readings = state.live_inputs?.readings;
      if (key === 'solar') compact = `<span title="AC solar">∿ ${measured(watts(readings ? readings.pv_ac_kw?.value : liveKnown ? o.pv_ac_kw : null), 'pv_ac_kw', 'AC solar')} W</span> · <span title="DC solar">⎓ ${measured(watts(readings ? readings.pv_dc_kw?.value : liveKnown ? o.pv_dc_kw : null), 'pv_dc_kw', 'DC solar')} W</span>`;
      if (key === 'ess') compact = `<span data-history-unavailable title="Configured minimum battery state of charge">≥ ${num(c.ess_automatic_soc_percent ?? c.ess_min_kwh/c.ess_capacity_kwh*100,1)}%</span> · <span title="ESS AC power: positive charging, negative discharging. Direct DC solar charging is separate.">${measured(watts(essDisplayPower(readings ? readings.ess_kw?.value : liveKnown ? o.ess_power_kw : null)), 'ess_kw', 'ESS AC power')} W</span>`;
      if (key === 'ev') compact = `<span title="Actual EV charging power" aria-label="Actual EV charging power: ${watts(evMeasuredPower(state))} W">⚡ ${measured(watts(evMeasuredPower(state)), 'ev_kw', 'Measured EV power')} W</span>`;
      let connected = liveKnown ? o.connected : null;
      if (!state.demo && state.live_inputs) {
        const connection = state.live_inputs.cards.ev?.label;
        connected = connection === 'Connected' ? true : connection === 'Away / disconnected' ? false : null;
      }
      const rows = dailyEnergyRows(dailyEnergy, key, state).map(row => {
        const source = {import:'grid_import_kwh',export:'grid_export_kwh',solar_ac:'pv_ac_kw',solar_dc:'pv_dc_kw',
          ess_charge:'ess_kw',ess_discharge:'ess_kw',house:'house',ev:'ev_kw'}[row.name];
        const coverage = row.partial ? ' Partial recorded coverage.' : '';
        const recorded = row.recordedAt ? ` Recorded through ${evIncidentTime(row.recordedAt, state.policy.timezone)}.` : '';
        return `<span class="energy-row" title="${esc(row.label)}: recorded today ⇢ fixed day-end estimate. ${esc(row.capture + ' ' + row.source + '. ' + row.error)}${recorded}${coverage}" aria-label="${esc(row.label)}: ${row.actual} kWh recorded, ${row.predicted} kWh fixed day-end estimate${row.partial ? ', partial coverage' : ''}"><span class="energy-symbol" aria-hidden="true">${row.symbol}</span>${measured(row.actual, source, row.label)}<span class="prediction-arrow" aria-hidden="true">⇢</span><span data-history-unavailable title="Forecast; not a measured HA entity">${row.predicted}</span><span class="energy-unit">kWh${row.partial ? ' ◐' : ''}</span></span>`;
      }).join('');
      const content = `<span class="live-label muted">${name}${key === 'ev' ? measured(connectionIcon(connected), 'connected', 'EV connection') : ''}</span><strong style="color:${colors[key]}">${measured(unit==='W'?watts(value):num(value,0), ({ess:'ess_soc',ev:'ev_soc'}[key] || key), name)} <small style="display:inline;font-size:13px">${unit}</small></strong>${compact ? `<small class="live-components">${compact}</small>` : ''}<div class="daily-energy">${rows}</div>${issues.length ? `<span class="input-warning" title="${esc(issues.map(powerText).join('; '))}" aria-label="${esc(issues.map(powerText).join('; '))}">⚠</span>` : ''}${unit==='%' && value !== null ?`<div class="meter"><i style="width:${Math.max(0,Math.min(100,value))}%;background:${colors[key]}"></i></div>`:''}`;
      const historyAction = options.native && !state.demo && sourceIds(key).length ? 'role="group"' : 'title="HA source history unavailable"';
      if (key !== 'grid') return `<article class="live-item" data-live="${key}" ${historyAction}>${content}</article>`;
      const peak = monthlyPeakWatts(state), peakText = peak === null ? '—' : String(Math.round(peak));
      const canOpen = options.native && !state.demo && !!options.entities?.monthly_peak_kw;
      const description = `${state.demo ? 'Synthetic demo: ' : ''}Current recorded monthly grid-import peak: ${peak === null ? 'unavailable' : peakText + ' W'} · 15-minute average.${options.native && !state.demo ? canOpen ? ' Open HA sensor history.' : ' HA sensor is not mapped.' : ''}`;
      const peakContent = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M3 20h18M3 17l6-7 4 4 4-10 4 13M3 4h10"/></svg><span>${peakText} W</span>`;
      const peakRow = options.native && !state.demo ?
        `<button type="button" class="grid-peak" data-entity-key="monthly_peak_kw" ${canOpen ? '' : 'disabled'} title="${esc(description)}" aria-label="${esc(description)}">${peakContent}</button>` :
        `<span class="grid-peak" title="${esc(description)}" aria-label="${esc(description)}">${peakContent}</span>`;
      const quarter = quarterMeasurement(state);
      const quarterText = quarter.measuredWatts === null ? '—' : String(Math.round(quarter.measuredWatts));
      const quarterDescription = 'Current quarter';
      const quarterIcon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 5v7h6M12 3v2M21 12h-2"/></svg>';
      const quarterContent = historyReading(`${quarterIcon}<span>${quarterText} W</span>`, sourceIds('quarter_import_kwh'),
        {native: options.native, demo: state.demo, label: quarterDescription, className: 'grid-quarter', key: 'quarter_import_kwh'});
      return `<article class="live-item"><div data-live="grid" ${historyAction}>${content}</div><div class="grid-peak-row">${peakRow}${quarterContent}</div></article>`;
    }).join('');
  }

  function openGoal(goal, kind = 'manual') {
    if (goal?.id?.startsWith('drive-') || !goal && kind === 'trip') {
      const drive = state?.trip_calendar?.trips.find(item => 'drive-' + item.id === goal?.id);
      if (options.native && options.navigate && page !== 'ev') {
        options.navigate('ev', {id:drive?.id || null});
        return;
      }
      if (page !== 'ev') showPage('ev');
      evPage.tripCalendar.open(drive || null);
      return;
    }
    const routed = state?.routes?.items.find(item => item.id === goal?.id);
    if (goal?.calendar && !routed) { showGoalDetail(goal.id); return; }
    if (!state) return;
    const form = $('goal-form');
    form.reset();
    form.elements.id.value = goal?.id || '';
    form.elements.destination.value = routed?.destination || '';
    form.elements.route_override.checked = !!routed?.override;
    dateTimePicker.setValue(form.elements.arrival, routed?.arrival || new Date(Date.parse(state.now) + 24 * 3600000).toISOString());
    dateTimePicker.setValue(form.elements.venue_departure, routed?.venue_departure || new Date(Date.parse(state.now) + 26 * 3600000).toISOString());
    form.elements.title.value = goal?.title || '';
    form.elements.kind.value = goal?.kind || kind;
    form.elements.target_soc_percent.value = goal?.target_soc_percent ?? 70;
    form.elements.distance_km.value = routed?.override?.distance_km ?? goal?.distance_km ?? 120;
    dateTimePicker.setValue(form.elements.deadline, routed?.override?.deadline || goal?.deadline || new Date(Date.parse(state.now) + 24 * 3600000).toISOString());
    dateTimePicker.setValue(form.elements.return_at, routed?.override?.return_at || goal?.return_at || null);
    form.elements.priority.value = goal?.priority ?? 50;
    $('form-title').textContent = goal ? 'Edit EV goal' : 'Add an EV goal';
    $('form-error').textContent = '';
    $('goal-power-profile').innerHTML = goal?.id ? '<p class="muted">For the currently saved requirement.</p>' + goalPowerProfileMarkup(state, goal) : '';
    toggleKind();
    $('goal-dialog').showModal();
  }

  function toggleKind() {
    const form = $('goal-form');
    const trip = form.elements.kind.value === 'trip';
    const routed = trip && (!!form.elements.destination.value.trim() ||
      state.routes?.items.some(item => item.id === form.elements.id.value));
    const overridden = routed && form.elements.route_override.checked;
    $('soc-field').hidden = trip;
    $('destination-field').hidden = !trip;
    $('arrival-field').hidden = $('venue-departure-field').hidden = !routed;
    $('override-field').hidden = !routed;
    $('distance-field').hidden = $('return-field').hidden = !trip || routed && !overridden;
    form.elements.deadline.closest('label').hidden = routed && !overridden;
    form.elements.arrival.required = form.elements.venue_departure.required = routed;
    form.elements.deadline.required = !routed || overridden
  }

  function detail(title, body) {
    $('detail-body').innerHTML = `<h2>${esc(title)}</h2>${body}`;
    $('detail-dialog').showModal()
  }

  function showGoalDetail(id) {
    if (id.startsWith('drive-')) {
      const goal = state.goals.find(item => item.id === id);
      if (goal) openGoal(goal);
      return;
    }
    const routed = state.routes?.items.find(item => item.id === id);
    if (routed) { openGoal(state.goals.find(item => item.id === id) || {id, title: routed.title, kind: 'trip', priority: routed.priority}); return; }
    const goal = state.goals.find(goal => goal.id === id) || state.schedule_goals.find(goal => goal.id === id);
    if (!goal) return;
    detail(goal.title,
      `<p>Deadline ${time(goal.deadline)}</p><p>${goal.kind === 'trip' ? `Total journey ${num(goal.distance_km, 0)} km · ${num(journeyEnergyKwh(goal, state.policy))} kWh driving, arrival reserve ${state.policy.arrival_reserve_km} km. ${goal.return_at ? 'Expected return ' + time(goal.return_at) : 'Return unknown; unavailable until reconnection.'}` : 'Timed state-of-charge requirement. No journey or withdrawal is assumed.'}</p>${goal.calendar ? `<p>Calendar: ${esc(goal.calendar.source)}. Provisional 50 km total / four hours from event start.<br>${esc(goal.calendar.location)}</p>` : ''}<p>Priority ${goal.priority}. ${goal.approval_state === 'granted' ? 'Approved task ceiling ' + watts(goal.approved_peak_kw) + ' W' : 'Normal automatic peak policy applies.'}</p>${goalPowerProfileMarkup(state, goal)}`);
  }

  async function showFaultHistory() {
    const incidents = await api('ev-incidents');
    detail('EV fault history', incidents.map(item => `<p><button data-incident="${esc(item.id)}">${evIncidentTime(item.detected_at,state.policy.timezone)} · ${esc(item.status)}</button> ${esc(item.reason)}</p>`).join('') || '<p>No recorded EV incidents.</p>');
  }

  async function showIncident(id) {
    incidentReport = await api(`ev-incidents/${encodeURIComponent(id)}`);
    const item = incidentReport.incident;
    detail('EV delivery incident', `<p>Detected ${evIncidentTime(item.detected_at,state.policy.timezone)} · Began ${evIncidentTime(item.started_at,state.policy.timezone)}</p><p>${esc(item.status)} · ${esc(item.reason)}</p><p>Reboot attempts ${item.reboot_attempts}/1 · Phone alert: ${esc(notificationText(item.notification))}</p><p>${esc(incidentReport.note)}</p><button data-download-incident="true">Download full incident JSON</button><p>${incidentReport.events.length} recorded events${incidentReport.truncated ? ' (report limit reached)' : ''}; preview shows the latest 100.</p><pre class="incident-trace">${esc(JSON.stringify(incidentReport.events.slice(-100),null,2))}</pre>`);
  }

  function showSessionDetail(id) {
    const session = state.accepted?.sessions.find(session => session.id === id);
    if (!session) return;
    detail(session.title,
      `<p>${time(session.start)} — ${time(session.end)}</p><p>${num(session.energy_kwh)} kWh ${session.resource === 'ess' && session.title === 'ESS supplying loads' ? 'from' : 'to'} battery</p>${session.resource === 'ev' ? sessionContributionMarkup(session, time) : `<p>${esc(powerText(session.reason))}</p><p>Source-specific reservations preserve required EV and household peak support.</p>`}${plannedPowerProfileMarkup(state, session)}`);
  }
  async function refresh(force = false) {
    if (loading) return;
    loading = true;
    try {
      const nextState = await statePoller.poll(force);
      if (!nextState || lifecycle.signal.aborted) return;
        // A read begun before a successful switch save cannot undo its acknowledgement.
        if (nextState.revision < state?.ev_control?.revision) nextState.ev_control = state.ev_control;
      planningActivity.update(nextState);
      connectionError = null;
      renderConnectionError();
      // Keep click targets and their backing records on the same displayed revision.
      if (!viewLocked()) {
        backendState = nextState;
        state = options.liveState ? options.liveState(backendState) : backendState;
        render();
        refreshEnergy();
      }
    } catch (error) {
      if (lifecycle.signal.aborted) return;
      if (connectionError?.message !== error.message)
        connectionError = {message: error.message, at: new Date().toISOString()};
      renderConnectionError();
      $('connection').textContent = 'Connection unavailable · retrying';
    } finally {
      loading = false
    }
  }

  async function refreshEnergy() {
    const energyDate = new Intl.DateTimeFormat('en-CA', {timeZone: state.policy.timezone,
      year: 'numeric', month: '2-digit', day: '2-digit'}).format(new Date(state.now));
    const key = `${state.demo}/${state.policy.timezone}/${energyDate}`;
    if (energyLoading || !['overview', 'planning'].includes(page) ||
        (Date.now() - energyRequestedAt <= 30000 && energyDay === key)) return;
    energyRequestedAt = Date.now();
    energyDay = key;
    energyLoading = true;
    try {
      const result = await api('daily-energy');
      if (!lifecycle.signal.aborted) dailyEnergy = result;
    } catch {
      // Retain the last dated subtotal; its tooltip states how far it was recorded.
    } finally {
      energyLoading = false;
      if (!lifecycle.signal.aborted && !viewLocked()) renderLive();
    }
  }
  root.addEventListener('pointerdown', () => {
    pointerHeld = true;
    pointerUntil = Date.now() + 350
  }, {
    signal: lifecycle.signal
  });
  const documentRoot = root.ownerDocument || root;
  root.addEventListener('click', event => {
    if (event.target.closest('button,input,select,a') && hasTextSelection(root)) clearTextSelection(root);
  }, {capture: true, signal: lifecycle.signal});
  documentRoot.addEventListener('pointerdown', event => {
    const target = event.composedPath()[0];
    if (hasTextSelection(root) && (!root.contains(target) || target.closest('button,input,select,a')))
      clearTextSelection(root);
  }, {signal: lifecycle.signal});
  for (const event of ['pointerup', 'pointercancel']) documentRoot.addEventListener(event, () => {
    pointerHeld = false;
    setTimeout(() => {
      if (!lifecycle.signal.aborted) renderConnectionError();
    }, 350);
  }, {signal: lifecycle.signal});

  function showPage(name) {
    graphCursor.cancelNavigation();
    pointerHeld = false;
    if (options.native && options.navigate) {
      options.navigate(name);
      return;
    }
    pointerUntil = 0;
    page = name;
    if (!options.native) history.replaceState(null, '', `#${name}`);
    render();
    if (name === 'settings') settingsPage.show();
  }
  for (const name of ['overview', 'planning', 'ev', 'profiles', 'settings', 'diagnostics']) $(name === 'diagnostics' ? 'diagnostics-tab' : name).onclick = () => showPage(name);
  $('back').onclick = () => {
    graphCursor.cancelNavigation();
    pointerHeld = false;
    pointerUntil = 0;
    if (selectedRange) { const span = selectedRange[1] - selectedRange[0]; selectedRange = selectedRange.map(at => at - span); }
    else offset -= 6;
    $('history-date').value = '';
    render()
  };
  $('forward').onclick = () => {
    graphCursor.cancelNavigation();
    pointerHeld = false;
    pointerUntil = 0;
    if (selectedRange) { const span = selectedRange[1] - selectedRange[0]; selectedRange = selectedRange.map(at => at + span); }
    else offset += 6;
    $('history-date').value = '';
    render()
  };
  $('now').onclick = () => {
    graphCursor.cancelNavigation();
    pointerHeld = false;
    pointerUntil = 0;
    offset = 0;
    selectedRange = null;
    $('history-date').value = '';
    render()
  };
  $('history-date').onchange = () => {
    graphCursor.cancelNavigation();
    pointerHeld = false;
    pointerUntil = 0;
    if (!$('history-date').value) return;
    try {
      const [start] = historyDayRange($('history-date').value, state.policy.timezone);
      selectedRange = [start, start + 6 * 3600000];
      render();
    } catch (error) {
      $('graph-history-status').textContent = error.message;
    }
  };
  root.addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button) return;
    try {
      if (button.dataset.routeRefresh) await api('journeys/refresh', 'POST', {});
      if (button.dataset.routeEdit) showGoalDetail(button.dataset.routeEdit);
      if (button.dataset.routeReset) await api(`journeys/${encodeURIComponent(button.dataset.routeReset)}/reset`, 'POST', {});
      if (button.dataset.routeDelete) await api(`journeys/${encodeURIComponent(button.dataset.routeDelete)}`, 'DELETE', {});
      if (button.dataset.routeRefresh || button.dataset.routeReset || button.dataset.routeDelete) await refresh(true);
    } catch (error) { $('ev-panel').querySelector('.ev-message').textContent = error.message; }
  }, {signal: lifecycle.signal});
  $('new-goal').onclick = () => openGoal();
  $('close-dialog').onclick = $('cancel-dialog').onclick = () => $('goal-dialog').close();
  $('close-detail').onclick = () => $('detail-dialog').close();
  $('goal-form').elements.kind.onchange = () => {
    const form = $('goal-form');
    if (form.elements.kind.value === 'trip' && !form.elements.id.value) {
      $('goal-dialog').close(); openGoal(null, 'trip');
    } else toggleKind();
  };
  $('goal-form').elements.destination.oninput = toggleKind;
  $('goal-form').elements.route_override.onchange = toggleKind;
  $('goal-form').onsubmit = async event => {
    event.preventDefault();
    const f = event.target.elements;
    try {
      if (f.kind.value === 'trip' && (f.destination.value.trim() || state.routes?.items.some(item => item.id === f.id.value))) {
        const body = {title: f.title.value, destination: f.destination.value.trim(),
          arrival: dateTimePicker.instant(f.arrival), venue_departure: dateTimePicker.instant(f.venue_departure),
          priority: Number(f.priority.value)};
        if (f.route_override.checked) body.override = {deadline: dateTimePicker.instant(f.deadline),
          return_at: dateTimePicker.instant(f.return_at), distance_km: Number(f.distance_km.value)};
        await api(f.id.value ? `journeys/${encodeURIComponent(f.id.value)}` : 'journeys', 'POST', body);
        $('goal-dialog').close();
        await refresh(true);
        return;
      }
      const body = {
        title: f.title.value,
        kind: f.kind.value,
        target_soc_percent: Number(f.target_soc_percent.value),
        deadline: dateTimePicker.instant(f.deadline),
        priority: Number(f.priority.value)
      };
      if (f.id.value) body.id = f.id.value;
      if (body.kind === 'trip') {
        body.distance_km = Number(f.distance_km.value);
        body.return_at = dateTimePicker.instant(f.return_at)
      }
      await api('goals', 'POST', body);
      $('goal-dialog').close();
      pointerUntil = 0;
      await refresh(true)
    } catch (error) {
      $('form-error').textContent = error.message
    }
  };
  $('hardware-toggle').onchange = async event => {
    hardwareIntent = event.target.checked;
    hardwareChanging = true;
    hardwareError = null;
    render();
    try {
      await api('control', 'POST', {
        enabled: hardwareIntent
      });
    } catch (error) {
      hardwareError = error.message;
    } finally {
      hardwareChanging = false;
      await refresh(true);
    }
  };
  $('refresh').onclick = async () => {
    try {
      await planningActivity.recalculate();
      pointerUntil = 0;
      await refresh(true)
    } catch (error) {
      $('status').textContent = error.message
    }
  };
  root.addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button || !state) return;
    try {
      if (button.dataset.faultHistory) await showFaultHistory();
      if (button.dataset.incident) await showIncident(button.dataset.incident);
      if (button.dataset.ackIncident) {
        await api(`ev-incidents/${encodeURIComponent(button.dataset.ackIncident)}/acknowledge`, 'POST', {});
        pointerUntil = 0;
        await refresh(true);
      }
      if (button.dataset.downloadIncident && incidentReport) {
        const url = URL.createObjectURL(new Blob([JSON.stringify(incidentReport,null,2)], {type:'application/json'}));
        const link = document.createElement('a');
        link.href = url; link.download = `ev-incident-${incidentReport.incident.id}.json`; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
      if (button.dataset.edit) openGoal(state.goals.find(g => g.id === button.dataset.edit));
      if (button.dataset.delete) {
        await api(`goals/${encodeURIComponent(button.dataset.delete)}`, 'DELETE', {});
        pointerUntil = 0;
        await refresh(true)
      }
      if (button.dataset.detail) {
        showGoalDetail(button.dataset.detail);
      }
      if (button.dataset.session) {
        showSessionDetail(button.dataset.session);
      }
      if (button.dataset.approve || button.dataset.reject) {
        const id = button.dataset.approve || button.dataset.reject;
        const issue = state.issues.find(i => i.goal_id === id);
        await api(`goals/${encodeURIComponent(id)}/approval`, 'POST', {
          state: button.dataset.approve ? 'granted' : 'rejected',
          peak_kw: issue.proposed_peak_kw,
          revision: issue.revision
        });
        pointerUntil = 0;
        await refresh(true)
      }
    } catch (error) {
      $('status').textContent = error.message
    }
  }, {
    signal: lifecycle.signal
  });
  $('history').onclick = async () => {
    try {
      const rows = await api('decisions');
      $('history-list').innerHTML = rows.map(r =>
        `<p><button data-decision="${esc(r.id)}">${time(r.at)} · ${esc(r.disposition)}${r.status ? ' · ' + esc(r.status) : ''}</button> ${r.reason ? esc(r.reason) : money(r.summary.comparison_eur) + ' comparison'}${r.seconds !== null && r.seconds !== undefined ? ' · ' + num(r.seconds,1) + ' s' : ''}</p>`
      ).join('')
    } catch (error) {
      $('status').textContent = error.message
    }
  };
  const openDecision = async event => {
    const b = event.target.closest('[data-decision]');
    if (b) {
      try {
        const id = encodeURIComponent(b.dataset.decision);
        const d = await api(`decisions/${id}`);
        detail(d.disposition.startsWith('rejected') ? 'Rejected planning attempt' : 'Persisted decision',
          `<p>${esc(d.disposition)} · ${esc(d.snapshot.provenance)}</p><pre>${esc(JSON.stringify({status:d.result.status,valid:d.result.valid,reason:d.result.reason,publication_errors:d.result.publication_errors,seconds:d.result.seconds,stages:d.result.stages,summary:d.result.summary,reasons:d.result.reasons,digest:d.digest},null,2))}</pre>`);
        const download = document.createElement('a');
        // Download server JSON directly so floating-point formatting and checksums survive.
        download.href = options.decisionDownloadUrl ? options.decisionDownloadUrl(id) : `./api/decisions/${id}?download=1`;
        download.download = 'energymanager-decision.json';
        download.textContent = 'Download full decision JSON (inputs and results)';
        $('detail-body').prepend(download);
      } catch (error) {
        detail('Decision unavailable', `<p class="error">${esc(error.message)}</p>`);
      }
    }
  };
  $('history-list').onclick = openDecision;
  $('approvals').addEventListener('click', openDecision, {signal: lifecycle.signal});
  if (!options.native) page = ['#planning', '#ev', '#profiles', '#settings', '#diagnostics'].includes(location.hash) ? location.hash.slice(1) : 'overview';
  await refresh(true);
  if (page === 'settings') await settingsPage.show();
  const timer = setInterval(refresh, 2000);
  return {
    updateLive() {
      if (!backendState || viewLocked()) return;
      const oldPeak = monthlyPeakWatts(state);
      state = options.liveState ? options.liveState(backendState) : backendState;
      if (page === 'overview' || page === 'planning') renderLive();
      else if (page === 'ev') evPage.updateStatus(state);
      if (page === 'overview' && monthlyPeakWatts(state) !== oldPeak) renderCharts();
    },
    dispose() {
      lifecycle.abort();
      graphHistory.dispose();
      planningActivity.dispose();
      evPage.dispose();
      clearInterval(timer);
      for (const dialog of root.querySelectorAll('dialog[open]')) dialog.close();
    }
  };

}
