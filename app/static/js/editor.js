// Quiz editor: quiz fields plus question cards, client checks mirroring the quiz rules,
// JSON save with inline errors, dirty tracking.
import { t, $, el, cloneShape, announce, confirmDialog } from './common.js';

const config = JSON.parse($('editor-config').textContent);
const L = config.limits;
const editor = $('editor');
const list = $('q-list');
const statusBox = $('save-status');
const saveBtn = $('save-btn');
const live = $('editor-live');
const tplQuestion = $('tpl-question').content.firstElementChild;
const tplRow = $('tpl-answer-row').content.firstElementChild;
let csrf = document.querySelector('meta[name="csrf-token"]').content;

const pick = (values, want) => (values.includes(want) ? want : values[0]);
const DEFAULT_TIME = pick(config.time_limits, 20);
const DEFAULT_POINTS = pick(config.points, 1000);
const DEFAULT_CATEGORY = pick(config.categories, 'general');
// Which limits pair fills {min}/{max} in each quiz.error.<code> text.
const LIMIT_OF = {
  title_length: 'title', description_length: 'description', questions_count: 'questions',
  question_length: 'question', options_count: 'options', option_length: 'option',
};

let uidSeq = 0;
let state;            // {id, updated_at, title, description, category, questions: [{uid, id, type, text, options, correct, time_limit, points}]}
let saved = '';       // payload JSON of the last saved (or loaded) quiz
let version = 0;      // bumps on every edit, so a save response knows if the user typed meanwhile
let errors = [];      // [{key, code}]; question keys use the uid, so errors follow a moved card
let liveKeys = null;  // after a failed save: the keys shown, re-checked on each edit until fixed
let saving = false;

// ---- data -----------------------------------------------------------------
function question(q = {}) {
  return {
    uid: ++uidSeq,
    id: q.id ?? null,
    type: q.type ?? 'mc',
    text: q.text ?? '',
    options: q.options?.length ? [...q.options] : ['', '', '', ''],
    correct: Number.isInteger(q.correct?.[0]) ? q.correct[0] : null,
    time_limit: q.time_limit ?? DEFAULT_TIME,
    points: q.points || DEFAULT_POINTS, // a poll has 0
  };
}

function fromData(d) {
  return {
    id: d?.id ?? null,
    updated_at: d?.updated_at,
    title: d?.title ?? '',
    description: d?.description ?? '',
    category: d?.category ?? DEFAULT_CATEGORY,
    questions: d?.questions?.length ? d.questions.map((q) => question(q)) : [question()],
  };
}

const isPoll = (q) => q.type === 'poll';

// QuizData as the server expects it: ids only for things that already exist.
function payload(s = state) {
  return {
    ...(s.id != null && { id: s.id }),
    title: s.title,
    description: s.description,
    category: s.category,
    questions: s.questions.map((q) => ({
      ...(q.id != null && { id: q.id }),
      type: q.type,
      text: q.text,
      options: [...q.options],
      // A poll keeps its right answer and points in `state` only, for switching back.
      correct: isPoll(q) ? null : q.correct == null ? [] : [q.correct],
      time_limit: q.time_limit,
      points: isPoll(q) ? 0 : q.points,
    })),
  };
}

const isDirty = () => JSON.stringify(payload()) !== saved;

// ---- rules (mirror app/services/quiz_rules.py) ------------------------------
const length = (s) => [...s.trim()].length; // code points, like Python len()
const fits = (s, [min, max]) => length(s) >= min && length(s) <= max;

function validate() {
  const out = [];
  const add = (key, code) => out.push({ key, code });
  if (!fits(state.title, L.title)) add('title', 'title_length');
  if (!fits(state.description, L.description)) add('description', 'description_length');
  if (!config.categories.includes(state.category)) add('category', 'category_invalid');
  for (const q of state.questions) {
    const k = q.uid;
    if (!fits(q.text, L.question)) add(`${k}:text`, 'question_length');
    if (q.options.length < L.options[0] || q.options.length > L.options[1]) add(`${k}:options`, 'options_count');
    const seen = new Set();
    q.options.forEach((o, j) => {
      const norm = o.trim().toLowerCase();
      if (!fits(o, L.option)) add(`${k}:options:${j}`, 'option_length');
      else if (seen.has(norm)) add(`${k}:options:${j}`, 'option_duplicate');
      seen.add(norm);
    });
    if (!isPoll(q) && (q.correct == null || q.correct >= q.options.length)) add(`${k}:correct`, 'correct_invalid');
    if (!config.time_limits.includes(q.time_limit)) add(`${k}:time_limit`, 'time_limit_invalid');
    if (!isPoll(q) && !config.points.includes(q.points)) add(`${k}:points`, 'points_invalid');
  }
  const n = state.questions.length;
  if (n < L.questions[0] || n > L.questions[1]) add('questions', 'questions_count');
  return out;
}

// Server path ("questions.2.options.1") -> error key, using the uids in the order they were sent.
function keyFromPath(path, uids) {
  const [head, n, field, j] = String(path ?? '').split('.');
  if (head !== 'questions') return ['title', 'description', 'category'].includes(head) ? head : 'general';
  const uid = uids[Number(n)];
  if (n === undefined || uid === undefined) return 'questions';
  if (field === 'options' && j !== undefined) return `${uid}:options:${j}`;
  return ['type', 'text', 'options', 'correct', 'time_limit', 'points'].includes(field) ? `${uid}:${field}` : `${uid}`;
}

function errorMessage(code) {
  const lim = L[LIMIT_OF[code]];
  const key = `quiz.error.${code}`;
  const text = t(key, lim ? { min: lim[0], max: lim[1] } : {});
  return text === key ? t('quiz.error.invalid') : text;
}

// Error key -> summary label, field to focus, inline error node; mark = set aria-invalid on the field.
function target(key) {
  const spot = (where, field, err, mark = true) => ({ where, field, err, mark });
  if (key === 'general') return spot('', null, null, false);
  if (key === 'questions') return spot(t('editor.questions_heading'), 'add-question', 'questions-err', false);
  if (!/^\d/.test(key)) return spot(t(`editor.${key}_label`), `quiz-${key}`, `quiz-${key}-err`);
  const [uid, field, j] = key.split(':');
  const i = state.questions.findIndex((q) => q.uid === Number(uid));
  if (i < 0) return null; // question deleted since
  const n = i + 1;
  const p = `q${i}`;
  if (field === 'options' && j !== undefined) {
    return spot(t('editor.where_option', { n, m: Number(j) + 1 }), `${p}-opt${j}`, `${p}-opt${j}-err`);
  }
  if (field === 'options') return spot(t('editor.where_options', { n }), `${p}-opt0`, `${p}-options-err`, false);
  if (field === 'type') return spot(t('editor.where_type', { n }), `${p}-type-mc`, `${p}-type-err`);
  if (field === 'correct') return spot(t('editor.where_correct', { n }), `${p}-correct0`, `${p}-correct-err`);
  if (field === 'time_limit') return spot(t('editor.where_time', { n }), `${p}-time`, `${p}-time-err`);
  if (field === 'points') return spot(t('editor.where_points', { n }), `${p}-points`, `${p}-points-err`);
  if (field === 'text') return spot(t('editor.where_question', { n }), `${p}-text`, `${p}-text-err`);
  return spot(t('editor.where_question', { n }), `${p}-text`, `${p}-err`, false);
}

// Inline errors plus the summary at the top. Returns the number of problems listed.
function paintErrors() {
  for (const n of editor.querySelectorAll('.field-error')) { n.hidden = true; n.textContent = ''; }
  for (const n of editor.querySelectorAll('[aria-invalid]')) n.removeAttribute('aria-invalid');
  const items = [];
  const seen = new Set();
  for (const { key, code } of errors) {
    const spot = target(key);
    if (!spot || seen.has(key)) continue;
    seen.add(key);
    const message = errorMessage(code);
    const errNode = spot.err && $(spot.err);
    if (errNode?.hidden) { errNode.textContent = message; errNode.hidden = false; }
    const field = spot.field && $(spot.field);
    if (field && spot.mark) {
      const group = field.type === 'radio' ? editor.querySelectorAll(`[name="${field.name}"]`) : [field];
      for (const f of group) f.setAttribute('aria-invalid', 'true');
    }
    const text = spot.where ? t('editor.summary_item', { where: spot.where, message }) : message;
    items.push(el('li', {}, field ? el('a', { href: `#${field.id}`, text }) : text));
  }
  const box = $('error-summary');
  box.hidden = !items.length;
  box.querySelector('h2 span').textContent = t(items.length === 1 ? 'editor.summary_one' : 'editor.summary_other', { count: items.length });
  $('error-summary-list').replaceChildren(...items);
  return items.length;
}

$('error-summary-list').addEventListener('click', (e) => {
  const link = e.target.closest('a');
  if (!link) return;
  e.preventDefault();
  const field = $(link.hash.slice(1));
  field?.focus({ preventScroll: true });
  field?.scrollIntoView({ block: 'center' });
});

// ---- render ---------------------------------------------------------------
function setCounter(node, field) {
  const count = field.value.length;
  node.textContent = t('editor.counter', { count, max: field.maxLength });
  node.classList.toggle('is-near', count > field.maxLength * 0.9);
}

function wire(node, id, label, describedBy) {
  node.id = id;
  if (label) node.setAttribute('aria-label', label);
  if (describedBy) node.setAttribute('aria-describedby', describedBy);
  return node;
}

function buildRow(q, i, j) {
  const row = tplRow.cloneNode(true);
  const p = `q${i}`;
  const m = j + 1;
  row.dataset.index = j;
  row.classList.add(`ans-${j}`);
  row.querySelector('[data-ref="shape"]').append(cloneShape(j));
  const input = wire(row.querySelector('[data-field="option"]'), `${p}-opt${j}`, t('editor.option_label', { n: m }), `${p}-opt${j}-err`);
  input.value = q.options[j];
  input.placeholder = t('editor.option_placeholder', { n: m });
  const radio = wire(row.querySelector('[data-field="correct"]'), `${p}-correct${j}`, t('editor.correct_label', { n: m }), `${p}-correct-err`);
  Object.assign(radio, { name: `${p}-correct`, value: String(j), checked: q.correct === j });
  const remove = wire(row.querySelector('[data-action="remove-option"]'), `${p}-remove${j}`, t('editor.remove_option', { n: m }));
  remove.hidden = q.options.length <= L.options[0];
  row.querySelector('[data-ref="option-err"]').id = `${p}-opt${j}-err`;
  return row;
}

function buildCard(q, i) {
  const card = tplQuestion.cloneNode(true);
  const ref = (name) => card.querySelector(`[data-ref="${name}"]`);
  const p = `q${i}`;
  const n = i + 1;
  const total = state.questions.length;
  card.dataset.index = i;
  card.classList.toggle('is-poll', isPoll(q));

  const title = ref('title');
  title.id = `${p}-title`;
  title.textContent = t('editor.question_n', { n });
  const blocked = {
    up: i === 0, down: i === total - 1, duplicate: total >= L.questions[1], delete: total <= L.questions[0],
  };
  for (const btn of card.querySelectorAll('.q-card__tools [data-action]')) {
    const action = btn.dataset.action;
    wire(btn, `${p}-${action}`, t(`editor.${action}_label`, { n }));
    btn.setAttribute('aria-disabled', String(blocked[action]));
  }
  ref('card-err').id = `${p}-err`;

  for (const radio of card.querySelectorAll('[data-field="type"]')) {
    wire(radio, `${p}-type-${radio.value}`, null, `${p}-type-err`);
    Object.assign(radio, { name: `${p}-type`, checked: radio.value === q.type });
  }
  ref('type-err').id = `${p}-type-err`;

  const text = wire(card.querySelector('[data-field="text"]'), `${p}-text`, null, `${p}-text-err`);
  text.value = q.text;
  ref('text-label').htmlFor = text.id;
  ref('text-err').id = `${p}-text-err`;
  setCounter(card.querySelector('[data-counter="text"]'), text);

  ref('answers').setAttribute('aria-describedby', `${p}-options-err ${p}-correct-err`);
  ref('options').append(...q.options.map((_, j) => buildRow(q, i, j)));
  const addOption = wire(card.querySelector('[data-action="add-option"]'), `${p}-add-option`);
  addOption.hidden = q.options.length >= L.options[1];
  ref('options-err').id = `${p}-options-err`;
  ref('correct-err').id = `${p}-correct-err`;

  for (const [field, short] of [['time_limit', 'time'], ['points', 'points']]) {
    const select = wire(card.querySelector(`[data-field="${field}"]`), `${p}-${short}`, null, `${p}-${short}-err`);
    select.value = String(q[field]);
    ref(`${short}-label`).htmlFor = select.id;
    ref(`${short}-err`).id = `${p}-${short}-err`;
  }
  return card;
}

// Rebuilds the cards. Focus goes to focusId, else back to the element that had it (same id).
function render(focusId) {
  const active = document.activeElement;
  const keep = focusId ?? (active?.id && list.contains(active) ? active.id : null);
  const sel = !focusId && typeof active?.selectionStart === 'number' ? [active.selectionStart, active.selectionEnd] : null;
  for (const f of ['title', 'description', 'category']) {
    const node = $(`quiz-${f}`);
    if (node.value !== state[f]) node.value = state[f];
    const counter = editor.querySelector(`[data-counter="${f}"]`);
    if (counter) setCounter(counter, node);
  }
  list.replaceChildren(...state.questions.map(buildCard));
  $('add-question').setAttribute('aria-disabled', String(state.questions.length >= L.questions[1]));
  paintErrors();
  syncDirty();
  const node = keep && $(keep);
  if (node && node !== document.activeElement) {
    node.focus();
    if (sel) try { node.setSelectionRange(...sel); } catch { /* not a text field */ }
  }
}

function setStatus(text, tone = '') {
  statusBox.dataset.tone = tone;
  announce(statusBox, text);
}

function syncDirty() {
  const dirty = isDirty();
  $('dirty-flag').hidden = !dirty;
  $('host-form').hidden = dirty || state.id == null;
  if (dirty && statusBox.dataset.tone === 'success') setStatus('');
}

function recheck() {
  if (liveKeys) errors = validate().filter((e) => liveKeys.has(e.key));
}

// Structural change: re-check, rebuild, move focus.
function commit(focusId) {
  version++;
  recheck();
  render(focusId);
}

// ---- editing ----------------------------------------------------------------
// Text fields on "input", selects and radios on "change" (each handled once).
function onEdit(e) {
  const node = e.target;
  const field = node.dataset?.field;
  if (!field || (e.type === 'input') !== (node.tagName === 'TEXTAREA' || node.type === 'text')) return;
  const card = node.closest('.q-card');
  if (!card) {
    state[field] = node.value;
  } else {
    const q = state.questions[Number(card.dataset.index)];
    if (field === 'option') q.options[Number(node.closest('.answer-row').dataset.index)] = node.value;
    else if (field === 'text') q.text = node.value;
    else if (field === 'type') {
      q.type = node.value;
      card.classList.toggle('is-poll', isPoll(q));
    }
    else q[field] = Number(node.value); // correct, time_limit, points
  }
  const counter = node.closest('.field')?.querySelector('[data-counter]');
  if (counter) setCounter(counter, node);
  version++;
  recheck();
  if (liveKeys) paintErrors();
  syncDirty();
}
editor.addEventListener('input', onEdit);
editor.addEventListener('change', onEdit);

function highlight(card) {
  card.classList.add('is-moved');
  card.addEventListener('animationend', () => card.classList.remove('is-moved'), { once: true });
}

list.addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-action]');
  if (!btn || btn.getAttribute('aria-disabled') === 'true') return;
  const qs = state.questions;
  const i = Number(btn.closest('.q-card').dataset.index);
  const q = qs[i];
  const action = btn.dataset.action;
  if (action === 'up' || action === 'down') {
    const to = action === 'up' ? i - 1 : i + 1;
    [qs[i], qs[to]] = [qs[to], qs[i]];
    commit(`q${to}-${action}`);
    highlight(list.children[to]);
    announce(live, t(`editor.announce_moved_${action}`, { from: i + 1, to: to + 1 }));
  } else if (action === 'duplicate') {
    qs.splice(i + 1, 0, { ...q, uid: ++uidSeq, id: null, options: [...q.options] });
    commit(`q${i + 1}-text`);
    highlight(list.children[i + 1]);
    announce(live, t('editor.announce_duplicated', { n: i + 1, m: i + 2 }));
  } else if (action === 'delete') {
    $('q-delete-title').textContent = t('editor.delete_title', { n: i + 1 });
    if (!(await confirmDialog($('q-delete-dialog')))) return;
    qs.splice(i, 1);
    commit(`q${Math.min(i, qs.length - 1)}-title`);
    announce(live, t('editor.announce_deleted', { n: i + 1 }));
  } else if (action === 'add-option') {
    q.options.push('');
    commit(`q${i}-opt${q.options.length - 1}`);
  } else if (action === 'remove-option') {
    const j = Number(btn.closest('.answer-row').dataset.index);
    q.options.splice(j, 1);
    if (q.correct === j) q.correct = null;
    else if (q.correct > j) q.correct -= 1;
    commit(`q${i}-opt${Math.min(j, q.options.length - 1)}`);
    announce(live, t('editor.announce_option_removed', { n: j + 1 }));
  }
});

$('add-question').addEventListener('click', (e) => {
  if (e.currentTarget.getAttribute('aria-disabled') === 'true') return;
  state.questions.push(question());
  commit(`q${state.questions.length - 1}-text`);
  announce(live, t('editor.announce_added', { n: state.questions.length }));
});

// ---- save -----------------------------------------------------------------
function showErrors() {
  liveKeys = new Set(errors.map((e) => e.key));
  const count = paintErrors();
  setStatus(t(count === 1 ? 'editor.status_fix_one' : 'editor.status_fix_other', { count }), 'error');
  if (count) $('error-summary').focus();
}

function onSaved(data, sentVersion, uids, isNew) {
  const fresh = fromData(data.quiz);
  saved = JSON.stringify(payload(fresh));
  if (version === sentVersion) {
    fresh.questions.forEach((q, i) => {
      if (isPoll(q)) ({ correct: q.correct, points: q.points } = state.questions[i]); // not in the reply
    });
    state = fresh;
  } else {
    // The user kept typing while saving: keep their edits, take only the new ids.
    data.quiz.questions.forEach((sq, i) => {
      const q = state.questions.find((x) => x.uid === uids[i]);
      if (q) q.id = sq.id;
    });
  }
  state.id = data.id;
  state.updated_at = data.quiz.updated_at;
  errors = [];
  liveKeys = null;
  if (isNew) {
    history.replaceState(null, '', data.edit_url);
    $('editor-heading').textContent = t('editor.heading_edit');
  }
  document.title = t('editor.page_title', { title: data.quiz.title });
  $('host-form').action = `/quizzes/${data.id}/host`;
  render();
  setStatus(t('editor.status_saved'), 'success');
}

const loggedOut = (res) => res?.status === 401 || res?.redirected;

// Non-JSON answers (a CSRF error page, a proxy error) end up as the generic message.
function failMessage(res) {
  if (!res) return t('editor.error_network');
  if (loggedOut(res)) return t('quiz.error.login_required');
  if (res.status === 404) return t('editor.error_not_found');
  if (res.status === 409) return t('quiz.error.conflict');
  if (res.status === 403) return t('editor.error_forbidden');
  if (res.status === 429) return t('error.rate_limited');
  return t('editor.error_server');
}

async function save() {
  if (saving) return;
  liveKeys = null;
  errors = validate();
  if (errors.length) return showErrors();
  paintErrors();
  saving = true;
  $('login-link').hidden = true;
  saveBtn.setAttribute('aria-disabled', 'true');
  setStatus(t('editor.status_saving'));
  const sentVersion = version;
  const uids = state.questions.map((q) => q.uid);
  const isNew = state.id == null;
  const body = JSON.stringify({ ...payload(), updated_at: state.updated_at });
  let res = null;
  let data = null;
  // Two tries at most: after logging in again in another tab, the page's CSRF token is stale
  // and the server answers 400 "csrf" with a fresh one.
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      res = await fetch(isNew ? '/quizzes' : `/quizzes/${state.id}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': csrf },
        body,
      });
      data = await res.json().catch(() => null);
    } catch {
      res = null; // network failure
    }
    if (res?.status !== 400 || typeof data?.csrf_token !== 'string') break;
    csrf = data.csrf_token;
    document.querySelector('meta[name="csrf-token"]').content = csrf;
  }
  saving = false;
  saveBtn.removeAttribute('aria-disabled');
  if (res && !res.redirected && res.ok && data?.ok) return onSaved(data, sentVersion, uids, isNew);
  if (res?.status === 400 && Array.isArray(data?.errors)) {
    errors = data.errors.map((e) => ({ key: keyFromPath(e.path, uids), code: e.code }));
    return showErrors();
  }
  // Logged out: the login link opens in a new tab, so the unsaved edits here survive.
  $('login-link').hidden = !loggedOut(res);
  setStatus(failMessage(res), 'error');
}

saveBtn.addEventListener('click', save);
document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 's') {
    e.preventDefault();
    if (!document.querySelector('dialog[open]')) save();
  }
});

addEventListener('beforeunload', (e) => {
  if (!isDirty()) return;
  e.preventDefault();
  e.returnValue = '';
});

// ---- start ----------------------------------------------------------------
state = fromData(JSON.parse($('quiz-data').textContent));
saved = JSON.stringify(payload());
render();
