// "My quizzes": relative "Edited ..." times and the delete confirmation.
import { t, $, confirmDialog } from './common.js';

const lang = document.documentElement.lang || 'en';
const rtf = new Intl.RelativeTimeFormat(lang, { numeric: 'auto' });
const full = new Intl.DateTimeFormat(lang, { dateStyle: 'medium', timeStyle: 'short' });
const STEPS = [[60, 'second'], [60, 'minute'], [24, 'hour'], [7, 'day'], [4.35, 'week'], [12, 'month'], [Infinity, 'year']];

function relative(date) {
  let n = Math.min(0, date.getTime() - Date.now()) / 1000; // clock skew: never "in 5 seconds"
  for (const [size, unit] of STEPS) {
    if (Math.abs(n) < size) return rtf.format(Math.round(n), unit);
    n /= size;
  }
  return '';
}

for (const node of document.querySelectorAll('time[data-relative]')) {
  const raw = node.getAttribute('datetime');
  // Naive ISO strings from the server are UTC: without a zone, JS would read them as local time.
  const date = new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(raw) ? raw : `${raw}Z`);
  if (Number.isNaN(date.getTime())) continue;
  node.textContent = t('dash.edited', { time: relative(date) });
  node.title = full.format(date);
}

const dialog = $('delete-dialog');
document.addEventListener('submit', async (e) => {
  const form = e.target.closest('[data-confirm-delete]');
  if (!form) return;
  e.preventDefault();
  $('delete-title').textContent = t('dash.delete_title', { title: form.dataset.title });
  if (await confirmDialog(dialog)) form.submit();
});
