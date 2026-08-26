export const num = (n) => Number(n || 0).toLocaleString('en-IN');

export const money = (n) => '₹' + Number(n || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 });

const pad2 = (n) => String(n).padStart(2, '0');

export function greeting() {
  const h = new Date().getHours();
  return h < 12 ? 'Good morning' : h < 17 ? 'Good afternoon' : 'Good evening';
}

export function todayLine(pharmacy) {
  const d = new Date();
  const day = d.toLocaleDateString('en-GB', { weekday: 'long' }).toUpperCase();
  const date = d.toLocaleDateString('en-GB', { day: '2-digit', month: 'long', year: 'numeric' }).toUpperCase();
  const city = (pharmacy?.city || '').split(',')[0].trim().toUpperCase();
  return [day, date, city].filter(Boolean).join(' · ');
}

export function istTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z');
  if (isNaN(d)) return '—';
  return d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Kolkata' }) + ' IST';
}

export function remaining(iso) {
  const ms = new Date(iso) - new Date();
  if (isNaN(ms)) return { text: '—', hours: 999, over: false };
  const over = ms < 0;
  const h = Math.abs(ms) / 36e5;
  const text = h < 1 ? `${Math.floor(h * 60)} min` : h < 48 ? `${Math.floor(h)}h ${pad2(Math.floor((h % 1) * 60))}m` : `${Math.floor(h / 24)} days`;
  return { text: over ? `${text} overdue` : text, hours: h, over };
}

export function countdown(untilMs) {
  const s = Math.max(0, Math.round((untilMs - Date.now()) / 1000));
  return s >= 3600 ? `${Math.floor(s / 3600)}h ${pad2(Math.floor((s % 3600) / 60))}m` : `${Math.floor(s / 60)}m ${pad2(s % 60)}s`;
}

export const sevClass = (s) => ({ CRITICAL: 'c', HIGH: 'h', INFO: 'i' }[s] || 'n');
export const sevWord = (s) => ({ CRITICAL: 'Critical', HIGH: 'High', INFO: 'Watch' }[s] || s);

export const ledgerChip = (action) => ({ QUARANTINE: 'o', RETURN: 'i', ESCALATE: 'c', DISMISS: 'n' }[action] || 'p');
