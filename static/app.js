/* RecWeb SPA */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const state = {
  config: { qualities: [], conditions: [] },
  status: null,
  schedules: [],
  conflicts: [],
  titles: [],
  keywords: [],
  channels: {},          // wave -> [{id, name}]
  epgServices: {},       // wave -> list
  epgCurrentService: null,
  sort: { sched: { key: "startSort", dir: 1 }, titles: { key: "startSort", dir: -1 },
          epg: { key: "start", dir: 1 }, search: { key: "start", dir: 1 },
          prefrec: { key: "keyword", dir: 1 } },
  epgPrograms: [],
  epgCtx: null,          // { wave, serviceId } for reserve buttons
  searchResults: [],
  prefrecRules: [],
  selSched: new Set(),
  selTitles: new Set(),
  grouped: false,
  collapsedGroups: new Set(),
  titlesFilter: "all",
  titlesSearch: "",
  newInited: false,
};

// ---------- helpers ----------

async function api(path, opts = {}) {
  // 先頭"/"を外して相対指定にする（サブパス配信: tailscale serve --set-path 等でも動く）
  const res = await fetch(path.replace(/^\//, ""), {
    method: opts.method || (opts.body ? "POST" : "GET"),
    headers: opts.body ? { "Content-Type": "application/json" } : undefined,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch { /* empty */ }
  if (!res.ok) {
    const msg = (data && (data.message || data.error)) || `HTTP ${res.status}`;
    const err = new Error(msg);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

function toast(msg, isErr = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast" + (isErr ? " err" : "");
  el.style.display = "block";
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.style.display = "none"; }, isErr ? 6000 : 3000);
}

function modal(title, bodyNode, actions) {
  $("#modal-title").textContent = title;
  const body = $("#modal-body");
  body.innerHTML = "";
  body.appendChild(bodyNode);
  const acts = $("#modal-actions");
  acts.innerHTML = "";
  (actions || []).forEach(a => {
    const b = document.createElement("button");
    b.className = "btn" + (a.cls ? " " + a.cls : "");
    b.textContent = a.label;
    b.onclick = () => a.onclick && a.onclick();
    acts.appendChild(b);
  });
  $("#modal-backdrop").style.display = "flex";
}

function closeModal() { $("#modal-backdrop").style.display = "none"; }
$("#modal-backdrop").addEventListener("click", e => { if (e.target.id === "modal-backdrop") closeModal(); });

function fmtDur(sec) {
  sec = Number(sec) || 0;
  const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
  if (h && m) return `${h}時間${m}分`;
  if (h) return `${h}時間`;
  return `${m}分`;
}

function fmtSize(mb) {
  mb = Number(mb) || 0;
  if (mb >= 1000) return `${(mb / 1000).toFixed(1)} GB`;
  return `${mb} MB`;
}

function fmtStart(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  const p = n => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function durBetween(startIso, endIso) {
  return Math.max(0, Math.round((new Date(endIso) - new Date(startIso)) / 1000));
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "html") e.innerHTML = v;
    else e.setAttribute(k, v);
  }
  for (const c of children) {
    if (c == null) continue;
    e.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
  }
  return e;
}

// ---------- status / header ----------

async function loadStatus() {
  const st = await api("/api/status");
  state.status = st;
  state.schedules = st.schedules;
  state.conflicts = st.conflicts;
  renderHeader(st);
  renderPlayback();
  renderNotices(st.notices);
  renderSchedules();
  if (state.epgPrograms.length && state.epgCtx) renderEpgPrograms();
  if (state.searchResults.length) renderSearchResults();
}

function renderHeader(st) {
  const dev = st.device;
  const power = st.power.powerstatus === "PowerOn" ? "電源ON"
    : st.power.powerstatus === "PowerInternalOn" ? "スタンバイ" : st.power.powerstatus || "?";
  $("#device-info").textContent =
    `${dev.name || "BDZレコーダー"}（${dev.host}） fw ${dev.firmware || "?"} ・ ${power}` +
    (st.power.playstatus && st.power.playstatus !== "Stopped" ? ` ・ 再生: ${st.power.playstatus}` : "");
  const wakeBtn = $("#btn-wake");
  if (wakeBtn) {
    wakeBtn.disabled = st.power.powerstatus === "PowerOn";
    wakeBtn.title = st.power.powerstatus === "PowerOn" ? "電源はONです"
      : dev.mac ? `電源ON（スタンバイ中はSOAP、完全オフ時はWake-on-LAN MAC: ${dev.mac}）`
      : "電源ON（完全オフ時のWake-on-LANにはMAC住所が必要ですが、未設定です）";
  }
  const disk = st.disk;
  const w = $("#disk-widget");
  w.innerHTML = "";
  if (disk.totalMB) {
    const usedPct = Math.min(100, 100 - disk.freePct);
    const cls = disk.freePct < 5 ? "crit" : disk.freePct < 15 ? "warn" : "";
    w.appendChild(el("span", {}, `HDD 空き ${fmtSize(disk.remainMB)} / ${fmtSize(disk.totalMB)}`));
    const bar = el("div", { class: "disk-bar" });
    bar.appendChild(el("div", { class: `disk-fill ${cls}`, style: `width:${usedPct}%` }));
    w.appendChild(bar);
    w.appendChild(el("span", {}, `${disk.freePct}%`));
  }
}

function playStatus() {
  return (state.status && state.status.power && state.status.power.playstatus) || "";
}

// 再生操作バーの表示切り替え（本体の電源が入っているとき表示。
// 再生中・一時停止中・早送り中は操作ボタン、停止中は続きから再生ボタン）
function renderPlayback() {
  const bar = $("#playback-bar");
  if (!bar) return;
  const power = (state.status && state.status.power && state.status.power.powerstatus) || "";
  const ps = playStatus();
  const active = ps === "Playing" || ps === "Paused" || ps === "Transitioning";
  const visible = active || (power === "PowerOn" && ps === "Stopped");
  bar.style.display = visible ? "" : "none";
  if (!visible) return;
  $("#pb-label").textContent = active ? "本体で再生中:" : "本体停止中:";
  $("#pb-resume").style.display = active ? "none" : "";
  ["#pb-toggle", "#pb-stop", "#pb-replay", "#pb-fr", "#pb-ff",
   "#pb-skip", "#pb-prev", "#pb-next"]
    .forEach((sel) => { $(sel).style.display = active ? "" : "none"; });
  if (!active) { $("#pb-state").textContent = ""; return; }
  const btn = $("#pb-toggle");
  if (ps === "Playing") btn.textContent = "一時停止";
  else if (ps === "Paused") btn.textContent = "再開";
  else btn.textContent = "正常速度";  // Transitioning（早送り中）
  $("#pb-state").textContent =
    ps === "Playing" ? "（再生中）" : ps === "Paused" ? "（一時停止中）" : "（早送り中）";
}

async function sendKey(key) {
  try {
    const r = await api("/api/remote_key", { body: { key } });
    if (state.status && state.status.power) state.status.power.playstatus = r.playstatus;
    renderHeader(state.status);
    renderPlayback();
    // 本体の状態遷移は非同期（続きから再生は数秒かけてPlayingになる）ため、
    // 応答は遷移前の状態であることがある。遅れて再取得してUIを最新化する
    refreshPlayState(2000);
    refreshPlayState(6000);
  } catch (e) { toast(e.message, true); }
}

// 本体状態を遅延再取得して再生UIだけを更新する（コマンド後の非同期な状態遷移用）。
// 画面全体では loadStatus() を再実行せず、電源・再生状態だけを更新する
function refreshPlayState(delayMs) {
  setTimeout(async () => {
    try {
      const st = await api("/api/status");
      if (!state.status) return;
      state.status.power = st.power;
      renderHeader(state.status);
      renderPlayback();
    } catch (e) { /* 無視 — 次回の一括取得で補正される */ }
  }, delayMs);
}

function renderNotices(notices) {
  const box = $("#notices");
  box.innerHTML = "";
  (notices || []).forEach(n => box.appendChild(el("div", { class: `notice ${n.kind}` }, n.text)));
}

// ---------- schedules tab ----------

function renderSchedules() {
  const tbody = $("#sched-table tbody");
  tbody.innerHTML = "";
  const { key, dir } = state.sort.sched;
  const rows = [...state.schedules].sort((a, b) => {
    const va = a[key], vb = b[key];
    return (va > vb ? 1 : va < vb ? -1 : 0) * dir;
  });
  $("#sched-count").textContent = `${rows.length} 件の予約`;
  for (const s of rows) {
    const tr = el("tr", { class: "clickable" });
    const chk = el("input", { type: "checkbox" });
    chk.checked = state.selSched.has(s.id);
    chk.onclick = e => { e.stopPropagation(); toggleSel(state.selSched, s.id, chk.checked, "#btn-sched-delete"); };
    tr.appendChild(el("td", { class: "chk" }, chk));
    tr.appendChild(el("td", {}, s.title));
    tr.appendChild(el("td", {}, fmtStart(s.start)));
    tr.appendChild(el("td", {}, fmtDur(s.duration)));
    tr.appendChild(el("td", {}, el("span", { class: "badge wave" }, s.wave || "?")));
    tr.appendChild(el("td", {}, String(s.quality)));
    tr.appendChild(el("td", {}, s.creator));
    const statusTd = el("td");
    if (s.recording) statusTd.appendChild(el("span", { class: "badge rec" }, "録画中"));
    if (s.conflictId && s.conflictId !== "0") statusTd.appendChild(el("span", { class: "badge conflict" }, "重複"));
    tr.appendChild(statusTd);
    const delBtn = el("button", { class: "btn small danger" }, "削除");
    delBtn.onclick = e => { e.stopPropagation(); deleteSchedule(s); };
    tr.appendChild(el("td", {}, delBtn));
    tr.onclick = () => showScheduleDetail(s);
    tbody.appendChild(tr);
  }
  // conflict panel
  const panel = $("#conflict-panel");
  if (state.conflicts.length) {
    panel.style.display = "block";
    panel.innerHTML = "<h3>⚠ 重複している予約</h3>";
    state.conflicts.forEach(c => {
      const partners = (c.partners || [])
        .map(p => `${fmtStart(p.start)}「${p.title}」`)
        .join("、");
      panel.appendChild(el("div", { class: "conflict-item" },
        `${fmtStart(c.start)}「${c.title}」` + (partners ? `　— 重複: ${partners}` : "")));
    });
  } else {
    panel.style.display = "none";
  }
  updateDelBtn();
}

function toggleSel(set, id, on, btnSel) {
  if (on) set.add(id); else set.delete(id);
  const btn = $(btnSel);
  if (btn) btn.disabled = set.size === 0;
}

function updateDelBtn() {
  $("#btn-sched-delete").disabled = state.selSched.size === 0;
  $("#btn-titles-delete").disabled = state.selTitles.size === 0;
}

async function deleteSchedule(s) {
  if (!confirm(`予約「${s.title}」(${fmtStart(s.start)}) を削除しますか？`)) return;
  await bulkDeleteSchedules([s.id]);
}

async function bulkDeleteSchedules(ids) {
  try {
    const r = await api("/api/schedules/delete", { body: { ids } });
    const results = r.results || [];
    const okN = results.filter(x => x.ok).length;
    const fails = results.filter(x => !x.ok);
    if (fails.length) toast(`${okN} 件削除、${fails.length} 件失敗: ${fails[0].error}`, fails.length === ids.length);
    else toast(`${okN} 件を削除しました`);
    results.filter(x => x.ok).forEach(x => state.selSched.delete(x.id));
    fails.forEach(f => state.selSched.delete(f.id));
    await loadStatus();
  } catch (e) { toast(e.message, true); }
}

function condLabel(code) {
  const c = state.config.conditions.find(x => String(x[0]) === String(code));
  return c ? c[1] : code;
}

function qualLabel(code) {
  const q = state.config.qualities.find(x => String(x[0]) === String(code));
  return q ? `${q[1]} (${q[0]})` : code;
}

const WAVE_BY_BT = { "2": "地上", "3": "BS", "4": "CS", "23": "BS4K", "24": "CS4K" };
const CREATOR_LABEL = { "1100": "おまかせ・まる録", "2100": "本体", "2200": "アプリ" };

async function showScheduleDetail(s) {
  try {
    const r = await api(`/api/schedule/${encodeURIComponent(s.id)}`);
    const info = r.info || {};
    const ch = info.channel || {};
    const body = el("div", { class: "kv" });
    const add = (k, v) => {
      if (v == null || v === "") return;
      body.appendChild(el("div", { class: "k" }, k));
      body.appendChild(el("div", {}, String(v)));
    };
    add("タイトル", info.title);
    if (info.scheduledStartDateTime) {
      add("開始", `${fmtStart(info.scheduledStartDateTime)}（${info.scheduledStartDateTime}）`);
      const st = new Date(info.scheduledStartDateTime);
      if (!isNaN(st)) add("終了", new Date(st.getTime() + Number(info.scheduledDuration || 0) * 1000).toLocaleString("ja-JP"));
    }
    add("尺", fmtDur(info.scheduledDuration));
    add("繰り返し", condLabel(info.scheduledConditionID));
    if (ch.serviceId) add("チャンネル", `${WAVE_BY_BT[ch.broadcastingType] || ch.broadcastingType} ${ch.serviceId}`);
    const mid = info.matchingId;
    if (mid && mid.value && mid.value.replace(/[,0x]/g, "")) add("番組追従", mid.value);
    add("録画品質", qualLabel(info.desiredQualityMode));
    add("録画先", info.recordDestinationID === "USBHDD" ? "USB HDD" : "内蔵HDD");
    add("作成者", CREATOR_LABEL[info.reservationCreatorID] || info.reservationCreatorID);
    if (info.mediaRemainAlertID && info.mediaRemainAlertID !== "0") add("保護", "あり");
    if (info.conflictID && info.conflictID !== "0") add("重複相手", info.conflictID);
    modal(`予約詳細: ${s.title}`, body, [
      { label: "閉じる", onclick: closeModal },
      { label: "削除", cls: "danger", onclick: async () => { closeModal(); await deleteSchedule(s); } },
    ]);
  } catch (e) { toast(e.message, true); }
}

// ---------- reservation flow (conflict check) ----------

// 本体が830系（アクション失敗）で拒否した場合のFriendlyな説明。処理したらtrue。
function showRecorderReject(e) {
  const code = e.data && e.data.code;
  if (!(e.status === 502 && (code === 830 || code === 803 || code === 820))) return false;
  const body = el("div");
  body.appendChild(el("p", {}, "本体がこの予約を拒否しました（エラー " + code + "）。"));
  body.appendChild(el("p", {}, "本体搭載のチューナー数を超える数の予約はできません。重複している予約を削除してください。"));
  modal("予約が拒否されました", body, [{ label: "閉じる", onclick: closeModal }]);
  return true;
}

async function reserveFlow(spec) {
  try {
    const r = await api("/api/reservations", { body: { spec } });
    toast(`予約しました（ID: ${r.created}）`);
    closeModal();
    await loadStatus();
  } catch (e) {
    if (e.status === 409 && e.data && e.data.needConfirm) {
      showConflictConfirm(spec, e.data.conflicts);
    } else if (!showRecorderReject(e)) toast(e.message, true);
  }
}

const WAVE_JA = { TRD: "地上波", BS: "BS", CS: "CS", ADVBSD: "BS4K", ADVCS: "CS4K" };

// 重複表示用のチャンネル名（EPGサービス一覧が読み込み済みなら名前、なければ0xID）
function channelLabel(c) {
  const svcNum = parseInt(c.serviceId, 16);
  const hex = isNaN(svcNum) ? String(c.serviceId || "") : `0x${svcNum.toString(16)}`;
  const sv = (state.epgServices[c.wave] || []).find(x => x.serviceId === svcNum);
  return [WAVE_JA[c.wave] || c.wave, sv ? `${sv.name} ${hex}` : hex].filter(Boolean).join(" ");
}

// schedule_view風のオブジェクトから詳細行（時刻帯/尺/チャンネル/作成者）を作る
function scheduleMeta(c) {
  const startIso = c.startSort || c.start;
  const endIso = startIso && !isNaN(new Date(startIso))
    ? new Date(new Date(startIso).getTime() + (Number(c.duration) || 0) * 1000).toISOString() : "";
  return [
    startIso ? `${fmtStart(startIso)}${endIso ? "〜" + fmtStart(endIso).split(" ")[1] : ""}` : "",
    fmtDur(c.duration),
    channelLabel(c),
    c.creator ? `作成者: ${c.creator}` : "",
    c.recording ? "録画中" : "",
  ].filter(Boolean).join("　/　");
}

function showConflictConfirm(spec, conflicts) {
  const body = el("div");
  body.appendChild(el("p", {}, "以下の既存予約と時間が重なります："));
  conflicts.forEach(c => {
    const item = el("div", { class: "conflict-item" });
    item.appendChild(el("div", { style: "font-weight:700" }, `「${c.title}」`));
    item.appendChild(el("div", { style: "color:#666;font-size:12px" }, scheduleMeta(c)));
    body.appendChild(item);
  });

  modal("重複の警告", body, [
    { label: "キャンセル", onclick: closeModal },
    { label: "予約する", cls: "primary", onclick: () => reserveForce(spec) },
  ]);
}

// 時刻の重なりから重複相手を探す（本体の conflictID は件数値で相手のIDではないため）
function overlappingSchedules(sched) {
  const st = sched.startSort || sched.start;
  if (!st || isNaN(new Date(st))) return [];
  const s = new Date(st).getTime();
  const e = s + (Number(sched.duration) || 0) * 1000;
  return state.schedules.filter(x => {
    if (x.id === sched.id) return false;
    const xs = new Date(x.startSort || x.start).getTime();
    if (isNaN(xs)) return false;
    return s < xs + (Number(x.duration) || 0) * 1000 && xs < e;
  });
}

// 新規予約一覧の「重複」バッジクリック: 重複相手の予約情報を表示
function showConflictPartner(sched) {
  const body = el("div");
  body.appendChild(el("p", {}, `予約「${sched.title}」(${fmtStart(sched.start)}) の重複相手：`));
  const byId = state.schedules.find(x => x.id === sched.conflictId);
  const others = byId ? [byId] : overlappingSchedules(sched);
  if (others.length) {
    others.forEach(other => {
      const card = el("div", { class: "conflict-item" });
      card.appendChild(el("div", { style: "font-weight:700" }, `「${other.title}」`));
      card.appendChild(el("div", { style: "color:#666;font-size:12px" }, scheduleMeta(other)));
      body.appendChild(card);
    });
  } else {
    body.appendChild(el("p", { style: "color:#666" }, "（重複相手の詳細を取得できませんでした）"));
  }
  modal("重複相手の情報", body, [{ label: "閉じる", onclick: closeModal }]);
}

async function reserveForce(spec) {
  try {
    const r = await api("/api/reservations", { body: { spec, force: true } });
    toast(`予約しました（ID: ${r.created}）`);
    closeModal();
    await loadStatus();
  } catch (e) {
    if (!showRecorderReject(e)) toast(e.message, true);
  }
}

// ---------- EPG tab ----------

async function loadEpgWave(wave, refresh = false) {
  const r = await api(`/api/epg/services?wave=${wave}${refresh ? "&refresh=1" : ""}`);
  state.epgServices[wave] = r.services;
  const d = await api(`/api/epg/days?wave=${wave}`);
  const dateSel = $("#epg-date");
  dateSel.innerHTML = "";
  d.days.forEach(day => {
    const opt = el("option", { value: day }, day);
    if (day === d.days[0]) opt.selected = true;
    dateSel.appendChild(opt);
  });
  const list = $("#epg-services");
  list.innerHTML = "";
  state.epgCurrentService = null;
  $("#epg-table tbody").innerHTML = "";
  r.services.forEach(sv => {
    const it = el("div", { class: "service-item" },
      sv.name, el("span", { class: "sid" }, `0x${sv.serviceId.toString(16)}`));
    it.onclick = () => selectEpgService(sv, it);
    list.appendChild(it);
  });
}

function sortList(list, s) {
  return [...list].sort((a, b) => {
    const va = a[s.key], vb = b[s.key];
    return (va > vb ? 1 : va < vb ? -1 : 0) * s.dir;
  });
}

// 予約済みのEPG programを判定ためのキー集合: "svc:eid"（番組追従）と "svc:start"（時間指定の開始時刻一致）
function reservedKeySet() {
  const keys = new Set();
  state.schedules.forEach(s => {
    const svc = parseInt(s.serviceId, 16);
    if (isNaN(svc)) return;
    const m = ((s.raw || {}).matchingId || {}).value || "";
    const parts = m.split(",");
    const eid = parseInt(parts[parts.length - 1], 16);
    if (!isNaN(eid) && eid > 0) keys.add(`${svc}:${eid}`);
    if (s.startSort) keys.add(`${svc}:${s.startSort}`);
  });
  return keys;
}

function isProgramReserved(p, keys) {
  return keys.has(`${p.sid}:${p.eid}`) || keys.has(`${p.sid}:${p.start}`);
}

// EPG programに対応する既存予約を検索（reservedKeySetと同じキー論理）
function findReservedSchedule(p) {
  return state.schedules.find(s => {
    if (parseInt(s.serviceId, 16) !== p.sid) return false;
    const m = ((s.raw || {}).matchingId || {}).value || "";
    const parts = m.split(",");
    const eid = parseInt(parts[parts.length - 1], 16);
    if (!isNaN(eid) && eid > 0 && eid === p.eid) return true;
    return !!s.startSort && s.startSort === p.start;
  });
}

// 予約済 programの「予約削除」ボタン用: 対応予約を確認のうえ削除し一覧を描き直す
async function deleteReservedProgram(p) {
  const s = findReservedSchedule(p);
  if (!s) { toast("該当する予約が見つかりませんでした", true); return; }
  if (!confirm(`予約「${s.title}」(${fmtStart(s.start)}) を削除しますか？`)) return;
  await bulkDeleteSchedules([s.id]);
  if (state.epgPrograms.length) renderEpgPrograms();
  if (state.searchResults.length) renderSearchResults();
}

async function selectEpgService(sv, itemEl) {
  $$("#epg-services .service-item").forEach(e => e.classList.remove("active"));
  if (itemEl) itemEl.classList.add("active");
  state.epgCurrentService = sv;
  const wave = $("#epg-wave").value;
  const date = $("#epg-date").value;
  const r = await api(`/api/epg/programs?wave=${wave}&service=${sv.serviceId}&date=${date}`);
  state.epgCtx = { wave, serviceId: sv.serviceId };
  state.epgPrograms = r.programs;
  renderEpgPrograms();
}

function renderEpgPrograms() {
  const tbody = $("#epg-table tbody");
  tbody.innerHTML = "";
  const list = sortList(state.epgPrograms, state.sort.epg);
  if (!list.length) {
    tbody.appendChild(el("tr", {}, el("td", { colspan: 5 }, "この日の番組はありません")));
    return;
  }
  const { wave, serviceId } = state.epgCtx;
  const rkeys = reservedKeySet();
  list.forEach(p => {
    const reserved = isProgramReserved(p, rkeys);
    const tr = el("tr");
    tr.appendChild(el("td", {}, fmtStart(p.start)));
    tr.appendChild(el("td", {}, fmtStart(p.end).split(" ")[1]));
    const titleTd = el("td");
    const sched = reserved ? findReservedSchedule(p) : null;
    if (reserved) titleTd.appendChild(el("span", { class: "badge reserved", title: "このプログラムは予約済みです" }, "予約済"));
    if (sched && sched.conflictId && sched.conflictId !== "0") {
      const cb = el("span", { class: "badge conflict clickable", title: "クリックで重複相手の情報を表示" }, "重複");
      cb.onclick = e => { e.stopPropagation(); showConflictPartner(sched); };
      titleTd.appendChild(cb);
    }
    titleTd.appendChild(document.createTextNode(p.title || "(名称なし)"));
    tr.appendChild(titleTd);
    tr.appendChild(el("td", { class: "desc", title: p.desc }, p.desc || ""));
    const btn = reserved
      ? el("button", { class: "btn small danger", title: "このプログラムの予約を削除します" }, "予約削除")
      : el("button", { class: "btn small primary" }, "予約");
    btn.onclick = () => reserved
      ? deleteReservedProgram(p)
      : openReserveDialog({
          title: p.title, wave, serviceId, start: p.start,
          durationSec: durBetween(p.start, p.end), eventId: p.eid,
        });
    tr.appendChild(el("td", {}, btn));
    tbody.appendChild(tr);
  });
}

// shared reserve dialog (quality / destination pick, then conflict-checked create)
function openReserveDialog(preset) {
  const body = el("div", { class: "form", style: "border:none;padding:0" });
  const add = (labelText, input) => body.appendChild(el("label", {}, labelText, input));
  add("タイトル", el("input", { type: "text", id: "rd-title", value: preset.title || "" }));
  const qSel = el("select", { id: "rd-quality" });
  state.config.qualities.forEach(([code, name]) => qSel.appendChild(el("option", { value: code }, `${name} (${code})`)));
  qSel.value = "250";
  add("録画品質", qSel);
  const dSel = el("select", { id: "rd-dest" });
  dSel.appendChild(el("option", { value: "HDD" }, "内蔵HDD"));
  dSel.appendChild(el("option", { value: "USBHDD" }, "USB HDD"));
  add("録画先", dSel);
  const info = el("div", { style: "grid-column:1/-1;color:#666;font-size:12px" },
    `チャンネル: 0x${Number(preset.serviceId).toString(16)}　開始: ${fmtStart(preset.start)}　尺: ${fmtDur(preset.durationSec)}` +
    (preset.eventId != null ? "　（番組追従予約）" : "　（時間指定予約）"));
  body.appendChild(info);
  modal("予約内容を確認", body, [
    { label: "キャンセル", onclick: closeModal },
    { label: "予約する", cls: "primary", onclick: () => {
      reserveFlow({
        title: $("#rd-title").value || preset.title || "予約",
        wave: preset.wave, serviceId: preset.serviceId,
        start: preset.start, durationSec: preset.durationSec,
        eventId: preset.eventId,
        quality: Number($("#rd-quality").value),
        destination: $("#rd-dest").value,
      });
    } },
  ]);
}

// ---------- keyword search ----------

async function doSearch() {
  const q = $("#search-input").value.trim();
  if (!q) return;
  try {
    const r = await api(`/api/epg/search?q=${encodeURIComponent(q)}`);
    state.keywords = r.keywords;
    renderKeywords();
    state.searchResults = r.results;
    renderSearchResults();
  } catch (e) { toast(e.message, true); }
}

function renderSearchResults() {
  const tbody = $("#search-table tbody");
  tbody.innerHTML = "";
  const list = sortList(state.searchResults, state.sort.search);
  if (!list.length) {
    tbody.appendChild(el("tr", {}, el("td", { colspan: 6 }, "該当する放送はありません（未来分）")));
    return;
  }
  const rkeys = reservedKeySet();
  list.forEach(p => {
    const reserved = isProgramReserved(p, rkeys);
    const tr = el("tr");
    tr.appendChild(el("td", {}, fmtStart(p.start) + (p.past ? "（放映済み）" : "")));
    tr.appendChild(el("td", {}, el("span", { class: "badge wave" }, p.wave)));
    tr.appendChild(el("td", {}, p.serviceName));
    const titleTd = el("td");
    const sched = reserved ? findReservedSchedule(p) : null;
    if (reserved) titleTd.appendChild(el("span", { class: "badge reserved", title: "このプログラムは予約済みです" }, "予約済"));
    if (sched && sched.conflictId && sched.conflictId !== "0") {
      const cb = el("span", { class: "badge conflict clickable", title: "クリックで重複相手の情報を表示" }, "重複");
      cb.onclick = e => { e.stopPropagation(); showConflictPartner(sched); };
      titleTd.appendChild(cb);
    }
    titleTd.appendChild(document.createTextNode(p.title));
    tr.appendChild(titleTd);
    tr.appendChild(el("td", { class: "desc", title: p.desc }, p.desc || ""));
    const btn = reserved
      ? el("button", { class: "btn small danger", title: "このプログラムの予約を削除します" }, "予約削除")
      : el("button", { class: "btn small primary" }, "予約");
    btn.onclick = () => reserved
      ? deleteReservedProgram(p)
      : openReserveDialog({
          title: p.title, wave: p.wave, serviceId: p.sid, start: p.start,
          durationSec: durBetween(p.start, p.end), eventId: p.eid,
        });
    tr.appendChild(el("td", {}, btn));
    tbody.appendChild(tr);
  });
}

function renderKeywords() {
  const box = $("#keyword-history");
  box.innerHTML = "";
  state.keywords.forEach(k => {
    const chip = el("span", { class: "chip" }, k.q);
    chip.onclick = () => { $("#search-input").value = k.q; doSearch(); };
    const x = el("span", { class: "x", title: "履歴から削除" }, "×");
    x.onclick = async e => {
      e.stopPropagation();
      await api("/api/keywords/delete", { body: { q: k.q } });
      state.keywords = state.keywords.filter(kk => kk.q !== k.q);
      renderKeywords();
    };
    chip.appendChild(x);
    box.appendChild(chip);
  });
}

// ---------- manual reservation ----------

async function loadChannels(wave) {
  if (state.channels[wave]) return state.channels[wave];
  const r = await api(`/api/channels?wave=${wave}`);
  let names = {};
  try {
    const svcs = state.epgServices[wave] || (await api(`/api/epg/services?wave=${wave}`)).services;
    state.epgServices[wave] = svcs;
    svcs.forEach(s => { names[s.serviceId] = s.name; });
  } catch { /* names optional */ }
  const list = r.channels.map(id => ({ id, name: names[id] || `0x${id.toString(16)}` }));
  state.channels[wave] = list;
  return list;
}

async function fillManualChannels() {
  const wave = $("#mf-wave").value;
  const sel = $("#mf-channel");
  sel.innerHTML = "";
  const list = await loadChannels(wave);
  list.forEach(c => sel.appendChild(el("option", { value: c.id }, c.name)));
}

async function initManualForm() {
  const condSel = $("#mf-condition");
  state.config.conditions.forEach(([code, name]) => condSel.appendChild(el("option", { value: code }, name)));
  const qSel = $("#mf-quality");
  state.config.qualities.forEach(([code, name]) => qSel.appendChild(el("option", { value: code }, `${name} (${code})`)));
  qSel.value = "250";
  $("#mf-date").value = new Date().toISOString().slice(0, 10);
  await fillManualChannels();
}

// ---------- pref-rec ----------

async function loadPrefrec() {
  const r = await api("/api/prefrec");
  state.prefrecRules = r.rules;
  renderPrefrec();
}

function renderPrefrec() {
  const tbody = $("#prefrec-table tbody");
  tbody.innerHTML = "";
  sortList(state.prefrecRules, state.sort.prefrec).forEach(rule => {
    const tr = el("tr");
    tr.appendChild(el("td", {}, rule.keyword || "—"));
    tr.appendChild(el("td", {}, rule.name || ""));
    tr.appendChild(el("td", {}, rule.timeScope === "ALL" ? "すべての時間帯" : rule.timeScope));
    tr.appendChild(el("td", {}, rule.broadcastScope || ""));
    tr.appendChild(el("td", {}, String(rule.quality)));
    tr.appendChild(el("td", {}, rule.destination === "HDD" ? "内蔵HDD" : rule.destination));
    const td = el("td");
    if (rule.editable) {
      const eb = el("button", { class: "btn small" }, "編集");
      eb.onclick = () => openPrefrecDialog(rule);
      td.appendChild(eb);
    } else {
      td.appendChild(el("span", { class: "hint", title: "本体で作られた条件はLANから編集できません" }, "本体で編集"));
    }
    const db = el("button", { class: "btn small danger", style: "margin-left:6px" }, "削除");
    db.onclick = async () => {
      if (!confirm(`条件「${rule.keyword || rule.name}」を削除しますか？`)) return;
      try { await api("/api/prefrec/delete", { body: { id: rule.id } }); toast("削除しました"); await loadPrefrec(); }
      catch (e) { toast(e.message, true); }
    };
    td.appendChild(db);
    tr.appendChild(td);
    tbody.appendChild(tr);
  });
}

function openPrefrecDialog(rule) {
  const isNew = !rule;
  const body = el("div", { class: "form", style: "border:none;padding:0" });
  const kw = el("input", { type: "text", value: rule ? rule.keyword : "", placeholder: "キーワード" });
  body.appendChild(el("label", {}, "キーワード", kw));
  const qSel = el("select");
  state.config.qualities.forEach(([code, name]) => qSel.appendChild(el("option", { value: code }, `${name} (${code})`)));
  qSel.value = rule ? rule.quality : "250";
  body.appendChild(el("label", {}, "録画品質", qSel));
  const bSel = el("select");
  [["ALL", "すべての放送"], ["TRD", "地上波"], ["BSD", "BS"], ["CSD", "CS"]].forEach(([v, n]) =>
    bSel.appendChild(el("option", { value: v }, n)));
  bSel.value = rule ? rule.broadcastScope : "ALL";
  body.appendChild(el("label", {}, "放送の範囲", bSel));
  const dSel = el("select");
  dSel.appendChild(el("option", { value: "HDD" }, "内蔵HDD"));
  dSel.appendChild(el("option", { value: "USBHDD" }, "USB HDD"));
  dSel.value = rule ? rule.destination : "HDD";
  body.appendChild(el("label", {}, "録画先", dSel));
  body.appendChild(el("div", { style: "grid-column:1/-1;color:#666;font-size:12px" },
    "※ 対象チャンネルの絞り込みは本体の画面で行ってください（LANからは変更不可）。"));
  modal(isNew ? "おまかせ・まる録条件を追加" : "条件を編集", body, [
    { label: "キャンセル", onclick: closeModal },
    { label: isNew ? "追加" : "更新", cls: "primary", onclick: async () => {
      const payload = { keyword: kw.value.trim(), quality: Number(qSel.value),
                        broadcastScope: bSel.value, destination: dSel.value };
      try {
        if (isNew) await api("/api/prefrec", { body: payload });
        else await api("/api/prefrec/update", { body: { ...payload, id: rule.id } });
        toast(isNew ? "条件を追加しました" : "条件を更新しました（IDが再発行されることがあります）");
        closeModal();
        await loadPrefrec();
      } catch (e) { toast(e.message, true); }
    } },
  ]);
}

// ---------- titles tab ----------

function visibleTitles() {
  let list = state.titles;
  if (state.titlesFilter === "unwatched") list = list.filter(t => !t.watched && !t.recording);
  else if (state.titlesFilter === "watched") list = list.filter(t => t.watched);
  else if (state.titlesFilter === "protected") list = list.filter(t => t.protected);
  if (state.titlesSearch) {
    const q = state.titlesSearch.toLowerCase();
    list = list.filter(t => t.title.toLowerCase().includes(q));
  }
  const { key, dir } = state.sort.titles;
  return [...list].sort((a, b) => {
    const va = a[key], vb = b[key];
    return (va > vb ? 1 : va < vb ? -1 : 0) * dir;
  });
}

function titleRow(t, indent = false) {
  const tr = el("tr");
  const chk = el("input", { type: "checkbox" });
  chk.checked = state.selTitles.has(t.id);
  chk.onclick = e => { e.stopPropagation(); toggleSel(state.selTitles, t.id, chk.checked, "#btn-titles-delete"); };
  tr.appendChild(el("td", { class: "chk" }, chk));
  const titleTd = el("td", indent ? { style: "padding-left:28px" } : {});
  titleTd.textContent = t.title;
  if (t.recording) titleTd.appendChild(el("span", { class: "badge rec", style: "margin-left:6px" }, "録画中"));
  else if (t.isNew) titleTd.appendChild(el("span", { class: "badge new", style: "margin-left:6px" }, "未視聴"));
  if (t.protected) titleTd.appendChild(el("span", { class: "badge protect", style: "margin-left:6px" }, "保護"));
  tr.appendChild(titleTd);
  tr.appendChild(el("td", {}, fmtStart(t.start)));
  tr.appendChild(el("td", {}, fmtDur(t.duration)));
  tr.appendChild(el("td", {}, fmtSize(t.size)));
  const watchedTd = el("td");
  watchedTd.textContent = t.watched ? `視聴済み${t.lastPlayback ? "（" + fmtStart(t.lastPlayback) + "）" : ""}` : "未視聴";
  tr.appendChild(watchedTd);
  const actTd = el("td");
  const pl = el("button", { class: "btn small", title: "本体に接続されたTVで再生します（常に先頭から）" }, "▶ 再生");
  pl.onclick = async () => {
    if (!state.status || !state.status.power || state.status.power.powerstatus !== "PowerOn")
      toast("本体の電源を入れています（最大2分かかります）…");
    pl.disabled = true;
    try {
      const r = await api("/api/play", { body: { id: t.id } });
      if (state.status && state.status.power) state.status.power.playstatus = r.playstatus;
      renderHeader(state.status);
      renderPlayback();
      refreshPlayState(2000);   // 本体の状態遷移は非同期なので遅れて再取得
      refreshPlayState(6000);
      toast(r.woken ? `電源ONして再生を開始しました: ${t.title}` : `再生を開始しました: ${t.title}`);
    } catch (e) { toast(e.message, true); }
    finally { pl.disabled = false; }
  };
  actTd.appendChild(pl);
  const pb = el("button", { class: "btn small", style: "margin-left:4px", title: "保護の切り替え" }, t.protected ? "保護解除" : "保護");
  pb.onclick = async () => {
    try {
      await api("/api/titles/update", { body: { id: t.id, protected: !t.protected } });
      toast(t.protected ? "保護を解除しました" : "保護しました");
      await loadTitles();
    } catch (e) { toast(e.message, true); }
  };
  actTd.appendChild(pb);
  const rb = el("button", { class: "btn small", style: "margin-left:4px" }, "名前");
  rb.onclick = () => renameTitle(t);
  actTd.appendChild(rb);
  const db = el("button", { class: "btn small danger", style: "margin-left:4px" }, "削除");
  db.onclick = () => deleteTitle(t);
  actTd.appendChild(db);
  tr.appendChild(actTd);
  return tr;
}

function renderTitles() {
  const tbody = $("#titles-table tbody");
  tbody.innerHTML = "";
  const list = visibleTitles();
  $("#titles-count").textContent = `${list.length} / ${state.titles.length} 件`;
  if (state.grouped) {
    const groups = new Map();
    list.forEach(t => {
      if (!groups.has(t.group)) groups.set(t.group, []);
      groups.get(t.group).push(t);
    });
    for (const [gname, items] of [...groups.entries()].sort((a, b) => b[1].length - a[1].length)) {
      const collapsed = state.collapsedGroups.has(gname);
      const head = el("tr", { class: "group-row", title: collapsed ? "クリックで展開" : "クリックで畳む" });
      head.appendChild(el("td", { class: "chk" }));
      const caret = el("span", { class: "group-caret" }, collapsed ? "▶" : "▼");
      head.appendChild(el("td", { colspan: 5 }, caret, `${gname}（${items.length}件）`));
      const acts = el("td", { colspan: 1 });
      const ga = (label, fn) => {
        const b = el("button", { class: "btn small", style: "margin-right:4px" }, label);
        b.onclick = async e => { e.stopPropagation(); await fn(items); };
        acts.appendChild(b);
      };
      ga("すべて保護", async items => groupAction(items, { protected: true }));
      ga("すべて解除", async items => groupAction(items, { protected: false }));
      ga("すべて削除", async items => {
        if (!confirm(`「${gname}」の ${items.length} 件をすべて削除しますか？（保護中のものはスキップされます）`)) return;
        await bulkDeleteTitles(items.map(t => t.id));
      });
      head.appendChild(acts);
      const subs = [];
      head.onclick = () => {
        const nowCollapsed = !state.collapsedGroups.has(gname);
        if (nowCollapsed) state.collapsedGroups.add(gname);
        else state.collapsedGroups.delete(gname);
        caret.textContent = nowCollapsed ? "▶" : "▼";
        head.title = nowCollapsed ? "クリックで展開" : "クリックで畳む";
        subs.forEach(s => s.classList.toggle("open", !nowCollapsed));
      };
      tbody.appendChild(head);
      items.forEach(t => {
        const sub = titleRow(t, true);
        sub.classList.add("group-sub");
        if (!collapsed) sub.classList.add("open");
        tbody.appendChild(sub);
        subs.push(sub);
      });
    }
  } else {
    list.forEach(t => tbody.appendChild(titleRow(t)));
  }
  updateDelBtn();
}

async function groupAction(items, changes) {
  let ok = 0, fail = 0;
  for (const t of items) {
    try { await api("/api/titles/update", { body: { id: t.id, ...changes } }); ok++; }
    catch { fail++; }
  }
  toast(`${ok} 件を変更${fail ? `、${fail} 件は失敗（保護中など）` : ""}`);
  await loadTitles();
}

async function bulkDeleteTitles(ids) {
  try {
    const r = await api("/api/titles/delete", { body: { ids } });
    const okN = r.results.filter(x => x.ok).length;
    const fails = r.results.filter(x => !x.ok);
    if (fails.length) {
      const extra = fails[0].error.includes("見つかりません") ? "（一覧を再読込みしました。再度お試しください）" : "";
      toast(`${okN} 件削除、${fails.length} 件失敗: ${fails[0].error}${extra}`, fails.length === ids.length);
    }
    else toast(`${okN} 件を削除しました`);
    fails.forEach(f => state.selTitles.delete(f.id));
    await loadTitles();
    // 削除で空き容量が増えるため、ヘッダーのHDD表示も更新する
    if (okN > 0) await loadStatus();
  } catch (e) { toast(e.message, true); }
}

async function deleteTitle(t) {
  if (!confirm(`「${t.title}」を削除しますか？`)) return;
  await bulkDeleteTitles([t.id]);
}

function renameTitle(t) {
  const input = el("input", { type: "text", value: t.title, style: "width:100%" });
  modal("タイトル名を変更", el("div", {}, input), [
    { label: "キャンセル", onclick: closeModal },
    { label: "変更", cls: "primary", onclick: async () => {
      const nv = input.value.trim();
      if (!nv) return;
      try {
        await api("/api/titles/update", { body: { id: t.id, title: nv } });
        toast("変更しました");
        closeModal();
        await loadTitles();
      } catch (e) { toast(e.message, true); }
    } },
  ]);
}

async function loadTitles() {
  const r = await api("/api/titles");
  state.titles = r.titles;
  renderTitles();
}

// ---------- wiring ----------

function initTabs() {
  $$(".tab").forEach(t => t.onclick = () => {
    $$(".tab").forEach(x => x.classList.remove("active"));
    $$(".tabpage").forEach(x => x.classList.remove("active"));
    t.classList.add("active");
    $(`#tab-${t.dataset.tab}`).classList.add("active");
    if (t.dataset.tab === "titles") loadTitles();  // 毎回再読込（本体側のID変化に追従）
    if (t.dataset.tab === "new" && !state.newInited) {
      state.newInited = true;
      initNewTab().catch(e => { state.newInited = false; toast(e.message, true); });
    }
  });
  $$(".subtab").forEach(t => t.onclick = () => {
    $$(".subtab").forEach(x => x.classList.remove("active"));
    $$(".subpage").forEach(x => x.classList.remove("active"));
    t.classList.add("active");
    $(`#sub-${t.dataset.sub}`).classList.add("active");
    if (t.dataset.sub === "prefrec") {
      if (!state.newInited) {
        state.newInited = true;
        initNewTab().catch(e => { state.newInited = false; toast(e.message, true); });
      } else {
        loadPrefrec().catch(e => toast(e.message, true));  // 毎回再読込（本体側の変更を追従）
      }
    }
  });
}

async function initNewTab() {
  const prefrecP = loadPrefrec().catch(e => toast(`おまかせ・まる録の取得に失敗: ${e.message}`, true));
  state.config = await api("/api/config");
  await initManualForm();
  await loadEpgWave("TRD");
  const k = await api("/api/keywords");
  state.keywords = k.keywords;
  renderKeywords();
  await prefrecP;
}

function initSortHandlers() {
  $$("#sched-table th[data-sort]").forEach(th => th.onclick = () => {
    const k = th.dataset.sort;
    const s = state.sort.sched;
    s.dir = s.key === k ? -s.dir : (k === "startSort" || k === "duration" ? -1 : 1);
    s.key = k;
    renderSchedules();
  });
  $$("#titles-table th[data-sort]").forEach(th => th.onclick = () => {
    const k = th.dataset.sort;
    const s = state.sort.titles;
    s.dir = s.key === k ? -s.dir : (k === "startSort" || k === "size" || k === "duration" ? -1 : 1);
    s.key = k;
    renderTitles();
  });
  const bindSort = (sel, s, rerender) => $$(sel).forEach(th => th.onclick = () => {
    const k = th.dataset.sort;
    s.dir = s.key === k ? -s.dir : 1;
    s.key = k;
    rerender();
  });
  bindSort("#epg-table th[data-sort]", state.sort.epg, renderEpgPrograms);
  bindSort("#search-table th[data-sort]", state.sort.search, renderSearchResults);
  bindSort("#prefrec-table th[data-sort]", state.sort.prefrec, renderPrefrec);
}

function init() {
  initTabs();
  initSortHandlers();
  $("#btn-refresh").onclick = async () => {
    try {
      await loadStatus();
      // 表示中のページの一覧も再読込（本体側での変更を反映）
      const tab = $(".tab.active");
      if (tab && tab.dataset.tab === "titles") await loadTitles();
      else if (tab && tab.dataset.tab === "new") {
        const sub = $(".subtab.active");
        if (sub && sub.dataset.sub === "prefrec") await loadPrefrec();
      }
      toast("更新しました");
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-wake").onclick = async () => {
    const b = $("#btn-wake");
    b.disabled = true;
    toast("本体の電源投入を指示しました。起動を待っています（最大2分）…");
    try {
      const r = await api("/api/wake", { method: "POST" });
      if (r.online) { toast("本体の電源が入りました"); await loadStatus(); }
      else toast("起動が完了しませんでした。本体の操作をご確認ください", true);
    } catch (e) { toast(e.message, true); }
    finally { b.disabled = false; }
  };
  $("#btn-sched-delete").onclick = async () => {
    if (!confirm(`${state.selSched.size} 件を削除しますか？`)) return;
    const ids = [...state.selSched];
    state.selSched.clear();
    await bulkDeleteSchedules(ids);
  };
  $("#btn-titles-delete").onclick = async () => {
    if (!confirm(`${state.selTitles.size} 件を削除しますか？`)) return;
    const ids = [...state.selTitles];
    state.selTitles.clear();
    await bulkDeleteTitles(ids);
  };
  $("#sched-checkall").onchange = e => {
    state.selSched.clear();
    if (e.target.checked) state.schedules.forEach(s => state.selSched.add(s.id));
    $$("#sched-table input[type=checkbox]").forEach(c => { if (!c.id) c.checked = e.target.checked; });
    updateDelBtn();
  };
  $("#titles-checkall").onchange = e => {
    state.selTitles.clear();
    if (e.target.checked) visibleTitles().forEach(t => state.selTitles.add(t.id));
    $$("#titles-table input[type=checkbox]").forEach(c => c.checked = e.target.checked);
    updateDelBtn();
  };
  $("#epg-wave").onchange = e => loadEpgWave(e.target.value);
  $("#epg-date").onchange = () => {
    if (state.epgCurrentService) {
      const wave = $("#epg-wave").value;
      selectEpgService(state.epgCurrentService, null).catch(err => toast(err.message, true));
    }
  };
  $("#btn-epg-refresh").onclick = async () => {
    try { await loadEpgWave($("#epg-wave").value, true); toast("番組表を更新しました"); }
    catch (e) { toast(e.message, true); }
  };
  $("#btn-search").onclick = doSearch;
  $("#search-input").addEventListener("keydown", e => { if (e.key === "Enter") doSearch(); });
  $("#mf-wave").onchange = fillManualChannels;
  $("#manual-form").onsubmit = e => {
    e.preventDefault();
    const date = $("#mf-date").value, time = $("#mf-time").value;
    if (!date || !time) { toast("日付と時刻を入力してください", true); return; }
    const chSel = $("#mf-channel");
    const serviceId = chSel.value ? Number(chSel.value) : null;
    if (serviceId == null) { toast("チャンネルを選択してください", true); return; }
    reserveFlow({
      title: $("#mf-title").value || "手動予約",
      wave: $("#mf-wave").value,
      serviceId,
      start: `${date}T${time}:00+09:00`,
      durationSec: Number($("#mf-duration").value) * 60,
      condition: $("#mf-condition").value,
      quality: Number($("#mf-quality").value),
      destination: $("#mf-destination").value,
    });
  };
  $("#btn-prefrec-new").onclick = () => openPrefrecDialog(null);
  $("#titles-grouped").onchange = e => { state.grouped = e.target.checked; renderTitles(); };
  $("#titles-filter").onchange = e => { state.titlesFilter = e.target.value; renderTitles(); };
  $("#titles-search").addEventListener("input", e => { state.titlesSearch = e.target.value; renderTitles(); });
  $("#pb-resume").onclick = () => sendKey("PLAY");
  $("#pb-toggle").onclick = () => sendKey(playStatus() === "Playing" ? "PAUSE" : "PLAY");
  $("#pb-stop").onclick = () => sendKey("PLAY_STOP");
  $("#pb-replay").onclick = () => sendKey("REPLAY");
  $("#pb-fr").onclick = () => sendKey("FR");
  $("#pb-ff").onclick = () => sendKey("FF");
  $("#pb-skip").onclick = () => sendKey("SKIP");
  $("#pb-prev").onclick = () => sendKey("PREV");
  $("#pb-next").onclick = () => sendKey("NEXT");

  api("/api/config").then(c => { state.config = c; }).catch(() => {});
  loadStatus().catch(e => toast(`接続失敗: ${e.message}`, true));
}

document.addEventListener("DOMContentLoaded", init);