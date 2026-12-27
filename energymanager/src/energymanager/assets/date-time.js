const formatter = new Map();
const unknownTime = 'Unknown time';

export function localDateTime(instant, zone) {
  if (!formatter.has(zone)) formatter.set(zone, new Intl.DateTimeFormat('en-CA', {
    timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  }));
  const parts = Object.fromEntries(formatter.get(zone).formatToParts(new Date(instant))
    .map(part => [part.type, part.value]));
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
}

export function dayFirst(value) {
  return value.replace(/^(\d{4})-(\d{2})-(\d{2})T?/, '$3/$2/$1 ').trim();
}

export function parseDayFirst(value) {
  const match = /^(\d{2})\/(\d{2})\/(\d{4}) (\d{2}):(\d{2})$/.exec(value.trim());
  return match ? `${match[3]}-${match[2]}-${match[1]}T${match[4]}:${match[5]}` : '';
}

// UI dates are always installation-local. Keep the original instant for edits and exports.
export function localStamp(instant, zone, seconds = false) {
  const date = new Date(instant);
  if (instant == null || !Number.isFinite(date.getTime())) return unknownTime;
  const stamp = dayFirst(localDateTime(date, zone));
  return seconds ? stamp + ':' + String(date.getUTCSeconds()).padStart(2, '0') : stamp;
}

export function localClock(instant, zone, seconds = false) {
  const stamp = localStamp(instant, zone, seconds);
  return stamp === unknownTime ? stamp : stamp.slice(11);
}

function omitSameDate(stamp, reference) {
  return stamp !== unknownTime && stamp.slice(0, 10) === reference.slice(0, 10) ? stamp.slice(11) : stamp;
}

export function contextualTime(instant, zone, reference, seconds = false) {
  return omitSameDate(localStamp(instant, zone, seconds), localStamp(reference, zone));
}

export function localRange(start, end, zone, seconds = false) {
  const duration = Math.abs(new Date(end) - new Date(start));
  const precise = seconds || (duration > 0 && duration < 60000);
  const from = localStamp(start, zone, precise);
  return from + ' – ' + omitSameDate(localStamp(end, zone, precise), from);
}

// A sensor can supply a clock reading, a calendar date, or an instant with an offset.
// A wall time without an offset already refers to the installation's calendar.
export function readingTime(value, zone, clockOnly = false) {
  const text = String(value ?? '').trim().replace(/^(\d{4}-\d\d-\d\d) /, '$1T');
  if (/^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?$/.test(text)) return text.slice(0, 5);
  if (validLocal(text + 'T00:00')) return clockOnly ? null : dayFirst(text);
  if (!validLocal(text.slice(0, 16))) return null;
  if (text.length === 16 || /^:[0-5]\d(?:\.\d+)?$/.test(text.slice(16)))
    return clockOnly ? text.slice(11, 16) : dayFirst(text.slice(0, 16));
  if (!/(Z|[+-]\d\d:?\d\d)$/.test(text) || !Number.isFinite(Date.parse(text))) return null;
  return clockOnly ? localClock(text, zone) : localStamp(text, zone);
}

// Only use this on displayed messages and evidence, never on a saved document.
export function localText(value, zone, seconds = false) {
  const timestamp = /\b\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?\b/g;
  return String(value ?? '').replace(timestamp, match => {
    const local = match.replace(' ', 'T');
    if (/(?:Z|[+-]\d\d:?\d\d)$/.test(local)) return localStamp(local, zone, seconds);
    return dayFirst(local.slice(0, seconds ? 19 : 16));
  });
}

export function validLocal(value) {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) return false;
  const [year, month, day, hour, minute] = value.split(/[-T:]/).map(Number);
  const date = new Date(Date.UTC(year, month - 1, day, hour, minute));
  return year >= 1900 && year <= 9999 && date.toISOString().slice(0, 16) === value;
}

// A clock change can give a local time zero, one or two real instants.
export function localInstants(value, zone) {
  if (!validLocal(value)) return [];
  const nominal = Date.parse(value + 'Z');
  const offsets = new Set();
  for (const hours of [-36, -24, -12, 0, 12, 24, 36]) {
    const sample = nominal + hours * 3600000;
    offsets.add(Date.parse(localDateTime(sample, zone) + 'Z') - sample);
  }
  return [...offsets].map(offset => nominal - offset)
    .filter(instant => localDateTime(instant, zone) === value)
    .sort((a, b) => a - b).map(instant => new Date(instant).toISOString());
}

// Keep an unchanged stored instant, including the later hour when clocks go back.
// New wall-clock entries use the earliest match. Spring gaps have no match.
export function localInstant(value, zone, saved) {
  if (saved && localDateTime(saved, zone) === value) return saved;
  return localInstants(value, zone)[0];
}

export function monthDays(year, month) {
  const first = new Date(Date.UTC(year, month - 1, 1));
  const padding = (first.getUTCDay() + 6) % 7;
  const count = new Date(Date.UTC(year, month, 0)).getUTCDate();
  return Array.from({length: Math.ceil((padding + count) / 7) * 7}, (_, index) =>
    index >= padding && index < padding + count ? index - padding + 1 : null);
}

export function clockValue(x, y, part) {
  const angle = (Math.atan2(x, -y) + Math.PI * 2) % (Math.PI * 2);
  if (part === 'minute') return Math.round(angle / (Math.PI * 2) * 60) % 60;
  const hour = Math.round(angle / (Math.PI * 2) * 12) % 12;
  return Math.hypot(x, y) < 80 ? (hour === 0 ? 0 : hour + 12) : (hour || 12);
}
