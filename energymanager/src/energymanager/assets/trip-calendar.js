import {
  dayFirst, localDateTime, localRange, localStamp, validLocal
} from './date-time.js';

import {userMessage} from './display.js';

const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;'
} [c]));
let library;

const displayKey = 'energymanager.ev.calendar-display.v1';

function syncLabel(info, state) {
  if (!info.calendar) return 'Connect Google Calendar to plan and edit drives.';
  const labels = {
    synchronizing: 'Checking Google Calendar',
    synchronized: 'Google Calendar up to date',
    unavailable: 'Google Calendar unavailable',
    reauthorization_required: 'Reconnect Google Calendar',
    push_unavailable_reconciling: 'Instant updates unavailable. EnergyManager will keep checking for changes.'
  };
  const details = [labels[info.sync] || 'Google Calendar'];
  if (!info.editable) {
    details.push('Editing disabled');
    if (info.last_read) details.push('Last refreshed ' + localStamp(info.last_read, state.policy.timezone));
    details.push(Date.parse(info.until) > Date.parse(state.now) ?
      'Using confirmed drives through ' + localStamp(info.until, state.policy.timezone) :
      'Trip readiness unknown. Daily and manual targets still apply.');
  }
  if (info.referee_sync === 'unavailable') details.push('Referee calendars unavailable');
  return details.join(' · ');
}

function routeDiagnosis(issue, expired = false) {
  if (!issue && expired) return 'The cause was not recorded.';
  if (!issue) return 'The cause wasn’t recorded. Try calculating the route again.';
  const stage = {home: 'Home Assistant', venue: 'Venue', routes: 'Routes', places: 'Places', timing: 'Timing'};
  const leg = issue.leg === 'return' ? 'Return' : 'Outbound';
  const status = issue.http_status ? ' (HTTP ' + issue.http_status + ')' : '';
  const reasons = {
    home_location: ['Home coordinates unavailable.', 'Check zone.home in Home Assistant.'],
    credentials: ['Google Maps key missing.', 'Check the Google Maps key in Settings.'],
    destination: ['Missing venue.', 'Check the source calendar location.'],
    no_route: ['No driving route.', 'Check the source calendar location.'],
    access_denied: ['Access denied.', 'Check the key restrictions, API access and billing.'],
    quota: ['Rate or quota limit reached.', 'Check the Google Maps quota.'],
    request_rejected: ['Request rejected.', 'Check the source location, times and Maps settings.'],
    timeout: ['Request timed out.', 'Try again later.'],
    connection: ['Connection failed.', 'Check the internet connection.'],
    provider: ['Service unavailable.', 'Try again later.'],
    invalid_response: ['Invalid response.', 'Try again later.'],
    invalid_journey: ['Invalid journey.', 'Check the fixture times and venue.'],
    traffic_timing: ['Traffic estimates could not confirm on-time arrival.', 'Try again later.'],
    past_arrival: ['Required arrival has passed.', 'Check the fixture time.'],
    past_departure: ['Required departure has passed.', 'Check the fixture time.']
  };
  const [reason, action] = reasons[issue.code] || ['Unknown failure.', 'Check the venue and Maps settings.'];
  return leg + ' · ' + stage[issue.stage] + status + ' · ' + reason + (expired ? '' : ' ' + action);
}

function loadCalendar() {
  if (!library) library = (async () => {
    for (const name of ['fullcalendar.global.min.js', 'luxon.min.js', 'fullcalendar-luxon.global.min.js']) {
      await new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = new URL(name, import.meta.url);
        script.onload = resolve;
        script.onerror = () => reject(new Error(
          'The calendar library could not be loaded. Reload the page.'));
        document.head.append(script);
      });
    }
  })();
  return library;
}

export class TripCalendarPage {
  constructor(api, picker) {
    this.api = api;
    this.picker = picker;
    this.display = {};
    try {
      const saved = JSON.parse(localStorage.getItem(displayKey));
      if (saved && typeof saved === 'object' && !Array.isArray(saved)) this.display = saved;
    } catch (error) {
      if (!(error instanceof DOMException || error instanceof SyntaxError)) throw error;
    }
    this.root = document.createElement('section');
    this.root.className = 'trip-calendar-workspace card';
    this.root.innerHTML =
      `<style>
      .trip-calendar-workspace{margin:16px 0;min-width:0;container-type:inline-size}
      .trip-calendar-heading,.trip-toolbar,.trip-connection-actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
      .trip-calendar-heading{justify-content:space-between;margin-bottom:12px}
      .trip-create-actions{display:flex;align-items:center;gap:8px}
      .trip-calendar-heading h2,.trip-sidebar h3,.trip-review h3{margin:0}
      .trip-layout{display:grid;grid-template-columns:minmax(155px,195px) minmax(0,1fr);gap:14px;align-items:start}
      .trip-layout:has(.trip-sidebar[hidden]){grid-template-columns:minmax(0,1fr)}
      .trip-sidebar,.trip-review{background:var(--surface-2,var(--surface,#fff));border:1px solid var(--line,#d9dee5);border-radius:8px;padding:12px}
      .trip-sidebar{display:block}
      .trip-calendar-rows{display:grid;gap:8px;margin:12px 0;padding:0;list-style:none}
      .trip-calendar-row{display:flex;align-items:center;gap:8px;justify-content:space-between}
      .trip-calendar-row label{display:flex;align-items:center;gap:6px;min-width:0;margin:0;overflow-wrap:anywhere}
      .trip-calendar-row input{width:auto;margin:0;padding:0}
      .trip-calendar-row input[type=color]{width:28px;height:26px;flex-shrink:0;border:1px solid var(--line,#d9dee5)}
      .trip-sync-status{font-size:.875rem;overflow-wrap:anywhere;margin:8px 0 0}
      .trip-calendar-main{min-width:0}
      .trip-review{margin:0 0 12px}.trip-review-heading{display:flex;justify-content:space-between;align-items:center;gap:8px}
      .trip-issues-list{display:grid;gap:6px;margin-top:8px}
      .trip-issues-list button{display:grid;gap:3px;text-align:left;overflow-wrap:anywhere}
      .trip-review [data-event-detail]{margin-top:12px;overflow-wrap:anywhere}
      .trip-review [data-event-detail] h4{margin:0}
      .trip-event-status{font-weight:700;flex:none}
      .trip-calendar-workspace .fc-timegrid-event .fc-event-main{container:trip-slot / size;padding:0 1px;overflow:hidden}
      .trip-event-label{display:flex;align-items:center;gap:3px;overflow:hidden;white-space:nowrap;line-height:1.15}
      .trip-event-title,.trip-event-time{min-width:0;overflow:hidden;text-overflow:ellipsis}
      .trip-event-status::before{content:"!";margin-right:2px}
      .trip-event-status span{display:none}
      .fc-timegrid-event .trip-event-time{display:none}
      .fc-timegrid-event .trip-event-label{font-size:10px;line-height:14px}
      @container trip-slot (max-height:13px){
        .fc-timegrid-event .trip-event-label{font-size:9px;line-height:10px}
      }
      /* FullCalendar can layer the next event over half of a minimum-height slot. */
      @container trip-slot (max-height:12px){
        .trip-event-label{max-width:50%}
      }
      @container trip-slot (min-height:28px){
        .trip-event-label{display:block}
        .trip-event-title,.fc-timegrid-event .trip-event-time{display:block}
        .trip-event-status{float:left}
      }
      @container trip-slot (min-height:42px){
        .trip-event-status{display:block;float:none;overflow:hidden;text-overflow:ellipsis}
        .trip-event-status::before{float:left}
        .trip-event-status span{display:block;overflow:hidden;text-overflow:ellipsis}
      }
      .trip-review .trip-problem-sync{color:inherit;text-decoration:underline double}
      .trip-review .trip-problem-route{color:inherit;text-decoration:underline dashed}
      .trip-calendar-workspace .fc-event.trip-problem-sync{border-inline-start:4px double currentColor}
      .trip-calendar-workspace .fc-event.trip-problem-route{border-block-end:3px dashed currentColor}
      .trip-calendar-workspace .fc-event:focus-visible{outline:2px solid var(--accent,#167b76);outline-offset:2px}
      @container(max-width:680px){
        .trip-layout{grid-template-columns:minmax(0,1fr)}
        .trip-calendar-rows{grid-template-columns:repeat(auto-fit,minmax(min(150px,100%),1fr))}
      }
      .trip-calendar-workspace .fc{margin-top:16px;font-size:12px;--fc-border-color:var(--line,#d9dee5);--fc-page-bg-color:var(--surface,#fff);--fc-today-bg-color:#278d8610}
      .trip-calendar-workspace .fc .fc-col-header-cell{background:var(--surface,#fff);color:inherit}
      .trip-calendar-workspace .fc .fc-event-resizable .fc-event-resizer{display:block}
      .trip-calendar-workspace .fc-toolbar{flex-wrap:wrap;gap:8px}.trip-calendar-workspace .fc-toolbar-title{font-size:18px}
      .trip-calendar-workspace dialog{color:inherit;background:var(--surface,#fff);border:1px solid var(--line,#ccd4de);border-radius:14px;width:min(620px,90vw);max-height:90vh;overflow:auto;padding:20px}
      .trip-calendar-workspace dialog::backdrop{background:#10223366}.trip-fields{display:grid;grid-template-columns:1fr 1fr;gap:12px}
      .trip-fields label{display:flex;flex-direction:column;gap:4px}.trip-fields input,.trip-fields select{min-width:0;width:100%;box-sizing:border-box}
      .trip-fields .wide{grid-column:1/-1}.trip-fields fieldset{min-width:0}.trip-search-results{display:flex;flex-direction:column;gap:4px;margin:6px 0}
      .trip-search-results button{text-align:left}.trip-weekdays{display:flex;flex-wrap:wrap;gap:10px}.trip-weekdays label{display:flex;flex-direction:row;align-items:center}
      .trip-maps-attribution{font:400 12px/1.4 sans-serif;white-space:nowrap;color:#5e5e5e;background:#fff;align-self:flex-start;padding:2px 4px}
      .trip-weekdays input{width:auto}.trip-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:16px}.trip-feedback:empty{display:none}
      .trip-feedback{white-space:pre-wrap;color:#ac351a}.trip-match{padding:8px 0;border-bottom:1px solid #d9dee5}
      @media(max-width:600px){.trip-fields{grid-template-columns:1fr}.trip-calendar-workspace dialog{padding:14px}.trip-calendar-workspace .fc-toolbar-title{font-size:16px}.trip-calendar-workspace .fc-button{padding:5px}}
    </style>
    <div class="trip-calendar-heading">
      <h2>Trip calendar</h2>
      <div class="trip-toolbar">
        <button type="button" data-calendars-toggle aria-controls="ev-calendar-sidebar" aria-expanded="true">Calendars</button>
        <button type="button" data-issues-toggle aria-controls="ev-calendar-issues" aria-expanded="false">Issues</button>
        <div class="trip-create-actions">
          <button type="button" class="primary" data-new>+ Drive</button>
          <button type="button" data-ev-add="manual">+ SoC goal</button>
        </div>
      </div>
    </div>
    <p class="trip-sync-status" data-collapsed-status role="status" hidden></p>
    <p class="trip-feedback" data-error role="alert"></p>
    <div class="trip-layout">
      <aside class="trip-sidebar" id="ev-calendar-sidebar" aria-label="Calendars">
        <h3>Calendars</h3>
        <ul class="trip-calendar-rows" data-calendar-rows></ul>
        <div class="trip-connection-actions"><button type="button" data-sync>Sync</button><button type="button" data-setup>Connection</button></div>
        <p class="trip-sync-status" data-sync-status role="status"></p>
      </aside>
      <div class="trip-calendar-main">
        <section class="trip-review" id="ev-calendar-review" aria-labelledby="ev-calendar-review-title" hidden>
          <div class="trip-review-heading"><h3 id="ev-calendar-review-title" tabindex="-1">Issues</h3>
          <button type="button" data-review-close>Close</button></div>
          <div class="trip-issues-list" id="ev-calendar-issues" data-issues-list></div>
          <div data-event-detail hidden></div>
          <p class="trip-feedback" data-review-status role="status"></p>
          <p class="trip-feedback" data-review-error role="alert"></p>
        </section>
        <div data-calendar></div>
      </div>
    </div>
    <dialog data-editor><form><h2 data-title>New drive</h2><div class="trip-fields">
      <label class="wide">Drive type<select name="mode"><option value="routed">Drive between places</option><option value="distance_only">Distance only · leave and return home</option></select></label>
      ${['origin','destination'].map(key=>`<div data-endpoint="${key}"><label>${key === 'origin' ? 'From' : 'To'}<input name="${key}" maxlength="1000" autocomplete="off"></label><button type="button" data-home="${key}">Home</button><button type="button" data-search="${key}">Search places</button><div class="trip-search-results" data-results="${key}"></div></div>`).join('')}
      <label>Timing<select name="timing"><option value="depart">Depart at · calculate arrival</option><option value="arrive">Arrive by · calculate departure</option><option value="fixed">Fixed start and end</option></select></label>
      <label>Distance (km, optional override)<input name="manual_km" type="number" min="0.001" step="any"><button type="button" data-calculated>Use calculated distance</button></label>
      <p class="wide subtle" data-route-detail></p>
      ${['start','end'].map(key=>`<label data-time="${key}">${key === 'start' ? 'Departure' : 'Arrival'}<input name="${key}" required></label>`).join('')}
      <fieldset class="wide" data-repeat><legend>Repeat</legend><label><select name="repeat"><option value="no">Once</option><option value="yes">Every N weeks</option></select></label><div data-rule><label>Weeks<input name="weeks" type="number" value="1" min="1" max="52"></label><div class="trip-weekdays">${['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].map((day,index)=>`<label><input type="checkbox" name="day${index}">${day}</label>`).join('')}</div><label>End date (optional)<input name="until"></label></div></fieldset>
      <label class="wide" data-scope>Apply to<select name="scope"><option value="occurrence">This drive</option><option value="following">This and following drives</option></select></label>
      </div><p class="trip-feedback" data-form-error role="alert"></p><div class="trip-actions"><button type="submit" class="primary">Save drive</button><button type="button" data-cancel>Cancel</button><button type="button" data-delete>Delete</button><button type="button" data-reverse>Add reverse drive</button></div><div data-reverse-options hidden><label>Position<select name="reverse_position"><option value="after">Immediately after</option><option value="before">Immediately before</option></select></label><label><input type="checkbox" name="reverse_recurring">Create independent reverse series</label><button type="button" data-confirm-reverse>Create reverse</button></div></form></dialog>
      <dialog data-connection><form><h2>Google Calendar connection</h2><p>Select a dedicated Google calendar for EV drives. Switching calendars copies nothing. Disconnecting removes drives from the plan and leaves Google events unchanged.</p><div class="trip-fields">
      <label class="wide">OAuth web client ID<input name="client_id" autocomplete="off"></label><label class="wide">Client secret (blank keeps saved)<input name="client_secret" type="password" autocomplete="new-password"></label><label class="wide">Exact OAuth redirect URL<input name="redirect_uri" type="url" placeholder="https://your-domain/api/ev/calendar/callback"></label><label class="wide">Exact push URL<input name="webhook_uri" type="url" placeholder="https://your-domain/api/ev/calendar/push"></label></div>
      <div class="trip-actions"><button type="submit">Save setup</button><button type="button" data-authorize>Authorize Google</button><button type="button" data-list>Load calendars</button></div><div data-calendar-list></div><div class="trip-actions"><button type="button" data-connect>Connect selected calendars</button><button type="button" data-disconnect>Disconnect</button><button type="button" data-close-connection>Close</button></div><p class="trip-feedback" data-connection-error role="alert"></p><a data-auth-link target="_blank" rel="noopener" hidden>Continue authorization with Google</a></form></dialog>`;
    this.editor = this.root.querySelector('[data-editor]');
    this.form = this.editor.querySelector('form');
    this.picker.bind(this.form.elements.start, 'Departure', true);
    this.picker.bind(this.form.elements.end, 'Arrival', true);
    this.picker.bind(this.form.elements.until, 'End date', false, {dateOnly: true});
    this.connection = this.root.querySelector('[data-connection]');
    this.connectionForm = this.connection.querySelector('form');
    this.form.addEventListener('change', () => this.toggle());
    this.lifecycle = new AbortController();
    this.root.addEventListener('pointerdown', event => {
      if (event.target.closest('.fc-timegrid-body,.fc-daygrid-body')) this.gestureActive = true;
    });
    for (const name of ['pointerup', 'pointercancel']) window.addEventListener(name, () => {
      this.gestureActive = false;
    }, {
      signal: this.lifecycle.signal
    });
    this.form.addEventListener('submit', event => {
      event.preventDefault();
      this.perform(() => this.save(), true);
    });
    this.connectionForm.addEventListener('submit', event => {
      event.preventDefault();
      this.perform(async () => {
        const data = Object.fromEntries(new FormData(this.connectionForm));
        await this.api('ev/calendar', 'POST', {
          action: 'setup',
          ...data
        });
        this.connectionForm.elements.client_secret.value = '';
      });
    });
    this.root.addEventListener('change', ({target}) => {
      if (!target.matches('[data-calendar-id]')) return;
      const key = target.dataset.calendarId;
      this.display = {
        ...this.display,
        [key]: {...this.display[key], ...(target.type === 'color' ? {color: target.value} : {visible: target.checked})}
      };
      try {
        localStorage.setItem(displayKey, JSON.stringify(this.display));
      } catch (error) {
        if (!(error instanceof DOMException)) throw error;
      }
      this.renderEvents();
    });
    this.root.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || this.editor.open || this.connection.open ||
          !event.target.closest('.trip-review')) return;
      event.stopPropagation();
      this.closeReview();
    });
    this.root.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button?.closest('dialog,.trip-toolbar,.trip-connection-actions,.trip-review') ||
          button.type === 'submit' && button.form || button.hasAttribute('data-ev-add')) return;
      if (button.hasAttribute('data-calendars-toggle')) {
        const sidebar = this.root.querySelector('.trip-sidebar');
        sidebar.hidden = !sidebar.hidden;
        this.root.querySelector('[data-collapsed-status]').hidden = !sidebar.hidden;
        button.setAttribute('aria-expanded', String(!sidebar.hidden));
        this.calendar?.updateSize();
        return;
      }
      if (button.hasAttribute('data-issues-toggle')) {
        if (this.showIssues) this.closeReview(true);
        else {
          this.showIssues = true;
          this.detailId = this.detailSnapshot = this.detailOrigin = null;
          this.reviewOrigin = button;
          this.renderReview();
          this.root.querySelector('#ev-calendar-review-title').focus();
        }
        return;
      }
      if (button.hasAttribute('data-review-close')) return this.closeReview();
      if (button.dataset.openIssue) return this.showEvent(button.dataset.openIssue, button);
      if (button.hasAttribute('data-edit-drive')) return this.open(this.events.get(this.detailId)?.drive);
      this.perform(async () => {
        if (button.hasAttribute('data-new')) this.open();
        if (button.hasAttribute('data-sync')) {
          await this.api('ev/calendar', 'POST', {
            action: 'sync'
          });
          await this.reload();
        }
        if (button.hasAttribute('data-setup')) this.openConnection();
        if (button.hasAttribute('data-cancel')) this.editor.close();
        if (button.hasAttribute('data-close-connection')) this.connection.close();
        if (button.dataset.home) {
          this.form.elements[button.dataset.home].value = 'Home';
          this.selectedPlaces[button.dataset.home] = null;
        }
        if (button.dataset.search) await this.search(button.dataset.search);
        if (button.hasAttribute('data-calculated')) this.form.elements.manual_km.value = '';
        if (button.hasAttribute('data-delete')) {
          await this.api(`ev/drives/${this.current.id}`, 'DELETE', {
            ...this.target,
            scope: this.form.elements.scope.value
          });
          this.editor.close();
          await this.reload();
        }
        if (button.hasAttribute('data-reverse')) this.form.querySelector('[data-reverse-options]').hidden =
          false;
        if (button.hasAttribute('data-confirm-reverse')) {
          await this.api(`ev/drives/${this.current.id}/reverse`, 'POST', {
            ...this.target,
            before: this.form.elements.reverse_position.value === 'before',
            recurring: this.form.elements.reverse_recurring.checked
          });
          this.editor.close();
          await this.reload();
        }
        if (button.hasAttribute('data-authorize')) {
          const {
            url
          } = await this.api('ev/calendar', 'POST', {
            action: 'authorize'
          });
          const link = this.root.querySelector('[data-auth-link]');
          link.href = url;
          link.hidden = false;
          link.focus();
        }
        if (button.hasAttribute('data-list')) await this.listCalendars();
        if (button.hasAttribute('data-connect')) {
          const calendar = this.connectionForm.querySelector('[name="ev_calendar"]').value;
          const selected = [...this.connectionForm.querySelectorAll('[data-visible]:checked')].map(input =>
            input.value);
          await this.api('ev/calendar', 'POST', {
            action: 'connect',
            calendar,
            selected,
            referee_selected: [...this.connectionForm.querySelectorAll('[data-referee]:checked')].map(input =>
              input.value)
          });
          this.connection.close();
          await this.reload();
        }
        if (button.hasAttribute('data-disconnect')) {
          await this.api('ev/calendar', 'POST', {
            action: 'disconnect'
          });
          await this.reload();
        }
        if (button.hasAttribute('data-retry-sync')) {
          await this.api('ev/calendar', 'POST', {action: 'sync'});
          await this.reload();
          this.root.querySelector('[data-review-status]').textContent = 'Retry queued.';
        }
        if (button.dataset.match) {
          await this.api('ev/calendar', 'POST', {
            action: 'match',
            calendar: this.info.calendar,
            id: button.dataset.match,
            operation: button.dataset.operation
          });
          await this.reload();
          if (button.dataset.operation !== 'regenerate') {
            this.root.querySelector('[data-review-status]').textContent =
              button.dataset.operation === 'retain' ? 'Drives kept.' : 'Drives removed.';
          }
        }
        if (button.dataset.dismiss) {
          await this.api('ev/calendar', 'POST', {
            action: 'dismiss',
            key: button.dataset.dismiss
          });
          await this.reload();
        }
      }, this.editor.open);
    });
  }

  get busy() {
    return this.editor.open || this.connection.open || this.pending || this.gestureActive;
  }

  async perform(action, form = false) {
    if (this.pending) return;
    this.pending = true;
    const target = this.root.querySelector(form ? '[data-form-error]' : this.connection.open ?
      '[data-connection-error]' : this.detailId ? '[data-review-error]' : '[data-error]');
    target.textContent = '';
    try {
      await action();
    } catch (error) {
      target.textContent = error.message || 'Change unconfirmed. Check the calendar before trying again.';
    } finally {
      this.pending = false;
    }
  }

  async update(state) {
    this.state = state;
    const info = state.trip_calendar;
    if (!info) return;
    const changed = this.info && (this.info.calendar !== info.calendar ||
      this.info.last_read !== info.last_read || this.info.editable !== info.editable);
    if (!this.info || !this.busy) {
      if (changed) {
        this.sequence++;
        this.context = [];
        this.extra = [];
        this.series = {};
      }
      this.info = info;
    }
    this.renderStatus();
    if (!this.calendar) {
      if (this.loading) return;
      this.loading = true;
      try {
        await loadCalendar();
        if (this.disposed) return;
        this.calendar = new window.FullCalendar.Calendar(this.root.querySelector('[data-calendar]'), {
          initialDate: state.now,
          locale: 'en-gb',
          timeZone: state.policy.timezone,
          initialView: matchMedia('(max-width:650px)').matches ? 'timeGridDay' : 'timeGridWeek',
          headerToolbar: {
            left: 'prev,next today',
            center: 'title',
            right: 'timeGridWeek,timeGridDay,dayGridMonth'
          },
          height: 650,
          scrollTime: '07:00:00',
          slotMinTime: '00:00:00',
          slotMaxTime: '24:00:00',
          allDaySlot: true,
          nowIndicator: true,
          buttonIcons: false,
          buttonText: {
            prev: '‹',
            next: '›'
          },
          firstDay: 1,
          eventTimeFormat: {
            hour: '2-digit',
            minute: '2-digit',
            hour12: false
          },
          slotLabelFormat: {
            hour: '2-digit',
            minute: '2-digit',
            hour12: false
          },
          editable: false,
          selectAllow: () => this.info.editable,
          eventResizableFromStart: true,
          selectable: true,
          selectMirror: true,
          longPressDelay: 350,
          select: selection => {
            this.open(null, selection.startStr, selection.endStr);
            this.calendar.unselect();
          },
          eventInteractive: true,
          eventClassNames: ({event}) => this.events.get(event.id)?.issues.map(issue => 'trip-problem-' + issue.kind) || [],
          eventContent: ({event, timeText}) => {
            const status = this.events.get(event.id)?.issues.map(issue => issue.label).join(' · ');
            return {html: `<div class="trip-event-label" aria-hidden="true">
              ${status ? '<span class="trip-event-status"><span>' + esc(status) + '</span></span>' : ''}
              <span class="trip-event-time">${esc(timeText)}</span>
              <span class="trip-event-title">${esc(event.title)}</span>
            </div>`};
          },
          eventDidMount: ({event, el}) => {
            el.dataset.calendarEvent = event.id;
            const item = this.events.get(event.id);
            const labels = item?.issues.map(issue => issue.label + '. ' + issue.detail) || [];
            const name = [event.title, this.eventRange(item), ...labels]
              .filter(Boolean).join(', ');
            el.setAttribute('aria-label', name);
            el.title = name;
          },
          eventClick: ({event, el}) => this.showEvent(event.id, el),
          eventDrop: change => this.move(change),
          eventResize: change => this.move(change),
          datesSet: () => this.perform(() => this.reload())
        });
        this.calendar.render();
        await this.reload();
      } catch (error) {
        this.root.querySelector('[data-error]').textContent = error.message;
      } finally {
        this.loading = false;
      }
    } else if (!this.busy) {
      this.renderEvents();
      if (changed) await this.perform(() => this.reload());
      requestAnimationFrame(() => this.calendar?.updateSize());
    }
  }

  async reload() {
    if (!this.calendar) return;
    const sequence = (this.sequence || 0) + 1;
    this.sequence = sequence;
    const start = this.calendar.view.activeStart.toISOString(),
      end = this.calendar.view.activeEnd.toISOString();
    const info = await this.api(`ev/calendar?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`);
    if (sequence !== this.sequence || this.disposed) return;
    this.info = info;
    this.context = info.context || [];
    this.extra = info.extra || [];
    this.series = info.series || {};
    this.renderEvents();
  }

  renderStatus() {
    if (!this.info) return;
    const live = this.editor?.open ? this.state.trip_calendar : this.info;
    const label = syncLabel(live, this.state);
    this.root.querySelector('[data-new]').disabled = !live.editable;
    if (this.editor?.open) {
      const disabled = !live.editable || this.target.calendar !== live.calendar;
      for (const button of this.form.querySelectorAll('[type="submit"],[data-delete],[data-confirm-reverse]')) {
        button.disabled = disabled;
      }
      if (disabled) this.form.querySelector('[data-form-error]').textContent = 'Calendar unavailable or changed. Reopen this drive after refreshing.';
    }
    for (const status of this.root.querySelectorAll('[data-sync-status],[data-collapsed-status]')) {
      if (status.textContent !== label) status.textContent = label;
    }
  }

  renderEvents() {
    if (!this.calendar) return;
    const {info} = this;
    const driveCalendar = info.calendar;
    const refereeCalendars = new Set(info.referee_selected);
    const sourceCalendars = [...new Set([...info.selected, ...refereeCalendars])].filter(id => id !== driveCalendar);
    const labels = info.calendar_labels || {};
    const rows = new Map();
    if (driveCalendar) rows.set(driveCalendar, labels[driveCalendar] || 'EV trips');
    for (const id of sourceCalendars) rows.set(id, labels[id] || id);
    const rowSignature = JSON.stringify([...rows]);
    if (rowSignature !== this.rowSignature) {
      this.rowSignature = rowSignature;
      const active = this.root.getRootNode().activeElement;
      const list = this.root.querySelector('[data-calendar-rows]');
      list.innerHTML = [...rows].map(([id, label]) => {
        const name = esc(label);
        return `<li class="trip-calendar-row">
          <label><input type="checkbox" data-calendar-id="${esc(id)}"${this.display[id]?.visible === false ? '' : ' checked'}>${name}</label>
          <input type="color" data-calendar-id="${esc(id)}" value="${this.calendarColor(id)}" aria-label="Color for ${name}">
        </li>`;
      }).join('');
      if (active?.hasAttribute('data-calendar-id')) {
        [...list.querySelectorAll('input')].find(input =>
          input.dataset.calendarId === active.dataset.calendarId && input.type === active.type)?.focus();
      }
    }

    const signature = JSON.stringify([info.calendar, info.trips, info.resolved, info.matches, info.notices,
      info.editable, info.blocked_imports, this.extra, this.context, rowSignature, this.display]);
    this.renderStatus();
    if (signature === this.signature) return;
    this.signature = signature;
    const events = new Map();
    const matches = new Map(info.matches.map(match => [match.id, match]));
    const blockedImports = info.blocked_imports || {};

    for (const source of this.context || []) {
      const id = source.calendar_id;
      if (sourceCalendars.includes(id)) events.set(source.id, {...source, calendarId: id, issues: []});
    }
    for (const drive of [...(this.extra || []), ...info.trips]) {
      const match = matches.get(drive.source);
      const route = info.resolved[drive.id];
      const issues = [];
      const lastGood = route?.distance_km != null;
      if (Object.hasOwn(blockedImports, drive.id)) issues.push({
        kind: 'sync', label: 'Google edit needs correction',
        detail: lastGood ? 'The plan still uses the previous trip estimate.' :
          'Correct the Google event or edit the drive in EnergyManager.'
      });
      if (route?.error || route?.warning) issues.push({
        kind: 'route', label: route.error ? 'Couldn’t calculate the route' : 'Travel time warning',
        detail: route.error ? userMessage(route.error, 'Route unavailable').replace(/\.$/, '') + (lastGood ?
          '. The plan still uses the previous trip estimate.' : '. No new trip estimate is available.') :
          'Travel time exceeds the allotted duration by more than 10 minutes.',
        retry: Boolean(route.error)
      });
      events.set(drive.id, {
        id: drive.id, title: drive.title, start: drive.start, end: drive.end, calendarId: driveCalendar,
        drive, match, issues
      });
    }
    for (const [id, info] of Object.entries(blockedImports)) {
      if (!events.has(id)) events.set(id, {
        id, title: info.title || 'Google drive', displayable: false, issues: [{
          kind: 'sync', label: 'Google edit needs correction',
          detail: 'Correct the event in Google Calendar, then retry synchronization.', retry: true
        }]
      });
    }

    const updates = new Map(info.notices.filter(item => item.kind === 'match_changed').map(item => [item.trip, item]));
    for (const match of matches.values()) {
      if (match.removed) continue;
      const issues = [];
      const update = updates.get(match.id);
      if (match.missing) issues.push({kind: 'source', label: 'Source match missing',
        detail: 'Keep its drives or remove them.'});
      else if (match.incomplete) issues.push({kind: 'sync',
        label: (match.incomplete === 'back' ? 'Return' : 'Outbound') + ' drive unconfirmed',
        detail: 'Check Google Calendar' + (match.expired ? '.' : ' or regenerate drives.')});
      else if (match.error && !match.expired) issues.push({kind: 'route', label: 'Couldn’t calculate the route',
        detail: routeDiagnosis(match.failure)});
      else if (match.place_warning) issues.push({kind: 'route', label: 'Place name unavailable',
        detail: routeDiagnosis(match.place_warning, match.expired) + ' Using the saved city or venue label.'});
      if (update) issues.push({kind: 'source', label: 'Match updated',
        detail: 'Match time or location changed. Both drives were regenerated.', notice: update.key});
      const {event} = match;
      const calendars = (event.calendars || []).filter(id => refereeCalendars.has(id));
      for (const id of calendars) {
        const providerId = event.calendar_events?.[id];
        const eventId = providerId ? id + ':' + providerId : 'match:' + match.id + ':' + id;
        const appointment = events.get(eventId);
        if (!match.missing) events.set(eventId, {
          id: eventId, title: event.title, start: event.start, end: event.end, calendarId: id,
          ...appointment, match, issues
        });
        else if (appointment) events.set(eventId, {...appointment, match, issues});
      }
      if (issues.length) events.set('match:' + match.id, {
        id: 'match:' + match.id, title: event.title, start: event.start, end: event.end,
        match, issues, displayable: false
      });
    }

    this.events = events;
    const active = this.root.getRootNode().activeElement;
    this.calendar.batchRendering(() => {
      this.calendar.removeAllEvents();
      for (const item of events.values()) {
        if (item.displayable === false || this.display[item.calendarId]?.visible === false) continue;
        const color = this.calendarColor(item.calendarId);
        const channels = color.slice(1).match(/../g).map(channel => parseInt(channel, 16) / 255)
          .map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
        const light = channels[0] * .2126 + channels[1] * .7152 + channels[2] * .0722 > .179;
        this.calendar.addEvent({
          id: item.id, title: item.title, start: item.start, end: item.end, editable: Boolean(info.editable && item.drive),
          backgroundColor: color, borderColor: color, textColor: light ? '#000' : '#fff'
        });
      }
    });
    if (active?.dataset.calendarEvent) this.focusEvent(active.dataset.calendarEvent);
    this.renderReview();
  }

  calendarColor(id) {
    const color = this.display[id]?.color;
    if (/^#[0-9a-f]{6}$/i.test(color)) return color;
    return id === this.info.calendar ? '#167b76' :
      (this.info.referee_selected || []).includes(id) ? '#6551a2' : '#718096';
  }

  focusEvent(id) {
    const event = [...this.root.querySelectorAll('[data-calendar-event]')]
      .find(node => node.dataset.calendarEvent === id);
    (event || this.root.querySelector('[data-issues-toggle]')).focus({preventScroll: true});
  }

  eventTime(value) {
    if (typeof value !== 'string') return '';
    if (validLocal(value + 'T00:00')) return dayFirst(value);
    return Number.isFinite(Date.parse(value)) ? localStamp(value, this.state.policy.timezone) : '';
  }

  eventRange(item) {
    const {start, end} = item || {};
    if (start?.length > 10 && end?.length > 10) return localRange(start, end, this.state.policy.timezone);
    return [this.eventTime(start), this.eventTime(end)].filter(Boolean).join(' – ');
  }

  showEvent(id, origin) {
    const details = this.events?.get(id);
    if (!details) return;
    this.detailId = id;
    this.detailSnapshot = details;
    this.detailOrigin = origin;
    if (!this.showIssues) this.reviewOrigin = origin;
    this.root.querySelector('[data-review-status]').textContent = '';
    this.root.querySelector('[data-review-error]').textContent = '';
    this.renderReview();
    this.root.querySelector('[data-event-detail] h4').focus();
  }

  closeReview(all = false) {
    const restore = this.detailOrigin || this.reviewOrigin;
    this.detailId = null;
    this.detailSnapshot = null;
    this.detailOrigin = null;
    if (all || !restore?.hasAttribute('data-open-issue')) {
      this.showIssues = false;
      this.reviewOrigin = null;
    }
    this.root.querySelector('[data-review-status]').textContent = '';
    this.root.querySelector('[data-review-error]').textContent = '';
    this.renderReview();
    if (all) this.root.querySelector('[data-issues-toggle]').focus();
    else if (restore?.isConnected) restore.focus({preventScroll: true});
    else if (restore?.dataset.calendarEvent) this.focusEvent(restore.dataset.calendarEvent);
    else {
      const link = [...this.root.querySelectorAll('[data-open-issue]')]
        .find(node => node.dataset.openIssue === restore?.dataset.openIssue);
      (link || this.root.querySelector(this.showIssues ? '#ev-calendar-review-title' : '[data-issues-toggle]')).focus();
    }
  }

  renderReview() {
    const toggle = this.root.querySelector('[data-issues-toggle]');
    const panel = this.root.querySelector('.trip-review');
    const list = this.root.querySelector('[data-issues-list]');
    const detail = this.root.querySelector('[data-event-detail]');
    const active = this.root.getRootNode().activeElement;
    const detailFocused = detail.contains(active);
    const items = [...(this.events?.values() || [])].filter(item =>
      item.issues.length && (!item.match || item.drive || item.displayable === false));
    items.sort((left, right) => (left.start || '').localeCompare(right.start || ''));
    toggle.textContent = items.length ? `Issues (${items.length})` : 'Issues';
    toggle.setAttribute('aria-expanded', String(Boolean(this.showIssues)));
    panel.hidden = !this.showIssues && !this.detailId;
    panel.querySelector('h3').textContent = this.showIssues ? 'Issues' : 'Event details';
    list.hidden = !this.showIssues;
    list.innerHTML = this.showIssues ? items.map(item =>
      `<button type="button" data-open-issue="${esc(item.id)}" aria-pressed="${this.detailId === item.id}">
        <strong>${esc(item.title)}</strong>
        <span>${[...item.issues.map(issue => esc(issue.label)), esc(this.eventTime(item.start))].filter(Boolean).join(' · ')}</span>
        ${item.match && !item.drive ? item.issues.filter(issue => issue.kind === 'route')
          .map(issue => '<span>' + esc(issue.detail) + '</span>').join('') : ''}
      </button>`).join('') || '<p>No outstanding issues.</p>' : '';

    let current = this.events?.get(this.detailId);
    if (!current && this.detailSnapshot) {
      const previous = this.detailSnapshot;
      const match = previous.match && this.info.matches.find(item => item.id === previous.match.id);
      current = {...previous, match, issues: [], drive: null};
    }
    const match = current?.match;
    const reviewStatus = this.root.querySelector('[data-review-status]');
    if (match?.missing) reviewStatus.textContent = '';
    if (match && !match.removed && !match.missing) {
      const message = match.queued ? 'Regeneration queued.' :
        match.expired ? 'Regeneration ends three hours after kickoff.' :
        match.incomplete ? 'Check Google Calendar for missing drives.' :
        match.error ? 'Couldn’t calculate the route.' : match.last_attempt ? 'Both drives regenerated.' : '';
      if (reviewStatus.textContent !== message) reviewStatus.textContent = message;
    }
    detail.hidden = !current;
    detail.innerHTML = current ? `<h4 tabindex="-1">${esc(current.title)}</h4>
      <p>${esc(this.eventRange(current))}</p>
      ${current.match?.event.location ? '<p>' + esc(current.match.event.location) + '</p>' : ''}
      ${current.issues.map(issue =>
        `<p><strong class="trip-problem-${issue.kind}">${esc(issue.label)}</strong> · ${esc(issue.detail)}
        ${issue.notice ? `<button type="button" data-dismiss="${esc(issue.notice)}">Dismiss</button>` : ''}</p>`
      ).join('')}
      ${match && !match.removed && (!match.missing || (match.expired && match.error)) ?
        this.matchDetails(match, current.drive) : ''}
      <div class="trip-actions">
        ${this.info.editable && current.drive ? '<button type="button" data-edit-drive>Edit drive</button>' : ''}
        ${current.issues.some(issue => issue.retry) ? '<button type="button" data-retry-sync>Retry</button>' : ''}
        ${this.info.editable && match && !match.missing && !match.removed && !match.expired ?
          `<button type="button" data-match="${esc(match.id)}" data-operation="regenerate"
            ${match.queued ? 'disabled' : ''}>Regenerate drives</button>` : ''}
        ${this.info.editable && current.match?.missing && !current.match.removed ?
          `<button type="button" data-match="${esc(current.match.id)}" data-operation="retain">Keep drives</button>
          <button type="button" data-match="${esc(current.match.id)}" data-operation="remove">Remove drives</button>` : ''}
      </div>` : '';
    if (active?.dataset.openIssue) {
      const button = [...list.querySelectorAll('button')].find(node => node.dataset.openIssue === active.dataset.openIssue);
      (button || panel.querySelector('h3')).focus({preventScroll: true});
    } else if (detailFocused && !active.isConnected && this.detailId) {
      const button = [...detail.querySelectorAll('button')].find(node => node.textContent === active.textContent);
      (button && !button.disabled ? button : detail.querySelector('h4'))?.focus({preventScroll: true});
    }
  }

  matchDetails(match, drive) {
    const legs = match.projected_legs || [];
    const projection = legs.length === 2 ? 'Both drives have trip estimates.' :
      legs.length ? 'Only the ' + legs[0] + ' drive has a trip estimate.' :
      'No trip estimate is available.';
    const retry = match.expired ? 'No more retries. The three-hour limit after kickoff has passed.' :
      match.incomplete ? 'Use Regenerate drives to check and complete the pair.' :
      match.queued ? 'Waiting for the route calculation.' :
      match.retry_at ? 'Next retry ' + this.eventTime(match.retry_at) + '.' :
      match.error ? 'No retry scheduled before the three-hour cutoff.' :
      match.place_warning ? 'No retry scheduled for the optional name lookup.' :
        'Route calculated.';
    let diagnosis = '';
    if (match.expired && match.error) {
      diagnosis = '<p>Routing failed. ' + esc(routeDiagnosis(match.failure, true)) + '</p>';
    } else if (drive && (match.error || match.place_warning)) {
      diagnosis = '<p>' + esc(routeDiagnosis(match.failure || match.place_warning, match.expired)) + '</p>';
    }
    return diagnosis + '<p>' + esc(projection) + '</p><p>Last attempt ' +
      esc(this.eventTime(match.last_attempt) || 'unknown') + '. ' + esc(retry) + '</p>';
  }

  open(drive = null, start = null, end = null) {
    if (!this.state || !this.info.editable) return;
    const series = drive?.series && this.series?.[drive.series];
    this.target = {calendar: this.info.calendar, event_id: drive?.event_id, revision: drive?.revision,
      series_revision: series?.revision};
    this.current = drive ? structuredClone(drive) : null;
    this.selectedPlaces = {};
    this.tokens = {};
    this.searchSequence = {};
    const begin = start || new Date(Date.parse(this.state.now) + 86400000).toISOString();
    const finish = end || new Date(Date.parse(begin) + 3600000).toISOString();
    const previous = [...this.info.trips, ...(this.extra || [])].filter(item => Date.parse(item.end) <=
      Date.parse(begin)).sort((a, b) => Date.parse(b.end) - Date.parse(a.end))[0];
    const values = {
      mode: drive?.mode || 'routed',
      origin: drive?.origin || previous?.destination || 'Home',
      destination: drive?.destination || '',
      timing: drive?.timing || 'fixed',
      start: localDateTime(drive?.start || begin, this.state.policy.timezone),
      end: localDateTime(drive?.end || finish, this.state.policy.timezone),
      manual_km: drive?.manual_km ?? '',
      repeat: 'no',
      scope: 'occurrence'
    };
    this.form.reset();
    for (const [key, value] of Object.entries(values)) this.form.elements[key].value = value;
    for (const key of ['start', 'end']) {
      this.picker.setValue(this.form.elements[key], drive?.[key] || (key === 'start' ? begin : finish));
    }
    const rule = series?.rule;
    this.picker.setValue(this.form.elements.until, rule?.until);
    if (rule) {
      this.form.elements.weeks.value = rule.weeks;
      rule.weekdays.forEach(day => this.form.elements['day' + day].checked = true);
    }
    this.root.querySelector('[data-title]').textContent = drive ? 'Edit drive' : 'New drive';
    this.form.querySelector('[data-scope]').hidden = !rule;
    this.form.elements.reverse_recurring.closest('label').hidden = !rule;
    this.form.querySelector('[data-repeat]').hidden = !!drive && !drive.series;
    this.form.querySelector('[data-delete]').hidden = this.form.querySelector('[data-reverse]').hidden = !drive;
    this.form.querySelector('[data-reverse-options]').hidden = true;
    this.form.querySelector('[data-form-error]').textContent = '';
    const route = drive && this.info.resolved[drive.id];
    this.form.querySelector('[data-route-detail]').textContent = route?.distance_km != null ?
      `${route.error ? 'Last valid planning data' : 'Saved planning distance'}: ${Number(route.distance_km).toFixed(1)} km · ${(route.distance_km*this.state.policy.consumption_kwh_per_100km/100).toFixed(1)} kWh driving.${route.calculated_km != null ? ' Calculated route: '+Number(route.calculated_km).toFixed(1)+' km.' : ''} Changes are calculated after Save.` :
      'Distance and driving energy are calculated after Save.';
    this.form.querySelectorAll('[data-results]').forEach(node => node.replaceChildren());
    this.toggle();
    if (!this.editor.open) this.editor.showModal();
    this.renderStatus();
    this.editor.scrollTop = 0;
  }

  toggle() {
    const f = this.form.elements,
      distance = f.mode.value === 'distance_only';
    if (distance) f.timing.value = 'fixed';
    f.timing.disabled = distance;
    this.form.querySelectorAll('[data-endpoint]').forEach(node => node.hidden = distance);
    for (const key of ['origin', 'destination']) f[key].required = !distance;
    f.manual_km.required = distance;
    for (const key of ['start', 'end']) {
      const visible = f.timing.value === 'fixed' || (key === 'start' && f.timing.value === 'depart') || (key ===
        'end' && f.timing.value === 'arrive');
      this.form.querySelector(`[data-time="${key}"]`).hidden = !visible;
      f[key].required = visible;
      this.picker.fields.get(f[key]).required = visible;
    }
    this.form.querySelector('[data-rule]').hidden = f.repeat.value !== 'yes' && f.scope.value !== 'following';
  }

  instant(key) {
    return this.picker.instant(this.form.elements[key]);
  }

  async save() {
    const f = this.form.elements,
      timing = f.timing.value;
    let start, end;
    if (timing === 'depart') {
      start = this.instant('start');
      end = new Date(Date.parse(start) + 3600000).toISOString();
    } else if (timing === 'arrive') {
      end = this.instant('end');
      start = new Date(Date.parse(end) - 3600000).toISOString();
    } else {
      start = this.instant('start');
      end = this.instant('end');
    }
    const body = {
      ...this.target,
      mode: f.mode.value,
      timing,
      start,
      end,
      origin: f.origin.value.trim(),
      destination: f.destination.value.trim(),
      manual_km: f.manual_km.value === '' ? null : Number(f.manual_km.value),
      origin_city: this.selectedPlaces.origin?.city || (f.origin.value.trim() === this.current?.origin ? this
        .current?.origin_city : '') || '',
      destination_city: this.selectedPlaces.destination?.city || (f.destination.value.trim() === this.current
        ?.destination ? this.current?.destination_city : '') || ''
    };
    if (f.repeat.value === 'yes' || f.scope.value === 'following') {
      body.rule = {
        weeks: Number(f.weeks.value),
        until: f.until.value || null,
        weekdays: Array.from({
          length: 7
        }, (_, i) => i).filter(i => f['day' + i].checked)
      };
      body.scope = f.scope.value;
      const originalRule = this.current?.series && this.series?.[this.current.series]?.rule;
      if (originalRule?.week_start != null) body.rule.week_start = originalRule.week_start;
    }
    await this.api(this.current ? `ev/drives/${this.current.id}` : 'ev/drives', 'POST', body);
    this.editor.close();
    await this.reload();
  }

  async move(change) {
    this.gestureActive = false;
    const original = this.events.get(change.event.id)?.drive;
    if (this.busy || !original || !this.info.editable) {
      change.revert();
      return;
    }
    this.pending = true;
    try {
      await this.api(`ev/drives/${original.id}`, 'POST', {
        calendar: this.info.calendar, event_id: original.event_id, revision: original.revision,
        timing: 'fixed',
        start: change.event.start.toISOString(),
        end: change.event.end.toISOString()
      });
      await this.reload();
    } catch (error) {
      change.revert();
      this.root.querySelector('[data-error]').textContent = error.message;
    } finally {
      this.pending = false;
    }
  }

  async search(key) {
    const token = this.tokens[key] ||= crypto.randomUUID(),
      text = this.form.elements[key].value;
    const sequence = (this.searchSequence[key] || 0) + 1;
    this.searchSequence[key] = sequence;
    const {
      result
    } = await this.api('ev/places', 'POST', {
      text,
      token
    });
    if (this.searchSequence[key] !== sequence || this.form.elements[key].value !== text) return;
    const list = this.form.querySelector(`[data-results="${key}"]`);
    list.replaceChildren();
    for (const item of result) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = item.label;
      button.onclick = () => this.perform(async () => {
        const {
          result: place
        } = await this.api('ev/places', 'POST', {
          id: item.id,
          token
        });
        if (!this.editor.open || this.form.elements[key].value !== text) return;
        this.form.elements[key].value = place.address;
        this.selectedPlaces[key] = place;
        delete this.tokens[key];
        list.replaceChildren();
      }, true);
      list.append(button);
    }
    const attribution = document.createElement('small');
    attribution.textContent = 'Google Maps';
    attribution.className = 'trip-maps-attribution';
    attribution.setAttribute('translate','no');
    list.append(attribution);
  }

  openConnection() {
    const oauth = this.info?.oauth || {};
    for (const key of ['client_id', 'redirect_uri', 'webhook_uri']) this.connectionForm.elements[key].value = oauth[
      key] || '';
    this.connectionForm.elements.client_secret.value = '';
    this.connection.showModal();
  }

  async listCalendars() {
    const {
      calendars
    } = await this.api('ev/calendar', 'POST', {
      action: 'calendars'
    });
    const calendarLabel = item => esc(item.summaryOverride?.trim() || item.summary);
    const writableOptions = calendars.filter(item => ['owner', 'writer'].includes(item.accessRole)).map(item =>
      `<option value="${esc(item.id)}"${item.id === this.info.calendar ? ' selected' : ''}>${calendarLabel(item)}</option>`
    ).join('');
    const options = calendars.map(item =>
      `<fieldset class="trip-source"><legend>${calendarLabel(item)}</legend>
        <label><input type="checkbox" data-visible value="${esc(item.id)}"${this.info.selected.includes(item.id) ? ' checked' : ''}> Include appointments</label>
        ${['reader', 'writer', 'owner'].includes(item.accessRole) ?
          `<label><input type="checkbox" data-referee value="${esc(item.id)}"${(this.info.referee_selected || []).includes(item.id) ? ' checked' : ''}> Referee calendar</label>` : ''}
      </fieldset>`
    ).join('');
    const list = this.connectionForm.querySelector('[data-calendar-list]');
    list.innerHTML = `<label>Dedicated writable EV calendar<select name="ev_calendar">${writableOptions}</select></label>${options}`;
    const destination = list.querySelector('[name="ev_calendar"]');
    const restrictDestination = () => {
      for (const input of list.querySelectorAll('[data-referee]')) {
        input.disabled = input.value === destination.value;
        if (input.disabled) input.checked = false;
      }
    };
    destination.onchange = restrictDestination;
    restrictDestination();
  }

  dispose() {
    this.lifecycle.abort();
    this.disposed = true;
    this.sequence++;
    this.calendar?.destroy();
  }
}
