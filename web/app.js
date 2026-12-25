'use strict';

/* 画面の組み立て（B案: iOS 時計アプリ型）。日付や表示文字列の純関数は lib.js（SL）に置いている。 */

const DAY_NAMES = ['月曜日', '火曜日', '水曜日', '木曜日', '金曜日', '土曜日', '日曜日'];
const LEAD_CHOICES = [1, 3, 5, 10, 15, 20, 30, 45, 60, 90, 120];
const LATE_CHOICES = [1, 2, 3, 5, 10, 15, 20, 30];
const SOUND_GROUPS = [['ランダム', 'random'], ['内蔵', 'builtin'], ['効果音ラボ', 'effects'],
  ['自分のファイル', 'user'], ['システム', 'system']];
const LOG_LABELS = { fired: '再生', error: 'エラー', missed: '取りこぼし', skipped: 'スキップ', test: '試聴', info: '情報' };
const VIEWS = ['schedules', 'timeline', 'speak', 'sounds', 'settings'];
// 以前の画面のハッシュも受け付ける（ブックマーク用）
const OLD_HASH = { list: 'schedules', week: 'timeline' };

let state = {
  settings: {}, schedules: [], sounds: { builtin: [], user: [], system: [] },
  voices: [], calendars: [], next_events: [], log: [], builtin_labels: {}, playing: false,
};
let editing = null;   // 編集中のスケジュール id（新規は null）
let draft = null;     // 編集中の下書き
let currentTab = null;
const scrollByTab = {};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

// ---------------------------------------------------------------- アイコン（固定の SVG。ユーザ文字列は入れない）

const SVG_NS = 'http://www.w3.org/2000/svg';
const ICONS = {
  bell: { d: ['M6 16v-5a6 6 0 0 1 12 0v5l2 2H4z', 'M10 21h4'], sw: 1.8 },
  power: { d: ['M12 3v8', 'M6.3 7a8 8 0 1 0 11.4 0'], sw: 2 },
  moon: { d: ['M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z'], sw: 1.8 },
  play: { d: ['M7 4l13 8-13 8z'], fill: true },
  stop: { rect: true, fill: true },
  check: { d: ['M5 12.5l4.5 4.5L19 7.5'], sw: 2.4 },
  chev: { d: ['M9 6l6 6-6 6'], sw: 2.4 },
  plus: { d: ['M12 5v14', 'M5 12h14'], sw: 2.2 },
  minus: { d: ['M6 12h12'], sw: 2.6 },
};

function icon(name, size = 16, cls = '') {
  const def = ICONS[name];
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', size);
  svg.setAttribute('height', size);
  svg.setAttribute('aria-hidden', 'true');
  if (cls) svg.setAttribute('class', cls);
  if (def.fill) {
    svg.setAttribute('fill', 'currentColor');
  } else {
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', def.sw);
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
  }
  if (def.rect) {
    const r = document.createElementNS(SVG_NS, 'rect');
    for (const [k, v] of Object.entries({ x: 6, y: 6, width: 12, height: 12, rx: 2 })) r.setAttribute(k, v);
    svg.append(r);
  }
  for (const d of def.d || []) {
    const p = document.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', d);
    svg.append(p);
  }
  return svg;
}

/** 要素を作る小さなヘルパ。文字列は必ず textContent で入れる。 */
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}

// 日本語の文を意味のまとまり（parts）ごとに折り返すための要素。
// まとまりの途中では改行せず、まとまりの間でだけ折り返す（1つが長すぎる場合だけ中で折り返す）。
function phrased(tag, cls, parts) {
  const e = el(tag, cls);
  let n = 0;
  for (const p of parts) {
    if (!p) continue;
    // 先頭の空白は inline-block の中だと消えるので、まとまりの外（折り返し可能な位置）に出す
    if (/^\s/.test(p) && n) e.append(' ');
    e.append(el('span', 'ph', p.trim()));
    n++;
  }
  return e;
}

function mkSwitch(checked, label, onChange) {
  const b = el('button', 'switch');
  b.type = 'button';
  b.setAttribute('role', 'switch');
  b.setAttribute('aria-label', label);
  setSwitch(b, checked);
  b.addEventListener('click', (ev) => {
    ev.stopPropagation();
    const next = b.getAttribute('aria-checked') !== 'true';
    setSwitch(b, next);
    onChange(next, b);
  });
  return b;
}

function setSwitch(b, on) { b.setAttribute('aria-checked', on ? 'true' : 'false'); }
function isOn(b) { return b.getAttribute('aria-checked') === 'true'; }

function checkCell(label, checked, onClick, sub) {
  const b = el('button', 'cell check-cell');
  b.type = 'button';
  b.setAttribute('role', 'menuitemradio');
  b.setAttribute('aria-checked', checked ? 'true' : 'false');
  const lab = el('span', 'cell-label', label);
  if (sub) { lab.append(document.createElement('br'), el('span', 'cell-sub', sub)); }
  b.append(lab, icon('check', 20, 'check'));
  b.addEventListener('click', onClick);
  return b;
}

function setRangeFill(input) {
  const min = Number(input.min || 0), max = Number(input.max || 100);
  const pct = ((Number(input.value) - min) / (max - min)) * 100;
  input.style.setProperty('--pct', `${pct}%`);
}

function fillSelect(sel, options, value) {
  sel.textContent = '';
  for (const o of options) {
    const opt = el('option', null, o.label);
    opt.value = o.value;
    sel.append(opt);
  }
  // 選択肢に無い値（以前に保存したもの）も失わないように足しておく
  if (value && !options.some((o) => o.value === String(value))) {
    const opt = el('option', null, String(value));
    opt.value = String(value);
    sel.append(opt);
  }
  sel.value = String(value);
}

// ---------------------------------------------------------------- 通信

const OFFLINE_MSG = 'サーバに接続できませんでした';
let netFails = 0;         // 続けてつながらなかった回数
let syncedAt = 0;         // 最後に読み込めた時刻（0 = まだ一度も読み込めていない）
let needRefresh = true;   // つながったら全体を読み直す（最初の読み込みと、切れたあと）

/** つながったか・つながらなかったかを覚えて、続けて 2 回だめなら画面に出す。
    1 回だけなら（スマホの復帰直後など）すぐ試し直して様子を見る */
function noteConnection(ok) {
  if (ok) netFails = 0;
  else {
    netFails += 1;
    if (netFails === 1) setTimeout(poll, 2000);
    else needRefresh = true;
  }
  renderOffline();
}

function renderOffline() {
  const off = netFails >= 2;
  const bar = $('#offline');
  document.documentElement.classList.toggle('is-offline', off);
  if (bar.hidden === off) bar.hidden = !off;
  const text = off ? SL.offlineText(syncedAt) : '';
  if ($('#offline-text').textContent !== text) $('#offline-text').textContent = text;
}

/** timeout（ミリ秒）を渡すと、返事が無いときにそこで諦める（Mac が寝ていると長く待たされるため） */
async function api(method, path, body, timeout) {
  const opt = { method, headers: {} };
  let timer = null;
  if (timeout && typeof AbortController !== 'undefined') {
    const ac = new AbortController();
    opt.signal = ac.signal;
    timer = setTimeout(() => ac.abort(), timeout);
  }
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  let res, text;
  try {
    res = await fetch(path, opt);
    text = await res.text();
  } catch (e) {
    noteConnection(false);
    throw new Error(OFFLINE_MSG);
  } finally {
    clearTimeout(timer);
  }
  // Tailscale 経由だと、本体が止まっているときは中継が 502 などを返す
  const down = res.status >= 502 && res.status <= 504;
  noteConnection(!down);
  if (down) throw new Error(OFFLINE_MSG);
  let data = {};
  if (text) { try { data = JSON.parse(text); } catch { /* 空でよい */ } }
  if (!res.ok) throw new Error(data.error || `エラー (${res.status})`);
  return data;
}

let toastTimer = null;
function toast(msg, isError) {
  const t = $('#toast');
  // <dialog> はトップレイヤーに出るので、開いているならその中に入れる
  const host = $('dialog[open]') || document.body;
  if (t.parentElement !== host) host.append(t);
  t.textContent = msg;
  t.classList.toggle('is-error', !!isError);
  t.hidden = false;
  t.style.animation = 'none';
  void t.offsetWidth;
  t.style.animation = '';
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, isError ? 5000 : 1800);
}

function fail(e) { toast(e.message || String(e), true); }

// ---------------------------------------------------------------- 確認（iOS 風アクションシート）

let asResolve = null;
function confirmSheet(title, okLabel) {
  const d = $('#actionsheet');
  $('#as-title').textContent = title;
  $('#as-ok').textContent = okLabel;
  if (asResolve) asResolve(false);
  return new Promise((resolve) => {
    asResolve = resolve;
    d.showModal();
  });
}

function closeSheet(result) {
  const d = $('#actionsheet');
  if (d.open) d.close();
  if (asResolve) { const r = asResolve; asResolve = null; r(result); }
}

// ---------------------------------------------------------------- 表示用の整形

const hmOf = (d) => `${d.getHours()}:${SL.pad2(d.getMinutes())}`;
const hmAt = (iso) => hmOf(SL.parseLocal(iso));

function fmtTs(ts) {
  return (ts || '').replace('T', ' ').slice(5, 16);
}

function soundLabel(ref) {
  if (!ref) return '—';
  for (const group of ['random', 'builtin', 'effects', 'user', 'system']) {
    const hit = (state.sounds[group] || []).find((s) => s.ref === ref);
    if (hit) return hit.label;
  }
  return state.builtin_labels[ref] || ref.replace(/^[a-z]+:/, '');
}

function whatParts(a) {
  a = a || {};
  const parts = [];
  if (a.type === 'sound') parts.push(soundLabel(a.sound));
  else if (a.type === 'both') parts.push(soundLabel(a.sound), '＋読み上げ');
  else if (a.type === 'speak') parts.push('読み上げ', `「${a.text || ''}」`);
  if (a.repeat > 1) parts.push(` ×${a.repeat}`);
  return parts;
}

// ---------------------------------------------------------------- 予定（ホーム）

function renderBanner() {
  if (!syncedAt) return;   // まだ読み込めていないのに「予定がありません」と出さない
  const box = $('#banner');
  box.textContent = '';
  box.className = 'banner';
  const st = state.settings;
  const next = state.next_events[0];

  if (st.master_enabled === false) {
    box.classList.add('is-off');
    const tile = el('span', 'tile');
    tile.append(icon('power', 22));
    const text = el('div', 'banner-text');
    text.append(phrased('span', 'banner-main', ['全体が', 'オフです']),
      phrased('span', 'banner-sub', ['予定は', '鳴りません']));
    const on = el('button', 'pill-btn', 'オンにする');
    on.type = 'button';
    on.addEventListener('click', () => setMaster(true));
    box.append(tile, text, on);
    return;
  }

  const tile = el('span', 'tile');
  tile.append(icon(next && next.quiet ? 'moon' : 'bell', 22));
  const text = el('div', 'banner-text');
  if (next) {
    const rel = SL.fmtCountdown(next.at);
    const when = SL.fmtWhen(next.at);
    const soon = SL.parseLocal(next.at) - new Date() < 86400000 && rel;
    text.append(phrased('span', 'banner-sub', soon ? ['次は', ` ${rel}`, ` · ${when}`] : ['次は', ` ${when}`]),
      phrased('span', 'banner-main', next.tag === 'lead' ? [next.name, `（${next.lead}分前の予告）`]
        : next.tag === 'late' ? [next.name, `（${next.lead}分過ぎたお知らせ）`] : [next.name]));
    const warn = SL.nextNote(next, st);
    if (warn) {
      box.classList.add('is-quiet');
      text.append(el('span', 'banner-warn', warn));
    }
  } else {
    text.append(el('span', 'banner-sub', '次の予定'),
      phrased('span', 'banner-main', state.schedules.length
        ? ['いまは鳴る予定がありません', '（すべてオフかもしれません）'] : ['まだ予定がありません']));
  }
  const q = st.quiet_hours || {};
  if (!(next && next.quiet) && SL.inQuiet(q, hmOf(new Date()))) {
    text.append(el('span', 'banner-note', `いまは禁止時間です（${SL.shortHM(q.start)}〜${SL.shortHM(q.end)}）`));
  }
  box.append(tile, text);
  if (next) {
    const test = el('button', 'round-btn');
    test.type = 'button';
    test.setAttribute('aria-label', `${next.name}を試聴`);
    test.append(icon('play', 16));
    test.addEventListener('click', () => testSchedule(next.schedule_id, next.tag));
    box.append(test);
  }
  const stop = el('button', 'round-btn' + (state.playing ? ' is-playing' : ''));
  stop.type = 'button';
  stop.setAttribute('aria-label', state.playing
    ? '鳴っている音と順番待ちを止める（再生中）' : '鳴っている音と順番待ちを止める');
  stop.append(icon('stop', 16));
  stop.addEventListener('click', stopSound);
  box.append(stop);
}

let editMode = false;

function renderSchedules() {
  const box = $('#sched-groups');
  box.textContent = '';
  box.classList.toggle('is-editing', editMode);
  const n = state.schedules.length;
  $('#sched-empty').hidden = n > 0;
  $('#edit-btn').hidden = n === 0;
  if (!n && editMode) setEditMode(false);

  for (const [title, kind] of SL.SECTIONS) {
    const rows = state.schedules.filter((s) => s.kind === kind)
      .sort((a, b) => SL.sortKey(a).localeCompare(SL.sortKey(b)));
    if (!rows.length) continue;
    const block = el('section', 'group-block');
    block.append(el('h2', 'group-head', title));
    const group = el('div', 'group');
    for (const s of rows) group.append(alarmRow(s));
    block.append(group);
    box.append(block);
  }
}

/** 鳴らない理由（一覧の行に出す）。鳴るなら空文字 */
function rowWarning(s) {
  if (!s.enabled) return '';
  if (s.kind === 'once' && SL.isPast(s)) return '日時が過ぎています';
  const q = SL.quietState(s, state.settings.quiet_hours);
  if (q === 'all') return '禁止時間なので鳴りません';
  if (q === 'some') return '禁止時間にかかる回は鳴りません';
  return '';
}

function alarmRow(s) {
  const row = el('div', 'alarm' + (s.enabled ? '' : ' is-off'));

  const del = el('button', 'alarm-del');
  del.type = 'button';
  del.setAttribute('aria-label', `${s.name}を削除`);
  const dot = el('span');
  dot.append(icon('minus', 14));
  del.append(dot);
  del.addEventListener('click', () => removeSchedule(s));

  const main = el('button', 'alarm-main');
  main.type = 'button';
  const time = SL.rowTime(s);
  const labelParts = SL.rowLabelParts(s);
  const warn = rowWarning(s);
  main.append(el('span', 'alarm-time' + (time.mid ? ' is-mid' : ''), time.text));
  main.append(phrased('span', 'alarm-label', labelParts));
  const detailParts = whatParts(s.action);
  if (s.lead_times && s.lead_times.length) detailParts.push(` · ${SL.leadLabel(s.lead_times)}に予告`);
  if (s.late_times && s.late_times.length) detailParts.push(` · ${SL.lateLabel(s.late_times)}に過ぎたお知らせ`);
  if (s.outing) detailParts.push(' · 天気と服装も');
  if (s.proverb) detailParts.push(' · ことわざも');
  if (s.until) detailParts.push(` · ${SL.shortHM(s.until)} まで流し続ける`);
  if ((s.outputs || []).length) detailParts.push(` · ${outputLabel(s.outputs)}で鳴らす`);
  const skipped = (s.skip_dates || []).filter((d) => d >= SL.isoDate(new Date()));
  if (skipped.length) {
    detailParts.push(` · ${skipped.slice(0, 2).map((d) => SL.onceLabel(d)).join('・')}${skipped.length > 2 ? ` ほか${skipped.length - 2}日` : ''}は鳴らさない`);
  }
  main.append(phrased('span', 'alarm-detail', detailParts));
  if (warn) {
    const w = el('span', 'alarm-warn');
    w.append(icon('moon', 12), el('span', null, warn));
    main.append(w);
  }
  if (s.note) main.append(el('span', 'alarm-note', s.note));
  main.setAttribute('aria-label',
    `${time.text} ${labelParts.join('')}。${detailParts.join('')}。${warn ? warn + '。' : ''}タップで編集`);
  main.addEventListener('click', () => openEditor(s));

  const dup = el('button', 'alarm-dup', '複製');
  dup.type = 'button';
  dup.setAttribute('aria-label', `${s.name}を複製`);
  dup.addEventListener('click', () => duplicate(s));

  const sw = mkSwitch(!!s.enabled, `${s.name}を有効にする`, (on, b) => toggleSchedule(s, on, b));

  row.append(del, main, dup, sw);
  return row;
}

function setEditMode(on) {
  editMode = on;
  $('#edit-btn').textContent = on ? '完了' : '編集';
  $('#edit-btn').classList.toggle('is-bold', on);
  $('#sched-groups').classList.toggle('is-editing', on);
}

function renderEmptyPresets() {
  const box = $('#empty-presets');
  box.textContent = '';
  for (const p of PRESETS) {
    const b = el('button', 'cell preset-cell');
    b.type = 'button';
    const lab = el('span', 'cell-label');
    lab.append(el('b', null, p.title), el('small', null, p.desc));
    b.append(lab, icon('chev', 14, 'chev'));
    b.addEventListener('click', () => openEditor(p.make(), { asNew: true, presets: true }));
    box.append(b);
  }
}

// ---------------------------------------------------------------- サウンド

let soundEdit = false;
let playingRef = null;

function renderSounds() {
  const box = $('#sound-groups');
  box.classList.toggle('is-editing', soundEdit);
  const { res, q, kind } = searchArea(box, 'sounds', '音を探す（例：チャイム、鳥、決定、雨）', SOUND_CHIPS, renderSounds);
  const hasUser = (state.sounds.user || []).length > 0;
  $('#sound-edit-btn').hidden = !hasUser;
  if (!hasUser && soundEdit) setSoundEdit(false);

  const notes = {
    builtin: 'この Mac の中で生成した音です。タップで試聴できます。',
    user: 'mp3 / m4a / wav / aiff など（30MB まで）。外部には送信しません。',
    system: 'macOS に入っている効果音です。',
    random: '鳴らすたびに、その中から 1 つを選んで鳴らします。タップで試聴（毎回ちがう音）。',
    effects: '効果音ラボ（soundeffect-lab.info）からこの Mac に取ってきた音です。再配布はできません。',
  };
  for (const [title, key] of SOUND_GROUPS) {
    if (kind && key !== kind) continue;
    const items = (state.sounds[key] || []).filter((s) => SL.matchText(q, soundFields(s, title)));
    if (!items.length && (key !== 'user' || q)) continue;
    if (key === 'effects' || key === 'random') {
      const blocks = foldedBlocks(title, items, (s) => soundRow(s, false), q ? () => true : null, 'sounds');
      blocks[blocks.length - 1].append(el('p', 'footnote', notes[key]));
      res.append(...blocks);
      continue;
    }
    const block = el('section', 'group-block');
    block.append(el('h2', 'group-head', title));
    const group = el('div', 'group');
    for (const s of items) group.append(soundRow(s, key === 'user'));
    if (key === 'user' && !q) group.append(addFileRow());
    block.append(group, el('p', 'footnote', notes[key]));
    res.append(block);
  }
  notFound(res);
}

// ---------------------------------------------------------------- 一覧の検索・絞り込み

const SOUND_CHIPS = [['', 'すべて'], ['random', 'ランダム'], ['builtin', '内蔵'], ['effects', '効果音ラボ'],
  ['user', '自分のファイル'], ['system', 'システム']];
const searchState = {};   // 一覧ごと（'sounds' / 'pick' / 声の一覧の id）の { q, kind }

/** box の先頭に検索欄（と絞り込みボタン）を 1 度だけ作り、結果を入れる場所を返す。
    入力のたびに rerender() が呼ばれるが、検索欄は作り直さないので文字入力が途切れない */
function searchArea(box, key, placeholder, chips, rerender) {
  const st = searchState[key] ||= { q: '', kind: '' };
  let tools = box.querySelector(':scope > .search-tools');
  let res = box.querySelector(':scope > .search-results');
  if (!tools) {
    box.textContent = '';
    tools = el('div', 'search-tools');
    const input = el('input', 'search-input');
    input.type = 'search';
    input.placeholder = placeholder;
    input.value = st.q;
    input.setAttribute('aria-label', placeholder);
    input.addEventListener('input', () => { st.q = input.value; rerender(); });
    tools.append(input);
    if (chips) {
      const row = el('div', 'chips');
      for (const [val, label] of chips) {
        const b = el('button', null, label);
        b.type = 'button';
        b.dataset.kind = val;
        b.addEventListener('click', () => { st.kind = val; rerender(); });
        row.append(b);
      }
      tools.append(row);
    }
    res = el('div', 'search-results');
    box.append(tools, res);
  }
  tools.querySelectorAll('[data-kind]').forEach((b) => b.classList.toggle('is-on', b.dataset.kind === st.kind));
  res.textContent = '';
  return { res, q: st.q.trim(), kind: st.kind };
}

function notFound(res) {
  if (!res.childElementCount) res.append(el('p', 'footnote search-empty', '見つかりませんでした。別のことばで探してみてください。'));
}

const soundFields = (s, title) => [s.label, s.sub, s.category, title, s.ref];

// 開いている折りたたみ（'一覧|組:分類'）。描き直しても開いたままにする
const openFolds = new Set();

/** 効果音・ランダムのように数が多い組は、分類ごとに折りたたむ。
    ユーザーが開いた分類と、open(list) が true の分類は開いておく */
function foldedBlocks(title, items, makeRow, open, listKey = '') {
  const cats = [];
  const byCat = {};
  for (const s of items) {
    const c = s.category || title;
    if (!byCat[c]) { byCat[c] = []; cats.push(c); }
    byCat[c].push(s);
  }
  return cats.map((c) => {
    const d = el('details', 'group-block fold');
    const key = `${listKey}|${title}:${c}`;
    if (openFolds.has(key) || (open && open(byCat[c]))) d.open = true;
    const sum = el('summary', 'group-head');
    sum.append(el('span', null, `${title}：${c}`), el('span', 'fold-n', `${byCat[c].length}`));
    const g = el('div', 'group');
    // 開いたときに初めて行を作る（数百行を一度に作らない）
    const fill = () => { if (!g.childElementCount) for (const s of byCat[c]) g.append(makeRow(s)); };
    if (d.open) fill();
    d.addEventListener('toggle', () => {
      if (d.open) { openFolds.add(key); fill(); } else openFolds.delete(key);
    });
    d.append(sum, g);
    return d;
  });
}

function soundRow(s, deletable) {
  const row = el('div', 'cell sound-row' + (playingRef === s.ref ? ' is-playing' : ''));
  row.dataset.ref = s.ref;
  if (deletable) {
    const del = el('button', 'alarm-del');
    del.type = 'button';
    del.setAttribute('aria-label', `${s.label}を削除`);
    const dot = el('span');
    dot.append(icon('minus', 14));
    del.append(dot);
    del.addEventListener('click', () => deleteSound(s));
    row.append(del);
  }
  const play = el('button', 'sound-play');
  play.type = 'button';
  const playing = playingRef === s.ref;
  play.setAttribute('aria-label', `${s.label}を${playing ? '止める' : '試聴'}`);
  const dot = el('span', 'play-dot');
  dot.append(icon(playing ? 'stop' : 'play', 14));
  play.append(dot, el('span', 'name', s.label));
  if (s.sub) play.title = s.sub;
  play.addEventListener('click', () => {
    if (playingRef === s.ref) stopSound();
    else preview(s.ref);
  });
  row.append(play);
  return row;
}

let uploadStatus = '';
function addFileRow() {
  const b = el('button', 'cell add-cell');
  b.type = 'button';
  const dot = el('span', 'play-dot');
  dot.append(icon('plus', 16));
  b.append(dot, el('span', 'cell-label', 'ファイルを追加'));
  if (uploadStatus) b.append(el('span', 'cell-value', uploadStatus));
  b.disabled = !!uploadStatus && uploadStatus.endsWith('…');
  b.addEventListener('click', () => $('#upload').click());
  return b;
}

function setSoundEdit(on) {
  soundEdit = on;
  $('#sound-edit-btn').textContent = on ? '完了' : '編集';
  $('#sound-edit-btn').classList.toggle('is-bold', on);
  $('#sound-groups').classList.toggle('is-editing', on);
}

function markPlaying(ref) {
  playingRef = ref;
  updatePlayingRows();
  if (ref) watchPlaying();
}

/** 再生中の印を付け替える。一覧は作り直さず、変わった行だけ差し替える */
function updatePlayingRows() {
  const all = {};
  for (const [key, items] of Object.entries(state.sounds || {})) {
    for (const s of items || []) all[s.ref] = [s, key === 'user'];
  }
  document.querySelectorAll('#sound-groups .sound-row').forEach((row) => {
    const hit = all[row.dataset.ref];
    if (hit && row.classList.contains('is-playing') !== (playingRef === row.dataset.ref)) {
      row.replaceWith(soundRow(...hit));
    }
  });
}

let playWatch = null;
function watchPlaying() {
  clearTimeout(playWatch);
  const started = Date.now();
  const check = async () => {
    try {
      const data = await api('GET', '/api/now');
      applyNow(data);
      if (!data.playing && Date.now() - started > 1200) { playingRef = null; updatePlayingRows(); return; }
    } catch { /* 次で見る */ }
    if (Date.now() - started < 10 * 60 * 1000) playWatch = setTimeout(check, 1500);
  };
  playWatch = setTimeout(check, 700);
}

// ---------------------------------------------------------------- 設定

function renderSettings() {
  const st = state.settings;
  setSwitch($('#master'), st.master_enabled !== false);
  $('#set-volume').value = st.default_volume ?? 0.6;
  $('#vol-out').textContent = SL.volumePct(st.default_volume);
  $('#set-rate').value = st.speak_rate ?? 180;
  $('#rate-out').textContent = st.speak_rate ?? 180;
  setRangeFill($('#set-volume'));
  setRangeFill($('#set-rate'));
  const q = st.quiet_hours || {};
  setSwitch($('#quiet-enabled'), !!q.enabled);
  $('#quiet-start').value = q.start || '23:00';
  $('#quiet-end').value = q.end || '07:00';
  $('#quiet-desc').textContent = SL.describeQuiet(q);
  $('#set-voice-val').textContent = voiceLabel(st.default_voice) || 'システム既定';
  renderDesigned();
  renderCalendarSettings();
  renderBgmList();
  renderAISettings();
  renderClaudeSettings();
  renderWeatherSettings();
  renderOutingSettings();
  const neural = state.voices.filter((v) => 'asleep' in v);
  $('#tts-idle-block').hidden = !neural.length;
  const vals = SL.settingValues(state);
  for (const k of Object.keys(vals)) $('#val-' + k).textContent = vals[k];
  const idle = String(st.tts_idle_minutes ?? 30);
  fillSelect($('#set-tts-idle'), TTS_IDLE_OPTIONS, idle);
  const asleep = neural.length && neural.every((v) => v.asleep);
  $('#tts-idle-desc').textContent = (idle === '0'
    ? 'Qwen3-TTS と AivisSpeech はずっと動かしておきます（それぞれメモリを約 3GB 使います）。'
    : 'しばらく使われなかったら止めてメモリを空け、次に声が要るときに自動で起こします。予定の読み上げは鳴る 3 分前から用意するので、遅れません。')
    + (asleep ? ' いまは休んでいます。' : '');
  if (!$('#push-voice').hidden) renderVoiceList($('#set-voice-list'), st.default_voice, (v) => { saveSettings({ default_voice: v }, '声を保存しました'); previewSpeech({ voice: v, rate: Number($('#set-rate').value), volume: Number($('#set-volume').value) }); });
}

async function saveSettings(patch, okMsg) {
  try {
    const data = await api('PUT', '/api/settings', patch);
    state.settings = data.settings;
    renderSettings();
    renderSchedules();
    await poll();
    if (okMsg) toast(okMsg);
    if (currentTab === 'timeline') loadTimeline(false);
  } catch (e) {
    fail(e);
    renderSettings();
  }
}

function setMaster(on) {
  return saveSettings({ master_enabled: on }, on ? '全体をオンにしました' : '全体をオフにしました');
}

function renderVoiceList(box, chosen, onPick, firstTitle) {
  box.dataset.chosen = chosen || '';
  const again = () => renderVoiceList(box, box.dataset.chosen, onPick, firstTitle);
  const { res, q } = searchArea(box, box.id, '声を探す（例：アナウンサー、女性、英語、Aivis）', null, again);
  const pick = (value) => { box.dataset.chosen = value; onPick(value); };
  const hit = (v) => SL.matchText(q, [v.label, v.name, v.locale, v.description,
    v.locale.startsWith('ja') ? '日本語' : '英語 english',
    v.name.startsWith('qwen:') ? 'qwen 機械学習' : v.name.startsWith('aivis:') ? 'aivisspeech 機械学習' : 'say 標準']);
  const mk = (title, items) => {
    const block = el('div', 'group-block');
    if (title) block.append(el('h3', 'group-head', title));
    const g = el('div', 'group');
    for (const [value, label, sub] of items) {
      const cell = checkCell(label, (box.dataset.chosen || '') === value, () => {
        for (const c of box.querySelectorAll('.check-cell')) c.setAttribute('aria-checked', 'false');
        cell.setAttribute('aria-checked', 'true');
        pick(value);
      }, sub);
      g.append(cell);
    }
    block.append(g);
    res.append(block);
  };
  if (!q) mk(firstTitle || null, [['', 'システム既定']]);
  const ja = state.voices.filter((v) => v.locale.startsWith('ja') && hit(v));
  const other = state.voices.filter((v) => !v.locale.startsWith('ja') && hit(v));
  if (ja.length) mk('日本語', ja.map((v) => [v.name, v.label || v.name, v.locale]));
  if (other.length) mk('英語', other.map((v) => [v.name, v.label || v.name, v.locale]));
  const cur = box.dataset.chosen;
  if (cur && !q && !state.voices.some((v) => v.name === cur)) {
    mk('見つからない声', [[cur, cur, 'この Mac にありません']]);
  }
  if (!state.voices.length) {
    res.append(el('p', 'footnote', 'この環境では読み上げの声の一覧を取得できませんでした。'));
  } else {
    notFound(res);
    res.append(el('p', 'footnote', 'タップすると選んで、Mac で試聴します。'));
  }
}

// 声の表示名（Qwen3-TTS の声は内部名 "qwen:ono_anna" ではなく読みやすい名前で出す）
function voiceLabel(name) {
  const v = state.voices.find((x) => x.name === name);
  return (v && v.label) || name;
}

function renderLog() {
  const box = $('#log');
  box.textContent = '';
  if (!state.log.length) {
    const c = el('div', 'cell');
    c.append(el('span', 'cell-label', 'まだ記録がありません'));
    box.append(c);
    return;
  }
  for (const e of state.log) {
    const row = el('div', 'cell log-row');
    row.append(el('span', 'badge lv-' + e.level, LOG_LABELS[e.level] || e.level),
      el('span', 'log-ts', fmtTs(e.ts)), el('span', 'log-msg', e.message));
    box.append(row);
  }
}

async function loadLog() {
  try {
    const data = await api('GET', '/api/log?limit=200');
    state.log = data.log;
    renderLog();
  } catch (e) { fail(e); }
}

function renderAbout() {
  const box = $('#about');
  box.textContent = '';
  const rows = [
    ['接続先', location.origin],
    ['サーバ起動', state.started_at ? state.started_at.replace('T', ' ').slice(0, 16) : '—'],
    ['内蔵サウンド', `${state.sounds.builtin.length} 種類`],
    ['読み上げの声', `${state.voices.length} 種類`],
    ['通信', (() => {
      const a = state.settings.ai || {};
      if (a.enabled && a.provider === 'anthropic') return 'Claude API（インターネット）も使う';
      if (a.enabled) return 'この Mac と AI サーバ';
      return 'この Mac の中だけ';
    })()],
  ];
  for (const [k, v] of rows) {
    const c = el('div', 'cell');
    c.append(el('span', 'cell-label', k), el('span', 'cell-value', v));
    box.append(c);
  }
}

// ---------------------------------------------------------------- 子画面（設定タブ内）

function openPush(id) {
  const p = $(id);
  p.classList.remove('is-leaving');
  p.hidden = false;
  p.querySelector('.push-scroll').scrollTop = 0;
  document.documentElement.classList.add('is-locked');
  const back = p.querySelector('[data-back]');
  setTimeout(() => back && back.focus({ preventScroll: true }), 50);
}

function closePush(p) {
  if (p.hidden) return;
  p.classList.add('is-leaving');
  setTimeout(() => {
    p.hidden = true;
    p.classList.remove('is-leaving');
    if (!$$('.push').some((x) => !x.hidden)) document.documentElement.classList.remove('is-locked');
  }, 200);
}

// ---------------------------------------------------------------- タイムライン

const PX_PER_MIN = 72 / 60;
let tlWeekStart = SL.weekStart(new Date());
let tlDay = SL.isoDate(new Date());
let tlEvents = {};          // 'YYYY-MM-DD' → events（発火時刻の日付で振り分け済み）
let tlNotes = {};           // 'YYYY-MM-DD' → その日の祝日・学校の休み（「PA デー」など）
let tlMaster = true;
let tlFetchedAt = 0;
let tlLayout = null;        // { yOf }
let tlMinute = null;        // 現在線を描いた時刻（分）

async function loadTimeline(scroll) {
  const start = SL.isoDate(tlWeekStart);
  try {
    // 翌週の月曜 0 時台の予定の予告は日曜に鳴るので、8 日分もらって振り分ける
    const data = await api('GET', `/api/calendar?start=${start}&days=8`);
    if (start !== SL.isoDate(tlWeekStart)) return; // 取得中に週が変わった
    tlEvents = SL.eventsByDate(data.days);
    tlNotes = Object.fromEntries(data.days.map((d) => [d.date, d.notes || []]));
    tlMaster = data.master_enabled !== false;
    tlFetchedAt = Date.now();
    renderTimeline(scroll);
  } catch (e) { fail(e); }
}

function renderWeek() {
  const box = $('#tl-week');
  box.textContent = '';
  const today = SL.isoDate(new Date());
  for (let i = 0; i < 7; i++) {
    const d = SL.addDays(tlWeekStart, i);
    const key = SL.isoDate(d);
    const b = el('button', 'day' + (key === today ? ' is-today' : ''));
    b.type = 'button';
    b.setAttribute('aria-pressed', key === tlDay ? 'true' : 'false');
    // 点は「その日に鳴る予定の数」（時報のような一定間隔は 1 つと数える）
    const mains = new Set((tlEvents[key] || []).filter((e) => e.tag === 'main' && e.enabled && !e.off)
      .map((e) => e.schedule_id)).size;
    b.setAttribute('aria-label', `${d.getMonth() + 1}月${d.getDate()}日（${SL.DAYS[i]}）${mains ? `、予定${mains}件` : ''}`);
    b.append(el('span', 'w', SL.DAYS[i]), el('span', 'n', String(d.getDate())),
      el('span', 'dots', '•'.repeat(Math.min(mains, 4))));
    b.addEventListener('click', () => { tlDay = key; renderTimeline(true); });
    box.append(b);
  }
}

function renderTlTitle() {
  $('#tl-month').textContent = SL.weekRangeLabel(SL.isoDate(tlWeekStart));
  const now = new Date();
  const notes = (tlNotes[tlDay] || []).join('・');
  $('#tl-day').textContent = (tlDay === SL.isoDate(now)
    ? `今日 · ${hmOf(now)}`
    : SL.onceLabel(tlDay)) + (notes ? ` · ${notes}` : '');
  $('#tl-today').hidden = tlDay === SL.isoDate(now);
}

function renderTimeline(scroll) {
  renderWeek();
  renderTlTitle();
  const axis = $('#tl-axis');
  axis.textContent = '';
  const events = tlEvents[tlDay] || [];
  const byId = Object.fromEntries(state.schedules.map((s) => [s.id, s]));
  const minOf = (iso) => { const d = SL.parseLocal(iso); return d.getHours() * 60 + d.getMinutes(); };

  // --- 描画するかたまりを作る
  const items = [];
  const leadsByMain = {};
  for (const e of events) {
    if (e.tag === 'lead' || e.tag === 'late') (leadsByMain[`${e.schedule_id}|${e.main_at}`] ||= []).push(e);
  }
  const chimeRows = {};
  for (const e of events) {
    if (e.tag === 'main' && e.kind === 'interval') {
      const key = `${e.schedule_id}|${Math.floor(minOf(e.at) / 60)}`;
      (chimeRows[key] ||= []).push(e);
    } else if (e.tag === 'main') {
      // カレンダーの予定は、読み上げの時刻（点）ではなく予定そのものの開始時刻にカードを置く
      const span = (e.source === 'calendar' || e.loop) && (e.starts_at || '').slice(0, 10) === tlDay;
      const endsToday = span && e.ends_at && e.ends_at.slice(0, 10) === tlDay;
      items.push({ min: span ? minOf(e.starts_at) : minOf(e.at), span,
        end: endsToday ? minOf(e.ends_at) : null,
        node: tlCard(e, leadsByMain[`${e.schedule_id}|${e.at}`] || [], byId[e.schedule_id]) });
    } else if ((e.tag === 'lead' || e.tag === 'late') && e.kind !== 'interval' && e.main_at.slice(0, 10) !== tlDay) {
      // 本番が翌日（0 時台）の予告・本番が前日の過ぎたお知らせは単独で出す
      items.push({ min: minOf(e.at), node: tlLeadOnly(e, byId[e.schedule_id]) });
    }
  }
  for (const rows of Object.values(chimeRows)) {
    items.push({ min: minOf(rows[0].at), node: tlChimes(rows, byId[rows[0].schedule_id]) });
  }
  // 現在時刻の線も並びに入れて、カードと重ならないようにする
  const now = new Date();
  const isToday = tlDay === SL.isoDate(now);
  if (isToday) {
    const n = el('div', 'tl-now');
    n.append(el('span', null, hmOf(now)), el('i'));
    items.push({ min: now.getHours() * 60 + now.getMinutes() + now.getSeconds() / 60, node: n, now: true });
  }
  items.sort((a, b) => a.min - b.min);
  tlMinute = isToday ? hmOf(now) : null;

  $('#tl-empty').hidden = events.length > 0;

  // --- 高さを測ってから、重ならないように縦方向へずらす（ずれた分だけ時間軸も伸ばす）
  const wraps = items.map((it) => {
    const w = el('div', it.now ? 'tl-item tl-item-now' : 'tl-item');
    w.style.visibility = 'hidden';
    w.append(it.node);
    axis.append(w);
    return w;
  });
  const heights = wraps.map((w) => w.offsetHeight);
  const segs = [{ from: 0, shift: 0 }];
  let cursor = -Infinity;
  const GAP = 8;
  // 時間帯で置いたカードの下の端。カードが予定の長さより高いときは、終了時刻の線をカードの下の端まで下げる
  const pending = [];
  const flush = (upto) => {
    pending.sort((a, b) => a.end - b.end);
    while (pending.length && pending[0].end <= upto) {
      const p = pending.shift();
      const cur = segs[segs.length - 1].shift;
      const at = p.end * PX_PER_MIN + cur;
      if (p.bottom > at) segs.push({ from: p.end, shift: cur + (p.bottom - at) });
    }
  };
  items.forEach((it, i) => {
    flush(it.min);
    let shift = segs[segs.length - 1].shift;
    // 時刻の位置からどれだけ上に出すか（時間帯で置くカードは、上の端をちょうど開始時刻に合わせる）
    const lift = it.now ? 10 : it.span ? 0 : 14;
    const ideal = it.min * PX_PER_MIN + shift - lift;
    if (ideal < cursor) {
      shift += cursor - ideal;
      segs.push({ from: it.min, shift });
    }
    const top = it.min * PX_PER_MIN + shift - lift;
    wraps[i].style.top = `${top}px`;
    wraps[i].style.visibility = '';
    cursor = top + heights[i] + GAP;
    if (it.span && it.end != null && it.end > it.min) pending.push({ end: it.end, bottom: top + heights[i] });
  });
  flush(Infinity);
  const yOf = (min) => {
    let shift = 0;
    for (const s of segs) if (s.from <= min) shift = s.shift;
    return min * PX_PER_MIN + shift;
  };
  const total = Math.max(yOf(24 * 60), cursor) + 24;
  axis.style.height = `${total}px`;

  const line = el('div', 'tl-line');
  axis.prepend(line);
  for (let h = 0; h <= 24; h++) {
    const row = el('div', 'tl-hour');
    row.style.top = `${yOf(h * 60)}px`;
    row.append(el('span', null, `${h}:00`), el('i'));
    axis.prepend(row);
  }
  for (const e of events) {
    const muted = SL.eventState(e, tlMaster)[1];
    const dot = el('span', 'tl-dot' + (e.tag !== 'main' ? ' is-lead' : '') + (e.past ? ' is-past' : '')
      + (muted ? ' is-muted' : ''));
    dot.style.top = `${yOf(minOf(e.at))}px`;
    axis.append(dot);
  }

  tlLayout = { yOf };
  if (scroll) scrollTimeline(events.length ? minOf(events[0].at) : 8 * 60);
}

/** 分が変わったら描き直す（現在線の位置と「あと○分」を更新） */
function tickTimeline() {
  if (currentTab !== 'timeline') return;
  renderTlTitle();
  if (tlMinute && tlMinute !== hmOf(new Date())) renderTimeline(false);
}

function scrollTimeline(fallbackMin) {
  if (currentTab !== 'timeline' || !tlLayout) return;
  const now = new Date();
  const min = tlDay === SL.isoDate(now) ? now.getHours() * 60 + now.getMinutes() : fallbackMin;
  const axis = $('#tl-axis');
  const head = $('.tl-head').offsetHeight;
  const top = axis.getBoundingClientRect().top + window.scrollY + tlLayout.yOf(min);
  window.scrollTo({ top: Math.max(0, top - head - 110), behavior: 'auto' });
}

function tlCard(e, leads, sched) {
  const [msg, muted] = SL.eventState(e, tlMaster);
  const b = el('button', 'tl-card' + (e.past ? ' is-past' : '') + (muted ? ' is-muted' : ''));
  b.type = 'button';
  const top = el('div', 'tl-card-top');
  const cal = (e.source === 'calendar' || e.loop) && e.starts_at;
  top.append(el('span', 't', cal ? `${hmAt(e.starts_at)}–${hmAt(e.ends_at || e.starts_at)}` : hmAt(e.at)),
    el('span', 'n', e.name));
  if (!e.past && !muted) top.append(el('span', 'rel', SL.fmtCountdown(e.at)));
  b.append(top);
  if (cal && e.ends_at && e.ends_at.slice(0, 10) === e.starts_at.slice(0, 10)) {
    // 予定の長さぶんの高さにする（1 時間の予定なら 1 時間ぶん）
    const mins = (SL.parseLocal(e.ends_at) - SL.parseLocal(e.starts_at)) / 60000;
    if (mins > 0) b.style.minHeight = `${Math.round(mins * PX_PER_MIN)}px`;
  }
  if (sched) {
    const a = sched.action || {};
    const parts = a.type === 'both' ? [soundLabel(a.sound), `＋「${a.text || ''}」`] : whatParts(a);
    b.append(phrased('span', 'tl-card-sub', parts));
  } else if (e.source === 'ai') {
    b.append(phrased('span', 'tl-card-sub', ['AI が今日の予定をまとめて読み上げます']));
  } else if (e.source === 'calendar') {
    b.append(phrased('span', 'tl-card-sub', [`カレンダー「${e.calendar || ''}」`, ` · ${hmAt(e.at)} に読み上げ`]));
  }
  if (leads.length) {
    const pills = el('div', 'tl-pills');
    for (const l of leads) {
      const lm = SL.eventState(l, tlMaster)[1];
      pills.append(el('span', 'tl-pill-s' + (lm ? ' is-muted' : ''), `${hmAt(l.at)} ${l.tag === 'late' ? '過ぎたお知らせ' : '予告'}`));
    }
    b.append(pills);
  }
  if (msg) {
    const st = el('span', 'tl-state');
    if (muted && e.quiet) st.append(icon('moon', 12));
    st.append(el('span', null, msg));
    b.append(st);
  }
  b.setAttribute('aria-label', `${hmAt(e.at)} ${e.name}${msg ? '、' + msg : ''}`);
  b.addEventListener('click', () => openOccurrence(e, sched));
  return b;
}

function tlLeadOnly(e, sched) {
  const [msg, muted] = SL.eventState(e, tlMaster);
  const wrap = el('div', 'tl-chimes');
  const b = el('button', 'tl-chime' + (e.past ? ' is-past' : '') + (muted ? ' is-muted' : ''));
  b.type = 'button';
  const what = e.tag === 'late' ? '過ぎたお知らせ' : '予告';
  b.append(icon(muted && e.quiet ? 'moon' : 'bell', 14), el('b', null, `${hmAt(e.at)} ${what}`),
    el('span', 'n', `${e.name}（${hmAt(e.main_at)}）`));
  b.setAttribute('aria-label', `${hmAt(e.at)} ${e.name}の${what}${msg ? '、' + msg : ''}`);
  if (msg) b.title = msg;
  b.addEventListener('click', () => openOccurrence(e, sched));
  wrap.append(b);
  return wrap;
}

function tlChimes(rows, sched) {
  const wrap = el('div', 'tl-chimes');
  const mk = (label, e) => {
    const [msg, muted] = SL.eventState(e, tlMaster);
    const b = el('button', 'tl-chime' + (e.past ? ' is-past' : '') + (muted ? ' is-muted' : ''));
    b.type = 'button';
    b.append(icon(muted && e.quiet ? 'moon' : 'bell', 14), el('b', null, label), el('span', 'n', e.name));
    b.setAttribute('aria-label', `${label} ${e.name}${msg ? '、' + msg : ''}`);
    if (msg) b.title = msg;
    b.addEventListener('click', () => openOccurrence(e, sched));
    return b;
  };
  if (rows.length > 4) {
    // 細かい間隔は 1 時間ぶんをまとめる
    const b = mk(`${hmAt(rows[0].at)}〜${hmAt(rows[rows.length - 1].at)}`, rows[rows.length - 1]);
    b.querySelector('.n').textContent = `${rows[0].name} · ${rows.length}回`;
    wrap.append(b);
  } else {
    for (const e of rows) wrap.append(mk(hmAt(e.at), e));
  }
  return wrap;
}

// ---------------------------------------------------------------- タイムラインの 1 回ぶん

let ocResolve = null;
/** 選択肢のシート。options: [{ key, label, danger }]。選んだ key（閉じたら null）を返す */
function choiceSheet(title, sub, stateText, options) {
  const d = $('#occsheet');
  $('#oc-title').textContent = title;
  $('#oc-sub').textContent = sub || '';
  $('#oc-state').textContent = stateText || '';
  const box = $('#oc-actions');
  box.textContent = '';
  if (ocResolve) ocResolve(null);
  return new Promise((resolve) => {
    ocResolve = resolve;
    for (const o of options) {
      const b = el('button', 'as-btn' + (o.danger ? ' is-danger' : ''), o.label);
      b.type = 'button';
      b.addEventListener('click', () => closeChoice(o.key));
      box.append(b);
    }
    d.showModal();
  });
}

function closeChoice(key) {
  const d = $('#occsheet');
  if (d.open) d.close();
  if (ocResolve) { const r = ocResolve; ocResolve = null; r(key); }
}

/** タイムラインで 1 回ぶんを押したとき。繰り返しの予定は「この日だけ鳴らさない」、カレンダーは読み上げる・読み上げない */
async function openOccurrence(e, sched) {
  if (e.source === 'calendar') return openCalendarEvent(e);
  if (!sched) return;
  if (sched.kind === 'once') { openEditor(sched); return; }
  const day = e.base_date || e.at.slice(0, 10);
  const [msg] = SL.eventState(e, tlMaster);
  const chimes = sched.kind === 'interval';
  const opts = [];
  if (e.skipped) opts.push({ key: 'on', label: 'この日も鳴らす' });
  else if (!e.past) opts.push({ key: 'off', label: chimes ? 'この日は鳴らさない（この日の分すべて）' : 'この日だけ鳴らさない', danger: true });
  if (!e.past) opts.push({ key: 'test', label: '試しに鳴らす' });
  opts.push({ key: 'edit', label: '予定を編集（毎回の設定）' });
  const when = chimes ? SL.onceLabel(day) : `${SL.onceLabel(day)} ${hmAt(e.main_at || e.at)}`;
  const key = await choiceSheet(sched.name, `${when} · ${SL.repeatSummary(sched)}`, msg, opts);
  if (key === 'edit') openEditor(sched);
  else if (key === 'test') testSchedule(sched.id, e.tag);
  else if (key === 'on' || key === 'off') {
    try {
      const data = await api('POST', `/api/schedules/${sched.id}/skip`, { date: day, off: key === 'off' });
      Object.assign(sched, data.schedule);
      toast(key === 'off' ? `${SL.onceLabel(day)} は鳴らしません` : `${SL.onceLabel(day)} も鳴らします`);
      renderSchedules();
      poll();
      loadTimeline(false);
    } catch (err) { fail(err); }
  }
}

async function openCalendarEvent(e) {
  const day = (e.starts_at || e.at).slice(0, 10);
  const span = e.starts_at ? `${hmAt(e.starts_at)}–${hmAt(e.ends_at || e.starts_at)}` : hmAt(e.at);
  let msg = SL.eventState(e, tlMaster)[0];
  if (!msg) msg = `${hmAt(e.at)} に読み上げます`;
  const opts = [];
  if (e.muted !== 'series' && (!e.past || e.muted === 'event')) {
    opts.push(e.muted === 'event' ? { key: 'event:on', label: 'この回を読み上げる' }
      : { key: 'event:off', label: 'この回は読み上げない', danger: true });
  }
  if (e.recurring || e.muted === 'series') {
    opts.push(e.muted === 'series' ? { key: 'series:on', label: '繰り返しの予定をまた読み上げる' }
      : { key: 'series:off', label: '繰り返しの予定をすべて読み上げない', danger: true });
  }
  if (!e.past) opts.push({ key: 'test', label: '試しに読み上げる' });
  const key = await choiceSheet(e.name, `カレンダー「${e.calendar || ''}」 · ${SL.onceLabel(day)} ${span}`, msg, opts);
  if (key === 'test') { testSchedule(e.schedule_id); return; }
  if (!key) return;
  const [scope, onoff] = key.split(':');
  try {
    const data = await api('POST', '/api/calendar/mute', { event: e.event_id, scope, off: onoff === 'off' });
    state.settings = data.settings;
    toast(onoff === 'off' ? (scope === 'series' ? '繰り返しの予定をすべて読み上げません' : 'この回は読み上げません')
      : '読み上げます');
    poll();
    loadTimeline(false);
  } catch (err) { fail(err); }
}

function shiftWeek(delta) {
  tlWeekStart = SL.addDays(tlWeekStart, delta * 7);
  tlDay = SL.isoDate(SL.addDays(SL.parseLocal(tlDay), delta * 7));
  tlEvents = {};
  renderTimeline(false);
  loadTimeline(true);
}

function goToday() {
  tlWeekStart = SL.weekStart(new Date());
  tlDay = SL.isoDate(new Date());
  loadTimeline(true);
}

// ---------------------------------------------------------------- 全体の描画・通信

function renderAll() {
  renderBanner();
  renderSchedules();
  renderSounds();
  renderSettings();
  renderLog();
  renderAbout();
}

function applyNow(data) {
  state.next_events = data.next_events;
  const was = state.playing;
  state.playing = !!data.playing;
  if (was !== state.playing) renderBanner();
}

async function refresh() {
  try {
    // 効果音の一覧は大きいので別に取る（変わっていなければブラウザの取り置きが使われる）
    const [data, lib] = await Promise.all([
      api('GET', '/api/state', undefined, 20000), api('GET', '/api/sounds', undefined, 20000)]);
    state = Object.assign(state, data, { sounds: lib.sounds });
    syncedAt = Date.now();
    needRefresh = false;
    renderAll();
    if (currentTab === 'timeline') await loadTimeline(false);
  } catch (e) {
    fail(e);
  }
}

async function poll() {
  try {
    const data = await api('GET', '/api/now', undefined, 6000);
    if (needRefresh) { await refresh(); return; }
    syncedAt = Date.now();
    state.next_events = data.next_events;
    state.playing = !!data.playing;
    if ($('#push-log').hidden) state.log = data.log;
    renderBanner();
    if (!$('#push-log').hidden) renderLog();
    if (currentTab === 'timeline') {
      if (Date.now() - tlFetchedAt > 55000) loadTimeline(false);
      else tickTimeline();
    }
  } catch { /* 一時的な失敗は黙って見送る */ }
}

let pollTimer = null;
function startPolling() {
  clearInterval(pollTimer);
  pollTimer = setInterval(poll, 10000);
}

async function stopSound() {
  try {
    await api('POST', '/api/stop');
    state.playing = false;
    playingRef = null;
    renderBanner();
    renderSounds();
    toast('止めました（順番待ちも取り消しました）');
  } catch (e) { fail(e); }
}

async function testSchedule(id, which) {
  try {
    await api('POST', `/api/schedules/${id}/test`, { which: which === 'lead' || which === 'late' ? which : 'main' });
    toast(which === 'lead' ? '予告を鳴らしました' : which === 'late' ? '過ぎたお知らせを鳴らしました' : '鳴らしました');
    watchPlaying();
  } catch (e) { fail(e); }
}

async function toggleSchedule(s, on, sw) {
  try {
    const data = await api('PATCH', `/api/schedules/${s.id}`, { enabled: on });
    Object.assign(s, data.schedule);
    renderSchedules();
    poll();
    if (currentTab === 'timeline') loadTimeline(false);
  } catch (e) {
    setSwitch(sw, !on);
    fail(e);
  }
}

async function removeSchedule(s) {
  if (!(await confirmSheet(`「${s.name}」を削除しますか？`, '予定を削除'))) return false;
  try {
    await api('DELETE', `/api/schedules/${s.id}`);
    toast('削除しました');
    await refresh();
    poll();
    return true;
  } catch (e) { fail(e); return false; }
}

function duplicate(s) {
  const copy = JSON.parse(JSON.stringify(s));
  copy.id = null;
  copy.name = (s.name || '予定') + ' のコピー';
  copy.last_fired = null;
  openEditor(copy, { asNew: true });
}

// --- 言葉で説明して声を作る（Qwen3-TTS）
function renderDesigned() {
  const qwen = state.voices.some((v) => v.name.startsWith('qwen:'));
  $('#design-block').hidden = !qwen;
  const made = state.voices.filter((v) => v.designed);
  $('#designed-block').hidden = !made.length;
  const box = $('#designed-list');
  box.textContent = '';
  for (const v of made) {
    const row = el('div', 'cell');
    const text = el('span', 'cell-label');
    text.append(el('span', null, v.label.replace('（Qwen3-TTS・作った声）', '')));
    if (v.description) text.append(el('span', 'cell-sub', v.description));
    const del = el('button', 'cell-del', '削除');
    del.type = 'button';
    del.addEventListener('click', async () => {
      if (!(await confirmSheet(`声「${text.firstChild.textContent}」を削除しますか？`, '削除'))) return;
      try {
        const res = await api('DELETE', `/api/voices/design/${v.name.split(':').pop()}`);
        state.voices = res.voices;
        renderSettings();
        toast('削除しました');
      } catch (e) { fail(e); }
    });
    row.append(text, del);
    box.append(row);
  }
}

async function makeVoice() {
  const name = $('#d-name').value.trim(), description = $('#d-desc').value.trim();
  if (!name || !description) { toast('名前と声の説明を入れてください', true); return; }
  const btn = $('#d-make');
  btn.disabled = true;
  btn.textContent = '作っています…（30 秒ほど）';
  try {
    const res = await api('POST', '/api/voices/design', { name, description, language: $('#d-lang').value });
    state.voices = res.voices;
    $('#d-name').value = '';
    $('#d-desc').value = '';
    renderSettings();
    toast(`声「${name}」を作りました`);
    previewSpeech({ voice: res.voice.name, rate: Number($('#set-rate').value), volume: Number($('#set-volume').value) });
  } catch (e) { fail(e); } finally {
    btn.disabled = false;
    btn.textContent = 'この説明で声を作る';
  }
}

// --- カレンダー連携
const CAL_LEADS = [0, 5, 10, 15, 30, 60].map((m) => ({ value: String(m), label: m ? `開始の${m}分前` : '開始時刻' }));
const CAL_DEFAULTS = { enabled: false, calendars: [], lead: 10, sound: 'builtin:melody_notice', voice: '', voice_en: '' };

function saveCalendar(patch, msg) {
  const cur = Object.assign({}, CAL_DEFAULTS, state.settings.calendar || {});
  return saveSettings({ calendar: Object.assign(cur, patch) }, msg);
}

function renderCalendarSettings() {
  const feed = state.calendar_feed || {};
  const cfg = Object.assign({}, CAL_DEFAULTS, state.settings.calendar || {});
  const ready = feed.installed && feed.status === 'authorized';
  $('#cal-controls').hidden = $('#cal-list-head').hidden = $('#cal-list').hidden = !ready;
  if (!feed.installed) {
    $('#cal-desc').textContent = 'Mac のカレンダー（iCloud の共有カレンダーも）の予定を読み上げられます。'
      + '使うには Mac mini で scripts/install-calendar.sh を実行して、カレンダーへのアクセスを許可してください。';
    return;
  }
  if (!ready) {
    $('#cal-desc').textContent = 'カレンダーへのアクセスが許可されていません。Mac のシステム設定 → プライバシーとセキュリティ → '
      + 'カレンダー で「sounder カレンダー連携」をオンにしてください。';
    return;
  }
  setSwitch($('#cal-enabled'), !!cfg.enabled);
  fillSelect($('#cal-lead'), CAL_LEADS, String(cfg.lead));
  const sounds = [{ value: '', label: 'なし（読み上げだけ）' }]
    .concat((state.sounds.builtin || []).map((s) => ({ value: s.ref, label: s.label })))
    .concat((state.sounds.random || []).map((s) => ({ value: s.ref, label: s.label })));
  fillSelect($('#cal-sound'), sounds, cfg.sound || '');
  if (!cfg.sound) $('#cal-sound').value = '';
  const enVoices = [{ value: '', label: '日本語と同じ声' }]
    .concat(state.voices.filter((v) => v.locale.startsWith('en')).map((v) => ({ value: v.name, label: v.label || v.name })));
  fillSelect($('#cal-voice-en'), enVoices, cfg.voice_en || '');
  if (!cfg.voice_en) $('#cal-voice-en').value = '';
  const box = $('#cal-list');
  box.textContent = '';
  for (const c of feed.calendars || []) {
    box.append(checkCell(c.title, cfg.calendars.includes(c.id), () => {
      const set = new Set(cfg.calendars);
      set.has(c.id) ? set.delete(c.id) : set.add(c.id);
      saveCalendar({ calendars: (feed.calendars || []).map((x) => x.id).filter((id) => set.has(id)) }, '保存しました');
    }, c.source));
  }
  const when = feed.generated ? SL.fmtWhen(feed.generated.slice(0, 19)) : '—';
  const lead = Number(cfg.lead);
  $('#cal-desc').textContent = `例：「${lead ? `${lead}分後に、算数があります。` : '算数の時間です。'}」 `
    + `声は既定の声（${voiceLabel(state.settings.default_voice) || 'システム既定'}）で読みます。`
    + `タイトルに日本語が無い予定は英語で読みます（例：「NBS starts in ${lead || 10} minutes.」）。終日の予定は読みません。`
    + `禁止時間と「すべての予定を鳴らす」の設定にも従います。予定は 5 分ごとに Mac のカレンダーから読み直します（最終 ${when}）。`;
}

// --- 時間帯で流す（毎日 start〜end のあいだ、サウンドを繰り返し流す。予定・タイムラインには出さない）

let bgmDraft = null;   // 編集中の 1 件（新規は id が空）

function bgmSummary(b) {
  const parts = [`${SL.shortHM(b.start)}〜${SL.shortHM(b.end)}`, soundLabel(b.sound)];
  parts.push((b.outputs || []).length ? outputLabel(b.outputs) : 'この Mac');
  return parts.join(' · ');
}

function renderBgmList() {
  const box = $('#bgm-list');
  box.textContent = '';
  for (const b of state.settings.bgm || []) {
    const row = el('div', 'cell bgm-row' + (b.enabled ? '' : ' is-off'));
    const main = el('button', 'bgm-main');
    main.type = 'button';
    main.append(el('span', 'bgm-name', b.name), el('span', 'cell-sub', bgmSummary(b)));
    main.setAttribute('aria-label', `${b.name}。${bgmSummary(b)}。タップで編集`);
    main.addEventListener('click', () => openBgm(b));
    const sw = mkSwitch(!!b.enabled, `${b.name}を流す`, (on) => saveBgmList(
      (state.settings.bgm || []).map((x) => (x.id === b.id ? { ...x, enabled: on } : x)),
      on ? `${b.name}をオンにしました` : `${b.name}をオフにしました`));
    row.append(main, sw);
    box.append(row);
  }
}

function saveBgmList(list, msg) {
  return saveSettings({ bgm: list }, msg);
}

function openBgm(b) {
  const firstSound = ((state.sounds.user || [])[0] || (state.sounds.builtin || [])[0] || {}).ref || '';
  bgmDraft = b ? JSON.parse(JSON.stringify(b))
    : { id: '', name: '', enabled: true, start: '09:00', end: '10:00', sound: firstSound,
        volume: state.settings.default_volume ?? 0.6, outputs: [] };
  $('#bgm-title').textContent = b ? '時間帯を編集' : '時間帯を追加';
  $('#bgm-name').value = bgmDraft.name;
  setSwitch($('#bgm-enabled'), bgmDraft.enabled);
  $('#bgm-start').value = bgmDraft.start;
  $('#bgm-end').value = bgmDraft.end;
  $('#bgm-volume').value = bgmDraft.volume;
  $('#bgm-delete-block').hidden = !b;
  renderBgmSounds();
  renderBgmValues();
  renderBgmOutputs();
  openPush('#push-bgm');
  loadAirplay(false, $('#bgm-output-scan'));
}

function renderBgmSounds() {
  const sel = $('#bgm-sound');
  sel.textContent = '';
  let known = false;
  for (const [title, key] of [['アップロードしたファイル', 'user'], ['内蔵', 'builtin'], ['Mac のサウンド', 'system']]) {
    const items = state.sounds[key] || [];
    if (!items.length) continue;
    const g = el('optgroup');
    g.label = title;
    for (const x of items) {
      const o = el('option', null, x.label);
      o.value = x.ref;
      if (x.ref === bgmDraft.sound) known = true;
      g.append(o);
    }
    sel.append(g);
  }
  if (bgmDraft.sound && !known) {
    const o = el('option', null, `${soundLabel(bgmDraft.sound)}（見つかりません）`);
    o.value = bgmDraft.sound;
    sel.prepend(o);
  }
  sel.value = bgmDraft.sound;
}

function renderBgmValues() {
  $('#bgm-vol-out').textContent = SL.volumePct(bgmDraft.volume);
  setRangeFill($('#bgm-volume'));
  const { start, end } = bgmDraft;
  $('#bgm-when').textContent = start && end && start !== end
    ? `毎日 ${SL.shortHM(start)} から ${end < start ? '翌日の ' : ''}${SL.shortHM(end)} まで、繰り返し流します。`
    : '';
}

function renderBgmOutputs() {
  const outs = bgmDraft.outputs || [];
  $('#bgm-output-block').hidden = !((airplay && airplay.available) || outs.length);
  outputCells($('#bgm-outputs'), outs, {
    set: (next) => { bgmDraft.outputs = next; renderBgmOutputs(); },
    base: () => Number(bgmDraft.volume ?? 0.6),
    baseLabel: '上の音量と同じ',
    preview: previewBgm,
  });
}

function previewBgm() {
  if (!bgmDraft.sound) { toast('サウンドを選んでください', true); return; }
  const outs = bgmDraft.outputs || [];
  api('POST', '/api/preview', { type: 'sound', sound: bgmDraft.sound, volume: Number(bgmDraft.volume), outputs: outs })
    .then(() => toast(outs.length ? `${outputLabel(outs)} で再生しました` : '再生しました')).catch(fail);
}

async function saveBgm() {
  const b = { ...bgmDraft, name: $('#bgm-name').value.trim(), start: $('#bgm-start').value, end: $('#bgm-end').value };
  if (!b.sound) { toast('サウンドを選んでください', true); return; }
  if (!b.start || !b.end) { toast('時刻を入れてください', true); return; }
  if (b.start === b.end) { toast('止める時刻は、流し始める時刻と違う時刻にしてください', true); return; }
  const list = (state.settings.bgm || []).slice();
  const i = list.findIndex((x) => x.id && x.id === b.id);
  if (i >= 0) list[i] = b; else list.push(b);
  const before = state.settings;
  await saveBgmList(list, '保存しました');
  if (state.settings !== before) { bgmDraft = null; closePush($('#push-bgm')); }
}

async function deleteBgm() {
  const b = bgmDraft;
  if (!(await confirmSheet(`「${b.name}」を削除しますか？`, '削除'))) return;
  const before = state.settings;
  await saveBgmList((state.settings.bgm || []).filter((x) => x.id !== b.id), '削除しました');
  if (state.settings !== before) { bgmDraft = null; closePush($('#push-bgm')); }
}

async function uploadBgmSound(file) {
  if (!file) return;
  const btn = $('#bgm-upload-btn');
  btn.disabled = true;
  btn.textContent = `${file.name} を追加中…`;
  try {
    const data = await uploadSound(file);
    state.sounds = data.sounds;
    bgmDraft.sound = data.sound.ref;
    renderBgmSounds();
    renderSounds();
    toast(`${data.sound.label} を追加しました`);
  } catch (e) { toast(`${file.name}: ${e.message}`, true); }
  btn.disabled = false;
  btn.textContent = 'ファイルを追加…';
  $('#bgm-upload').value = '';
}

// --- 天気（WeatherKit の補助アプリ）
function renderWeatherSettings() {
  const w = state.weather || {};
  $('#go-weather').hidden = !w.installed;
  if (!w.installed) return;
  const loc = w.location || {};
  if (document.activeElement !== $('#weather-q') && !$('#weather-q').value) $('#weather-q').value = loc.name || '';
  const box = $('#weather-desc');
  box.textContent = '';
  let msg;
  if (loc.lat == null) msg = '天気を取る場所を決めてください。朝のお知らせで今日の天気も伝えます。';
  else if (w.status === 'ok') msg = `${loc.name}：${w.summary}。30 分ごとに更新（最終 ${SL.fmtWhen((w.generated || '').slice(0, 19))}）。`;
  else if (w.status === 'error') msg = `天気を取れませんでした（${w.error || ''}）。Apple Developer で WeatherKit がオンになっているか確かめてください。`;
  else msg = `${loc.name}：天気を取りに行っています…`;
  box.append(el('span', null, msg + ' '));
  // Apple Weather の表示と、データの出どころへのリンク（WeatherKit の決まり）
  const a = document.createElement('a');
  a.href = (w.attribution && w.attribution.legal_url) || 'https://weatherkit.apple.com/legal-attribution.html';
  a.target = '_blank';
  a.rel = 'noopener';
  a.textContent = ' Weather のデータについて';
  box.append(a);
}

const OUTING_DEFAULTS = { rephrase: true, french: false, french_voice: 'Amélie', english_voice: '' };

function saveOuting(patch, msg) {
  const cur = Object.assign({}, OUTING_DEFAULTS, state.settings.outing || {});
  return saveSettings({ outing: Object.assign(cur, patch) }, msg);
}

function renderOutingSettings() {
  const cfg = Object.assign({}, OUTING_DEFAULTS, state.settings.outing || {});
  const loc = (state.weather || {}).location || {};
  if (document.activeElement !== $('#outing-pickup')) $('#outing-pickup').value = loc.pickup || '';
  setSwitch($('#outing-rephrase'), !!cfg.rephrase);
  setSwitch($('#outing-french'), !!cfg.french);
  $$('[data-french-only]').forEach((e) => { e.hidden = !cfg.french; });
  const voices = (list, prefix, first) => [{ value: '', label: first }]
    .concat((list || []).filter((v) => (v.locale || '').startsWith(prefix)).map((v) => ({ value: v.name, label: v.label || v.name })));
  fillSelect($('#outing-french-voice'), voices(state.french_voices, 'fr', '予定と同じ声'), cfg.french_voice || '');
  if (!cfg.french_voice) $('#outing-french-voice').value = '';
  fillSelect($('#outing-english-voice'), voices(state.voices, 'en', '予定と同じ声'), cfg.english_voice || '');
  if (!cfg.english_voice) $('#outing-english-voice').value = '';
  const ai = state.settings.ai || {};
  $('#outing-rephrase').disabled = !ai.enabled;
  $('#outing-rephrase-label').textContent = ai.enabled ? 'AI で毎日言い回しを変える' : 'AI で毎日言い回しを変える（AI 連携がオフ）';
}

async function findWeatherPlace() {
  const q = $('#weather-q').value.trim();
  if (!q) { toast('地名を入れてください', true); return; }
  const btn = $('#weather-find');
  btn.disabled = true;
  try {
    const r = await api('POST', '/api/weather/locate', { query: q });
    const box = $('#weather-found');
    box.textContent = '';
    if (!r.found.length) { toast('見つかりませんでした', true); return; }
    const pick = async (f) => {
      box.textContent = '';
      $('#weather-q').value = f.name;
      await saveSettings({ weather: f }, `場所を ${f.name} にしました`);
    };
    if (r.found.length === 1) { await pick(r.found[0]); return; }
    for (const f of r.found) {
      const c = checkCell(f.name, false, () => pick(f), `${f.lat}, ${f.lon}`);
      box.append(c);
    }
  } catch (e) { fail(e); } finally { btn.disabled = false; }
}

// --- Claude API を使う機能
function claudeReady() {
  const a = state.settings.ai || {};
  return !!(a.enabled && a.provider === 'anthropic' && a.claude_api_key_set);
}

function renderClaudeSettings() {
  const c = Object.assign({ enabled: false, time: '06:30' }, (state.settings.ai || {}).closure || {});
  setSwitch($('#ai-closure'), !!c.enabled);
  if (document.activeElement !== $('#ai-closure-time')) $('#ai-closure-time').value = c.time;
  const t = state.closure_today;
  let msg = '11月〜4月の授業日の朝、Claude が TDSB の公式サイトとトロントのニュースをウェブ検索して、大雪などの臨時休校を確かめます。'
    + '休校なら朝のお知らせで伝え、学校の休みの予定（お休みの日に TDSB を選んだもの）は鳴らしません。1 回数円〜十数円かかります。';
  if (t) {
    msg += t.error ? ` 今日：確かめられませんでした（${t.error}）。`
      : t.closed && t.confidence === 'high' ? ` 今日：臨時休校です（${t.reason}）。`
        : t.closed ? ' 今日：休校かもしれない情報がありましたが、はっきりしないので普段どおりにします。'
          : ' 今日：臨時休校はありません。';
  }
  $('#ai-closure-desc').textContent = msg;
}

let noticeEvents = [];
const NOTICE_KINDS = { event: '行事', no_school: '学校が休み', early_dismissal: '早帰り', deadline: '締め切り', other: 'その他' };

async function readNotice(file) {
  if (!file) return;
  if (file.size > 25 * 1024 * 1024) { toast('25MB までのファイルにしてください', true); return; }
  const btn = $('#notice-pick');
  btn.disabled = true;
  btn.textContent = 'Claude が読んでいます…（30 秒ほど）';
  try {
    const data = await new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(String(fr.result).split(',')[1] || '');
      fr.onerror = () => reject(new Error('ファイルを読めませんでした'));
      fr.readAsDataURL(file);
    });
    const r = await api('POST', '/api/ai/notice', { filename: file.name, data });
    noticeEvents = r.events.map((e) => Object.assign({ pick: e.kind !== 'other', remind_time: e.time || '08:20' }, e));
    renderNotice();
    toast(r.events.length ? `${r.events.length} 件見つかりました` : '日付のある行事が見つかりませんでした', !r.events.length);
  } catch (e) { fail(e); } finally {
    btn.disabled = false;
    btn.textContent = 'お知らせ（PDF・写真）を選ぶ';
    $('#notice-file').value = '';
  }
}

function renderNotice() {
  const box = $('#notice-results');
  box.textContent = '';
  for (const e of noticeEvents) {
    const row = el('div', 'cell notice-row');
    const check = el('button', 'notice-check');
    check.type = 'button';
    check.setAttribute('role', 'checkbox');
    check.setAttribute('aria-checked', e.pick ? 'true' : 'false');
    check.append(icon('check', 16));
    check.addEventListener('click', () => { e.pick = !e.pick; renderNotice(); });
    const label = el('span', 'cell-label');
    label.append(el('span', null, e.title),
      el('span', 'cell-sub', `${SL.onceLabel(e.date)} ${e.time || ''} · ${NOTICE_KINDS[e.kind] || e.kind}${e.note ? ' · ' + e.note : ''}`));
    row.append(check, label);
    if (e.kind !== 'no_school') {
      const t = el('input', 'cell-input');
      t.type = 'time';
      t.value = e.remind_time;
      t.setAttribute('aria-label', `${e.title} を知らせる時刻`);
      t.addEventListener('change', () => { e.remind_time = t.value; });
      row.append(t);
    }
    box.append(row);
  }
  $('#notice-apply').hidden = !noticeEvents.length;
}

async function applyNotice() {
  const items = noticeEvents.filter((e) => e.pick);
  if (!items.length) { toast('追加するものを選んでください', true); return; }
  try {
    const r = await api('POST', '/api/ai/notice/apply', { items });
    noticeEvents = [];
    renderNotice();
    toast(`${r.added.length} 件追加しました`);
    await refresh();
  } catch (e) { fail(e); }
}

async function draftFromWords() {
  const text = $('#nl-text').value.trim();
  if (!text) { toast('どんな予定か入れてください', true); return; }
  const btn = $('#nl-go');
  btn.disabled = true;
  btn.textContent = 'Claude が考えています…';
  try {
    const r = await api('POST', '/api/ai/schedule', { text });
    // 下書きを編集画面に入れる（まだ保存しない）
    openEditor(r.draft, { asNew: true, fromWords: true });
    $('#nl-text').value = text;
    toast('下書きを作りました。確かめてから保存してください');
  } catch (e) { fail(e); } finally {
    btn.disabled = false;
    btn.textContent = 'この内容で下書きを作る';
  }
}

// --- AI 連携（オプション）
const AI_DAYS = [
  { value: '0,1,2,3,4,5,6', label: '毎日' }, { value: '0,1,2,3,4', label: '平日' }, { value: '5,6', label: '週末' },
];
let aiLastText = '';

function aiSettings() {
  const a = state.settings.ai || {};
  // API キーは画面に返ってこない（*_set で入っているかだけ分かる）。保存のときも送らない＝そのまま
  return Object.assign({ enabled: false, provider: 'openai', url: 'http://spark-1:8000/v1', model: '', claude_model: '' }, a,
    { briefing: Object.assign({ enabled: false, time: '07:30', days: [0, 1, 2, 3, 4, 5, 6], sound: 'builtin:melody_morning', voice: '' }, a.briefing || {}) });
}

function saveAI(patch, msg) {
  const cur = aiSettings();
  const next = Object.assign(cur, patch, { briefing: Object.assign(cur.briefing, patch.briefing || {}) });
  delete next.api_key_set;
  delete next.claude_api_key_set;
  return saveSettings({ ai: next }, msg);
}

function renderAISettings() {
  const a = aiSettings();
  setSwitch($('#ai-enabled'), !!a.enabled);
  const claude = a.provider === 'anthropic';
  $$('#push-ai [data-ai-only]').forEach((n) => {
    n.hidden = !a.enabled || (n.dataset.provider && n.dataset.provider !== a.provider);
  });
  $('#ai-provider').value = a.provider || 'openai';
  if (document.activeElement !== $('#ai-url')) $('#ai-url').value = a.url || '';
  if (document.activeElement !== $('#ai-model')) $('#ai-model').value = a.model || '';
  if (document.activeElement !== $('#ai-claude-model')) $('#ai-claude-model').value = a.claude_model || '';
  $('#ai-claude-key').placeholder = a.claude_api_key_set ? '設定済み（変えるときだけ入力）' : 'sk-ant-…';
  $('#ai-desc').textContent = !a.enabled
    ? '同じネットワークや Tailscale の AI サーバ（OpenAI 互換の API）、または Claude API を使って、今日の予定をまとめて朝に読み上げたりできます。'
    : claude
      ? '予定の中身（カレンダーの予定名・時刻・場所、天気、祝日・休校日）を Anthropic の Claude API に送って文を作らせます（インターネット経由・API の利用料がかかります）。'
        + 'API キーは Mac mini の中にだけ保存し、画面には表示しません。AI が答えないときは決まった文で読み上げます。'
      : '予定の中身（カレンダーの予定名・時刻・場所、祝日・休校日）を、このサーバの AI に送って文を作らせます。'
        + 'OpenAI 互換の API（vLLM・Ollama・LM Studio など）が使えます。AI が答えないときは決まった文で読み上げます。';
  const b = a.briefing;
  setSwitch($('#ai-brief'), !!b.enabled);
  if (document.activeElement !== $('#ai-brief-time')) $('#ai-brief-time').value = b.time;
  if (document.activeElement !== $('#ai-brief-off')) $('#ai-brief-off').value = b.holiday_time || '';
  fillSelect($('#ai-brief-days'), AI_DAYS, (b.days || []).join(','));
  const sounds = [{ value: '', label: 'なし（読み上げだけ）' }]
    .concat((state.sounds.builtin || []).map((s) => ({ value: s.ref, label: s.label })));
  fillSelect($('#ai-brief-sound'), sounds, b.sound || '');
  if (!b.sound) $('#ai-brief-sound').value = '';
  $('#ai-brief-desc').textContent = (aiLastText ? `今日のお知らせ：「${aiLastText}」 ` : '')
    + `${b.time} に、今日の天気と、カレンダー連携で選んだカレンダーの今日の予定をまとめて、既定の声で読み上げます。`
    + (b.holiday_time ? `土日と祝日（オンタリオ州）は ${b.holiday_time} に鳴らします（学校だけの休みはいつもの時刻）。` : '休みの日の時刻を入れると、土日と祝日だけその時刻に鳴らします。');
}

// ---------------------------------------------------------------- 読み上げ（その場で）

const JOB_DONE = ['done', 'failed', 'stopped'];
let spJob = null;          // いま見ている再生の記録
let spSystem = {};         // Mac 本体の音量
let spTimer = null;

function renderSpeak() {
  const voices = [{ value: '', label: `既定の声（${voiceLabel(state.settings.default_voice) || 'システム既定'}）` }]
    .concat(state.voices.map((v) => ({ value: v.name, label: v.label || v.name })));
  const keep = $('#sp-voice').value;
  fillSelect($('#sp-voice'), voices, keep || '');
  if (!keep) $('#sp-voice').value = '';
  renderSpeakStatus();
  loadSpeakHistory();
}

function fmtJobTime(iso) { return iso ? iso.slice(11, 19) : ''; }

function renderSpeakStatus() {
  const box = $('#sp-status');
  const j = spJob;
  box.hidden = !j;
  if (!j) return;
  box.className = 'sp-status is-' + j.state;
  box.textContent = '';
  const msg = {
    queued: '順番待ち…',
    preparing: '声を作っています…（機械学習の声は数秒かかります）',
    playing: 'Mac で再生中…',
    done: `再生しました（${fmtJobTime(j.finished)} に終了・${j.seconds} 秒）`,
    stopped: `止まりました：${j.reason || ''}`,
    failed: `再生できませんでした：${j.reason || ''}`,
  }[j.state] || j.state;
  box.append(el('strong', null, (j.state === 'done' ? '✓ ' : j.state === 'failed' ? '✕ ' : '') + msg));
  if (j.note) box.append(el('span', null, j.note));
  // 音は Mac で出ていても、本体の音量が 0・ミュートなら聞こえない
  if (spSystem.muted) box.append(el('span', 'warn', 'Mac 本体がミュートになっています。スピーカーから音は出ていません。'));
  else if (spSystem.volume === 0) box.append(el('span', 'warn', 'Mac 本体の音量が 0 です。スピーカーから音は出ていません。'));
  else if (spSystem.volume != null && spSystem.volume < 20) box.append(el('span', 'warn', `Mac 本体の音量が ${spSystem.volume}% と小さめです。`));
}

async function speakNow(text) {
  text = (text ?? $('#sp-text').value).trim();
  if (!text) { toast('読み上げる文章を入れてください', true); return; }
  const btn = $('#sp-go');
  btn.disabled = true;
  try {
    const r = await api('POST', '/api/speak', { text, voice: $('#sp-voice').value });
    spJob = r.job;
    spSystem = r.system || {};
    renderSpeakStatus();
    watchSpeakJob(r.job.id);
  } catch (e) { fail(e); btn.disabled = false; }
}

function watchSpeakJob(id) {
  clearTimeout(spTimer);
  const started = Date.now();
  const tick = async () => {
    try {
      const r = await api('GET', `/api/jobs/${id}`);
      if (spJob && spJob.id === id) { spJob = r.job; renderSpeakStatus(); }
      if (JOB_DONE.includes(r.job.state)) {
        $('#sp-go').disabled = false;
        loadSpeakHistory();
        return;
      }
    } catch { /* 次で見る */ }
    if (Date.now() - started < 5 * 60 * 1000) spTimer = setTimeout(tick, 500);
    else $('#sp-go').disabled = false;
  };
  spTimer = setTimeout(tick, 300);
}

async function loadSpeakHistory() {
  try {
    const r = await api('GET', '/api/jobs?kind=speak');
    const box = $('#sp-history');
    box.textContent = '';
    $('#sp-history-block').hidden = !r.jobs.length;
    for (const j of r.jobs.slice(0, 10)) {
      const row = el('div', 'cell sp-row');
      const mark = { done: '✓', failed: '✕', stopped: '■' }[j.state] || '…';
      const label = el('span', 'cell-label');
      label.append(el('span', 'sp-row-text', j.text || ''),
        el('span', 'cell-sub', `${mark} ${fmtJobTime(j.created)}　${{ done: '再生しました', failed: '失敗', stopped: '止めました' }[j.state] || '処理中'}`));
      const again = el('button', 'cell-del sp-again', 'もう一度');
      again.type = 'button';
      again.addEventListener('click', () => { $('#sp-text').value = j.text || ''; speakNow(j.text); });
      row.append(label, again);
      box.append(row);
    }
  } catch { /* 表示しないだけ */ }
}

const TTS_IDLE_OPTIONS = [['0', '休ませない'], ['10', '10分使わなかったら'], ['30', '30分使わなかったら'],
  ['60', '1時間使わなかったら'], ['180', '3時間使わなかったら']].map(([value, label]) => ({ value, label }));

/** 読み上げを Mac で試聴する（声・速さを変えたとき）。文章が空なら声の言語に合う見本を読む */
function previewSpeech({ voice, rate, volume, text }) {
  const v = state.voices.find((x) => x.name === voice);
  const ja = !v || v.locale.startsWith('ja');
  const sample = (text || '').trim() || (ja ? 'お出かけの時間です。' : "It's time to go.");
  api('POST', '/api/preview', { type: 'speak', text: sample, voice: voice || '', rate, volume })
    .then(() => toast(v && v.asleep ? 'Mac で再生します（声のエンジンを起こすので 10 秒ほどかかります）'
      : v && 'asleep' in v ? 'Mac で再生します（声を作るのに数秒かかります）' : 'Mac で再生します'))
    .catch(fail);
}

async function preview(ref) {
  if (!ref) { toast('サウンドを選んでください', true); return; }
  try {
    await api('POST', '/api/preview', { type: 'sound', sound: ref });
    markPlaying(ref);
  } catch (e) { fail(e); }
}

async function deleteSound(s) {
  const name = s.ref.slice('user:'.length);
  if (!(await confirmSheet(`「${s.label}」を削除しますか？`, 'サウンドを削除'))) return;
  try {
    const data = await api('DELETE', `/api/sounds/${encodeURIComponent(name)}`);
    state.sounds = data.sounds;
    renderSounds();
    toast('削除しました');
  } catch (e) { fail(e); }
}

async function uploadSound(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  }
  return api('POST', '/api/sounds', { filename: file.name, data: btoa(bin) });
}

async function uploadFiles(files) {
  for (const file of files) {
    uploadStatus = `${file.name} を追加中…`;
    renderSounds();
    try {
      const data = await uploadSound(file);
      state.sounds = data.sounds;
      uploadStatus = `${data.sound.label} を追加しました`;
      renderSounds();
    } catch (e) {
      uploadStatus = '';
      renderSounds();
      toast(`${file.name}: ${e.message}`, true);
    }
  }
  $('#upload').value = '';
  setTimeout(() => { uploadStatus = ''; renderSounds(); }, 4000);
}

// ---------------------------------------------------------------- 編集シート

function blank() {
  const now = new Date();
  return {
    id: null, name: '', enabled: true, kind: 'weekly', time: `${SL.pad2(now.getHours())}:00`,
    date: SL.isoDate(now),
    days: [0, 1, 2, 3, 4], every_minutes: 60, every_weeks: 1, week_of: SL.isoDate(now),
    day_of_month: String(now.getDate()), month: String(now.getMonth() + 1),
    window: { start: '09:00', end: '21:00' }, lead_times: [], late_times: [], note: '', skip: [], outing: false, proverb: false,
    action: {
      type: 'sound', sound: 'builtin:doorbell',
      volume: state.settings.default_volume ?? 0.6, repeat: 1,
      text: '', voice: state.settings.default_voice || '', rate: state.settings.speak_rate ?? 180,
    },
    lead_action: { sound: 'builtin:melody_notice', speak_remaining: false },
  };
}

/** sched を下書きにしてシートを開く。
    opts.asNew: 新規として保存 / opts.presets: よく使う型を出す / opts.dateISO・opts.kind: 新規の初期値 */
function openEditor(sched, opts = {}) {
  const b = blank();
  draft = sched ? JSON.parse(JSON.stringify(sched)) : b;
  if (!sched && opts.kind) draft.kind = opts.kind;
  if (!sched && opts.dateISO) {
    draft.date = opts.dateISO;
    draft.days = [(SL.parseLocal(opts.dateISO).getDay() + 6) % 7];
  }
  draft.action = Object.assign({}, b.action, draft.action || {});
  draft.lead_action = Object.assign({}, b.lead_action, draft.lead_action || {});
  if (!draft.window) draft.window = b.window;
  if (!draft.date) draft.date = b.date;
  if (!draft.time) draft.time = b.time;
  if (!draft.every_minutes) draft.every_minutes = 60;
  draft.every_weeks = Number(draft.every_weeks) || 1;
  if (!draft.week_of) draft.week_of = b.week_of;
  draft.day_of_month = String(draft.day_of_month ?? b.day_of_month);
  draft.month = String(draft.month ?? b.month);
  if (!draft.days || !draft.days.length) draft.days = draft.kind === 'interval' ? [0, 1, 2, 3, 4, 5, 6] : b.days;
  draft.lead_times = draft.lead_times || [];
  draft.late_times = draft.late_times || [];
  draft.skip = draft.skip || [];
  if (!draft.action.sound) draft.action.sound = b.action.sound;
  draft._sound = draft.action.type !== 'speak';
  draft._speak = draft.action.type !== 'sound';
  editing = opts.asNew ? null : (sched ? sched.id : null);

  $('#editor-title').textContent = editing ? '予定を編集' : '予定を追加';
  $('#editor-error').hidden = true;
  $('#preset-strip').hidden = !(opts.presets || !sched);
  $('#nl-block').hidden = !(claudeReady() && (opts.presets || !sched || opts.fromWords));
  $('#editor-danger').hidden = !editing;

  const hist = [];
  if (editing && sched.enabled && sched.next_at) hist.push(`次回 ${SL.fmtWhen(sched.next_at)}`);
  if (editing && sched.last_fired) hist.push(`前回 ${SL.fmtWhen(sched.last_fired)}`);
  $('#f-history').hidden = !hist.length;
  $('#f-history').textContent = hist.join('　·　');

  $$('.sheet-page').forEach((p) => p.classList.remove('is-current', 'is-behind'));
  $('#pg-main').classList.add('is-current');
  $('#pg-main .sheet-scroll').scrollTop = 0;
  fillEditor();

  const d = $('#editor');
  d.classList.remove('is-closing');
  if (!d.open) d.showModal();
  document.documentElement.classList.add('is-locked', 'sheet-open');
  $('#editor-cancel').focus({ preventScroll: true });
}

function fillEditor() {
  $('#f-name').value = draft.name;
  $('#f-time').value = draft.time;
  $('#f-date').value = draft.date;
  $('#f-date2').value = draft.date;
  $('#f-win-start').value = draft.window.start;
  $('#f-win-end').value = draft.window.end;
  $('#f-win-start2').value = draft.window.start;
  $('#f-win-end2').value = draft.window.end;
  fillSelect($('#f-every'), SL.intervalOptions(), String(draft.every_minutes));
  fillSelect($('#f-weeks'), SL.weeksOptions(), String(draft.every_weeks));
  $('#f-week-of').value = draft.week_of;
  fillSelect($('#f-dom'), SL.domOptions(), draft.day_of_month);
  fillSelect($('#f-month'), SL.monthOptions(), draft.month);
  $('#f-note').value = draft.note || '';
  $('#f-until').value = draft.until || '';
  $('#f-volume').value = draft.action.volume ?? 0.6;
  $('#f-text').value = draft.action.text || '';
  $('#f-rate').value = draft.action.rate || 180;
  setSwitch($('#f-lead-speak'), !!draft.lead_action.speak_remaining);
  setSwitch($('#f-outing'), !!draft.outing);
  setSwitch($('#f-proverb'), !!draft.proverb);
  $('#f-outing-block').hidden = !(state.weather && state.weather.installed);
  renderOutput();
  loadAirplay(false);
  renderEditorValues();
}

// AirPlay の機器（鳴らす場所）。null = まだ聞いていない
let airplay = null;

async function loadAirplay(refresh, btn = $('#f-output-scan')) {
  if (airplay && !refresh) return;
  if (refresh) { btn.disabled = true; btn.textContent = '探しています…'; }
  try {
    airplay = await api('GET', `/api/airplay${refresh ? '?refresh=1' : ''}`);
    if (draft) renderOutput();
    if (bgmDraft) renderBgmOutputs();
    if (refresh) toast(`${airplay.devices.length} 台見つかりました`);
  } catch (e) { fail(e); }
  btn.disabled = false;
  btn.textContent = 'AirPlay の機器を探し直す';
}

function renderOutput() {
  const outs = draft.outputs || [];
  $('#f-output-block').hidden = !((airplay && airplay.available) || outs.length);
  outputCells($('#f-outputs'), outs, {
    set: (next) => { draft.outputs = next; renderOutput(); },
    base: () => Number(draft.action.volume ?? 0.6),
    baseLabel: '予定と同じ',
    preview: () => { if (actionType()) previewMain(); },
  });
}

// 鳴らす場所のスイッチと、選んだ場所ごとの音量。ctx = { set(outs), base(), baseLabel, preview() }
function outputCells(box, outs, ctx) {
  const devices = (airplay && airplay.devices) || [];
  const chosen = new Set(outs.length ? outs.map((o) => o.id) : ['mac']);
  const places = [{ id: 'mac', name: 'この Mac' }].concat(devices);
  for (const o of outs) {
    if (!places.some((p) => p.id === o.id)) places.push({ ...o, missing: true });
  }
  box.textContent = '';
  for (const p of places) {
    const c = el('div', 'cell');
    const lid = `${box.id}-${p.id}`;
    const label = el('span', 'cell-label', p.missing ? `${p.name || p.id}（見つかっていません）` : p.name);
    label.id = lid;
    const sw = el('button', 'switch');
    sw.type = 'button';
    sw.setAttribute('role', 'switch');
    sw.setAttribute('aria-labelledby', lid);
    setSwitch(sw, chosen.has(p.id));
    sw.addEventListener('click', () => {
      if (chosen.has(p.id)) chosen.delete(p.id); else chosen.add(p.id);
      if (!chosen.size) { chosen.add('mac'); toast('どこにも鳴らさないことはできないので、この Mac にしました'); }
      ctx.set([...chosen].filter((id) => !(chosen.size === 1 && id === 'mac')).map((id) => {
        const d = places.find((x) => x.id === id) || {};
        const before = outs.find((o) => o.id === id);
        const o = { id, name: d.name || id, address: d.address || '' };
        if (before && before.volume != null) o.volume = before.volume;
        return o;
      }));
    });
    c.append(label, sw);
    box.append(c);
    const out = outs.find((o) => o.id === p.id);
    if (out) box.append(outputVolumeCell(out, p.id === 'mac', ctx));
  }
}

// 鳴らす場所ごとの音量。指定が無ければ予定の音量（AirPlay の機器は 100% まで）
function outputVolumeCell(out, isMac, ctx) {
  const c = el('div', 'cell cell-slider out-vol');
  const label = el('span', 'cell-label');
  const range = el('input');
  range.type = 'range';
  range.min = '0';
  range.max = isMac ? '1.5' : '1';
  range.step = '0.05';
  range.setAttribute('aria-label', `${out.name || out.id}の音量`);
  const shown = el('output', 'cell-value');
  const show = () => {
    const own = out.volume != null;
    range.value = own ? out.volume : Math.min(ctx.base(), Number(range.max));
    label.textContent = own ? '音量' : `音量（${ctx.baseLabel}）`;
    shown.textContent = SL.volumePct(range.value);
    setRangeFill(range);
  };
  range.addEventListener('input', () => { out.volume = Number(range.value); show(); });
  range.addEventListener('change', () => ctx.preview());
  c.append(label, range, shown);
  show();
  return c;
}

function outputLabel(outs) { return (outs || []).map((o) => o.name || o.id).join('・'); }

function renderEditorValues() {
  $$('#editor [data-kind-for]').forEach((e) => {
    e.hidden = !e.dataset.kindFor.split(' ').includes(draft.kind);
  });
  $('#v-repeat').textContent = SL.repeatSummary(draft);
  $('#f-caption').textContent = SL.describeRecurrence(draft);
  const past = SL.pastWarning(draft);
  $('#f-past').hidden = !past;
  $('#f-past').textContent = past;
  $('#v-sound').textContent = draft._sound ? soundLabel(draft.action.sound) : 'なし';
  $('#v-speak').textContent = draft._speak ? (draft.action.text || '（文章を入力）') : 'オフ';
  $('#f-vol-out').textContent = SL.volumePct(draft.action.volume);
  setRangeFill($('#f-volume'));
  const loopable = draft.kind !== 'interval';
  const looping = loopable && !!draft.until;
  $('#f-loop-cell').hidden = !loopable;
  $('#f-until-cell').hidden = !looping;
  $('#f-loop-note').hidden = !looping;
  $('#f-repeat-cell').hidden = looping;
  setSwitch($('#f-loop'), looping);
  $('#f-repeat-out').textContent = `×${draft.action.repeat || 1}`;
  $('#f-repeat-dec').disabled = (draft.action.repeat || 1) <= 1;
  $('#f-repeat-inc').disabled = (draft.action.repeat || 1) >= 10;
  const hasLeads = draft.lead_times.length > 0;
  $('#v-lead').textContent = hasLeads ? SL.leadLabel(draft.lead_times) : 'なし';
  $$('#editor [data-leads-only]').forEach((e) => { e.hidden = !hasLeads; });
  $('#v-lead-sound').textContent = soundLabel(draft.lead_action.sound);
  $('#f-late-block').hidden = draft.kind === 'interval';
  $('#v-late').textContent = draft.late_times.length ? SL.lateLabel(draft.late_times) : 'なし';
  $('#f-late-test').hidden = !draft.late_times.length;
}

function pushPage(id) {
  const cur = $('.sheet-page.is-current');
  const next = $(id);
  if (id === '#pg-repeat') renderRepeatPage();
  if (id === '#pg-speak') renderSpeakPage();
  if (id === '#pg-lead') renderLeadPage();
  if (id === '#pg-late') renderLatePage();
  next.querySelector('.sheet-scroll').scrollTop = 0;
  cur.classList.remove('is-current');
  cur.classList.add('is-behind');
  next.classList.add('is-current');
  setTimeout(() => next.querySelector('[data-pop]').focus({ preventScroll: true }), 320);
}

function popPage() {
  const cur = $('.sheet-page.is-current');
  if (!cur || cur.id === 'pg-main') return false;
  cur.classList.remove('is-current');
  const main = $('#pg-main');
  main.classList.remove('is-behind');
  main.classList.add('is-current');
  renderEditorValues();
  return true;
}

function closeEditor() {
  const d = $('#editor');
  if (!d.open) return;
  d.classList.add('is-closing');
  setTimeout(() => {
    d.classList.remove('is-closing');
    if (d.open) d.close();
  }, 200);
}

// --- 子画面: 繰り返し
function renderRepeatPage() {
  $$('#f-kind button').forEach((b) => b.setAttribute('aria-checked', b.dataset.kind === draft.kind ? 'true' : 'false'));
  $$('#pg-repeat [data-kind-for]').forEach((e) => {
    e.hidden = !e.dataset.kindFor.split(' ').includes(draft.kind);
  });
  $('#f-week-of-cell').hidden = draft.every_weeks <= 1;
  $('#f-week-of-hint').textContent = draft.every_weeks > 1
    ? `この日を含む週から、${draft.every_weeks}週ごとに鳴ります。交互に鳴らすときは、もう一方の予定を 1 週ずらした日にします。`
    : '';
  const hint = SL.domHint(draft.day_of_month);
  $('#f-dom-hint').textContent = hint || '「月末」を選ぶと、その月の最後の日に鳴ります。';
  const box = $('#f-days');
  box.textContent = '';
  DAY_NAMES.forEach((label, i) => {
    box.append(checkCell(label, draft.days.includes(i), () => {
      const set = new Set(draft.days);
      set.has(i) ? set.delete(i) : set.add(i);
      draft.days = Array.from(set).sort((x, y) => x - y);
      renderRepeatPage();
    }));
  });
  box.querySelectorAll('.check-cell').forEach((c) => c.setAttribute('role', 'menuitemcheckbox'));
  const cur = draft.days.join(',');
  $$('#f-quick button').forEach((b) => b.classList.toggle('is-on', b.dataset.days === cur));
  renderSkip();
}

// 祝日・学校の休校日を選ぶ（TDSB の小学校と中高はどちらか一方）
function renderSkip() {
  const box = $('#f-skip');
  box.textContent = '';
  const cals = state.calendars || [];
  for (const c of cals) {
    box.append(checkCell(c.label, draft.skip.includes(c.id), () => {
      let set = draft.skip.filter((x) => x !== c.id);
      if (!draft.skip.includes(c.id)) {
        if (c.id.startsWith('tdsb_')) set = set.filter((x) => !x.startsWith('tdsb_'));
        set.push(c.id);
      }
      draft.skip = cals.map((x) => x.id).filter((id) => set.includes(id));
      renderRepeatPage();
      renderEditorValues();
    }));
  }
  box.querySelectorAll('.check-cell').forEach((c) => c.setAttribute('role', 'menuitemcheckbox'));
  const tdsb = cals.find((c) => draft.skip.includes(c.id) && c.known_until);
  $('#f-skip-hint').textContent = tdsb
    ? `TDSB の休校日（PA デー・冬休み・3 月休み・夏休みなど）は ${tdsb.known_until.replace(/^(\d+)-0?(\d+)-0?(\d+)$/, '$1年$2月$3日')}までの分が入っています。その先の日は、新しい年度の予定表を入れるまでは普段どおり鳴ります。`
    : '祝日は元日・ファミリー・デー・グッドフライデー・ビクトリア・デー・カナダ・デー・レイバー・デー・サンクスギビング・クリスマス・ボクシング・デー（土日に重なったら振替休日も）です。';
}

// --- 子画面: サウンド（本番 / 予告）
let soundTarget = 'main';
function renderSoundPage() {
  const box = $('#pg-sound-list');
  const { res, q, kind } = searchArea(box, 'pick', '音を探す（例：チャイム、鳥、決定、雨）', SOUND_CHIPS, renderSoundPage);
  const isMain = soundTarget === 'main';
  $('#pg-sound-title').textContent = isMain ? 'サウンド' : '予告のサウンド';
  const chosen = isMain ? (draft._sound ? draft.action.sound : '') : draft.lead_action.sound;
  const pick = (ref) => {
    if (isMain) {
      if (!ref) draft._sound = false;
      else { draft._sound = true; draft.action.sound = ref; }
    } else {
      draft.lead_action.sound = ref;
    }
    renderSoundPage();
    renderEditorValues();
    if (ref) preview(ref);
  };
  const mkRow = (ref, label) => {
    const row = el('button', 'cell check-cell');
    row.type = 'button';
    row.setAttribute('role', 'menuitemradio');
    row.setAttribute('aria-checked', ref === chosen ? 'true' : 'false');
    if (ref) {
      const dot = el('span', 'play-dot');
      dot.append(icon('play', 12));
      row.append(dot);
    }
    row.append(el('span', 'cell-label', label), icon('check', 20, 'check'));
    row.addEventListener('click', () => pick(ref));
    return row;
  };
  if (isMain && !q && !kind) {
    const block = el('div', 'group-block');
    const g = el('div', 'group');
    g.append(mkRow('', 'なし（読み上げだけ）'));
    block.append(g);
    res.append(block);
  }
  let known = !chosen;
  for (const [title, key] of SOUND_GROUPS) {
    if ((state.sounds[key] || []).some((s) => s.ref === chosen)) known = true;
    if (kind && key !== kind) continue;
    const items = (state.sounds[key] || []).filter((s) => SL.matchText(q, soundFields(s, title)));
    if (!items.length) continue;
    if (key === 'effects' || key === 'random') {
      res.append(...foldedBlocks(title, items, (s) => mkRow(s.ref, s.label),
        (list) => !!q || list.some((s) => s.ref === chosen), 'pick'));
      continue;
    }
    const block = el('div', 'group-block');
    block.append(el('h3', 'group-head', title));
    const g = el('div', 'group');
    for (const s of items) g.append(mkRow(s.ref, s.label));
    block.append(g);
    res.append(block);
  }
  if (!known && !q && !kind) {
    const block = el('div', 'group-block');
    block.append(el('h3', 'group-head', '見つからないサウンド'));
    const g = el('div', 'group');
    g.append(mkRow(chosen, `${chosen}（見つかりません）`));
    block.append(g);
    res.append(block);
  }
  notFound(res);
  res.append(el('p', 'footnote', 'タップすると選んで、Mac で試聴します。'));
}

// --- 子画面: 読み上げ
function renderSpeakPage() {
  setSwitch($('#f-speak'), draft._speak);
  $('[data-speak-only]').hidden = !draft._speak;
  $('#f-rate-out').textContent = $('#f-rate').value;
  setRangeFill($('#f-rate'));
  renderVoiceList($('#f-voice-list'), draft.action.voice, (v) => {
    draft.action.voice = v;
    previewSpeech({ voice: v, rate: Number(draft.action.rate), volume: Number(draft.action.volume), text: draft.action.text });
  }, '声');
}

// --- 子画面: 予告
function renderLeadPage() {
  const box = $('#f-leads');
  box.textContent = '';
  box.append(checkCell('なし', !draft.lead_times.length, () => { draft.lead_times = []; renderLeadPage(); }));
  for (const m of LEAD_CHOICES) {
    box.append(checkCell(`${m}分前`, draft.lead_times.includes(m), () => {
      const set = new Set(draft.lead_times);
      if (set.has(m)) set.delete(m);
      else if (set.size >= 8) { toast('予告は 8 つまでです', true); return; }
      else set.add(m);
      draft.lead_times = Array.from(set).sort((x, y) => y - x);
      renderLeadPage();
    }));
  }
  box.querySelectorAll('.check-cell').forEach((c, i) => { if (i) c.setAttribute('role', 'menuitemcheckbox'); });
}

// --- 子画面: 過ぎたお知らせ
function renderLatePage() {
  const box = $('#f-lates');
  box.textContent = '';
  box.append(checkCell('なし', !draft.late_times.length, () => { draft.late_times = []; renderLatePage(); }));
  for (const m of LATE_CHOICES) {
    box.append(checkCell(`${m}分後`, draft.late_times.includes(m), () => {
      const set = new Set(draft.late_times);
      if (set.has(m)) set.delete(m);
      else if (set.size >= 8) { toast('過ぎたお知らせは 8 つまでです', true); return; }
      else set.add(m);
      draft.late_times = Array.from(set).sort((x, y) => x - y);
      renderLatePage();
    }));
  }
  box.querySelectorAll('.check-cell').forEach((c, i) => { if (i) c.setAttribute('role', 'menuitemcheckbox'); });
}

function actionType() {
  if (draft._sound && draft._speak) return 'both';
  if (draft._speak) return 'speak';
  if (draft._sound) return 'sound';
  return null;
}

function domValue() {
  return draft.day_of_month === 'last' ? 'last' : Number(draft.day_of_month);
}

function collect() {
  const type = actionType();
  if (!type) throw new Error('サウンドか読み上げのどちらかを選んでください');
  const kind = draft.kind;
  const a = draft.action;
  const payload = {
    name: $('#f-name').value.trim(),
    enabled: draft.enabled !== false,
    kind, note: $('#f-note').value.trim(),
    lead_times: draft.lead_times,
    late_times: kind === 'interval' ? [] : draft.late_times,
    skip: kind === 'once' ? [] : draft.skip,
    outing: !!draft.outing,
    proverb: !!draft.proverb,
    outputs: draft.outputs || [],
    until: kind !== 'interval' && draft.until ? draft.until : null,
    action: {
      type,
      sound: a.sound,
      text: (a.text || '').trim(),
      voice: a.voice || '',
      rate: Number(a.rate) || 180,
      volume: Number(a.volume),
      repeat: Number(a.repeat) || 1,
    },
    lead_action: {
      sound: draft.lead_action.sound,
      speak_remaining: !!draft.lead_action.speak_remaining,
      volume: Number(a.volume),
    },
  };
  if (kind === 'weekly') {
    payload.time = draft.time;
    payload.days = draft.days;
    payload.every_weeks = draft.every_weeks;
    if (draft.every_weeks > 1) payload.week_of = draft.week_of;
  }
  if (kind === 'monthly') { payload.time = draft.time; payload.day_of_month = domValue(); }
  if (kind === 'yearly') {
    payload.time = draft.time;
    payload.day_of_month = domValue();
    payload.month = Number(draft.month);
  }
  if (kind === 'once') { payload.time = draft.time; payload.date = draft.date; }
  if (kind === 'interval') {
    payload.every_minutes = Number(draft.every_minutes);
    payload.window = { start: draft.window.start, end: draft.window.end };
    payload.anchor = draft.window.start;
    payload.days = draft.days.length ? draft.days : [0, 1, 2, 3, 4, 5, 6];
  }
  return payload;
}

function showEditorError(msg) {
  const err = $('#editor-error');
  err.textContent = msg;
  err.hidden = false;
  popPage();
  $('#pg-main .sheet-scroll').scrollTo({ top: 0, behavior: 'smooth' });
}

async function save() {
  let payload;
  try { payload = collect(); } catch (e) { showEditorError(e.message); return; }
  try {
    if (editing) await api('PUT', `/api/schedules/${editing}`, payload);
    else await api('POST', '/api/schedules', payload);
    closeEditor();
    toast(editing ? '更新しました' : '追加しました');
    await refresh();
    poll();
  } catch (e) {
    showEditorError(e.message);
  }
}

/** 編集中の内容（保存前の変更も含む）を、新しい予定として開き直す */
function copyCurrent() {
  draft.name = $('#f-name').value;
  draft.note = $('#f-note').value;
  const copy = JSON.parse(JSON.stringify(draft));
  copy.action.type = actionType() || copy.action.type;
  copy.id = null;
  copy.last_fired = null;
  copy.name = (draft.name.trim() || '予定') + ' のコピー';
  openEditor(copy, { asNew: true });
  toast('コピーを作りました（まだ保存していません）');
}

function previewMain() {
  const type = actionType();
  if (!type) { toast('サウンドか読み上げを選んでください', true); return; }
  const a = draft.action;
  api('POST', '/api/preview', {
    type, sound: a.sound, text: (a.text || '').trim() || '読み上げの見本です', voice: a.voice,
    rate: Number(a.rate), volume: Number(a.volume), outputs: draft.outputs || [],
  }).then(() => toast((draft.outputs || []).length ? `${outputLabel(draft.outputs)} で再生しました` : '再生しました')).catch(fail);
}

function previewLead() {
  const a = draft.action;
  if (draft.lead_action.speak_remaining) {
    const m = draft.lead_times[draft.lead_times.length - 1] || 5;
    api('POST', '/api/preview', {
      type: 'both', sound: draft.lead_action.sound,
      text: `${$('#f-name').value.trim() || 'その予定'}まで、あと${m}分です。`,
      voice: a.voice, volume: Number(a.volume),
    }).then(() => toast('予告を再生しました')).catch(fail);
  } else {
    api('POST', '/api/preview', { type: 'sound', sound: draft.lead_action.sound, volume: Number(a.volume) })
      .then(() => toast('予告を再生しました')).catch(fail);
  }
}

function previewLate() {
  const a = draft.action;
  const m = draft.late_times[0] || 3;
  api('POST', '/api/preview', {
    type: 'both', sound: 'builtin:alarm',
    text: `${($('#f-name').value.trim() || 'その予定').replace(/(.)の時間$/, '$1').trim()}の時間を、${m}分過ぎています。`,
    voice: a.voice, volume: Number(a.volume), outputs: draft.outputs || [],
  }).then(() => toast('過ぎたお知らせを再生しました')).catch(fail);
}

// ---------------------------------------------------------------- よく使う型

function preset(fields, action, leadAction) {
  const d = Object.assign(blank(), fields);
  d.action = Object.assign(d.action, action);
  if (leadAction) d.lead_action = leadAction;
  return d;
}

const PRESETS = [
  {
    title: 'お出かけの合図', desc: '平日 8:15 にピンポーン。10分前と5分前に予告',
    make: () => preset({ name: 'お出かけの時間', kind: 'weekly', time: '08:15', days: [0, 1, 2, 3, 4], lead_times: [10, 5] },
      { type: 'both', sound: 'builtin:doorbell', text: 'お出かけの時間です。', volume: 0.7 },
      { sound: 'builtin:melody_notice', speak_remaining: true }),
  },
  {
    title: '朝のメロディー', desc: '毎日 7:00 にやさしいメロディー',
    make: () => preset({ name: '朝のメロディー', kind: 'weekly', time: '07:00', days: [0, 1, 2, 3, 4, 5, 6] },
      { type: 'sound', sound: 'builtin:melody_morning', volume: 0.55 }),
  },
  {
    title: '時報', desc: '9:00〜21:00 の毎正時にウェストミンスター',
    make: () => preset({ name: '時報', kind: 'interval', every_minutes: 60,
      window: { start: '09:00', end: '21:00' }, days: [0, 1, 2, 3, 4, 5, 6] },
    { type: 'sound', sound: 'builtin:westminster', volume: 0.45 }),
  },
  {
    title: '休憩のうながし', desc: '平日 10:00〜18:00 の 90分ごと',
    make: () => preset({ name: '休憩しよう', kind: 'interval', every_minutes: 90,
      window: { start: '10:00', end: '18:00' }, days: [0, 1, 2, 3, 4] },
    { type: 'sound', sound: 'builtin:melody_notice', volume: 0.5 }),
  },
  {
    title: 'ゴミ出し', desc: '火・金 7:30 に読み上げ付き。15分前に予告',
    make: () => preset({ name: 'ゴミ出し', kind: 'weekly', time: '07:30', days: [1, 4], lead_times: [15] },
      { type: 'both', sound: 'builtin:chime_up', text: 'ゴミ出しの日です。', volume: 0.6 },
      { sound: 'builtin:ding', speak_remaining: false }),
  },
  {
    title: '毎月の支払い', desc: '毎月25日 10:00 に読み上げで知らせる',
    make: () => preset({ name: '支払い日', kind: 'monthly', day_of_month: '25', time: '10:00' },
      { type: 'both', sound: 'builtin:chime_up', text: '今日は支払いの日です。', volume: 0.6 }),
  },
  {
    title: '記念日', desc: '毎年 決まった日に鳴らす',
    make: () => preset({ name: '記念日', kind: 'yearly', month: '1', day_of_month: '1', time: '09:00' },
      { type: 'sound', sound: 'builtin:melody_morning', volume: 0.6 }),
  },
  {
    title: 'おやすみの合図', desc: '毎日 22:30 にやさしいメロディー',
    make: () => preset({ name: 'おやすみ', kind: 'weekly', time: '22:30', days: [0, 1, 2, 3, 4, 5, 6] },
      { type: 'sound', sound: 'builtin:melody_relax', volume: 0.4 }),
  },
];

function renderPresets() {
  const box = $('#presets');
  box.textContent = '';
  for (const p of PRESETS) {
    const b = el('button', 'preset');
    b.type = 'button';
    b.append(el('b', null, p.title), el('span', null, p.desc));
    b.addEventListener('click', () => {
      openEditor(p.make(), { asNew: true, presets: true });
      toast(`「${p.title}」を読み込みました`);
    });
    box.append(b);
  }
  renderEmptyPresets();
}

// ---------------------------------------------------------------- タブ（ハッシュで切り替える。戻る操作が効く）

function viewFromHash() {
  const h = (location.hash || '').replace(/^#/, '');
  const name = OLD_HASH[h] || h || 'schedules';
  return VIEWS.includes(name) ? name : 'schedules';
}

function showTab(name, fromHash) {
  if (!fromHash) {
    const hash = name === 'schedules' ? '' : name;
    if ((location.hash || '').replace(/^#/, '') !== hash) {
      location.hash = hash;   // hashchange から改めて呼ばれる
      return;
    }
  }
  $$('.push').forEach((p) => { p.hidden = true; });
  document.documentElement.classList.remove('is-locked');
  if (name === currentTab) {
    window.scrollTo({ top: 0, behavior: 'smooth' });
    return;
  }
  if (currentTab) scrollByTab[currentTab] = window.scrollY;
  currentTab = name;
  $$('.tab').forEach((t) => t.setAttribute('aria-selected', t.dataset.tab === name ? 'true' : 'false'));
  $$('.view').forEach((v) => { v.hidden = v.id !== 'view-' + name; });
  if (name === 'speak') renderSpeak();
  if (name === 'timeline') {
    renderTimeline(false);
    loadTimeline(true);
  } else {
    window.scrollTo(0, scrollByTab[name] || 0);
  }
}

function watchLargeTitles() {
  if (!('IntersectionObserver' in window)) return;
  for (const view of $$('.view')) {
    const h1 = view.querySelector('.large-title');
    const bar = view.querySelector('.navbar');
    if (!h1 || !bar) continue;
    new IntersectionObserver(([entry]) => {
      if (view.hidden) return;
      bar.classList.toggle('is-scrolled', !entry.isIntersecting);
    }, { rootMargin: '-52px 0px 0px 0px', threshold: 0 }).observe(h1);
  }
}

// ---------------------------------------------------------------- 配線

function wire() {
  $$('.tab').forEach((tab) => tab.addEventListener('click', () => showTab(tab.dataset.tab)));
  $('.tabbar').addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
    const tabs = $$('.tab');
    const i = tabs.findIndex((t) => t.dataset.tab === currentTab);
    const next = tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
    showTab(next.dataset.tab);
    next.focus();
  });
  window.addEventListener('hashchange', () => showTab(viewFromHash(), true));

  // 予定
  $('#new-btn').addEventListener('click', () => openEditor(null));
  $('#edit-btn').addEventListener('click', () => setEditMode(!editMode));
  $('#empty-new').addEventListener('click', () => openEditor(null));

  // タイムライン
  $('#tl-prev').addEventListener('click', () => shiftWeek(-1));
  $('#tl-next').addEventListener('click', () => shiftWeek(1));
  $('#tl-today').addEventListener('click', goToday);
  $('#tl-add').addEventListener('click', () => openEditor(null, { dateISO: tlDay, kind: 'once' }));
  let sx = null, sy = null;
  const head = $('.tl-head');
  head.addEventListener('touchstart', (e) => { sx = e.touches[0].clientX; sy = e.touches[0].clientY; }, { passive: true });
  head.addEventListener('touchend', (e) => {
    if (sx === null) return;
    const dx = e.changedTouches[0].clientX - sx;
    const dy = e.changedTouches[0].clientY - sy;
    sx = null;
    if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy) * 1.5) shiftWeek(dx < 0 ? 1 : -1);
  }, { passive: true });

  // サウンド
  $('#sound-edit-btn').addEventListener('click', () => setSoundEdit(!soundEdit));
  $('#upload').addEventListener('change', (e) => uploadFiles(Array.from(e.target.files || [])));

  // 設定（即時保存）
  $('#master').addEventListener('click', () => {
    const on = !isOn($('#master'));
    setSwitch($('#master'), on);
    setMaster(on);
  });
  $('#stop-btn').addEventListener('click', stopSound);
  $('#set-volume').addEventListener('input', (e) => {
    $('#vol-out').textContent = SL.volumePct(e.target.value);
    setRangeFill(e.target);
  });
  $('#set-volume').addEventListener('change', (e) => {
    saveSettings({ default_volume: Number(e.target.value) }, '音量を保存しました');
    api('POST', '/api/preview', { type: 'sound', sound: 'builtin:ding', volume: Number(e.target.value) }).catch(fail);
  });
  $('#vol-test').addEventListener('click', () => {
    api('POST', '/api/preview', { type: 'sound', sound: 'builtin:ding', volume: Number($('#set-volume').value) })
      .then(() => toast('再生しました')).catch(fail);
  });
  $('#set-rate').addEventListener('input', (e) => { $('#rate-out').textContent = e.target.value; setRangeFill(e.target); });
  $('#weather-find').addEventListener('click', findWeatherPlace);
  $('#outing-pickup').addEventListener('change', (e) => saveSettings({ weather: { pickup: e.target.value } },
    e.target.value ? `帰りの時刻を ${e.target.value} にしました` : '帰りの天気は言いません'));
  $('#outing-rephrase').addEventListener('click', () => {
    const on = !isOn($('#outing-rephrase'));
    saveOuting({ rephrase: on }, on ? 'AI で言い回しを変えます' : 'いつもの言い回しで読みます');
  });
  $('#outing-french').addEventListener('click', () => {
    const on = !isOn($('#outing-french'));
    saveOuting({ french: on }, on ? '今日のフランス語をオンにしました' : '今日のフランス語をオフにしました');
  });
  $('#outing-french-voice').addEventListener('change', (e) => saveOuting({ french_voice: e.target.value }, '保存しました'));
  $('#outing-english-voice').addEventListener('change', (e) => saveOuting({ english_voice: e.target.value }, '保存しました'));
  $('#weather-q').addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); findWeatherPlace(); } });
  $('#ai-enabled').addEventListener('click', () => {
    const on = !isOn($('#ai-enabled'));
    setSwitch($('#ai-enabled'), on);
    saveAI({ enabled: on }, on ? 'AI 連携をオンにしました' : 'AI 連携をオフにしました');
  });
  $('#ai-url').addEventListener('change', (e) => saveAI({ url: e.target.value.trim() }, '保存しました'));
  $('#ai-model').addEventListener('change', (e) => saveAI({ model: e.target.value.trim() }, '保存しました'));
  $('#ai-provider').addEventListener('change', (e) => saveAI({ provider: e.target.value }, '保存しました'));
  $('#ai-claude-model').addEventListener('change', (e) => saveAI({ claude_model: e.target.value.trim() }, '保存しました'));
  $('#ai-claude-key').addEventListener('change', async (e) => {
    const key = e.target.value.trim();
    if (!key) return;
    await saveAI({ claude_api_key: key }, 'API キーを保存しました');
    e.target.value = '';
  });
  $('#ai-check').addEventListener('click', async () => {
    const btn = $('#ai-check');
    btn.disabled = true;
    try {
      const r = await api('POST', '/api/ai/check', {});
      toast(r.ok ? `つながりました（モデル: ${r.model}）` : (r.error || 'モデルが見つかりません'), !r.ok);
    } catch (e) { fail(e); } finally { btn.disabled = false; }
  });
  $('#ai-brief').addEventListener('click', () => {
    const on = !isOn($('#ai-brief'));
    setSwitch($('#ai-brief'), on);
    saveAI({ briefing: { enabled: on } }, on ? '朝のお知らせをオンにしました' : '朝のお知らせをオフにしました');
  });
  $('#ai-brief-time').addEventListener('change', (e) => { if (e.target.value) saveAI({ briefing: { time: e.target.value } }, '保存しました'); });
  $('#ai-brief-off').addEventListener('change', (e) => saveAI({ briefing: { holiday_time: e.target.value } }, '保存しました'));
  $('#ai-brief-days').addEventListener('change', (e) => saveAI({ briefing: { days: e.target.value.split(',').map(Number) } }, '保存しました'));
  $('#ai-brief-sound').addEventListener('change', (e) => saveAI({ briefing: { sound: e.target.value } }, '保存しました'));
  $('#ai-brief-try').addEventListener('click', async () => {
    const btn = $('#ai-brief-try');
    btn.disabled = true;
    btn.textContent = '作っています…';
    try {
      const r = await api('POST', '/api/ai/briefing', { play: true });
      aiLastText = r.text;
      renderAISettings();
      toast('Mac で再生します');
    } catch (e) { fail(e); } finally {
      btn.disabled = false;
      btn.textContent = '今日のお知らせを作って鳴らす';
    }
  });
  $('#cal-enabled').addEventListener('click', () => {
    const on = !isOn($('#cal-enabled'));
    setSwitch($('#cal-enabled'), on);
    saveCalendar({ enabled: on }, on ? 'カレンダーの読み上げをオンにしました' : 'カレンダーの読み上げをオフにしました');
  });
  $('#cal-lead').addEventListener('change', (e) => saveCalendar({ lead: Number(e.target.value) }, '保存しました'));
  $('#cal-voice-en').addEventListener('change', (e) => {
    saveCalendar({ voice_en: e.target.value }, '保存しました');
    previewSpeech({ voice: e.target.value || state.settings.default_voice, rate: Number($('#set-rate').value),
      volume: Number($('#set-volume').value), text: 'NBS starts in 10 minutes.' });
  });
  $('#cal-sound').addEventListener('change', (e) => {
    saveCalendar({ sound: e.target.value }, '保存しました');
    if (e.target.value) preview(e.target.value);
  });
  $('#set-tts-idle').addEventListener('change', (e) => saveSettings({ tts_idle_minutes: Number(e.target.value) }, '保存しました'));
  $('#set-rate').addEventListener('change', (e) => {
    saveSettings({ speak_rate: Number(e.target.value) }, '速さを保存しました');
    previewSpeech({ voice: state.settings.default_voice, rate: Number(e.target.value), volume: Number($('#set-volume').value) });
  });
  $('#voice-test').addEventListener('click', () => {
    api('POST', '/api/preview', {
      type: 'speak', text: 'お出かけの時間です。', voice: state.settings.default_voice || '',
      rate: Number($('#set-rate').value), volume: Number($('#set-volume').value),
    }).then(() => toast('再生しました')).catch(fail);
  });
  $('#quiet-enabled').addEventListener('click', () => {
    const on = !isOn($('#quiet-enabled'));
    setSwitch($('#quiet-enabled'), on);
    saveSettings({ quiet_hours: { enabled: on } }, on ? '禁止時間をオンにしました' : '禁止時間をオフにしました');
  });
  const saveQuiet = () => {
    const start = $('#quiet-start').value, end = $('#quiet-end').value;
    if (!start || !end) return;
    saveSettings({ quiet_hours: { enabled: isOn($('#quiet-enabled')), start, end } }, '禁止時間を保存しました');
  };
  $('#quiet-start').addEventListener('change', saveQuiet);
  $('#quiet-end').addEventListener('change', saveQuiet);
  $('#d-make').addEventListener('click', makeVoice);
  $('#nl-go').addEventListener('click', draftFromWords);
  $('#ai-closure').addEventListener('click', () => {
    const on = !isOn($('#ai-closure'));
    setSwitch($('#ai-closure'), on);
    saveAI({ closure: Object.assign({}, (state.settings.ai || {}).closure, { enabled: on }) },
      on ? '臨時休校の確認をオンにしました' : '臨時休校の確認をオフにしました');
  });
  $('#ai-closure-time').addEventListener('change', (e) => {
    if (e.target.value) saveAI({ closure: Object.assign({}, (state.settings.ai || {}).closure, { time: e.target.value }) }, '保存しました');
  });
  $('#ai-closure-now').addEventListener('click', async () => {
    const btn = $('#ai-closure-now');
    btn.disabled = true;
    btn.textContent = 'Claude が調べています…（1〜2 分）';
    try {
      const r = await api('POST', '/api/ai/closure', {});
      state.closure_today = r.closure;
      renderClaudeSettings();
      toast(r.closure.closed && r.closure.confidence === 'high' ? `臨時休校です（${r.closure.reason}）` : '臨時休校はありません');
    } catch (e) { fail(e); } finally {
      btn.disabled = false;
      btn.textContent = '今日の休校を今すぐ確かめる';
    }
  });
  $('#notice-pick').addEventListener('click', () => $('#notice-file').click());
  $('#notice-file').addEventListener('change', (e) => readNotice(e.target.files[0]));
  $('#notice-apply').addEventListener('click', applyNotice);
  $('#sp-go').addEventListener('click', () => speakNow());
  $('#set-voice-btn').addEventListener('click', () => {
    renderVoiceList($('#set-voice-list'), state.settings.default_voice, (v) => { saveSettings({ default_voice: v }, '声を保存しました'); previewSpeech({ voice: v, rate: Number($('#set-rate').value), volume: Number($('#set-volume').value) }); });
    openPush('#push-voice');
  });
  $$('[data-open]').forEach((b) => b.addEventListener('click', () => openPush('#' + b.dataset.open)));
  $('#log-btn').addEventListener('click', () => { renderLog(); openPush('#push-log'); loadLog(); });
  $('#bgm-add').addEventListener('click', () => openBgm(null));
  $('#bgm-save').addEventListener('click', saveBgm);
  $('#bgm-delete').addEventListener('click', deleteBgm);
  $('#bgm-test').addEventListener('click', previewBgm);
  $('#bgm-enabled').addEventListener('click', () => { bgmDraft.enabled = !bgmDraft.enabled; setSwitch($('#bgm-enabled'), bgmDraft.enabled); });
  $('#bgm-sound').addEventListener('change', (e) => { bgmDraft.sound = e.target.value; });
  $('#bgm-volume').addEventListener('input', (e) => { bgmDraft.volume = Number(e.target.value); renderBgmValues(); if ((bgmDraft.outputs || []).length) renderBgmOutputs(); });
  $('#bgm-volume').addEventListener('change', previewBgm);
  for (const id of ['#bgm-start', '#bgm-end']) {
    $(id).addEventListener('input', () => { bgmDraft.start = $('#bgm-start').value; bgmDraft.end = $('#bgm-end').value; renderBgmValues(); });
  }
  $('#bgm-upload-btn').addEventListener('click', () => $('#bgm-upload').click());
  $('#bgm-upload').addEventListener('change', (e) => uploadBgmSound(e.target.files[0]));
  $('#bgm-output-scan').addEventListener('click', () => loadAirplay(true, $('#bgm-output-scan')));
  $('#reload-log').addEventListener('click', loadLog);
  $$('[data-back]').forEach((b) => b.addEventListener('click', () => closePush(b.closest('.push'))));

  // 編集シート
  const ed = $('#editor');
  $('#editor-save').addEventListener('click', save);
  $('#editor-cancel').addEventListener('click', closeEditor);
  ed.addEventListener('cancel', (e) => {
    e.preventDefault();
    if (!popPage()) closeEditor();
  });
  ed.addEventListener('close', () => {
    document.documentElement.classList.remove('is-locked', 'sheet-open');
    const t = $('#toast');
    if (t.parentElement !== document.body) document.body.append(t);
  });
  $$('[data-push]').forEach((b) => b.addEventListener('click', () => {
    if (b.dataset.soundTarget) { soundTarget = b.dataset.soundTarget; renderSoundPage(); }
    pushPage('#' + b.dataset.push);
  }));
  $$('[data-pop]').forEach((b) => b.addEventListener('click', popPage));
  $('#editor-dup').addEventListener('click', copyCurrent);
  $('#editor-del').addEventListener('click', async () => {
    const src = state.schedules.find((s) => s.id === editing);
    if (src && await removeSchedule(src)) closeEditor();
  });

  // 入力 → 下書き
  $('#f-name').addEventListener('input', (e) => { draft.name = e.target.value; });
  $('#f-note').addEventListener('input', (e) => { draft.note = e.target.value; });
  $('#f-loop').addEventListener('click', () => {
    if (draft.until) {
      draft.until = null;
    } else {
      // 既定は 1 時間後まで。読み上げは使えないのでオフにする
      const [h, m] = (draft.time || '22:00').split(':').map(Number);
      draft.until = `${SL.pad2((h + 1) % 24)}:${SL.pad2(m)}`;
      if (draft._speak) { draft._speak = false; draft._sound = true; renderSpeakPage(); }
    }
    $('#f-until').value = draft.until || '';
    renderEditorValues();
  });
  $('#f-until').addEventListener('change', (e) => {
    if (e.target.value) draft.until = e.target.value;
    renderEditorValues();
  });
  $('#f-time').addEventListener('change', (e) => {
    if (e.target.value) draft.time = e.target.value;
    renderEditorValues();
  });
  for (const id of ['#f-date', '#f-date2']) {
    $(id).addEventListener('change', (e) => {
      if (!e.target.value) return;
      draft.date = e.target.value;
      $('#f-date').value = $('#f-date2').value = draft.date;
      renderEditorValues();
    });
  }
  for (const [a, b, key] of [['#f-win-start', '#f-win-start2', 'start'], ['#f-win-end', '#f-win-end2', 'end']]) {
    for (const id of [a, b]) {
      $(id).addEventListener('change', (e) => {
        if (!e.target.value) return;
        draft.window[key] = e.target.value;
        $(a).value = $(b).value = e.target.value;
        renderEditorValues();
      });
    }
  }
  $('#f-every').addEventListener('change', (e) => { draft.every_minutes = Number(e.target.value); renderEditorValues(); });
  $('#f-weeks').addEventListener('change', (e) => { draft.every_weeks = Number(e.target.value); renderRepeatPage(); renderEditorValues(); });
  $('#f-week-of').addEventListener('change', (e) => { if (e.target.value) draft.week_of = e.target.value; renderEditorValues(); });
  $('#f-dom').addEventListener('change', (e) => { draft.day_of_month = e.target.value; renderRepeatPage(); renderEditorValues(); });
  $('#f-month').addEventListener('change', (e) => { draft.month = e.target.value; renderEditorValues(); });
  $$('#f-kind button').forEach((b) => b.addEventListener('click', () => {
    draft.kind = b.dataset.kind;
    if (draft.kind === 'interval' && !draft.days.length) draft.days = [0, 1, 2, 3, 4, 5, 6];
    renderRepeatPage();
    renderEditorValues();
  }));
  $$('#f-quick button').forEach((b) => b.addEventListener('click', () => {
    draft.days = b.dataset.days.split(',').map(Number);
    renderRepeatPage();
  }));
  $('#f-volume').addEventListener('input', (e) => { draft.action.volume = Number(e.target.value); renderEditorValues(); if ((draft.outputs || []).length) renderOutput(); });
  $('#f-volume').addEventListener('change', () => { if (actionType()) previewMain(); });
  $('#f-test').addEventListener('click', previewMain);
  $('#f-repeat-dec').addEventListener('click', () => { draft.action.repeat = Math.max(1, (draft.action.repeat || 1) - 1); renderEditorValues(); });
  $('#f-repeat-inc').addEventListener('click', () => { draft.action.repeat = Math.min(10, (draft.action.repeat || 1) + 1); renderEditorValues(); });
  $('#f-lead-speak').addEventListener('click', () => {
    draft.lead_action.speak_remaining = !draft.lead_action.speak_remaining;
    setSwitch($('#f-lead-speak'), draft.lead_action.speak_remaining);
    if (draft.lead_action.speak_remaining) previewLead();
  });
  $('#f-lead-test').addEventListener('click', previewLead);
  $('#f-late-test').addEventListener('click', previewLate);
  $('#f-output-scan').addEventListener('click', () => loadAirplay(true));
  $('#f-outing').addEventListener('click', () => {
    draft.outing = !draft.outing;
    setSwitch($('#f-outing'), draft.outing);
  });
  $('#f-proverb').addEventListener('click', () => {
    draft.proverb = !draft.proverb;
    setSwitch($('#f-proverb'), draft.proverb);
  });
  $('#f-speak').addEventListener('click', () => {
    draft._speak = !draft._speak;
    renderSpeakPage();
    renderEditorValues();
    if (draft._speak) setTimeout(() => $('#f-text').focus(), 50);
  });
  $('#f-text').addEventListener('input', (e) => { draft.action.text = e.target.value; });
  $('#f-rate').addEventListener('input', (e) => {
    draft.action.rate = Number(e.target.value);
    $('#f-rate-out').textContent = e.target.value;
    setRangeFill(e.target);
  });
  $('#f-rate').addEventListener('change', () => {
    const a = draft.action;
    previewSpeech({ voice: a.voice, rate: Number(a.rate), volume: Number(a.volume), text: a.text });
  });

  // デスクトップ Chrome ではアイコンを隠しているので、タップでピッカーを出す
  $$('input[type="time"], input[type="date"]').forEach((i) => i.addEventListener('click', () => {
    try { i.showPicker(); } catch { /* iOS などはネイティブの動作に任せる */ }
  }));

  // 確認シート
  $('#as-ok').addEventListener('click', () => closeSheet(true));
  $('#as-cancel').addEventListener('click', () => closeSheet(false));
  $('#oc-cancel').addEventListener('click', () => closeChoice(null));
  $('#occsheet').addEventListener('cancel', (e) => { e.preventDefault(); closeChoice(null); });
  $('#occsheet').addEventListener('click', (e) => { if (e.target === e.currentTarget) closeChoice(null); });
  $('#actionsheet').addEventListener('cancel', (e) => { e.preventDefault(); closeSheet(false); });
  $('#actionsheet').addEventListener('click', (e) => { if (e.target === e.currentTarget) closeSheet(false); });

  // キーボード（PC 用）: n で新規、タイムラインでは ← → で前後の週
  document.addEventListener('keydown', (e) => {
    const typing = ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName);
    if (typing || e.metaKey || e.ctrlKey || e.altKey || $('dialog[open]')) return;
    if (e.key === 'n') { e.preventDefault(); openEditor(null); }
    if (currentTab === 'timeline' && e.key === 'ArrowLeft') shiftWeek(-1);
    if (currentTab === 'timeline' && e.key === 'ArrowRight') shiftWeek(1);
  });

  // つながらないとき
  $('#offline-retry').addEventListener('click', async () => {
    const btn = $('#offline-retry');
    btn.disabled = true;
    btn.textContent = '確認中…';
    await poll();
    btn.disabled = false;
    btn.textContent = '再接続';
  });

  // 画面が見えていない間はポーリングを止める
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { clearInterval(pollTimer); pollTimer = null; }
    else { poll(); startPolling(); }
  });
}

wire();
watchLargeTitles();
renderPresets();
showTab(viewFromHash(), true);
refresh();
startPolling();
// 「あと○分」と現在線は、通信を待たずに 15 秒ごとに描き直す
setInterval(() => { renderBanner(); tickTimeline(); renderOffline(); }, 15000);

// HTTPS（Tailscale など）で開いたときは PWA としてサービスワーカーを入れる（http の LAN 直では使えない）
if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator && window.isSecureContext) {
  navigator.serviceWorker.register('/sw.js').catch(() => { /* 入らなくても普通に使える */ });
}
