// Player page: join, answer, see results. States are <section class="p-view"> elements.
import {
  t, errorText, num, $, el, cloneShape, cloneIcon, announce, countdown, store, reducedMotion,
  playSound, vibrate, bindMuteButton, createSocket, emitAck,
} from './common.js';

const STORE_KEY = 'tapfire.player';
const CLAIM_KEY = 'tapfire.claim'; // {token, xp, until}: claimable XP outlives a reload (24 h)
const CLAIM_MS = 24 * 60 * 60 * 1000;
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
let lastQuestion = null;   // QuestionPayload of shownQ
let resultsQ = -1;         // q of the last results shown
let answered = null;       // {q, choice} for the open question
let over = false;          // game ended or kicked: never rejoin again
let stopTimer = () => {};
const loggedIn = app.dataset.loggedIn === 'true';
let claimToken = null;     // rejoin token, kept after game over: it claims anonymous XP
let pendingProgress = null; // `progress` that arrived before the final screen
let progressShown = false;  // the event and a rejoin's PlayerState can both carry it: show once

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
  answered = lastQuestion = null;
  $('p-me').hidden = true;
  stopTimer();
  showJoin(errorText(res.error));
});

function applyState(s, isRejoin) {
  if (s.status === 'ended') {
    showFinal(s.final);
    return showProgress(s.progress);
  }
  if (s.status === 'lobby') return showLobby();
  if (s.status === 'question' && s.q <= resultsQ) return; // the results overtook this ack
  currentQ = Math.max(currentQ, s.q);
  if (s.question) lastQuestion = s.question;
  if (s.choice != null) answered = { q: s.q, choice: s.choice };
  if (s.status === 'question') {
    if (s.answered) {
      shownQ = s.q; // after a page reload: the results are for a question this player answered
      return showLocked(s.choice);
    }
    if (s.question) return showQuestion(s.question);
    return showMsg('late');
  }
  if (s.status === 'results' && s.results) {
    // Someone who joined after this question opened has no result for it.
    if (isRejoin && s.question) return showResult(s.results, true);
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
  lastQuestion = p;
  startTimer(p.remaining_ms, p.time_limit_ms);
  if (same) return;

  answered = null;
  $('q-progress').textContent = t('player.progress', { n: p.q + 1, total: p.total });
  const poll = p.type === 'poll';
  $('q-points').textContent = poll ? t('player.poll_prompt') : t('player.points', { points: num(p.points) });
  $('q-text').textContent = p.text;
  $('q-answers').replaceChildren(...p.options.map((text, i) => answerButton(i, text, p.q)));
  show('question');
  announce(live, t(poll ? 'player.announce_poll' : 'player.question_of', { n: p.q + 1, total: p.total }));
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
  const voted = lastQuestion?.q === currentQ && lastQuestion.type === 'poll';
  $('locked-title').textContent = t(voted ? 'player.vote_counted' : 'player.locked_heading');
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

  const poll = r.correct == null;
  $('result-icon').hidden = $('result-stats').hidden = poll;
  $('result-votes').hidden = !poll;
  if (poll) return showPollResult(r, mine);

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

// Vote bars with this player's pick marked. No right or wrong, points or sound.
function showPollResult(r, mine) {
  const options = lastQuestion?.q === r.q ? lastQuestion.options : [];
  const pick = mine.answered_last && answered?.q === r.q ? answered.choice : null;
  const total = r.counts.reduce((a, b) => a + b, 0);
  $('v-result').dataset.tone = 'neutral';
  $('result-title').textContent = t('player.poll_results');
  $('result-points').hidden = true;
  $('result-votes').replaceChildren(...r.counts.map((n, i) => {
    const fill = el('span', { class: 'rq-bar__fill' });
    fill.style.setProperty('--share', String(total ? n / total : 0));
    return el('li', { class: `rq-opt ans-${i}${i === pick ? ' is-mine' : ''}` }, [
      el('span', { class: 'shape-tile rq-opt__shape' }, cloneShape(i)),
      el('span', { class: 'rq-opt__text', text: options[i] ?? t('player.option_n', { n: i + 1 }) }),
      i === pick ? el('span', { class: 'tag tag--sm', text: t('player.your_vote') }) : null,
      el('span', { class: 'rq-opt__stats' }, [
        el('span', { class: 'rq-bar', 'aria-hidden': 'true' }, fill),
        el('span', { class: 'rq-opt__count', text: t('report.option_votes', { count: num(n), pct: total ? Math.round(n * 100 / total) : 0 }) }),
      ]),
    ]);
  }));
  show('result'); // moves focus to the title, just above the bars
}

socket.on('results', (r) => showResult(r));

// ---- game over / kicked ---------------------------------------------------
function finish() {
  over = true;
  stopTimer();
  claimToken = stored?.token ?? claimToken;
  store.remove(STORE_KEY);
  stored = null;
}

function showFinal(f) {
  finish();
  const standings = f?.standings || [];
  const pollOnly = Boolean(f?.poll_only); // no rank or score, and polls earn no XP to show or claim
  if (pollOnly) progressShown = true;
  const mine = pollOnly ? null : standings.find((s) => s.id === me?.player_id);
  const won = mine?.rank === 1;
  setIcon($('final-icon'), won ? 'crown' : 'flag');
  $('final-icon').classList.toggle('badge-icon--gold', won);
  $('final-title').textContent = t(pollOnly ? 'player.final_poll' : won ? 'player.final_winner' : 'player.final_heading');
  $('final-rank').textContent = mine ? t('player.rank_of', { rank: num(mine.rank), count: num(standings.length) }) : '';
  $('final-score').textContent = mine ? t('player.score', { score: num(mine.score) }) : '';
  show('final');
  if (mine) announce(live, `${$('final-title').textContent} ${$('final-rank').textContent}`);
  // Logged out: invite to sign up until a claimable `progress` replaces it (none comes if the game isn't saved).
  if (!progressShown) {
    $('xp').hidden = loggedIn;
    $('xp-signup').hidden = loggedIn;
  }
  if (pendingProgress) showProgress(pendingProgress);
}

socket.on('game_over', showFinal);

// ---- XP, level-up, badges, streak (after game_over) -----------------------
const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });
const share = (info) => (info.needed ? Math.min(1, info.into / info.needed) : 1);
const titleOf = (info) => t(`level.title.${info.title}`);
const medalFor = (code) => $('tpl-badges').content.querySelector(`[data-badge="${CSS.escape(code)}"]`)?.cloneNode(true);
const xpFill = () => $('xp-bar').firstElementChild;

function showProgress(p) {
  if (!p || progressShown) return;
  if (view !== 'final') { pendingProgress = p; return; }
  progressShown = true;
  pendingProgress = null;
  $('xp').hidden = false;
  $('xp-signup').hidden = true;
  if (p.reason === 'anonymous') {
    if (!p.claimable || !claimToken) { $('xp-signup').hidden = false; return; }
    showEarned(p.xp_earned);
    showNote(t('progress.anonymous', { xp: num(p.xp_earned) }));
    const form = $('xp-claim');
    form.elements.token.value = claimToken;
    form.hidden = false;
    store.set(CLAIM_KEY, { token: claimToken, xp: p.xp_earned, until: Date.now() + CLAIM_MS });
    $('final-again').classList.replace('btn--primary', 'btn--secondary'); // one primary: keep the XP
    return;
  }
  if (p.reason) return showNote(t(`progress.${p.reason}`)); // own_game, not_saved
  celebrate(p);
}

socket.on('progress', showProgress);

// A claimable game from before a reload: offer it on the join screen until used or expired.
function offerPendingClaim() {
  const pending = store.get(CLAIM_KEY);
  if (!pending?.token || !(pending.until > Date.now())) { store.remove(CLAIM_KEY); return; }
  const form = $('join-claim');
  form.elements.token.value = pending.token;
  form.querySelector('.xp-note').textContent = t('progress.pending', { xp: num(pending.xp) });
  form.hidden = false;
}
for (const id of ['xp-claim', 'join-claim']) {
  $(id).addEventListener('submit', () => store.remove(CLAIM_KEY)); // the server keeps it from here
}
offerPendingClaim();

function showNote(text) {
  $('xp-note').textContent = text;
  $('xp-note').hidden = false;
}

function showEarned(xp) {
  $('xp-earned').textContent = t('progress.earned', { xp: num(xp) });
  $('xp-earned').hidden = false;
}

function setLevel(info, fill) {
  $('xp-lv').textContent = t('progress.level', { level: num(info.level) });
  $('xp-title').textContent = titleOf(info);
  $('xp-count').textContent = t('progress.count', { into: num(info.into), needed: num(info.needed) });
  xpFill().style.transform = `scaleX(${fill})`;
}

// reason null: XP added to the account. Final values go to screen readers first; the screen then catches up.
async function celebrate(p) {
  const { before, after } = p;
  const badges = p.badges || [];
  const calm = reducedMotion();
  const leveled = Boolean(before && after && after.level > before.level);

  showEarned(p.xp_earned);
  $('xp-profile').hidden = false;

  const spoken = [t('progress.announce_xp', { xp: num(p.xp_earned) })];
  if (after) spoken.push(t(leveled ? 'progress.level_up_detail' : 'progress.announce_level', { level: num(after.level), title: titleOf(after) }));
  if (calm && badges.length) spoken.push(t('progress.announce_badges', { names: badges.map((c) => t(`badge.${c}.name`)).join(', ') }));
  if (p.streak) spoken.push(t('progress.announce_streak', { count: num(p.streak) }));
  announce($('xp-live'), spoken.join(' '));

  if (before && after) {
    const bar = $('xp-bar');
    bar.setAttribute('aria-valuemax', after.needed);
    bar.setAttribute('aria-valuenow', after.into);
    bar.setAttribute('aria-valuetext', t('progress.valuetext', { into: num(after.into), needed: num(after.needed), level: num(after.level + 1) }));
    $('xp-level').hidden = false;
    if (calm) setLevel(after, share(after));
    else await fillBar(before, after);
  }
  if (leveled) {
    $('xp-levelup').lastElementChild.textContent = t('progress.level_up_detail', { level: num(after.level), title: titleOf(after) });
    $('xp-levelup').hidden = false;
    playSound('levelup');
    vibrate([60, 40, 120]);
  }
  if (badges.length) {
    if (!calm) {
      for (const code of badges) await badgeToast(code);
    }
    $('xp-badges').querySelector('ul').replaceChildren(...badges.map(badgeItem));
    $('xp-badges').hidden = false;
  }
  if (p.streak) {
    $('xp-streak').lastElementChild.textContent = t('profile.streak', { count: num(p.streak) });
    $('xp-streak').hidden = false;
  }
}

// Fills from `before` to `after`, wrapping to empty at each level gained.
async function fillBar(before, after) {
  const fill = xpFill();
  setLevel(before, share(before));
  await wait(500);
  let level = before.level;
  let from = share(before);
  for (;;) {
    const last = level >= after.level;
    const to = last ? share(after) : 1;
    const anim = fill.animate([{ transform: `scaleX(${from})` }, { transform: `scaleX(${to})` }], {
      duration: 250 + 1100 * (to - from),
      easing: last ? 'cubic-bezier(.2, .8, .2, 1)' : 'ease-in',
      fill: 'forwards',
    });
    await anim.finished;
    fill.style.transform = `scaleX(${to})`;
    anim.cancel();
    if (last) break;
    level += 1;
    from = 0;
    // Mid-wrap: the next level's numbers and title belong to the server, so only the chip changes.
    $('xp-lv').textContent = t('progress.level', { level: num(level) });
    $('xp-title').textContent = '';
    $('xp-count').textContent = '';
    $('xp-lv').animate([{ transform: 'scale(1.3)' }, { transform: 'none' }], { duration: 350, easing: 'ease-out' });
    vibrate(30);
  }
  setLevel(after, share(after));
}

function badgeItem(code) {
  return el('li', { class: 'badge-item' }, [
    medalFor(code),
    el('span', { class: 'badge-item__text' }, [
      el('strong', { text: t(`badge.${code}.name`) }),
      el('span', { text: t(`badge.${code}.desc`) }),
    ]),
  ]);
}

// One popup at a time. Closes on its button or after a few seconds; pointer or focus inside holds it open.
function badgeToast(code) {
  return new Promise((resolve) => {
    const closeBtn = el('button', { class: 'icon-btn toast__close', type: 'button', 'aria-label': t('common.dismiss') }, cloneIcon('x'));
    const node = el('div', { class: 'toast' }, [
      medalFor(code),
      el('p', { class: 'toast__text' }, [
        el('span', { class: 'toast__kicker', text: t('progress.badge_unlocked') }),
        el('strong', { class: 'toast__name', text: t(`badge.${code}.name`) }),
        el('span', { class: 'toast__desc', text: t(`badge.${code}.desc`) }),
      ]),
      closeBtn,
    ]);
    let timer = 0;
    const arm = () => { clearTimeout(timer); timer = setTimeout(close, 5000); };
    const hold = () => clearTimeout(timer);
    function close() {
      if (!node.isConnected) return; // a focusout during remove() re-arms the timer
      hold();
      const hadFocus = node.contains(document.activeElement);
      node.remove();
      if (hadFocus) $('final-title').focus({ preventScroll: true });
      setTimeout(resolve, 250);
    }
    closeBtn.addEventListener('click', close);
    node.addEventListener('pointerenter', hold);
    node.addEventListener('pointerleave', arm);
    node.addEventListener('focusin', hold);
    node.addEventListener('focusout', arm);
    $('toasts').append(node);
    playSound('badge');
    vibrate(40);
    arm();
  });
}

socket.on('kicked', () => {
  finish();
  socket.disconnect();
  showMsg('kicked');
});

// ---- start ----------------------------------------------------------------
if (canRejoin()) showMsg('rejoin');
else showJoin();
