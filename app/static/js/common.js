// Shared helpers for every page (game screens, dashboard, editor).
import { zzfx, ZZFX } from './vendor/zzfx.js';

// ---- i18n -----------------------------------------------------------------
const STRINGS = JSON.parse(document.getElementById('i18n-strings')?.textContent || '{}');

export function t(key, vars = {}) {
  const s = STRINGS[key] ?? key;
  return s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));
}

export function errorText(code) {
  return `error.${code}` in STRINGS ? t(`error.${code}`) : t('error.generic');
}

const numberFormat = new Intl.NumberFormat(document.documentElement.lang || 'en');
export const num = (n) => numberFormat.format(n);

// ---- DOM ------------------------------------------------------------------
export const $ = (id) => document.getElementById(id);

// Text goes in through textContent / append(string), never as HTML.
export function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') node.className = v;
    else if (k === 'text') node.textContent = v;
    else if (k === 'dataset') Object.assign(node.dataset, v);
    else node.setAttribute(k, v === true ? '' : String(v));
  }
  for (const c of [].concat(children)) if (c != null) node.append(c);
  return node;
}

export const cloneShape = (i) => $('tpl-shapes').content.querySelector(`[data-shape="${Number(i)}"]`).cloneNode(true);
export const cloneIcon = (name) => $('tpl-icons').content.querySelector(`[data-icon="${name}"]`).cloneNode(true);

export const reducedMotion = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

// Clear first so repeating the same sentence is announced again.
export function announce(region, text) {
  region.textContent = '';
  setTimeout(() => { region.textContent = text; }, 60);
}

// Display-only countdown: calls onFrame(msLeft) every frame until 0. Returns a stop function.
export function countdown(remainingMs, onFrame) {
  const end = performance.now() + Math.max(0, remainingMs);
  let raf = 0;
  const step = () => {
    const ms = Math.max(0, end - performance.now());
    onFrame(ms);
    if (ms > 0) raf = requestAnimationFrame(step);
  };
  step();
  return () => cancelAnimationFrame(raf);
}

// <form method="dialog"> sets returnValue from the clicked button.
export function confirmDialog(dialog) {
  return new Promise((resolve) => {
    dialog.returnValue = '';
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirm'), { once: true });
    dialog.showModal();
  });
}

// Site-wide behaviour (base.html loads this module on every page):
// flash dismiss buttons and show/hide password toggles.
document.addEventListener('click', (e) => {
  const dismiss = e.target.closest?.('[data-dismiss]');
  if (dismiss) {
    const box = dismiss.closest('.flashes');
    const next = dismiss.closest('.flash').nextElementSibling ?? dismiss.closest('.flash').previousElementSibling;
    dismiss.closest('.flash').remove();
    if (next) next.querySelector('[data-dismiss]').focus();
    else box.remove();
    return;
  }
  const toggle = e.target.closest?.('[data-password-toggle]');
  if (toggle) {
    const input = $(toggle.getAttribute('aria-controls'));
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    toggle.setAttribute('aria-pressed', String(show));
  }
});

// ---- storage --------------------------------------------------------------
export const store = {
  get(key) { try { return JSON.parse(localStorage.getItem(key)); } catch { return null; } },
  set(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private mode */ } },
  remove(key) { try { localStorage.removeItem(key); } catch { /* private mode */ } },
};

// XP an anonymous player can still claim: {token, xp, until}. Forgotten only once the server has
// the token (POST /claim redirects with this hash), so a failed request can be retried.
export const CLAIM_KEY = 'tapfire.claim';
if (location.hash === '#claimed') store.remove(CLAIM_KEY);

// ---- sound, mute, vibration -----------------------------------------------
const MUTE_KEY = 'tapfire.muted';
let muted = store.get(MUTE_KEY) === true;
export const isMuted = () => muted;

ZZFX.volume = 0.22;
// ZzFX parameters: volume, randomness, frequency, attack, sustain, release, shape, shapeCurve,
// slide, deltaSlide, pitchJump, pitchJumpTime
const SOUNDS = {
  join: [0.35, 0, 880, 0.005, 0.02, 0.1, 0, 1.5, 0, 0, 220, 0.03],
  tick: [0.25, 0, 1250, 0, 0.01, 0.04, 1, 2],
  correct: [0.5, 0, 523, 0.01, 0.1, 0.28, 0, 1.4, 0, 0, 262, 0.08],
  wrong: [0.45, 0, 240, 0.01, 0.12, 0.2, 1, 1, 0, 0, -60, 0.1],
  levelup: [0.5, 0, 392, 0.02, 0.22, 0.4, 0, 1.6, 0, 0, 392, 0.1],
  badge: [0.4, 0, 784, 0.01, 0.06, 0.32, 0, 2, 0, 0, 392, 0.05],
};

export function playSound(name) {
  if (muted || ZZFX.audioContext.state !== 'running') return;
  try { zzfx(...SOUNDS[name]); } catch { /* audio unavailable */ }
}

// The AudioContext starts suspended until a user gesture.
const unlockAudio = () => {
  if (ZZFX.audioContext.state !== 'running') ZZFX.audioContext.resume().catch(() => {});
};
addEventListener('pointerdown', unlockAudio, { capture: true });
addEventListener('keydown', unlockAudio, { capture: true });

export function vibrate(pattern) {
  // Browsers block (and log) vibration until the page has had a real tap, e.g. after a reload.
  if (!muted && navigator.vibrate && navigator.userActivation?.hasBeenActive !== false) navigator.vibrate(pattern);
}

// Toggle button with aria-pressed (true = muted). Returns the toggle function for shortcuts.
export function bindMuteButton(btn) {
  const sync = () => btn.setAttribute('aria-pressed', String(muted));
  const toggle = () => {
    muted = !muted;
    store.set(MUTE_KEY, muted);
    sync();
  };
  btn.addEventListener('click', toggle);
  sync();
  return toggle;
}

// ---- socket ---------------------------------------------------------------
export function createSocket() {
  const banner = $('conn-banner');
  const text = banner.querySelector('[data-text]');
  const socket = window.io();
  const setOffline = (offline) => {
    if (offline && banner.hidden) {
      banner.hidden = false;
      setTimeout(() => { text.textContent = t('common.reconnecting'); }, 60);
    } else if (!offline) {
      banner.hidden = true;
      text.textContent = '';
    }
  };
  socket.on('connect', () => setOffline(false));
  // socket.active is false after socket.disconnect() or a server-side kick: no retry, no banner.
  socket.on('disconnect', () => setOffline(socket.active));
  socket.on('connect_error', () => setOffline(socket.active));
  return socket;
}

// Always resolves to {ok: true, ...} or {ok: false, error}.
export async function emitAck(socket, event, payload = {}) {
  try {
    const res = await socket.timeout(5000).emitWithAck(event, payload);
    return res && typeof res === 'object' ? res : { ok: false, error: 'invalid' };
  } catch {
    return { ok: false, error: 'timeout' };
  }
}
