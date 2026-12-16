// Site pages (My quizzes, game history, game report, profile): local dates, result bars, delete confirmation.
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

// <time data-relative> shows "2 days ago" (full date on hover), <time data-date> the full local date.
// data-key wraps the text in a string with a {time} placeholder.
for (const node of document.querySelectorAll('time[data-relative], time[data-date]')) {
  const raw = node.getAttribute('datetime');
  // Naive ISO strings from the server are UTC: without a zone, JS would read them as local time.
  const date = new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(raw) ? raw : `${raw}Z`);
  if (Number.isNaN(date.getTime())) continue;
  const isRelative = 'relative' in node.dataset;
  const text = isRelative ? relative(date) : full.format(date);
  node.textContent = node.dataset.key ? t(node.dataset.key, { time: text }) : text;
  if (isRelative) node.title = full.format(date);
}

// Report bars: data-share (0 to 1) becomes the --share width.
for (const bar of document.querySelectorAll('[data-share]')) bar.style.setProperty('--share', bar.dataset.share);

// Delete forms ask first: data-confirm names the <dialog>, data-confirm-title (optional) sets its heading.
document.addEventListener('submit', async (e) => {
  const form = e.target.closest('form[data-confirm]');
  if (!form) return;
  e.preventDefault();
  const dialog = $(form.dataset.confirm);
  if (form.dataset.confirmTitle) dialog.querySelector('.modal__title').textContent = form.dataset.confirmTitle;
  if (await confirmDialog(dialog)) form.submit();
});
