// 추적관리: 산 종목을 "무엇을 중점으로 볼지" 골라 지켜본다.
// 손실 관리 / 매수세 감소 / 과열 후 꺾임 / 반등·회복 / 거래량·이슈 — 모든 항목을 계속 보여 주고, 고른 항목(🔔)이 새로 켜질 때만 알린다.
// 거래 기록·이력·손익 합계는 단계 D에서 붙인다.
import { $, api, base, esc, fmtPrice, fmtUsd, kstShort, pct, postJSON } from "./util.js";
import { S, on, openSymbol, evHtml } from "./state.js";
import { attach, matches } from "./picker.js";
import * as advisor from "./advisor.js";

const editing = new Set(), openDet = new Set(), html = new Map(), A = new Map();
// 에이전트 의견: 종목별 가장 최근 답(latest), 받는 중(pending), 실패 사유(err), 자동 의견 설정·사용량(auto)
const OP = { latest: {}, pending: new Set(), err: new Map(), auto: null, ready: false, loaded: false };
const SCOPES = [["off", "끔"], ["watch", "추적 종목 알림만"], ["all", "모든 알림"]];
let wPick = null;
const TONE = { up: ["up", "▲"], down: ["down", "▼"], neutral: ["dim", "●"], warn: ["r1", "●"] };
const short = (c) => c.label.replace("추적: ", "");
const condName = (id) => S.conditions.find((c) => c.id === id)?.name || id;
const patch = (sym, body) => api(`/api/watch/${sym}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function flow(w) {
  const f = w.flow || {}, i = w.indicators || {};
  const chip = (k, v) => `<span class="fchip"><i>${k}</i>${v}</span>`;
  return [chip("1시간", pct(f.chg_1h) + "%"), chip("24시간", pct(f.chg_24h) + "%"), chip("미결제약정 1시간", pct(f.oi_chg_1h) + "%"),
    chip("거래대금(24시간 대비)", f.rvol_1h_recent == null ? "-" : f.rvol_1h_recent.toFixed(1) + "배"),
    chip("펀딩", f.funding == null ? "-" : (f.funding * 100).toFixed(4) + "%"), chip("1시간 RSI", i.rsi ?? "-"),
    chip("24시간 거래대금", "$" + fmtUsd(f.turnover_24h))].join("");
}

function techniques(sym) {
  const a = A.get(sym)?.data;
  if (!a) return '<span class="dim">기법 분석을 불러오는 중…</span>';
  if (a.error) return `<span class="dim">${esc(a.error)}</span>`;
  return a.sections.map((s) => { const t = TONE[s.tone] || TONE.neutral;
    return `<span class="fchip"><span class="${t[0]}">${t[1]}</span> <i>${esc(s.title.replace(/ \(.*/, ""))}</i>${esc(s.state)}</span>`; }).join("");
}

function condRow(c) {
  const cls = c.on ? `on ${c.tone}` : c.on === null ? "na" : "", mark = c.on ? "●" : c.on === null ? "?" : "○";
  return `<div class="cond ${cls}"><span>${mark}</span><span>${c.focus ? "🔔 " : ""}${short(c)}</span><span class="d">${esc(c.detail)}</span></div>`;
}

function condCheck(w) {
  const c = w.conditions.find((x) => x.key === "watch_cond_off");
  if (!w.cond) return `<div class="wsec"><h5>찾은 조건</h5><span class="dim">적어 두지 않음 — [설정]에서 고르면 그 조건에서 벗어날 때 알려 줍니다.</span></div>`;
  const items = c?.items || [], k = `${w.symbol}:cond`;
  const head = c?.on === null ? '<span class="dim">판단 불가</span>' : c?.on ? '<span class="down">벗어남</span>' : '<span class="up">지금도 해당</span>';
  return `<details class="wsec" data-k="${k}" ${openDet.has(k) || c?.on ? "open" : ""}><summary><h5>찾은 조건 · ${esc(condName(w.cond))}</h5> ${head}
      <span class="dim">${items.filter((i) => i.ok).length}/${items.length} 항목 충족</span></summary>
    ${items.map((i) => `<div class="cond ${i.ok === false ? "on down" : i.ok === null ? "na" : ""}"><span>${i.ok === false ? "×" : i.ok === null ? "?" : "✓"}</span>
      <span>${esc(i.label)}</span><span class="d">${esc(i.detail)}</span></div>`).join("") || `<span class="dim">${esc(c?.detail || "")}</span>`}</details>`;
}

function opinion(w) {
  const s = w.symbol, m = OP.latest[s], wait = OP.pending.has(s), err = OP.err.get(s);
  const btn = `<span class="wbtn"><button data-review="${s}" ${wait || !OP.ready ? "disabled" : ""}>${m ? "의견 새로 받기" : "의견 받기"}</button>${
    m ? `<button data-adv="${s}">논의 이어가기</button>` : ""}</span>`;
  let body;
  if (!OP.loaded) body = '<span class="dim">불러오는 중…</span>';
  else if (!OP.ready) body = '<span class="dim">AI 충전금이 있으면 [의견 받기]로 의견을 받을 수 있습니다(1회 300원 부과). 충전은 계정 메뉴의 [이용권·충전]에서 합니다.</span>';
  else if (m) body = `<div class="wopText">${esc(m.text)}</div>${m.note ? `<div class="wopNote">${esc(m.note)}</div>` : ""}`;
  else body = '<span class="dim">아직 의견이 없습니다. 알림이 울리면 자동으로 붙고, [의견 받기]로 바로 받을 수도 있습니다.</span>';
  return `<div class="wsec wop"><div class="wopHead"><h5>에이전트 의견</h5>${
      m ? `<span class="dim">${advisor.KIND[m.kind] || "논의 중 답"} · ${kstShort(m.ts)}</span>` : ""}${
      wait ? '<span class="info">새 의견을 받는 중…</span>' : ""}${btn}</div>${body}${
      err ? `<div class="wopNote">${esc(err)}</div>` : ""}
    <div class="dim wopFoot">관측값에 대한 의견이며 예측·매매 권유가 아닙니다.</div></div>`;
}

const won = (n) => Number(n).toLocaleString("ko-KR");
function autoCost(a) {      // 켜 두면 드는 사용료 안내(1회 추정 × 하루 상한)
  const day = `하루 최대 ${a.daily_max}회 ≈ ${won(a.est_day_won)}원, 30일이면 최대 약 ${won(a.est_day_won * 30)}원`;
  return a.enabled ? `<b class="warn">켜져 있음: 알림마다 AI를 불러 1회 약 ${won(a.est_won)}원(API 사용료 추정) · ${day}</b>`
    : `켜면 알림마다 AI를 불러 1회 약 ${won(a.est_won)}원(API 사용료 추정)이 듭니다 · ${day}`;
}

function autoBar() {
  const box = $("advAuto"); if (!box) return;
  const a = OP.auto; if (!a) { box.innerHTML = ""; return; }
  const cur = a.enabled ? a.scope : "off";
  const h = `<div class="advAuto"><b>에이전트 자동 의견</b>
    <span class="seg">${SCOPES.map(([k, n]) => `<button data-auto="${k}" class="${k === cur ? "on" : ""}" aria-pressed="${k === cur}">${n}</button>`).join("")}</span>
    <span class="dim">${a.member ? "자동 의견은 충전금으로 받지 않아 회원 계정에서는 작동하지 않습니다 — 추적 카드의 [의견 받기]를 직접 눌러 주세요"
      : `${autoCost(a)} · 최근 24시간 ${a.used_24h}/${a.daily_max}건 · 같은 종목은 ${a.cooldown_min}분 간격${a.push ? " · 휴대폰 알림으로도 옵니다" : ""}`}</span></div>`;
  if (box.dataset.h !== h) { box.innerHTML = h; box.dataset.h = h; }
}

async function loadOpinions() {
  try {
    const d = await api("/api/advisor/latest");
    OP.latest = d.latest; OP.pending = new Set(d.pending); OP.auto = d.auto; OP.ready = d.ready; OP.loaded = true;
  } catch { OP.loaded = true; }
  autoBar(); render();
}

function view(w) {
  const alerts = w.conditions.filter((c) => c.on && c.focus), others = w.conditions.filter((c) => c.on && !c.focus);
  const news = w.conditions.find((c) => c.key === "watch_news")?.news || [];
  const evs = S.events.filter((e) => e.symbol === w.symbol).slice(0, 5);
  const groups = S.watchGroups.map((g) => { const cs = w.conditions.filter((c) => c.group === g.key), k = `${w.symbol}:${g.key}`, n = cs.filter((c) => c.on).length;
    return `<details class="wsec" data-k="${k}" ${openDet.has(k) ? "open" : ""}><summary><h5>${g.name}</h5>
      <span class="${n ? (cs[0].tone === "up" ? "up" : cs[0].tone === "info" ? "info" : "down") : "dim"}">${n ? `${n}개 켜짐` : "켜진 것 없음"}</span>
      <span class="dim">${g.desc} · 알림 ${cs.filter((c) => c.focus).length}/${cs.length}</span></summary>${cs.map(condRow).join("")}</details>`; }).join("");
  const down = alerts.some((c) => c.tone === "down");
  return `<div class="wtop"><span class="ws" data-s="${w.symbol}">${base(w.symbol)}</span>
      <span class="wp">${fmtPrice(w.price)}</span><span class="wpnl">${pct(w.pnl_pct)}%</span>
      <span class="dim">최고가 대비 ${pct(w.from_peak_pct)}%</span>
      <span class="wbtn"><button data-s="${w.symbol}">차트·기법</button><button class="primary" data-adv="${w.symbol}">논의</button><button data-edit="${w.symbol}">설정</button><button data-del="${w.symbol}">추적 해제</button></span></div>
    <div class="wmeta">매수가 ${fmtPrice(w.entry_price)} (${kstShort(w.entry_ms)}) · 진입 후 최고 ${fmtPrice(w.peak)} (${kstShort(w.peak_ms)})${
      w.trough != null ? ` · 그 뒤 저점 ${fmtPrice(w.trough)}` : ""}${w.stale ? ' · <span class="down">데이터 지연</span>' : ""}</div>
    <div class="wsec now ${alerts.length ? (down ? "bad" : "good") : ""}"><h5>지금 알림 중인 항목</h5>
      ${alerts.length ? alerts.map(condRow).join("") : '<span class="dim">고른 중점 항목 중 켜진 것이 없습니다.</span>'}
      ${others.length ? `<div class="dim" style="margin-top:4px">알림 꺼 둔 항목 중 켜진 것: ${others.map(short).join(", ")}</div>` : ""}</div>
    ${opinion(w)}
    <div class="wsec"><h5>지금 흐름</h5><div class="fchips">${flow(w)}</div></div>
    <div class="wsec"><h5>기법별 상태 <a href="#/s/${w.symbol}" class="dim">자세히 ›</a></h5><div class="fchips">${techniques(w.symbol)}</div></div>
    ${condCheck(w)}${groups}
    ${news.length ? `<div class="wsec"><h5>매수 뒤 거래소 공지</h5>${news.map((n) => `<div><a href="${esc(n.url)}" target="_blank" rel="noopener noreferrer">${esc(n.title)} ↗</a></div>`).join("")}</div>` : ""}
    <div class="wsec"><h5>이 종목 최근 알림·신호</h5>${evs.length ? evs.map((e) => evHtml(e, false, false)).join("") : '<span class="dim">아직 없음</span>'}</div>`;
}

function editor(w) {
  const L = w.limits, ph = (v) => `기본 ${v}`;
  const groups = S.watchGroups.map((g) => { const cs = w.conditions.filter((c) => c.group === g.key);
    return `<fieldset><legend><label class="chk"><input type="checkbox" data-grp="${g.key}" ${cs.every((c) => c.focus) ? "checked" : ""}> <b>${g.name}</b></label>
        <span class="dim">${g.desc}</span></legend>
      ${cs.map((c) => `<label class="chk"><input type="checkbox" data-key="${c.key}" data-g="${g.key}" ${c.focus ? "checked" : ""}> ${short(c)}</label>`).join("")}</fieldset>`; }).join("");
  return `<div class="wtop"><span class="ws">${base(w.symbol)}</span><span class="dim">무엇을 중점으로 볼지 고르세요. 체크한 항목이 새로 켜질 때만 알림이 옵니다(화면에는 전부 보입니다).</span></div>
    <div class="wedit">${groups}
      <fieldset><legend><b>기준값</b> <span class="dim">비워 두면 기본값</span></legend>
        <label>최고가 대비 되밀림 <input data-f="trail_pct" inputmode="decimal" value="${w.trail_pct ?? ""}" placeholder="${ph(L.trail_pct)}"> %</label>
        <label>매수가 대비 손실 <input data-f="stop_pct" inputmode="decimal" value="${w.stop_pct ?? ""}" placeholder="${ph(L.stop_pct)}"> %</label>
        <label>저점 대비 반등 <input data-f="rebound_pct" inputmode="decimal" value="${w.rebound_pct ?? ""}" placeholder="${ph(L.rebound_pct)}"> %</label></fieldset>
      <fieldset><legend><b>기본 정보</b></legend>
        <label>매수가 <input data-f="entry_price" inputmode="decimal" value="${w.entry_price}"></label>
        <label>찾은 조건 <select data-f="cond"><option value="">없음</option>${S.conditions.map((c) => `<option value="${esc(c.id)}" ${c.id === w.cond ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select></label>
        <label>메모 <input data-f="note" value="${esc(w.note)}" maxlength="200" style="width:220px"></label></fieldset>
      <div class="wbtn"><button class="primary" data-save="${w.symbol}">저장</button><button data-cancel="${w.symbol}">닫기</button></div></div>`;
}

async function save(sym, card) {
  const body = { focus: [...card.querySelectorAll("[data-key]:checked")].map((x) => x.dataset.key) };
  if (body.focus.length === card.querySelectorAll("[data-key]").length) body.focus = null;      // 전부 = 기본
  for (const k of ["trail_pct", "stop_pct", "rebound_pct"]) {
    const v = card.querySelector(`[data-f=${k}]`).value.trim();
    if (v && !(parseFloat(v) > 0 && parseFloat(v) <= 100)) return alert("기준값은 0보다 크고 100 이하인 숫자로 넣으세요");
    body[k] = v ? parseFloat(v) : null;
  }
  const px = parseFloat(card.querySelector("[data-f=entry_price]").value);
  if (!(px > 0)) return alert("매수가를 확인하세요");
  Object.assign(body, { entry_price: px, cond: card.querySelector("[data-f=cond]").value, note: card.querySelector("[data-f=note]").value });
  try { await patch(sym, body); editing.delete(sym); html.delete(sym); render(); } catch (e) { alert(e.message); }
}

function render() {
  const box = $("wcards"); if (!box) return;
  const live = new Set(S.watch.map((w) => w.symbol));
  for (const el of [...box.querySelectorAll("[data-card]")]) if (!live.has(el.dataset.card)) { el.remove(); html.delete(el.dataset.card); editing.delete(el.dataset.card); }
  box.querySelector(".empty")?.remove();
  if (!S.watch.length) box.innerHTML = '<div class="empty">추적 중인 종목이 없습니다. 위에 종목과 매수가를 넣거나, 검색조건 결과의 [추적], 코인 화면의 [추적 시작]을 누르세요.</div>';
  for (const w of S.watch) {
    let el = box.querySelector(`[data-card="${w.symbol}"]`);
    if (!el) { el = document.createElement("div"); el.dataset.card = w.symbol; box.appendChild(el); }
    const alerts = w.conditions.filter((c) => c.on && c.focus);
    el.className = `wcard ${alerts.some((c) => c.tone === "down") ? "alert" : alerts.length ? "good" : ""}`;
    if (editing.has(w.symbol)) { if (!el.querySelector(".wedit")) el.innerHTML = editor(w); continue; }   // 고치는 중에는 덮어쓰지 않는다
    const h = view(w);
    if (html.get(w.symbol) !== h) { html.set(w.symbol, h); el.innerHTML = h; }
  }
  $("holdStrip").innerHTML = S.watch.map((w) => { const n = w.alerts.length;
    return `<span class="hold ${n ? "alert" : ""}" data-s="${w.symbol}" title="알림 중인 중점 항목 ${n}개">${base(w.symbol)} ${pct(w.pnl_pct)}%${n ? ` ●${n}` : ""}</span>`; }).join("");
  const sel = $("wCond"), opts = '<option value="">찾은 조건 없음</option>' + S.conditions.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("");
  if (sel && sel.dataset.h !== opts) { const v = sel.value; sel.innerHTML = opts; sel.dataset.h = opts; sel.value = v; }
}

async function loadAnalysis() {
  if (document.hidden || !$("view-trades").classList.contains("on")) return;
  const ttl = (S.chart?.analysis_refresh_sec || 60) * 1000;
  for (const w of S.watch) {
    const a = A.get(w.symbol);
    if (a && Date.now() - a.ts < ttl) continue;
    A.set(w.symbol, { ts: Date.now(), data: a?.data });
    try { A.get(w.symbol).data = await api(`/api/symbol/${w.symbol}/analysis`); } catch (e) { A.get(w.symbol).data = { error: `기법 분석을 불러오지 못했습니다: ${e.message}` }; }
    render();
  }
}

export function init() {
  $("wcards").addEventListener("click", async (e) => {
    const t = e.target, card = t.closest("[data-card]");
    if (t.dataset.del) { if (confirm(`${t.dataset.del} 추적을 해제할까요? (기록은 남습니다)`)) await api(`/api/watch/${t.dataset.del}`, { method: "DELETE" }).catch((err) => alert(err.message)); return; }
    if (t.dataset.edit) { editing.add(t.dataset.edit); html.delete(t.dataset.edit); card.innerHTML = ""; return render(); }
    if (t.dataset.cancel) { editing.delete(t.dataset.cancel); return render(); }
    if (t.dataset.save) return save(t.dataset.save, card);
    if (t.dataset.adv) return advisor.open(t.dataset.adv);
    if (t.dataset.review) { const s = t.dataset.review; OP.err.delete(s);
      try { const r = await postJSON(`/api/advisor/${s}/review`, {});
        if (r.queued) OP.pending.add(s); else OP.err.set(s, r.reason); } catch (err) { OP.err.set(s, err.message); }
      return render(); }
    const s = t.closest("[data-s]")?.dataset.s; if (s && !t.closest("details summary")) openSymbol(s);
  });
  $("wcards").addEventListener("change", (e) => {
    const g = e.target.dataset?.grp, card = e.target.closest("[data-card]");
    if (g) for (const x of card.querySelectorAll(`[data-g="${g}"]`)) x.checked = e.target.checked;
    else if (e.target.dataset?.g) { const grp = e.target.dataset.g;
      card.querySelector(`[data-grp="${grp}"]`).checked = [...card.querySelectorAll(`[data-g="${grp}"]`)].every((x) => x.checked); }
  });
  $("wcards").addEventListener("toggle", (e) => { const k = e.target.dataset?.k; if (!k) return;
    if (e.target.open) openDet.add(k); else openDet.delete(k); html.clear(); }, true);
  $("holdStrip").addEventListener("click", (e) => { const s = e.target.closest("[data-s]")?.dataset.s; if (s) openSymbol(s); });
  // 종목을 고르면 매수가 칸으로 넘어가고, 지금 가격을 참고로 보여 준다(자동으로 채우지는 않는다)
  wPick = attach($("wSym"), { keep: true, onPick: (sym) => { const r = S.rows.get(sym);
    $("wPx").placeholder = r?.price != null ? `매수가 (지금 ${fmtPrice(r.price)})` : "매수가"; $("wPx").focus(); } });
  $("wAdd").addEventListener("click", async () => {
    // 종목은 목록에서 고른 것만 받는다. 이름을 끝까지 정확히 적은 경우(감시 종목과 일치)만 고른 것으로 본다
    const typed = $("wSym").value.trim().toUpperCase().replace(/USDT$/, "");
    const sym = $("wSym").dataset.sym || (typed && matches(typed, 1)[0]?.symbol === typed + "USDT" ? typed + "USDT" : "");
    const px = parseFloat($("wPx").value);
    if (!sym) { $("wSym").focus(); return alert("종목을 검색해서 목록의 이름을 눌러 고르세요"); }
    if (!(px > 0)) { $("wPx").focus(); return alert("매수가를 입력하세요"); }
    try { await postJSON("/api/watch", { symbol: sym, entry_price: px, cond: $("wCond").value }); wPick.clear(); $("wPx").value = ""; $("wPx").placeholder = "매수가"; }
    catch (err) { alert(err.message); }
  });
  on("watch", () => { render(); loadAnalysis(); }); on("conditions", render);
  on("signals", () => { html.clear(); render(); });
  on("advisor", (m) => { OP.pending.delete(m.symbol);
    if (m.error) OP.err.set(m.symbol, `의견을 받지 못했습니다: ${m.error}`); else OP.err.delete(m.symbol);
    loadOpinions(); });
  $("advAuto").addEventListener("click", async (e) => { const k = e.target.dataset?.auto; if (!k) return;
    const a = OP.auto;
    if (k !== "off" && a && !a.enabled && !a.member && !confirm(`자동 의견을 켤까요?\n\n알림이 울릴 때마다 AI를 불러 1회 약 ${won(a.est_won)}원(API 사용료 추정)이 듭니다.\n하루 최대 ${a.daily_max}회 ≈ ${won(a.est_day_won)}원, 30일이면 최대 약 ${won(a.est_day_won * 30)}원입니다.`)) return;
    try { OP.auto = await postJSON("/api/advisor/auto", k === "off" ? { enabled: false } : { enabled: true, scope: k }); autoBar(); }
    catch (err) { alert(err.message); } });
  let seen = "";                                    // 추적 종목이 바뀌면(등록 직후 포함) 의견 목록을 다시 받는다
  on("watch", () => { const k = S.watch.map((w) => w.symbol).join(); if (k !== seen) { seen = k; loadOpinions(); } });
  setInterval(loadAnalysis, 15000);
}
export function show() { render(); loadAnalysis(); loadOpinions(); }
