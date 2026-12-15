// Player page: join, answer, see results. States are <section class="p-view"> elements.
import {
  t, errorText, num, $, cloneShape, cloneIcon, announce, countdown, store,
  playSound, vibrate, bindMuteButton, createSocket, emitAck,
} from './common.js';

const STORE_KEY = 'tapfire.player';
const app = $('player-app');
const live = $('p-live');
const views = [...app.querySelectorAll('.p-view')];
const prefill = app.dataset.prefillCode || '';

let view = 'join';
let me = null;            // {player_id, nickname}
let stored = store.get(STORE_KEY);
let rejoinAllowed = false; // true once this page joined, so reconnects always rejoin
let currentQ = -1;         // highest q seen in any question or results payload
let shownQ = -1;           // q of the last question shown to this player
let resultsQ = -1;         // q of the last results shown
let answered = null;       // {q, choice} for the open question
let over = false;          // game ended or kicked: never rejoin again
let stopTimer = () => {};

bindMuteButton($('p-mute'));
const socket = createSocket();

// ---- view switching -------------------------------------------------------
function show(name) {
  view = name;
  for (const v of views) v.hidden = v.id !== `v-${name}`;
  if (name !== 'join') $(`v-${name}`).querySelector('[tabindex="-1"]')?.focus({ preventScroll: true });
}

function setIcon(box, name) {
  box.replaceChildren(cloneIcon(name));
}

const MESSAGES = {
  rejoin: ['clock', 'player.rejoin_heading', 'player.rejoin_hint'],
  late: ['play', 'player.late_heading', 'player.late_hint'],
  timeup: ['clock', 'player.timeup_heading', 'player.timeup_hint'],
  kicked: ['x', 'player.kicked_heading', 'player.kicked_hint'],
};

function showMsg(kind) {
  const [icon, title, text] = MESSAGES[kind];
  setIcon($('msg-icon'), icon);
  $('msg-title').textContent = t(title);
  $('msg-text').textContent = t(text);
  $('msg-link').hidden = kind !== 'kicked';
  show('msg');
}

// ---- join form ------------------------------------------------------------
const form = $('join-form');
const codeIn = $('join-code');
const nickIn = $('join-nick');
const submitBtn = $('join-submit');

function showJoin(message = '', field = null) {
  if (stored?.nickname && !nickIn.value) nickIn.value = stored.nickname;
  setFormError(message, field);
  show('join');
  (field || (codeIn.value ? nickIn : codeIn)).focus();
}

function setFormError(message, field) {
  $('join-error').textContent = message;
  for (const f of [codeIn, nickIn]) f.removeAttribute('aria-invalid');
  field?.setAttribute('aria-invalid', 'true');
}

codeIn.addEventListener('input', () => {
  const digits = codeIn.value.replace(/\D/g, '').slice(0, 6);
  if (digits !== codeIn.value) codeIn.value = digits;
});

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  if (submitBtn.disabled) return;
  const code = codeIn.value.trim();
  const nickname = nickIn.value.trim().replace(/\s+/g, ' ');
  if (!/^\d{6}$/.test(code)) return showJoin(t('player.code_invalid'), codeIn);
  if (nickname.length < 2 || nickname.length > 16) return showJoin(errorText('nickname_invalid'), nickIn);

  setFormError('', null);
  submitBtn.disabled = true;
  submitBtn.textContent = t('player.joining');
  const res = await emitAck(socket, 'join', { code, nickname });
  submitBtn.disabled = false;
  submitBtn.textContent = t('player.join_button');

  if (res.ok) return onJoined(res, code, false);
  const field = ['game_not_found', 'game_full', 'game_over'].includes(res.error) ? codeIn
    : String(res.error).startsWith('nickname_') ? nickIn : null;
  showJoin(errorText(res.error), field);
});

// ---- join / rejoin --------------------------------------------------------
const canRejoin = () => !over && stored?.code && stored?.token
  && (rejoinAllowed || !prefill || stored.code === prefill);

function onJoined(res, code, isRejoin) {
  me = { player_id: res.player_id, nickname: res.nickname };
  stored = { code, token: res.token, player_id: res.player_id, nickname: res.nickname };
  store.set(STORE_KEY, stored);
  rejoinAllowed = true;
  $('p-me').textContent = res.nickname;
  $('p-me').hidden = false;
  applyState(res.state, isRejoin);
}

// Runs on the first connect (page load) and on every reconnect.
socket.on('connect', async () => {
  if (!canRejoin()) return;
  const { code, token } = stored;
  const res = await emitAck(socket, 'rejoin', { code, token });
  if (res.ok) return onJoined(res, code, true);
  if (res.error === 'timeout') {
    // Not an error ack: keep the entry so the next reconnect can retry.
    if (!me) showJoin(errorText('timeout'));
    return;
  }
  store.remove(STORE_KEY);
  stored = null;
  me = null;
  rejoinAllowed = false;
  currentQ = shownQ = resultsQ = -1; // a new game starts its own q count
  answered = null;
  $('p-me').hidden = true;
  stopTimer();
  showJoin(errorText(res.error));
});

function applyState(s, isRejoin) {
  if (s.status === 'ended') return showFinal(s.final);
  if (s.status === 'lobby') return showLobby();
  currentQ = Math.max(currentQ, s.q);
  if (s.status === 'question') {
    if (s.question) return showQuestion(s.question);
    if (s.answered) return showLocked(answered?.q === s.q ? answered.choice : null);
    return showMsg('late');
  }
  if (s.status === 'results' && s.results) {
    // A fresh join during results has no question of its own yet.
    if (isRejoin) return showResult(s.results, true);
    return showMsg('late');
  }
  showMsg('late');
}

// ---- lobby ----------------------------------------------------------------
function showLobby() {
  $('lobby-title').textContent = t('player.lobby_heading', { nickname: me.nickname });
  show('lobby');
}

socket.on('lobby_update', (p) => {
  const pill = $('lobby-count');
  pill.querySelector('span').textContent = t('player.lobby_count', { count: num(p.count) });
  pill.hidden = false;
});

// ---- question -------------------------------------------------------------
function startTimer(remainingMs, limitMs) {
  stopTimer();
  const bar = $('q-timer');
  stopTimer = countdown(remainingMs, (ms) => {
    bar.style.setProperty('--p', String(Math.min(1, ms / limitMs)));
    bar.classList.toggle('is-danger', ms <= 5000);
  });
}

function answerButton(i, text, q) {
  const btn = $('tpl-answer').content.firstElementChild.cloneNode(true);
  btn.classList.add(`ans-${i}`);
  btn.querySelector('.answer__shape').append(cloneShape(i));
  btn.querySelector('.answer__text').textContent = text;
  btn.addEventListener('click', () => choose(q, i));
  return btn;
}

function showQuestion(p) {
  if (p.q < currentQ || p.q <= resultsQ) return; // stale
  if (p.q === shownQ && answered?.q === p.q) return; // already locked in
  const same = p.q === shownQ && view === 'question';
  currentQ = p.q;
  shownQ = p.q;
  startTimer(p.remaining_ms, p.time_limit_ms);
  if (same) return;

  answered = null;
  $('q-progress').textContent = t('player.progress', { n: p.q + 1, total: p.total });
  $('q-points').textContent = t('player.points', { points: num(p.points) });
  $('q-text').textContent = p.text;
  $('q-answers').replaceChildren(...p.options.map((text, i) => answerButton(i, text, p.q)));
  show('question');
  announce(live, t('player.question_of', { n: p.q + 1, total: p.total }));
}

socket.on('question', showQuestion);

async function choose(q, choice) {
  if (answered || q !== shownQ || view !== 'question') return;
  answered = { q, choice };
  showLocked(choice);
  vibrate(30);
  const res = await emitAck(socket, 'answer', { q, choice });
  if (q < currentQ || q <= resultsQ || view !== 'locked') return; // stale ack
  if (res.ok || res.error === 'duplicate') return;
  if (res.error === 'late' || res.error === 'not_open') return showMsg('timeup');
  $('locked-error').textContent = errorText(res.error);
  $('locked-retry').hidden = false;
}

$('locked-retry').addEventListener('click', () => {
  answered = null;
  show('question');
});

function showLocked(choice) {
  const tile = $('locked-tile');
  tile.className = 'locked-tile';
  tile.replaceChildren();
  if (choice != null) {
    tile.classList.add(`ans-${choice}`);
    tile.append(cloneShape(choice));
  }
  tile.hidden = choice == null;
  $('locked-error').textContent = '';
  $('locked-retry').hidden = true;
  show('locked');
}

// ---- results --------------------------------------------------------------
function showResult(r, fromRejoin = false) {
  if (r.q < currentQ || r.q <= resultsQ) return; // stale
  currentQ = r.q;
  resultsQ = r.q;
  stopTimer();
  const mine = r.standings.find((s) => s.id === me?.player_id);
  // Joined after this question opened: nothing to score yet.
  if (!mine || (shownQ !== r.q && !fromRejoin)) return showMsg('late');

  const box = $('v-result');
  const count = num(r.standings.length);
  let tone;
  let icon;
  let title;
  let points = '';
  let spoken;
  if (mine.answered_last && mine.last_correct) {
    tone = 'success'; icon = 'check'; title = t('player.correct');
    points = t('player.points_gained', { points: num(mine.last_points) });
    spoken = t('player.announce_correct', { points: num(mine.last_points) });
  } else if (mine.answered_last) {
    tone = 'danger'; icon = 'x'; title = t('player.wrong');
    spoken = t('player.announce_wrong');
  } else {
    tone = 'neutral'; icon = 'clock'; title = t('player.timeup_heading');
    spoken = t('player.announce_timeup');
  }
  box.dataset.tone = tone;
  setIcon($('result-icon'), icon);
  $('result-title').textContent = title;
  $('result-points').textContent = points;
  $('result-points').hidden = !points;
  $('result-score').textContent = t('player.score', { score: num(mine.score) });
  $('result-rank').textContent = t('player.rank_of', { rank: num(mine.rank), count });
  show('result');
  announce(live, `${spoken} ${t('player.rank_of', { rank: num(mine.rank), count })}`);

  if (tone === 'success') {
    playSound('correct');
    vibrate([40, 60, 40]);
  } else {
    playSound('wrong');
    vibrate(160);
  }
}

socket.on('results', (r) => showResult(r));

// ---- game over / kicked ---------------------------------------------------
function finish() {
  over = true;
  stopTimer();
  store.remove(STORE_KEY);
  stored = null;
}

function showFinal(f) {
  finish();
  const standings = f?.standings || [];
  const mine = standings.find((s) => s.id === me?.player_id);
  const won = mine?.rank === 1;
  setIcon($('final-icon'), won ? 'crown' : 'flag');
  $('final-icon').classList.toggle('badge-icon--gold', won);
  $('final-title').textContent = t(won ? 'player.final_winner' : 'player.final_heading');
  $('final-rank').textContent = mine ? t('player.rank_of', { rank: num(mine.rank), count: num(standings.length) }) : '';
  $('final-score').textContent = mine ? t('player.score', { score: num(mine.score) }) : '';
  show('final');
  if (mine) announce(live, `${$('final-title').textContent} ${$('final-rank').textContent}`);
}

socket.on('game_over', showFinal);

socket.on('kicked', () => {
  finish();
  socket.disconnect();
  showMsg('kicked');
});

// ---- start ----------------------------------------------------------------
if (canRejoin()) showMsg('rejoin');
else showJoin();
