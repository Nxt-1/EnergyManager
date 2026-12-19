import {localStamp} from './date-time.js';
import {DiagnosticsPage, diagnosticsAttention} from './diagnostics.js';
import {ApplianceProfilesPage} from './appliance-profiles.js';
import {
  SettingsPage
} from './settings.js';
import {
  powerText,
  userMessage,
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
import {GraphHistory, observedPoints, recordedSources, stepPoints} from './graph-history.js';
import {GraphCursor, plotInsets, clipSeries} from './graph-cursor.js';
import {graphDisplay, requestError, StatePoller} from './dashboard-client.js';
import {hasTextSelection, clearTextSelection} from './text-selection.js';
import {PlanningActivity} from './planning-activity.js';
import {evMeasuredPower, progressWarningMarkup} from './ev-status.js';
import {historySources, historyReading} from './ha-history.js';
import {peakDisplay, quarterMeasurement, quarterBands} from './peak-display.js';
import {essSegments, essLane, essDetail} from './ess-timeline.js';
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
  let state, backendState, graphState, page = options.page || 'overview',
    offset = 0,
    loading = false,
    pointerHeld = false,
    pointerUntil = 0,
    hardwareChanging = false,
    hardwareIntent = false,
    hardwareError = null;
  const energy = options.cache?.energy ?? {};
  const graphModels = {};
  let incidentReport = null;
  let pendingTrip = options.openTrip;
  let selectedRange = null;
  let connectionError = null;
  const statePoller = new StatePoller(api, options.cache);
  const planningActivity = new PlanningActivity($('planning-activity'), $('refresh'),
    () => api('replan', 'POST', {}), () => viewLocked());
  let batterySegments = [];
  const graphHistory = new GraphHistory(api, () => {
    if (state && !viewLocked() && ['overview', 'planning'].includes(page)) renderTimeRange(false);
  }, options.cache?.history);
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
    } finally {
      if (method !== 'GET') statePoller.invalidate();
    }
  }
  const sourceIds = key => historySources(key, options.entities, options.historySources);
  const measured = (content, key, label, className = 'history-reading') => historyReading(content, sourceIds(key),
    {native: options.native, demo: state.demo, label, className});
  const profilesPage = new ApplianceProfilesPage($('profiles-panel'), api, lifecycle.signal, {native: options.native});
  const settingsPage = new SettingsPage($('settings-panel'), api, lifecycle.signal);
  const dateTimePicker = new DateTimePicker(() => state.policy.timezone, () => state.now, root);
  const diagnosticsPage = new DiagnosticsPage($('diagnostics-panel'), api, lifecycle.signal, dateTimePicker, options.downloadUrl);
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
    entities: options.native ? options.entities : null
  });
  dateTimePicker.bind($('goal-form').elements.deadline, 'Deadline', true);
  const graphCursor = new GraphCursor(root, at => new Date(at).toLocaleString('en-GB', {
    timeZone: state.policy.timezone, day: '2-digit', month: 'short',
    hour: '2-digit', minute: '2-digit', second: '2-digit'
  }), colors, lifecycle.signal, {
    enabled: () => page === 'overview',
    changed: (nextRange, finished) => {
      selectedRange = nextRange;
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
    if (page === 'planning') {
      const plan = graphState.accepted;
      return plan ? [Date.parse(plan.intervals[0].start), Date.parse(plan.intervals.at(-1).end)] :
        [now, now + 168 * 3600000];
    }
    if (selectedRange) return selectedRange;
    return [now - 2 * 3600000 + offset * 3600000, now + 4 * 3600000 + offset * 3600000];
  }

  function visibleSessions(plan) {
    return (plan?.sessions || []).filter(session => session.resource === 'ev');
  }

  function points(series, soc = false) {
    const {capabilities, accepted: plan} = graphState;
    const planned = [];
    if (plan) {
      const flows = plan.flows;
      for (const [index, interval] of plan.intervals.entries()) {
        let value;
        if (soc) {
          const evKnown = interval.ev_state_known !== false;
          value = series === 'ev' ?
            (evKnown ? flows.ev_energy[index] / capabilities.ev_capacity_kwh * 100 : null) :
            flows.ess_energy[index] / capabilities
            .ess_capacity_kwh * 100;
        } else {
          const powers = {
            grid: flows.import_kw[index] - flows.export_kw[index],
            ess: flows.ess_kw[index],
            solar: interval.pv_ac_kw + interval.pv_dc_kw,
            house: interval.house_kw,
            ev: flows.ev_kw[index]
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
          flows.ess_energy.at(-1) / capabilities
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
    const peakState = !soc && page === 'overview' ? peakDisplay(graphState) : null;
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
    const svgHeight = soc ? height : height + 20;
    const chartLabel = soc ? 'Battery state of charge chart' : 'Power viewer, power in watts over time';
    let svg =
      `<svg viewBox="0 0 ${width} ${svgHeight}" role="img" aria-label="${chartLabel}, ${esc(time(start))} to ${esc(time(end))}">`;
    if (!soc) {
      svg += `<g class="axis-title" text-anchor="middle">
        <text x="${(left + width - right) / 2}" y="${svgHeight - 8}">Time</text>
        <text transform="rotate(-90)" x="${-(top + height - bottom) / 2}" y="14">Power · W</text>
      </g>`;
    }
    if (peakState) {
      for (const band of quarterBands(start, end, Date.parse(state.now), state.policy.timezone))
        svg += `<rect class="quarter-band${band.alternate ? ' quarter-alternate' : ''}${band.active ? ' quarter-active' : ''}" x="${x(band.start)}" y="${top}" width="${x(band.end)-x(band.start)}" height="${height-top-bottom}"/>`;
    }
    const tickX = left - (soc ? 9 : 5);
    for (let tick = 0; tick <= 4; tick++) {
      const value = low + (high - low) * tick / 4,
        pos = y(value);
      svg +=
        `<line class="grid" x1="${left}" x2="${width-right}" y1="${pos}" y2="${pos}"/><text class="axis" x="${tickX}" y="${pos+4}" text-anchor="end">${num(value, 0)}</text>`;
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
    if (!soc) {
      const warning = $('peak-forecast-warning');
      warning.hidden = !peakState?.reason;
      warning.title = peakState?.reason || '';
    }
    if (peakState) {
      const quarter = peakState.quarter;
      if (quarter.projectedWatts !== null && quarter.end >= start && quarter.end <= end)
        svg += `<circle class="quarter-projection" cx="${x(quarter.end)}" cy="${y(quarter.projectedWatts)}" r="4.5" stroke="${colors.grid}" stroke-width="2" fill="var(--surface)"><title>Projected quarter: ${Math.round(quarter.projectedWatts)} W</title></circle>`;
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
    const text = connectionError ? `${evIncidentTime(connectionError.at, state?.policy.timezone)} · ${connectionError.message} Retrying automatically.` : '';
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
    const text = [$('connection-error-message').textContent, connectionError?.details].filter(Boolean).join('\n');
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
      $('copy-connection-error').textContent = 'Text selected. Copy to continue.';
    }
  };

  function renderCharts() {
    $('power').innerHTML = chart();
    $('soc').innerHTML = chart(true);
    graphCursor.update(graphModels);
    $('graph-history-status').hidden = !graphHistory.error;
    $('graph-history-status').textContent = graphHistory.error ? 'Couldn’t load older readings' : '';
    $('graph-history-status').title = graphHistory.error || '';
  }

  function renderTimeRange(loadHistory = true) {
    const [start, end] = range(), plan = graphState.accepted;
    const minutes = Math.round((end-start)/60000);
    const spanLabel = minutes % 60 ? `${minutes} minutes` : `${minutes/60} ${minutes === 60 ? 'hour' : 'hours'}`;
    $('back').setAttribute('aria-label', `Previous ${spanLabel}`);
    $('forward').setAttribute('aria-label', `Next ${spanLabel}`);
    $('period').textContent = `${time(start)} — ${time(end)}`;
    $('period').title = plan ? `${plan.summary.intervals} intervals · ${num(plan.seconds,1)} s calculation` : '';
    if (loadHistory) graphHistory.load(start, end, Date.parse(state.now), `${state.demo}/${state.policy.timezone}`);
    renderCharts();
    const sessions = visibleSessions(plan);
    const ev = sessions.filter(session => Date.parse(session.end) > start && Date.parse(session.start) < end)
      .map(session => {
        const left = Math.max(start, Date.parse(session.start)), right = Math.min(end, Date.parse(session.end));
        return `<button class="timeline-run" data-session="${esc(session.id)}"
          style="background:${colors.ev};left:${(left-start)/(end-start)*100}%;width:${(right-left)/(end-start)*100}%"
          title="${esc(session.title)} / ${esc(time(session.start))}" aria-label="EV session ${esc(time(session.start))}"></button>`;
      }).join('');
    const focus = root.activeElement || document.activeElement;
    const focusedSegment = batterySegments[focus?.dataset?.ess];
    batterySegments = essSegments(graphState, graphHistory.data?.ess_history, start, end);
    $('timeline').innerHTML =
      `<div class="timeline-lane"><small>EV</small><div class="timeline-track">${ev}</div></div>
      ${essLane(batterySegments, state.policy.timezone, time)}`;
    if (focusedSegment) {
      const midpoint = (focusedSegment.start + focusedSegment.end) / 2;
      const index = batterySegments.findIndex(item => item.start <= midpoint && midpoint < item.end);
      $('timeline').querySelector(`[data-ess="${index}"]`)?.focus({preventScroll: true});
    }
  }

  function renderHardware() {
    const hardware = state.hardware_control;
    $('hardware-toggle').checked = hardwareChanging ? hardwareIntent : !!hardware?.requested;
    $('hardware-toggle').disabled = hardwareChanging || (!hardware?.requested && !hardware?.can_enable);
    const reason = hardwareError || hardware?.reason;
    $('hardware-status').textContent = hardwareChanging ? 'Applying…' : reason ||
      (hardware?.requested && !hardware.enabled ? 'Hardware control requested, waiting for activation.' : '');
    $('hardware-toggle').title = $('hardware-status').textContent || (hardware?.enabled ? 'On' : 'Off');
  }

  function renderAttention() {
    const issues = state.display_issues ?? state.issues;
    // The failed attempt and its download already appear with the current schedule.
    const displayIssues = issues.filter(issue => issue.kind !== 'planning');
    const error = state.error && state.error !== state.planning_failure?.reason &&
      !issues.some(issue => issue.kind === 'planning' && issue.reason === state.error);
    $('approval-card').hidden = !displayIssues.length && !error;
    const goalTitle = id => state.goals.find(g => g.id === id)?.title ||
      state.accepted?.goals.find(g => g.id === id)?.title || 'EV goal';
    const choiceText = issue => {
      let text = issue.text;
      for (const at of [issue.expiry, issue.option?.deadline]) {
        if (at) text = text.replaceAll(at, localStamp(at, state.policy.timezone));
      }
      return text;
    };
    const expandedProgress = new Set([...$('approvals').querySelectorAll('[data-progress-warning][open]')].map(item => item.dataset.progressWarning));
    const message = error ? `<p class="error">${esc(userMessage(state.error))}</p>` : '';
    $('approvals').innerHTML = message + displayIssues.map(i => ['collective','conflict'].includes(i.kind) ?
      `<section class="issue"><strong>${esc(i.title)}</strong><p>${esc(choiceText(i))}</p>${i.state==='pending'?`<button data-approve="${esc(i.goal_id)}">${i.kind==='conflict'?'Accept new deadline':'Allow higher peak'}</button>${i.kind==='collective'?` <button data-reject="${esc(i.goal_id)}">Refuse</button>`:''}`:esc(i.state)}</section>` : i.kind === 'ev_progress' ?
      progressWarningMarkup(i, state, options) :
      `<section class="issue"><strong>${esc(i.title||goalTitle(i.goal_id))}</strong><p>${esc(powerText(i.text))}</p><p>${i.kind==='ess_peak'?'Specific forecast peak':i.shortfall_kwh===null?'Waiting for updated EV SoC':num(i.shortfall_kwh)+' kWh short'}${i.state && i.state !== 'reconciliation_required' ? ' · ' + esc(i.state.replaceAll('_', ' ')) : ''}</p>${i.notification ? `<p>${esc(notificationStatus(i.notification))}</p>` : ''}${i.proposed_peak_kw && i.state === 'pending'?`<p>Requested ceiling ${watts(i.proposed_peak_kw)} W</p><button data-approve="${esc(i.goal_id)}">Approve</button> <button data-reject="${esc(i.goal_id)}">Reject</button>`:''}</section>`
    ).join('');
    for (const item of $('approvals').querySelectorAll('[data-progress-warning]')) item.open = expandedProgress.has(item.dataset.progressWarning);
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
    $('charger-status').title = chargerMessage ? `EV · ${userMessage(chargerMessage)}` : '';
    $('charger-status').querySelector('span').textContent = $('charger-status').title;
    const faultText = evFaultText(fault, state.policy.timezone);
    $('ev-fault-banner').hidden = !faultText;
    $('ev-fault-banner').innerHTML = faultText ? `<strong>${['pending','rebooting','verifying'].includes(fault.status) ? 'EV recovery in progress' : 'EV charging needs attention'}</strong><button data-incident="${esc(fault.id)}">Incident details & logs</button>${fault.status === 'unresolved' ? ` <button data-ack-incident="${esc(fault.id)}">Acknowledge after checking</button>` : ''}` : '';
    $('new-goal').disabled = false;
    $('app-version').textContent = ` ${state.version}`;
    if (!options.native) document.title = `EnergyManager · ${state.version}`;
    $('dashboard').hidden = ['settings', 'ev', 'profiles', 'diagnostics'].includes(page);
    $('diagnostics-panel').hidden = page !== 'diagnostics';
    const attention = diagnosticsAttention(state);
    $('diagnostics-tab').dataset.attention = attention;
    options.setDiagnosticsAttention?.(attention);
    diagnosticsPage.setVisible(page === 'diagnostics', state);
    if (page === 'diagnostics') renderAttention();
    $('profiles-panel').hidden = page !== 'profiles';
    profilesPage.timezone = state.policy.timezone;
    profilesPage.setVisible(page === 'profiles');
    $('ev-panel').hidden = page !== 'ev';
    $('settings-panel').hidden = page !== 'settings';
    $('native-setup').hidden = !!options.native || page !== 'settings';
    for (const name of ['overview', 'planning', 'ev', 'profiles', 'settings', 'diagnostics']) {
      $(name === 'diagnostics' ? 'diagnostics-tab' : name).setAttribute('aria-selected', String(page === name));
    }
    $('connection').textContent = state.provenance.startsWith('SYNTHETIC') ? 'SYNTHETIC · Connected' : 'Connected';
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
      return;
    }
    const o = state.observation,
      c = state.capabilities,
      plan = state.accepted;
    $('power-title').textContent = page === 'planning' ? '7 days · Power viewer' : 'Power viewer';
    $('navigation').hidden = page === 'planning';
    renderLive();
    renderTimeRange();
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
        <p>${goal.stock_kwh !== undefined && goal.stock_kwh !== null ? num(goal.stock_kwh / c.ev_capacity_kwh * 100, 1) + '% planned · ' : ''}${goal.shortfall_kwh === null ? 'Goal result unavailable' : goal.shortfall_kwh > .001 ? num(goal.shortfall_kwh) + ' kWh shortfall' : 'One shared battery trajectory'}</p>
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
      '<p class="empty">No goals due in the next 24 hours.</p>' : '<p class="empty">Add a drive or timed SoC goal.</p>');
    $('cost-card').hidden = page !== 'planning';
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
      const rows = dailyEnergyRows(energy.data, key, state).map(row => {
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
    if (!state || goal && goal.kind !== 'manual') return;
    const form = $('goal-form');
    form.reset();
    form.elements.id.value = goal?.id || '';
    form.elements.title.value = goal?.title || '';
    form.elements.target_soc_percent.value = goal?.target_soc_percent ?? 70;
    dateTimePicker.setValue(form.elements.deadline, goal?.deadline || new Date(Date.parse(state.now) + 24 * 3600000).toISOString());
    form.elements.priority.value = goal?.priority ?? 50;
    $('form-title').textContent = goal ? 'Edit SoC goal' : 'Add a SoC goal';
    $('form-error').textContent = '';
    $('goal-power-profile').innerHTML = goal?.id ? '<p class="muted">For the currently saved requirement.</p>' + goalPowerProfileMarkup(state, goal) : '';
    $('goal-dialog').showModal();
  }

  function detail(title, body) {
    showDetailMarkup(`<h2>${esc(title)}</h2>${body}`);
  }

  function showDetailMarkup(markup) {
    $('detail-body').innerHTML = markup;
    $('detail-dialog').showModal();
  }

  function showGoalDetail(id) {
    if (id.startsWith('drive-')) {
      const goal = state.goals.find(item => item.id === id);
      if (goal) openGoal(goal);
      return;
    }
    const goal = state.goals.find(goal => goal.id === id) || state.schedule_goals.find(goal => goal.id === id);
    if (!goal) return;
    detail(goal.title,
      `<p>Deadline ${time(goal.deadline)}</p><p>${goal.kind === 'trip' ? `Total journey ${num(goal.distance_km, 0)} km · ${num(journeyEnergyKwh(goal, state.policy))} kWh driving, arrival reserve ${state.policy.arrival_reserve_km} km. ${goal.return_at ? 'Expected return ' + time(goal.return_at) : 'Return unknown; unavailable until reconnection.'}` : 'Timed state-of-charge requirement. No journey or withdrawal is assumed.'}</p><p>Peak use requires current collective authority.</p>${goalPowerProfileMarkup(state, goal)}`);
  }

  async function showFaultHistory() {
    const incidents = await api('ev-incidents');
    detail('EV fault history', incidents.map(item => `<p><button data-incident="${esc(item.id)}">${evIncidentTime(item.detected_at,state.policy.timezone)} · ${esc(item.status.replaceAll('_', ' '))}</button> ${esc(item.reason)}</p>`).join('') || '<p>No recorded EV incidents.</p>');
  }

  async function showIncident(id) {
    incidentReport = await api(`ev-incidents/${encodeURIComponent(id)}`);
    const item = incidentReport.incident;
    detail('EV delivery incident', `<p>Detected ${evIncidentTime(item.detected_at,state.policy.timezone)} · Began ${evIncidentTime(item.started_at,state.policy.timezone)}</p><p>${esc(item.status)} · ${esc(item.reason)}</p><p>Reboot attempts ${item.reboot_attempts}/1 · Phone alert: ${esc(notificationText(item.notification))}</p><p>${esc(incidentReport.note)}</p><button data-download-incident="true">Download full incident JSON</button><p>${incidentReport.events.length} recorded events${incidentReport.truncated ? ' (report limit reached)' : ''}; preview shows the latest 100.</p><pre class="incident-trace">${esc(JSON.stringify(incidentReport.events.slice(-100),null,2))}</pre>`);
  }

  function showSessionDetail(id, source = state) {
    const session = visibleSessions(source.accepted).find(session => session.id === id);
    if (!session) return;
    detail(session.title,
      `<p>${time(session.start)} – ${time(session.end)}</p><p>${num(session.energy_kwh)} kWh to battery</p>
      ${sessionContributionMarkup(session, time)}${plannedPowerProfileMarkup(source, session)}`);
  }
  function applyLiveState() {
    state = options.liveState ? options.liveState(backendState) : backendState;
    graphState = graphDisplay(state, graphState);
  }
  function display(next) {
    backendState = next;
    applyLiveState();
    if (options.cache) options.cache.graph = graphState;
    render();
    refreshEnergy();
  }
  async function refresh(force = false) {
    if (loading && !force) return;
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
      if (!viewLocked()) display(nextState);
    } catch (error) {
      if (lifecycle.signal.aborted) return;
      if (connectionError?.message !== error.message)
        connectionError = {message: error.message, details: error.details, at: new Date().toISOString()};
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
    if (!['overview', 'planning'].includes(page) ||
        (energy.key === key && Date.now() - energy.requested <= 30000)) return;
    energy.requested = Date.now();
    energy.key = key;
    try {
      const result = await api('daily-energy');
      if (energy.key === key) energy.data = result;
    } catch {
      // Retain the last dated subtotal; its tooltip states how far it was recorded.
    } finally {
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
  const icon = $('plan-icon'), tooltip = $('plan-info');
  icon.onpointerenter = event => {
    if (event.pointerType === 'mouse') tooltip.hidden = false;
  };
  icon.onpointerleave = event => {
    if (event.pointerType === 'mouse') tooltip.hidden = true;
  };
  icon.onfocus = () => {
    if (icon.matches(':focus-visible')) tooltip.hidden = false;
  };
  icon.onblur = () => { tooltip.hidden = true; };
  icon.onclick = event => {
    tooltip.hidden = event.pointerType === 'touch' ? !tooltip.hidden : false;
  };
  documentRoot.addEventListener('keydown', event => {
    if (event.key === 'Escape') tooltip.hidden = true;
  }, {signal: lifecycle.signal});
  root.addEventListener('click', event => {
    if (event.target.closest('button,input,select,a') && hasTextSelection(root)) clearTextSelection(root);
  }, {capture: true, signal: lifecycle.signal});
  documentRoot.addEventListener('pointerdown', event => {
    const target = event.composedPath()[0];
    if (!icon.contains(target)) tooltip.hidden = true;
    if (hasTextSelection(root) && (!root.contains(target) || target.closest('button,input,select,a')))
      clearTextSelection(root);
  }, {signal: lifecycle.signal});
  for (const event of ['pointerup', 'pointercancel']) documentRoot.addEventListener(event, () => {
    pointerHeld = false;
    setTimeout(() => {
      if (!lifecycle.signal.aborted) renderConnectionError();
    }, 350);
  }, {signal: lifecycle.signal});

  function bannerTitle() {
    $('page-title').textContent = {overview: 'Overview', planning: 'Planning', ev: 'EV',
      profiles: 'Appliances', diagnostics: 'Diagnostics', settings: 'Settings'}[page];
    tooltip.hidden = true;
  }

  function showPage(name) {
    graphCursor.cancelNavigation();
    pointerHeld = false;
    if (options.native && options.navigate) {
      options.navigate(name);
      return;
    }
    pointerUntil = 0;
    page = name;
    bannerTitle();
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
    render()
  };
  $('forward').onclick = () => {
    graphCursor.cancelNavigation();
    pointerHeld = false;
    pointerUntil = 0;
    if (selectedRange) { const span = selectedRange[1] - selectedRange[0]; selectedRange = selectedRange.map(at => at + span); }
    else offset += 6;
    render()
  };
  $('now').onclick = () => {
    graphCursor.cancelNavigation();
    pointerHeld = false;
    pointerUntil = 0;
    offset = 0;
    selectedRange = null;
    render()
  };
  $('new-goal').onclick = () => openGoal();
  $('close-dialog').onclick = $('cancel-dialog').onclick = () => $('goal-dialog').close();
  $('close-detail').onclick = () => $('detail-dialog').close();
  $('goal-form').onsubmit = async event => {
    event.preventDefault();
    const f = event.target.elements;
    try {
      const body = {
        title: f.title.value,
        kind: 'manual',
        target_soc_percent: Number(f.target_soc_percent.value),
        deadline: dateTimePicker.instant(f.deadline),
        priority: Number(f.priority.value)
      };
      if (f.id.value) body.id = f.id.value;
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
      pointerUntil = 0;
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
      if (button.hasAttribute('data-ess')) {
        const segment = batterySegments[Number(button.dataset.ess)];
        showDetailMarkup(essDetail(graphState, graphHistory.data, segment));
      }
      if (button.dataset.session) {
        showSessionDetail(button.dataset.session, graphState);
      }
      if (button.dataset.approve || button.dataset.reject) {
        $('status').textContent = '';
        const id = button.dataset.approve || button.dataset.reject;
        const issue = state.issues.find(i => i.goal_id === id && i.state === 'pending');
        if (!issue) throw new Error('This decision is no longer available.');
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
  if (!options.native) page = ['#planning', '#ev', '#profiles', '#settings', '#diagnostics'].includes(location.hash) ? location.hash.slice(1) : 'overview';
  bannerTitle();
  const recent = statePoller.recent;
  if (recent) {
    graphState = options.cache.graph;
    planningActivity.update(recent);
    display(recent);
    void refresh(true);
  } else await refresh(true);
  if (page === 'settings') await settingsPage.show();
  const timer = setInterval(refresh, 2000);
  return {
    updateLive() {
      if (!backendState || viewLocked()) return;
      const oldPeak = monthlyPeakWatts(state);
      applyLiveState();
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
