// Host (big screen) page: lobby, questions, results, leaderboard, final podium (or thanks after a poll).
import {
  t, errorText, num, $, el, cloneShape, cloneIcon, announce, countdown, reducedMotion,
  playSound, bindMuteButton, createSocket, emitAck,
} from './common.js';

const app = $('host-app');
const code = app.dataset.code;
const live = $('h-live');
const views = [...app.querySelectorAll('.h-view')];
const ctl = {
  bar: $('h-controls'),
  start: $('h-start'),
  reveal: $('h-reveal'),
  next: $('h-next'),
  end: $('h-end'),
  home: $('h-new'),
  report: $('h-report'),
};
const RING_LENGTH = 282.74; // 2 * PI * r, r = 45

let view = 'lobby';
let lobby = { players: [], count: 0, max: Number(app.dataset.max) };
let currentQ = -1;
let poll = false;         // the current round is a poll: live bars, no right answer, no leaderboard
let lastQuestion = null;  // QuestionPayload of the current round
let lastResults = null;   // ResultsPayload of the current round
let prevStandings = null; // standings of the round before, for the leaderboard FLIP
let seenPlayers = null;   // ids already announced; null until the first lobby render
let savesHistory = true;  // false: host was logged out, so the game gets no report
let reportUrl = null;     // set by game_saved or HostState.report_url
const chips = new Map();
let stopRing = () => {};

const toggleMute = bindMuteButton($('h-mute'));
const socket = createSocket();

// ---- views and controls ---------------------------------------------------
// View name -> section id. Question and results share the round section.
const SECTIONS = {
  lobby: 'v-lobby', question: 'v-round', results: 'v-round', board: 'v-board', final: 'v-final', lost: 'v-lost',
};

function show(name, spoken) {
  const changed = SECTIONS[name] !== SECTIONS[view];
  view = name;
  for (const v of views) v.hidden = v.id !== SECTIONS[name];
  $('h-top-join').hidden = name === 'lobby' || name === 'lost';
  syncControls();
  // After a poll the next question opens in the same section.
  if (changed || name === 'question') $(SECTIONS[name]).querySelector('[tabindex="-1"]')?.focus({ preventScroll: true });
  if (spoken) announce(live, spoken);
}

function syncControls() {
  ctl.bar.hidden = view === 'lost';
  ctl.start.hidden = view !== 'lobby';
  ctl.start.disabled = lobby.count < 1;
  ctl.reveal.hidden = view !== 'question';
  ctl.next.hidden = view !== 'results' && view !== 'board';
  // A poll's results go straight on; a last poll says "Finish", since a poll-only game has no final results.
  $('h-next-label').textContent = view !== 'board' && !poll ? t('host.next')
    : t(!lastResults?.is_last ? 'host.next_question' : poll ? 'host.finish' : 'host.final_results');
  ctl.end.hidden = view === 'final' || view === 'lost';
  ctl.home.hidden = view !== 'final';
  ctl.report.hidden = view !== 'final' || !reportUrl;
  $('h-nosave').hidden = view !== 'final' || savesHistory;
}

function setMsg(text) {
  $('h-msg').textContent = text;
}

async function act(btn, event, payload = {}) {
  if (btn.disabled) return null;
  btn.disabled = true;
  setMsg('');
  const res = await emitAck(socket, event, payload);
  btn.disabled = false;
  syncControls();
  if (!res.ok) setMsg(errorText(res.error));
  return res;
}

// <form method="dialog"> sets returnValue from the clicked button.
function confirmDialog(dialog) {
  return new Promise((resolve) => {
    dialog.returnValue = '';
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirm'), { once: true });
    dialog.showModal();
  });
}

ctl.start.addEventListener('click', () => act(ctl.start, 'start'));
ctl.reveal.addEventListener('click', () => act(ctl.reveal, 'reveal'));
ctl.next.addEventListener('click', () => (view === 'results' && !poll ? showBoard() : act(ctl.next, 'next')));
ctl.end.addEventListener('click', async () => {
  if (await confirmDialog($('end-dialog'))) act(ctl.end, 'end');
});

function primaryButton() {
  if (view === 'lobby') return ctl.start;
  if (view === 'results' || view === 'board') return ctl.next;
  return null;
}

document.addEventListener('keydown', (e) => {
  if (e.defaultPrevented || e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
  if (document.querySelector('dialog[open]')) return;
  if (e.target.closest?.('input, textarea, select, [contenteditable]')) return;
  const key = e.key.toLowerCase();
  if (key === ' ' || key === 'enter') {
    if (e.target.closest?.('button, a')) return; // let the focused control activate itself
    const btn = primaryButton();
    if (btn && !btn.hidden && !btn.disabled) {
      e.preventDefault();
      btn.click();
    }
  } else if (key === 'r') {
    if (view === 'question' && !ctl.reveal.disabled) ctl.reveal.click();
  } else if (key === 'm') {
    toggleMute();
  } else if (key === 'escape') {
    if (!ctl.end.hidden && !ctl.end.disabled) {
      e.preventDefault(); // else this same Esc press cancels the dialog it just opened
      ctl.end.click();
    }
  }
});

// ---- connection -----------------------------------------------------------
async function hostJoin() {
  const res = await emitAck(socket, 'host_join', { code });
  if (res.ok) {
    setMsg('');
    return rebuild(res.state);
  }
  if (res.error === 'not_host' || res.error === 'game_not_found') {
    socket.disconnect();
    return showLost(res.error);
  }
  // Transient (timeout, rate limit): say so and retry while connected.
  setMsg(errorText(res.error));
  setTimeout(() => { if (socket.connected) hostJoin(); }, 3000);
}

socket.on('connect', hostJoin);

function rebuild(s) {
  savesHistory = s.saves_history !== false;
  setReport(s.report_url);
  renderLobby(s.lobby, false);
  if (s.status === 'question' && s.question) {
    showQuestion(s.question, s.answer_count);
    if (s.votes) showVotes({ q: s.q, counts: s.votes });
  }
  else if (s.status === 'results' && s.results) {
    if (s.question) lastQuestion = s.question; // lets a reconnecting host redraw option text
    showResults(s.results);
  }
  else if (s.status === 'ended' && s.final) showFinal(s.final);
  else if (s.status === 'lobby') show('lobby');
}

function showLost(errorCode) {
  stopRing();
  $('lost-text').textContent = errorText(errorCode);
  show('lost', t('host.lost_heading'));
}

// ---- lobby ----------------------------------------------------------------
function makeChip(p) {
  const remove = el('button', {
    type: 'button',
    class: 'chip__remove',
    'aria-label': t('host.remove_player', { nickname: p.nickname }),
  }, cloneIcon('x'));
  remove.addEventListener('click', async () => {
    $('kick-title').textContent = t('host.kick_title', { nickname: p.nickname });
    if (!(await confirmDialog($('kick-dialog')))) return;
    const res = await emitAck(socket, 'kick', { player_id: p.id });
    if (!res.ok) return setMsg(errorText(res.error));
    $('players-title').focus({ preventScroll: true });
  });
  return el('li', { class: 'chip', dataset: { id: p.id } }, [
    el('span', { class: 'chip__name', text: p.nickname }),
    el('span', { class: 'chip__off sr-only', text: t('host.offline') }),
    remove,
  ]);
}

function renderLobby(p, isLive = true) {
  lobby = p;
  const list = $('h-players');
  const ids = new Set(p.players.map((x) => x.id));
  for (const [id, li] of chips) {
    if (!ids.has(id)) { li.remove(); chips.delete(id); }
  }
  const arrivals = [];
  p.players.forEach((player, i) => {
    let li = chips.get(player.id);
    if (!li) {
      li = makeChip(player);
      chips.set(player.id, li);
      if (seenPlayers && !seenPlayers.has(player.id)) {
        arrivals.push(player);
        if (isLive && !reducedMotion()) {
          li.classList.add('is-new');
          li.addEventListener('animationend', () => li.classList.remove('is-new'), { once: true });
        }
      }
    }
    li.classList.toggle('is-offline', !player.connected);
    li.querySelector('.chip__off').hidden = player.connected;
    if (list.children[i] !== li) list.insertBefore(li, list.children[i] || null);
  });
  seenPlayers = new Set([...(seenPlayers || []), ...ids]);

  $('h-count').textContent = t('host.players_count', { count: num(p.count), max: num(p.max) });
  $('h-empty').hidden = p.players.length > 0;
  syncControls();
  if (isLive && arrivals.length && view === 'lobby') {
    playSound('join');
    announce(live, t('host.announce_joined', { nickname: arrivals.at(-1).nickname }));
  }
}

socket.on('lobby_update', (p) => renderLobby(p));

// ---- question and results -------------------------------------------------
function renderOptions(options) {
  const tpl = $('tpl-option').content.firstElementChild;
  $('r-options').replaceChildren(...options.map((text, i) => {
    const li = tpl.cloneNode(true);
    li.classList.add(`ans-${i}`);
    li.querySelector('.opt__shape').append(cloneShape(i));
    li.querySelector('.opt__text').textContent = text;
    return li;
  }));
}

// Counts and share bars on the option cards.
function setBars(cards, counts) {
  const sum = counts.reduce((a, b) => a + b, 0);
  cards.forEach((li, i) => {
    const n = counts[i] || 0;
    li.querySelector('.opt__count').textContent = num(n);
    li.querySelector('.opt__fill').style.setProperty('--share', String(sum ? n / sum : 0));
  });
}

function setPoll(on) {
  poll = on;
  $('v-round').classList.toggle('is-poll', on);
  $('r-poll').hidden = !on;
}

function setAnswered(c) {
  $('r-answered').textContent = t(poll ? 'host.voted' : 'host.answered', { answered: num(c.answered), eligible: num(c.eligible) });
}

function setRoundHeader(q, total, text) {
  $('r-progress').textContent = t('host.question_of', { n: q + 1, total });
  const textEl = $('r-text');
  textEl.textContent = text;
  textEl.classList.toggle('is-long', text.length > 90);
}

function startRing(remainingMs, limitMs) {
  stopRing();
  const ring = $('h-ring');
  const bar = $('ring-bar');
  const numEl = $('ring-num');
  let lastSec = null;
  ring.classList.remove('is-danger');
  stopRing = countdown(remainingMs, (ms) => {
    bar.setAttribute('stroke-dashoffset', (RING_LENGTH * (1 - Math.min(1, ms / limitMs))).toFixed(2));
    const sec = Math.ceil(ms / 1000);
    if (sec === lastSec) return;
    numEl.textContent = num(sec);
    ring.classList.toggle('is-danger', sec <= 5);
    if (lastSec !== null && sec > 0 && sec <= 5) playSound('tick');
    lastSec = sec;
  });
}

function showQuestion(q, count) {
  if (q.q < currentQ) return; // stale
  const same = view === 'question' && q.q === currentQ;
  currentQ = q.q;
  lastQuestion = q;
  setPoll(q.type === 'poll');
  startRing(q.remaining_ms, q.time_limit_ms);
  setAnswered(count || { answered: 0, eligible: lobby.count });
  if (same) return;

  setMsg('');
  setRoundHeader(q.q, q.total, q.text);
  $('r-points').textContent = t('host.points', { points: num(q.points) });
  $('r-points').hidden = poll;
  renderOptions(q.options);
  if (poll) setBars([...$('r-options').children], []);
  $('v-round').classList.remove('is-results');
  $('h-ring').hidden = false;
  show('question', t('host.question_of', { n: q.q + 1, total: q.total }));
}

socket.on('question', (q) => showQuestion(q));
socket.on('answer_count', (c) => { if (view === 'question') setAnswered(c); });

function showVotes(v) {
  if (view === 'question' && v.q === currentQ) setBars([...$('r-options').children], v.counts);
}
socket.on('poll_votes', showVotes);

function showResults(r) {
  if (r.q < currentQ) return; // stale
  if (!lastResults || lastResults.q !== r.q) {
    prevStandings = lastResults ? lastResults.standings : prevStandings;
    lastResults = r;
  }
  // Already past results for this round (e.g. reconnect while on the leaderboard).
  if (r.q === currentQ && (view === 'results' || view === 'board')) return;
  currentQ = r.q;
  setPoll(r.correct == null);
  stopRing();
  setMsg('');

  // ResultsPayload has no question text: reuse the round we showed, or fall back to shapes only.
  const known = lastQuestion?.q === r.q;
  setRoundHeader(r.q, r.total, known ? lastQuestion.text : t('host.results_heading'));
  $('r-points').hidden = !known || poll;
  renderOptions(known ? lastQuestion.options : r.counts.map(() => ''));
  setAnswered({ answered: r.answered, eligible: r.eligible });
  $('v-round').classList.add('is-results');
  $('h-ring').hidden = true;

  const cards = [...$('r-options').children];
  if (poll) {
    setBars(cards, r.counts); // the live bars are already there: no growing from zero again
  } else {
    cards.forEach((li, i) => {
      const correct = r.correct.includes(i);
      li.classList.toggle('is-correct', correct);
      li.classList.toggle('is-dim', !correct);
    });
    // Grow the bars after the cards are on screen.
    requestAnimationFrame(() => requestAnimationFrame(() => setBars(cards, r.counts)));
  }
  show('results', t('host.announce_results', { n: r.q + 1 }));
}

socket.on('results', (r) => showResults(r));

// ---- leaderboard ----------------------------------------------------------
function countUp(node, from, to, delay) {
  if (reducedMotion() || from === to) {
    node.textContent = num(to);
    return;
  }
  node.textContent = num(from);
  const start = performance.now() + delay;
  const step = (now) => {
    const k = Math.min(1, Math.max(0, (now - start) / 900));
    node.textContent = num(Math.round(from + (to - from) * (1 - (1 - k) ** 3)));
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

function boardRow(s) {
  return el('li', { class: 'board-row', dataset: { id: s.id, rank: s.rank } }, [
    el('span', { class: 'board-row__rank', text: num(s.rank) }),
    el('span', { class: 'board-row__name', text: s.nickname }),
    s.last_points > 0
      ? el('span', { class: 'gain', text: t('host.gain', { points: num(s.last_points) }) })
      : el('span'),
    el('span', { class: 'board-row__score' }),
  ]);
}

function showBoard() {
  const r = lastResults;
  if (!r) return;
  const top = r.standings.slice(0, 5);
  const list = $('board');
  list.replaceChildren(...top.map(boardRow));
  show('board', t('host.leaderboard_heading'));

  const prevIndex = new Map((prevStandings || []).map((s, i) => [s.id, i]));
  const prevScore = new Map((prevStandings || []).map((s) => [s.id, s.score]));
  const rows = [...list.children];
  const pitch = rows.length > 1 ? rows[1].offsetTop - rows[0].offsetTop : 0;
  const motion = !reducedMotion();
  rows.forEach((row, i) => {
    const s = top[i];
    countUp(row.querySelector('.board-row__score'), prevScore.get(s.id) ?? s.score - s.last_points, s.score, 300);
    if (!motion) return;
    const easing = 'cubic-bezier(.2, .8, .2, 1)';
    if (!prevStandings) {
      row.animate([{ opacity: 0, transform: 'translateY(.75em)' }, { opacity: 1, transform: 'none' }],
        { duration: 400, delay: i * 80, easing, fill: 'backwards' });
      return;
    }
    // FLIP from the row's place in the previous standings (off the list = just below it).
    const from = Math.min(prevIndex.get(s.id) ?? top.length, top.length);
    if (from === i) return;
    row.classList.toggle('is-climbing', from > i);
    row.animate([
      { transform: `translateY(${(from - i) * pitch}px)`, opacity: from >= top.length ? 0 : 1 },
      { transform: 'none', opacity: 1 },
    ], { duration: 900, delay: 300, easing, fill: 'backwards' });
  });
}

// ---- final ----------------------------------------------------------------
function celebrate() {
  if (reducedMotion() || typeof window.confetti !== 'function') return;
  const css = getComputedStyle(document.documentElement);
  const colors = ['--brand', '--brand-2', '--ans-0', '--ans-1', '--ans-2', '--ans-3']
    .map((v) => css.getPropertyValue(v).trim());
  const burst = (x, angle) => window.confetti({
    particleCount: 90, spread: 70, startVelocity: 55, angle, origin: { x, y: 0.8 },
    colors, disableForReducedMotion: true,
  });
  burst(0.2, 60);
  burst(0.8, 120);
}

function showFinal(f) {
  stopRing();
  const first = view !== 'final';
  const standings = f.standings || [];
  if (f.poll_only) {
    SECTIONS.final = 'v-thanks';
    const n = standings.length;
    $('thanks-count').textContent = t(n === 1 ? 'host.thanks_count_one' : 'host.thanks_count_other', { count: num(n) });
    return show('final', $('thanks-count').textContent);
  }

  $('podium').replaceChildren(...standings.slice(0, 3).map((s, i) => el('li', {
    class: `podium__col podium__col--${i + 1}`,
  }, [
    i === 0 ? el('span', { class: 'podium__crown' }, cloneIcon('crown')) : null,
    el('span', { class: 'podium__name', text: s.nickname }),
    el('span', { class: 'podium__score', text: t('host.score', { score: num(s.score) }) }),
    el('span', { class: 'podium__block' }, el('span', { class: 'podium__rank', text: num(s.rank) })),
  ])));

  $('final-list').replaceChildren(...standings.map((s) => el('li', {
    class: 'final-row', dataset: { rank: s.rank },
  }, [
    el('span', { class: 'final-row__rank', text: num(s.rank) }),
    el('span', { class: 'final-row__name', text: s.nickname }),
    el('span', { class: 'final-row__correct', text: t('host.correct_count', { count: num(s.correct_count) }) }),
    el('span', { class: 'final-row__score', text: num(s.score) }),
  ])));

  const winner = standings[0];
  show('final', winner ? t('host.announce_final', { nickname: winner.nickname }) : t('host.final_heading'));
  if (first && winner) setTimeout(celebrate, 900);
}

socket.on('game_over', (f) => showFinal(f));

// Appears next to "New game" without moving focus off the podium.
function setReport(url) {
  // Same-site paths only. Resolving catches tricks like "/\\evil.com", which browsers read as "//".
  const target = typeof url === 'string' && url.startsWith('/') ? new URL(url, location.origin) : null;
  if (target && target.origin === location.origin) {
    reportUrl = target.pathname;
    ctl.report.href = reportUrl;
  }
  syncControls();
}

socket.on('game_saved', (p) => {
  setReport(p?.report_url);
  if (!p?.report_url) setMsg(t('host.save_failed'));
});
