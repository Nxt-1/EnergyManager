import {contextualTime, dayFirst, localClock, localStamp} from './date-time.js';

const zone = 'Europe/Brussels';
const hour = 3600000;
const modeKey = 'energymanager.market.mode.v1';
const clock = time => localClock(time, zone);
const stamp = slot => slot ? `${clock(slot.start)} – ${contextualTime(slot.end, zone, slot.start)}` : 'No price';
const price = value => Number.isFinite(value) ? value.toFixed(2) : '—';
const dayOffset = (day, offset) => new Date(Date.parse(day) + offset * 24 * hour).toISOString().slice(0, 10);
const variable = {gsc: 'Green certificates (GSC)', wkk: 'Cogeneration (WKK)', excise: 'Excise',
  contribution: 'Energy contribution', network: 'Distribution and transmission'};
const annual = {fixed: 'Supplier fee', management: 'Data management', capacity: 'Capacity charge'};
const units = key => key === 'capacity' ? '€/kW/year' : key in annual ? '€/year' :
  key === 'vat' ? '%' : key === 'multiplier' ? '×' : 'c€/kWh';

export function breakdown(p, t) {
  const supplier = p * t.multiplier + t.margin;
  const vat = supplier * t.vat / 100;
  const total = Object.keys(variable).reduce((sum, key) => sum + t[key], supplier + vat);
  return {supplier, vat, total};
}

export function deliverySlots(days, tariff) {
  return days.flatMap((day, index) => {
    const length = day.minutes * 60000;
    return day.eur_mwh.map((raw, i) => {
      const start = Date.parse(day.start) + i * length;
      const wholesale = Number.isFinite(raw) ? raw / 10 : null;
      const value = tariff && wholesale !== null ? breakdown(wholesale, tariff).total : wholesale;
      return {day: index, start, end: start + length, value, wholesale};
    });
  });
}

// Durations are elapsed time, including on clock changes and across the hourly auction cutover.
export function cheapest(slots, hours, from) {
  let best = null;
  const duration = hours * hour;
  for (let i = 0; i < slots.length; i++) {
    const start = slots[i].start;
    if (start < from) continue;
    let end = start, cost = 0;
    for (let j = i; j < slots.length && end < start + duration; j++) {
      const slot = slots[j];
      if (slot.start !== end || slot.value === null) break;
      cost += slot.value * (slot.end - end);
      end = slot.end;
    }
    if (end === start + duration && (!best || cost / duration < best.value)) {
      best = {start, end, value: cost / duration, day: slots[i].day};
    }
  }
  return best;
}

function daily(slots, index) {
  const day = slots.filter(s => s.day === index);
  const valid = day.filter(s => s.value !== null);
  const average = valid.length ? valid.reduce((sum, s) => sum + s.value, 0) / valid.length : null;
  valid.sort((a, b) => a.value - b.value);
  return {low: valid[0], high: valid.at(-1), average, count: valid.length, missing: day.length - valid.length};
}

export function publication(state, now, missing) {
  if (state === 'complete') return 'Tomorrow published';
  if (state === 'retry') return 'Tomorrow · retry pending';
  if (state === 'partial') return missing ? `Tomorrow partial · ${missing} missing` : 'Tomorrow partial';
  if (state !== 'awaiting publication') return 'Tomorrow unavailable';
  return clock(now) < '13:30' ? 'Tomorrow · expected at 13:00' : 'Tomorrow · awaiting publication';
}

function tomorrowHeading(state, now, day) {
  if (!day.missing) return 'Tomorrow';
  if (day.count) {
    const partial = publication('partial', now, day.missing);
    return state === 'retry' ? partial + ' · retry pending' : partial;
  }
  return publication(state === 'complete' ? null : state, now);
}

function drawChart(svg, slots, now, best, current, boundary) {
  const width = svg.clientWidth;
  if (!width || !slots.length) return;
  const left = 44, right = width - 12, top = 29, bottom = 216;
  const start = slots[0].start, end = slots.at(-1).end;
  const x = t => left + (t - start) / (end - start) * (right - left);
  const values = slots.map(s => s.value).filter(Number.isFinite);
  const min = Math.min(0, ...values), max = Math.max(0, ...values);
  const rough = (max - min || 1) / 7;
  const scale = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].find(v => v * scale >= rough) * scale;
  const low = Math.floor(min / step), high = max === min ? 5 : Math.ceil(max / step);
  const y = v => bottom - (v / step - low) / (high - low) * (bottom - top);
  const text = (cx, cy, label, align = 'middle') =>
    `<text x="${cx}" y="${cy}" text-anchor="${align}">${label}</text>`;
  const line = (x1, y1, x2, y2, color, dash = '') =>
    `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${color}" stroke-dasharray="${dash}"/>`;
  let chart = text(0, 15, 'c€/kWh', 'start');
  for (let tick = low; tick <= high; tick++) {
    const h = y(tick * step);
    chart += line(left, h, right, h, tick ? 'var(--line)' : 'var(--muted)', tick ? '3 3' : '') +
      text(left - 7, h + 4, Number((tick * step).toPrecision(5)), 'end');
  }
  for (const s of slots) {
    const time = clock(s.start);
    if (time.endsWith(':00') && Number(time.slice(0, 2)) % (width < 560 ? 12 : 6) === 0)
      chart += text(x(s.start), bottom + 21, time, s.start === start ? 'start' : 'middle');
  }
  chart += text(right, bottom + 21, '00:00', 'end') +
    line(x(boundary), top, x(boundary), bottom, 'var(--muted)', '4 4');
  if (best) {
    const a = x(best.start), b = x(best.end);
    chart += `<rect x="${a}" y="${top}" width="${b-a}" height="${bottom-top}" fill="var(--best)" opacity=".16"/>` +
      line(a, top, b, top, 'var(--best)');
    if (width > 520 && (!current || Math.abs(x(now) - (a+b)/2) > 68))
      chart += text(Math.min(right - 23, (a+b)/2), 16, `Best ${(best.end-best.start)/hour}h`);
  }
  let previous = null;
  for (const s of slots) {
    const a = x(s.start), b = x(s.end);
    if (s.value === null) {
      previous = null;
      continue;
    }
    const color = s.value < 0 ? 'var(--negative)' : 'var(--curve)';
    const h = y(s.value);
    chart += `<rect x="${a}" width="${b-a}" y="${Math.min(y(0), h)}" height="${Math.abs(y(0)-h)}"
      fill="${color}" opacity=".12"/><path d="M${a} ${previous ?? h} V${h} H${b}" fill="none"
      stroke="${color}" stroke-width="2" stroke-linejoin="round"/>`;
    previous = h;
  }
  if (current) {
    const a = x(now);
    chart += line(a, top - 4, a, bottom, 'currentColor', '4 3') +
      text(Math.max(84, a), 16, 'Now ' + clock(now));
    if (current.value !== null)
      chart += `<circle cx="${a}" cy="${y(current.value)}" r="4" fill="currentColor" stroke="var(--surface)"/>`;
  }
  svg.innerHTML = chart;
}

const tariffFields = fields => Object.entries(fields).map(([key, label]) =>
  `<label>${label} <small>${units(key)}</small><input type="number" step="any" name="${key}" required
    ${key === 'vat' ? 'min="0" max="100"' : ''}></label>`).join('');

const template = `<section data-main>
  <div class="market-row market-title"><div><h2>Electricity market</h2>
    <span data-mode></span> <button class="diagnostic-nav" data-cost hidden>Breakdown →</button></div>
    <div class="market-actions"><div class="market-group"><button data-wholesale>Wholesale</button>
      <button data-import>My tariff</button></div>
    <div class="market-group"><button data-prev aria-label="Previous day">‹</button>
      <button data-today>Today</button><button data-next aria-label="Next day">›</button></div></div></div>
  <article class="card">
    <div class="market-stats" data-metrics></div>
    <div class="market-days" data-days></div>
    <div class="market-chart"><svg data-chart tabindex="0" role="slider" aria-label="Inspect delivery price"
      aria-valuemin="0"></svg><output data-tip hidden></output></div>
    <div class="market-row market-legend"><span data-series></span><span data-best></span></div>
  </article>
  <article class="card"><div class="market-row"><h2 data-periods></h2><small>Average price · c€/kWh</small></div>
    <div class="market-windows">${[1,2,4].map(h => `<button data-hours="${h}"></button>`).join('')}</div>
  </article>
</section>
<p data-status role="status"></p><button data-reload hidden>Retry</button>
<section data-detail hidden>
  <div class="market-row market-title"><h2>Price breakdown</h2>
    <button class="diagnostic-nav" data-back>← Back to market</button></div>
  <article class="card"><div class="market-row"><h2>Estimated import price</h2><small data-slot></small></div>
    <div data-breakdown></div><h3>Billed separately</h3><div data-annual></div>
  </article>
</section>
<section data-settings hidden>
  <article class="card">
    <div class="market-row"><h2>Dynamic tariff settings</h2><button data-edit>Edit tariff</button></div>
    <p>Energie.be · Elektriciteit dynamisch online · December 2026 · Fluvius Antwerpen</p>
    <small data-saved></small>
    <form hidden>
      <p>These estimates apply to all dates until you change them. Planning and control keep their own rates.</p>
      <fieldset><legend>Supplier</legend><div class="tariff-grid">
        ${tariffFields({multiplier: 'Wholesale multiplier', margin: 'Supplier margin', vat: 'VAT on supplier price'})}
      </div></fieldset>
      <fieldset><legend>Other charges including VAT</legend><div class="tariff-grid">${tariffFields(variable)}</div></fieldset>
      <fieldset><legend>Billed separately</legend><div class="tariff-grid">${tariffFields(annual)}</div></fieldset>
      <div class="market-actions"><button type="button" data-reset>Use preset</button>
        <button type="button" data-cancel>Cancel</button><button class="primary">Save tariff</button></div>
      <p data-error role="alert" class="error"></p>
    </form>
  </article>
</section>`;
export class MarketPage {
  constructor(root, api, signal) {
    this.root = root;
    this.api = api;
    root.innerHTML = template;
    const get = this.get = name => root.querySelector(`[data-${name}]`);
    this.form = root.querySelector('form');
    this.visible = false;
    this.hours = 2;
    this.request = 0;
    this.today = true;
    try {
      this.tariff = globalThis.localStorage?.getItem(modeKey) === 'tariff';
    } catch {
      this.tariff = false;
    }
    get('main').hidden = true;
    get('wholesale').onclick = () => this.setMode(false);
    get('import').onclick = () => this.setMode(true);
    get('prev').onclick = () => this.load(dayOffset(this.data.day, -1));
    get('next').onclick = () => this.load(dayOffset(this.data.day, 1));
    get('today').onclick = () => this.load();
    get('reload').onclick = () => this.load(this.failedDay);
    get('cost').onclick = () => this.showDetail(true);
    get('back').onclick = () => this.showDetail(false);
    get('edit').onclick = () => {
      this.request++;
      this.loading = false;
      get('reload').hidden = true;
      this.editing = this.data.tariff;
      this.fill(this.editing.values);
      this.form.hidden = false;
      get('edit').hidden = true;
      get('back').disabled = true;
      this.form.elements.multiplier.focus();
    };
    get('reset').onclick = () => this.fill(this.editing.preset);
    get('cancel').onclick = () => {
      this.finishEditing();
      this.load(this.selected, true);
    };
    this.form.oninput = () => this.renderBreakdown();
    this.form.onsubmit = event => {
      event.preventDefault();
      this.save();
    };
    for (const button of root.querySelectorAll('[data-hours]')) {
      button.onclick = () => {
        this.hours = Number(button.dataset.hours);
        this.render();
      };
    }
    const svg = get('chart');
    const inspect = event => {
      if (!this.slots?.length) return;
      const ratio = (event.clientX - svg.getBoundingClientRect().left - 44) / (svg.clientWidth - 56);
      const start = this.slots[0].start, end = this.slots.at(-1).end;
      const at = start + Math.max(0, Math.min(1, ratio)) * (end - start);
      this.inspect(this.slots.findIndex(slot => slot.end > at), true);
    };
    svg.onpointermove = svg.onpointerdown = inspect;
    svg.onfocus = () => this.inspect(this.index, true);
    svg.onblur = svg.onpointerleave = () => { get('tip').hidden = true; };
    svg.onkeydown = event => {
      const moves = {ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1};
      if (event.key === 'Escape') get('tip').hidden = true;
      else if (event.key in moves || ['Home', 'End'].includes(event.key)) {
        event.preventDefault();
        const index = event.key === 'Home' ? 0 : event.key === 'End' ? this.slots.length-1 :
          Math.max(0, this.index + moves[event.key]);
        this.inspect(index, true);
      }
    };
    const observer = new ResizeObserver(() => this.draw());
    observer.observe(svg);
    const timer = setInterval(() => {
      if (!root.hidden && !this.loading && !this.editing && get('detail').hidden) this.load(this.selected, true);
    }, 60000);
    signal.addEventListener('abort', () => {
      observer.disconnect();
      clearInterval(timer);
      this.request++;
    }, {once: true});
  }

  setVisible(visible) {
    if (this.visible === visible) return;
    this.visible = visible;
    this.root.hidden = !visible;
    if (visible && !this.editing) this.load(this.selected);
  }

  async load(day, refresh = false) {
    const id = ++this.request, get = this.get;
    this.loading = true;
    get('reload').hidden = true;
    if (!refresh) get('status').textContent = 'Loading market prices…';
    try {
      const data = await this.api(day ? 'market?day=' + day : 'market');
      if (id !== this.request) return;
      if (this.data?.day !== data.day) this.index = undefined;
      this.data = data;
      this.today = data.today === data.day;
      this.selected = this.today ? undefined : day;
      get('status').textContent = data.enabled ? '' : 'Market prices require the PostgreSQL Elia archive.';
      this.render();
    } catch (error) {
      if (id !== this.request) return;
      this.failedDay = day;
      if (this.today && this.data?.publication === 'awaiting publication') {
        this.data.publication = null;
        this.render();
      }
      get('status').textContent = error.message;
      get('reload').hidden = false;
    } finally {
      if (id === this.request) this.loading = false;
    }
  }

  setMode(tariff) {
    this.tariff = tariff;
    try {
      globalThis.localStorage?.setItem(modeKey, tariff ? 'tariff' : 'wholesale');
    } catch {
      // Storage can be blocked or full. Keep the selection for this page.
    }
    this.render();
  }

  showDetail(open) {
    this.get('main').hidden = open || !this.data.enabled;
    this.get('tip').hidden = true;
    this.get('detail').hidden = !open;
    this.get('settings').hidden = !open && this.data.enabled;
    if (open) this.renderBreakdown();
    else this.load(this.selected, true);
    this.get(open ? 'back' : 'cost').focus();
  }

  inspect(index, show) {
    const slots = this.slots;
    if (!slots?.length) return;
    this.index = index < 0 ? slots.length-1 : Math.min(index, slots.length-1);
    const s = slots[this.index], svg = this.get('chart'), tip = this.get('tip');
    const label = dayFirst(this.data.days[s.day].date) + ' · ' + stamp(s) + ' · ' +
      (s.value === null ? 'No price' : price(s.value) + ' c€/kWh');
    svg.setAttribute('aria-valuemax', slots.length-1);
    svg.setAttribute('aria-valuenow', this.index);
    svg.setAttribute('aria-valuetext', label);
    tip.textContent = label;
    tip.hidden = !show;
    const ratio = (s.start - slots[0].start) / (slots.at(-1).end - slots[0].start);
    tip.style[ratio < .5 ? 'left' : 'right'] = 'auto';
    tip.style[ratio < .5 ? 'right' : 'left'] = '5%';
  }

  draw() {
    if (!this.root.hidden && !this.get('main').hidden && this.slots?.length)
      drawChart(this.get('chart'), this.slots, this.now, this.best, this.current, Date.parse(this.data.days[1].start));
  }

  render() {
    const data = this.data, get = this.get;
    const detail = !get('detail').hidden;
    get('main').hidden = detail || !data.enabled;
    get('settings').hidden = !detail && data.enabled;
    get('saved').textContent = data.tariff.saved_at ? 'Custom values saved ' + localStamp(data.tariff.saved_at, this.zone || zone) :
      'Using the original preset';
    if (!data.enabled) return;
    this.now = Date.parse(data.now);
    this.slots = deliverySlots(data.days, this.tariff ? data.tariff.values : null);
    this.current = this.slots.find(s => s.start <= this.now && this.now < s.end);
    const first = daily(this.slots, 0), second = daily(this.slots, 1);
    const label = i => this.today ? ['Today', 'Tomorrow'][i] : dayFirst(data.days[i].date);
    const initial = this.today ? this.current : this.slots.find(s => s.value !== null);
    this.inspect(this.index ?? Math.max(0, this.slots.indexOf(initial)), !get('tip').hidden);
    get('prev').disabled = data.day === data.earliest;
    get('next').disabled = get('today').disabled = this.today;
    get('today').textContent = this.today ? 'Today' : 'Back to today';
    get('wholesale').setAttribute('aria-pressed', String(!this.tariff));
    get('import').setAttribute('aria-pressed', String(!!this.tariff));
    get('cost').hidden = !this.tariff;
    get('mode').textContent = this.tariff ? 'Estimated import price' : 'Belgium · Day-ahead wholesale prices';
    get('series').textContent = this.tariff ? 'Estimated import price' : 'Wholesale price';
    const stat = (title, value, note) => `<div><span>${title}</span><div><b>${price(value)}</b> c€/kWh</div>
      <small>${note}</small></div>`;
    const average = (day, title, caption) => stat(title, day.average,
      day.missing ? `${day.count} of ${day.count + day.missing} intervals · ${day.missing} missing` : caption);
    get('metrics').innerHTML = (this.today ?
      stat('Current price', this.current?.value, stamp(this.current)) : average(first, 'Average', label(0))) +
      stat('Lowest', first.low?.value, stamp(first.low)) +
      (this.today ? average(first, 'Average', `Today · ${first.count * data.days[0].minutes / 60} hours`) :
        average(second, 'Next day avg.', label(1))) +
      stat('Highest', first.high?.value, stamp(first.high));
    const headings = get('days');
    // Match the plot's elapsed-time split even on 23- and 25-hour delivery days.
    headings.style.gridTemplateColumns = data.days.map(d => d.minutes * d.eur_mwh.length + 'fr').join(' ');
    const tomorrow = this.today ? tomorrowHeading(data.publication, this.now, second) : label(1);
    headings.innerHTML = `<span>${label(0)}</span><span>${tomorrow}</span>`;
    get('periods').textContent = this.today ? 'Cheapest upcoming periods' : 'Cheapest periods in view';
    for (const button of this.root.querySelectorAll('[data-hours]')) {
      const hours = Number(button.dataset.hours), selected = hours === this.hours;
      const best = cheapest(this.slots, hours, this.today ? this.now : 0);
      const duration = hours + (hours === 1 ? ' hour' : ' hours');
      if (selected) {
        this.best = best;
        get('best').textContent = 'Cheapest ' + duration;
        get('best').hidden = !best;
      }
      button.setAttribute('aria-pressed', String(selected && !!best));
      button.disabled = !best;
      button.innerHTML = `<span>${duration}</span>` + (best ?
        `<strong>${stamp(best)}</strong><small>${label(best.day)} · ${price(best.value)} c€/kWh</small>` :
        '<strong>Unavailable</strong>');
    }
    if (detail) this.renderBreakdown();
    this.draw();
  }

  fill(values) {
    for (const [field, value] of Object.entries(values)) this.form.elements.namedItem(field).value = value;
    this.renderBreakdown();
  }

  draft() {
    return Object.fromEntries([...new FormData(this.form)].map(([key, value]) => [key, value ? Number(value) : NaN]));
  }

  renderBreakdown() {
    const t = this.editing ? this.draft() : this.data.tariff.values;
    const slot = this.slots?.[this.index], p = slot?.wholesale;
    const row = (label, amount, unit = 'c€/kWh') =>
      `<div class="market-row"><span>${label}</span><span>${Number.isFinite(amount) ? Number(amount.toFixed(5)) : '—'} ${unit}</span></div>`;
    const {supplier, vat, total} = breakdown(p ?? NaN, t);
    const field = key => Number.isFinite(t[key]) ? t[key] : '—';
    this.get('slot').textContent = slot ? dayFirst(this.data.days[slot.day].date) + ' · ' + stamp(slot) : 'No price';
    this.get('breakdown').innerHTML = row('Wholesale reference', p) +
      row(`Supplier (${field('multiplier')} × wholesale + ${field('margin')})`, supplier) + row(`Supplier VAT (${field('vat')}%)`, vat) +
      Object.entries(variable).map(([key, label]) => row(label, t[key])).join('') +
      row('Estimated import price', total);
    this.get('annual').innerHTML = Object.entries(annual).map(([key,label]) => row(label, t[key], units(key))).join('');
  }

  finishEditing() {
    this.editing = null;
    this.form.hidden = true;
    this.get('edit').hidden = this.get('back').disabled = false;
    this.get('error').textContent = '';
    this.render();
    this.get('edit').focus();
  }

  async save() {
    const values = this.draft();
    this.request++;
    this.loading = false;
    const controls = this.form.querySelectorAll('input, button');
    for (const control of controls) control.disabled = true;
    try {
      this.data.tariff = await this.api('market/tariff', 'POST', {revision: this.editing.revision, values});
      this.finishEditing();
    } catch (error) {
      this.get('error').textContent = error.message;
    } finally {
      for (const control of controls) control.disabled = false;
    }
  }
}
