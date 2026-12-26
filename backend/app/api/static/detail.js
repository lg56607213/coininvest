// 코인 상세: 거래소 화면처럼 위에 가격 줄, 가운데 캔들 차트, 오른쪽에 지금 상태. 보기 전용(주문 기능 없음).
import { $, api, base, esc, fmtPrice, fmtUsd, kst, kstFull, kstShort, pct, postJSON } from "./util.js";
import { S, on, evHtml, openSymbol } from "./state.js";
import { SymbolChart, PANES } from "./chart.js";
import { attach } from "./picker.js";
import * as advisor from "./advisor.js";

const LS = "cr.chart";
const IV_LABEL = { "1": "1분", "5": "5분", "15": "15분", "30": "30분", "60": "1시간", "240": "4시간", "D": "1일" };
const pref = Object.assign({ interval: null, show: { ma_f: true, ma_s: true, ma_l: false, bb: true, vol: true, rsi: true, macd: false, oi: false, funding: false } },
  JSON.parse(localStorage.getItem(LS) || "{}"));
const D = { sym: null, chart: null, timer: null, limit: null, info: null, seq: 0, busy: false };
const save = () => localStorage.setItem(LS, JSON.stringify(pref));

export function init() {
  D.chart = new SymbolChart($("chart"), $("legend"));
  $("dBack").addEventListener("click", () => { location.hash = D.from || "#/radar"; });
  attach($("dSwitch"), { onPick: openSymbol });
  $("dAdv").addEventListener("click", () => { if (D.sym) advisor.open(D.sym); });
  $("dIntervals").addEventListener("click", (e) => { const iv = e.target.dataset?.iv; if (!iv) return;
    pref.interval = iv; save(); D.limit = S.chart.default_limit; load(); });
  $("dToggles").addEventListener("change", (e) => { const k = e.target.dataset?.k; if (!k) return;
    pref.show[k] = e.target.checked; save(); if (D.data) draw(D.data); });
  $("dMore").addEventListener("click", () => { D.limit = Math.min(1000, (D.limit || S.chart.default_limit) * 2); load(); });
  $("dSide").addEventListener("click", async (e) => {
    const pane = e.target.dataset?.pane;
    if (pane) { localStorage.setItem("cr.side", pane);
      for (const b of $("dSide").querySelectorAll("[data-pane]")) b.classList.toggle("on", b.dataset.pane === pane);
      for (const p of $("dSide").querySelectorAll("[data-p]")) p.hidden = p.dataset.p !== pane;
      return; }
    if (e.target.id === "dDescMore") { const o = $("dDesc").classList.toggle("open"); e.target.textContent = o ? "접기" : "더 보기"; return; }
    if (e.target.id === "dAdd") {
      const px = parseFloat($("dAddPx").value); if (!(px > 0)) return alert("매수가를 입력하세요");
      try { await postJSON("/api/watch", { symbol: D.sym, entry_price: px, cond: $("dAddCond")?.value || "" }); } catch (err) { alert(err.message); }
    }
  });
  on("rows", (rows) => { if (!D.sym) return; const r = rows.find((x) => x.symbol === D.sym); if (r) { head(r); D.chart.setPrice(r.price); side(); } });
  on("watch", () => { if (D.sym) { side(); entry(); } });
  on("signals", (evs) => { if (!D.sym || !D.info) return; const mine = evs.filter((e) => e.symbol === D.sym);
    if (mine.length) { D.info.events = mine.concat(D.info.events); side(); D.chart.setEvents(D.info.events); } });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && D.sym) refresh(); });
}

export function show(sym, from) {
  D.sym = sym; D.from = from; D.info = null; D.data = null; D.limit = S.chart?.default_limit;
  $("dSym").textContent = base(sym); $("dBybit").href = `https://www.bybit.com/trade/usdt/${sym}`;
  D.coin = null; D.trackKey = null; D.evKey = null;
  skeleton(); head(S.rows.get(sym)); side(); load();
  api(`/api/coin/${sym}/info`).then((c) => { if (D.sym !== sym) return; D.coin = c; about(); })
    .catch((e) => { if (D.sym === sym) $("dAbout").innerHTML = `<h4>코인 소개</h4><div class="empty">불러오지 못했습니다: ${esc(e.message)}</div>`; });
  api(`/api/symbol/${sym}`).then((d) => { if (D.sym !== sym) return; D.info = d; side(); D.chart.setEvents(d.events); })
    .catch((e) => msg(e.message));
  clearInterval(D.timer); clearInterval(D.aTimer);
  D.timer = setInterval(refresh, (S.chart?.refresh_sec || 4) * 1000);
  loadAnalysis();
  D.aTimer = setInterval(loadAnalysis, (S.chart?.analysis_refresh_sec || 60) * 1000);
}

export function hide() { clearInterval(D.timer); clearInterval(D.aTimer); D.timer = null; D.sym = null; D.chart.destroy(); }

function interval() { return S.chart.intervals.includes(pref.interval) ? pref.interval : S.chart.default_interval; }
function msg(t) { $("chartMsg").textContent = t || ""; }
function note(d) { const n = [...d.notes]; if (d.gaps) n.push(`빠진 봉 ${d.gaps}개(채우지 않음)`);
  if (d.stale) n.push("데이터 지연 — 분석 불가"); if (!d.bars.length) n.push("표시할 봉이 없습니다"); msg(n.join(" · ")); }

async function load() {
  const sym = D.sym, iv = interval(), seq = ++D.seq;
  $("dIntervals").innerHTML = S.chart.intervals.map((k) => `<button data-iv="${k}" class="${k === iv ? "on" : ""}">${IV_LABEL[k] || k}</button>`).join("");
  $("dToggles").innerHTML = toggles();
  msg("차트를 불러오는 중…");
  try {
    const d = await api(`/api/klines?symbol=${sym}&interval=${iv}&limit=${D.limit}`);
    if (seq !== D.seq || D.sym !== sym) return;
    draw(d);
  } catch (e) { if (seq === D.seq) msg(`차트를 불러오지 못했습니다: ${e.message}`); }
}

function draw(d) {
  D.data = d; D.chart.render(d, pref.show); note(d); entry();
  if (D.info) D.chart.setEvents(D.info.events);
  $("dToggles").innerHTML = toggles(d.ind_params);
}

async function refresh() {
  if (!D.sym || !D.data || D.busy || document.hidden) return;
  const sym = D.sym, iv = D.data.interval, seq = D.seq; D.busy = true;
  try {
    const t = await api(`/api/klines?symbol=${sym}&interval=${iv}&limit=2`);
    if (seq === D.seq && D.sym === sym) { D.chart.applyTail(t); note({ ...t, gaps: D.data.gaps, bars: D.data.bars }); }
  } catch (e) { msg(`갱신 실패: ${e.message}`); } finally { D.busy = false; }
}

function toggles(p) {
  const s = pref.show, cb = (k, label) => `<label><input type="checkbox" data-k="${k}" ${s[k] ? "checked" : ""}>${label}</label>`;
  const ma = p ? [["ma_f", `이평${p.ma_f}`], ["ma_s", `이평${p.ma_s}`], ["ma_l", `이평${p.ma_l}`], ["bb", `볼린저(${p.bb_len}, ${p.bb_k})`]]
    : [["ma_f", "이평(단기)"], ["ma_s", "이평(중기)"], ["ma_l", "이평(장기)"], ["bb", "볼린저"]];
  return ma.map(([k, l]) => cb(k, l)).join("") + '<span class="sep"></span>' + PANES.map(([k, l]) => cb(k, l)).join("");
}

function entry() { const w = S.watch.find((x) => x.symbol === D.sym); D.chart.setEntry(w ? w.entry_price : null); }

function head(r) {
  if (!r) return;
  const up = (r.chg_24h ?? 0) >= 0;
  $("dPx").textContent = fmtPrice(r.price); $("dPx").className = "dpx " + (up ? "up" : "down");
  document.title = `${fmtPrice(r.price)} ${base(r.symbol)} · Coin Radar`;
  const left = r.next_funding_ms ? Math.max(0, r.next_funding_ms - Date.now()) : null;
  const cd = left == null ? "-" : `${String(Math.floor(left / 3.6e6)).padStart(2, "0")}:${String(Math.floor(left % 3.6e6 / 6e4)).padStart(2, "0")}:${String(Math.floor(left % 6e4 / 1e3)).padStart(2, "0")}`;
  $("dStats").innerHTML =
    stat("24시간 변화", pct(r.chg_24h) + "%") + stat("1시간 / 5분", `${pct(r.chg_1h)}% / ${pct(r.chg_5m)}%`) +
    stat("24시간 거래대금", "$" + fmtUsd(r.turnover_24h)) +
    stat("미결제약정", `$${fmtUsd(r.oi_value)} (1시간 ${r.oi_chg_1h != null ? pct(r.oi_chg_1h) + "%" : "…"})`) +
    stat("펀딩비 / 다음 정산까지", `${r.funding != null ? (r.funding * 100).toFixed(4) + "%" : "-"} / ${cd}`) +
    (r.stale ? stat("상태", '<span class="down">데이터 지연 — 분석 불가</span>') : "");
}
const stat = (label, html) => `<div class="stat"><small>${label}</small><span>${html}</span></div>`;

const x = (v, f = 1, suf = "×") => v == null ? "…" : v.toFixed(f) + suf;
const num = (v) => v == null ? "없음" : fmtUsd(v);

function skeleton() {
  const tab = localStorage.getItem("cr.side") || "analysis", hid = (k) => (k === tab ? "" : "hidden");
  $("dSide").innerHTML = `<div class="stabs">${[["analysis", "기법 분석"], ["about", "코인 소개·일정"], ["live", "실시간·기록"]]
      .map(([k, l]) => `<button data-pane="${k}" class="${k === tab ? "on" : ""}">${l}</button>`).join("")}</div>
    <div class="spane" data-p="analysis" ${hid("analysis")}><div id="dAnalysis"><div class="empty">분석 중…</div></div></div>
    <div class="spane" data-p="about" ${hid("about")}>
      <div class="card" id="dAbout"><h4>코인 소개</h4><div class="empty">불러오는 중…</div></div>
      <div class="card" id="dSched"><h4>주요 일정</h4><div class="empty">불러오는 중…</div></div></div>
    <div class="spane" data-p="live" ${hid("live")}>
      <div class="card" id="dNow"></div><div class="card" id="dTrack"></div>
      <div class="card"><h4 id="dEvHead">이 종목 신호 기록</h4><div class="evlist" id="dEvents"><div class="empty">불러오는 중…</div></div></div>
      <div class="card"><details><summary id="dBaseHead">평소 수준 (기준선)</summary><div id="dBase"></div></details></div></div>`;
}

const TONE = { up: ["up", "▲"], down: ["down", "▼"], hot: ["r2", "●"], cold: ["accent", "●"], neutral: ["dim", "■"], na: ["dim", "?"] };
async function loadAnalysis() {
  const sym = D.sym; if (!sym || document.hidden) return;
  try {
    const a = await api(`/api/symbol/${sym}/analysis`);
    if (D.sym !== sym || !$("dAnalysis")) return;
    if (a.error) { $("dAnalysis").innerHTML = `<div class="card"><div class="empty">${esc(a.error)}</div></div>`; return; }
    const open = new Set([...$("dAnalysis").querySelectorAll("details[open]")].map((d) => d.dataset.k));
    const first = !$("dAnalysis").querySelector("details");
    $("dAnalysis").innerHTML = `<div class="card"><h4>한눈에 (확정 1시간봉 ${kstShort(a.as_of_ms)} 마감 기준 · ${a.bars}봉${a.gaps ? ` · 빠진 봉 ${a.gaps}` : ""})</h4>
        ${a.sections.map((s) => `<div class="sumrow"><span class="${TONE[s.tone][0]}">${TONE[s.tone][1]}</span><span>${esc(s.title.replace(/ \(.*/, ""))}</span><b>${esc(s.state)}</b></div>`).join("")}
        <p class="dim" style="margin:8px 0 0">▲▼는 그 기법이 통념상 읽히는 방향입니다. ${esc(a.caveat)}</p></div>` +
      a.sections.map((s) => `<details class="card tech" data-k="${s.key}" ${first || open.has(s.key) ? "open" : ""}>
        <summary><span class="${TONE[s.tone][0]}">${TONE[s.tone][1]}</span> ${esc(s.title)} <b>${esc(s.state)}</b></summary>
        <ul>${s.facts.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
        ${s.reading ? `<p class="reading">${esc(s.reading)}</p>` : ""}</details>`).join("");
  } catch (e) { if (D.sym === sym && $("dAnalysis")) $("dAnalysis").innerHTML = `<div class="card"><div class="empty">분석을 불러오지 못했습니다: ${esc(e.message)}</div></div>`; }
}

function about() {
  const c = D.coin; if (!c) return;
  const src = c.source_url ? `<a href="${esc(c.source_url)}" target="_blank" rel="noopener noreferrer">${esc(c.source)} ↗</a>` : "";
  if (!c.found) {
    $("dAbout").innerHTML = `<h4>코인 소개</h4><div class="empty">${esc(c.error || `${c.base} — 공개 자료에서 찾지 못했습니다`)}</div>`;
  } else {
    const long = (c.description || "").length > 260;
    $("dAbout").innerHTML = `<h4>코인 소개 · ${esc(c.name)}${c.rank ? ` · 시가총액 ${c.rank}위` : ""}</h4>
      <div class="cats">${c.categories.slice(0, 6).map((k) => `<span>${esc(k)}</span>`).join("")}</div>
      ${c.description ? `<div class="about" id="dDesc">${esc(c.description)}</div>${long ? '<button class="linkbtn" id="dDescMore">더 보기</button>' : ""}`
        : '<div class="dim">설명 없음</div>'}
      <p class="dim" style="margin:8px 0 0">${c.description_lang === "en" ? "설명은 출처의 영어 원문입니다. " : ""}출처 ${src}
        ${c.homepage ? ` · <a href="${esc(c.homepage)}" target="_blank" rel="noopener noreferrer">공식 홈페이지 ↗</a>` : ""}
        ${c.same_ticker > 1 ? `<br>같은 티커를 쓰는 코인이 ${c.same_ticker}개라 시가총액이 가장 큰 것을 골랐습니다. 이름이 다르면 출처에서 확인하세요.` : ""}
        ${c.error ? `<br><span class="r1">${esc(c.error)}</span>` : ""}</p>`;
  }
  sched();
}

function sched() {
  const c = D.coin; if (!c) return;
  const r = S.rows.get(D.sym) || {}, sp = c.supply || {}, items = [];
  if (r.next_funding_ms) items.push(`<div class="sched"><b>다음 펀딩 정산</b> ${kstShort(r.next_funding_ms)} · 현재 펀딩비 ${r.funding != null ? (r.funding * 100).toFixed(4) + "%" : "없음"}</div>`);
  for (const e of c.calendar || []) items.push(`<div class="sched"><b>${esc(kstShort(e.start_ms).slice(0, e.all_day ? 7 : undefined))}</b> ${esc(e.title)}${e.sure ? "" : ' <span class="r1">날짜 확인 필요</span>'}
      <div class="dim">${esc(e.note)}${e.url ? ` <a href="${esc(e.url)}" target="_blank" rel="noopener noreferrer">출처</a>` : ""}</div></div>`);
  let unlock = `<div class="sched"><b>유통 물량</b> `;
  if (c.found && sp.locked_pct != null) unlock += `아직 유통되지 않은 물량 <b class="${sp.locked_pct >= 50 ? "r2" : sp.locked_pct >= 20 ? "r1" : ""}">${sp.locked_pct}%</b>
      <div class="bar" title="유통 ${num(sp.circulating)} / 최대 ${num(sp.max ?? sp.total)}"><i style="width:${100 - sp.locked_pct}%"></i></div>
      <span class="dim">유통 ${num(sp.circulating)} · 총 발행 ${num(sp.total)} · 최대 ${num(sp.max)}${c.fdv_usd && c.market_cap_usd ? ` · 시가총액 $${fmtUsd(c.market_cap_usd)} / 완전희석 $${fmtUsd(c.fdv_usd)}` : ""}</span>`;
  else unlock += `<span class="dim">유통량 자료 없음</span>`;
  unlock += "</div>";
  items.push(unlock);
  if (c.notice) items.push(`<div class="sched"><b>출처 공지</b> ${esc(c.notice)}</div>`);
  for (const a of c.announcements) items.push(`<div class="sched"><span class="tag" style="margin:0 4px 0 0">${esc(a.type)}</span>
      <a href="${esc(a.url)}" target="_blank" rel="noopener noreferrer">${esc(a.title)}</a>
      <div class="dim">${a.start_ms ? kstShort(a.start_ms) + (a.end_ms && a.end_ms !== a.start_ms ? " ~ " + kstShort(a.end_ms) : "") : "게시 " + kstShort(a.publish_ms)}</div></div>`);
  if (!c.announcements.length) items.push(`<div class="sched dim">${esc(c.announcements_error || `Bybit 최근 공지 ${c.announcements_checked}건에 이 코인 관련 공지 없음`)}</div>`);
  $("dSched").innerHTML = `<h4>주요 일정</h4>${items.join("")}`;
}

function side() {
  if (!$("dNow")) return;
  const sym = D.sym, r = S.rows.get(sym) || {}, w = S.watch.find((v) => v.symbol === sym), d = D.info, b = d?.baseline || {};
  const hit = (r.triggered || []).map((k) => `<span class="tag">${S.labels[k] || k}</span>`).join("") || '<span class="dim">없음</span>';
  $("dNow").innerHTML = `<h4>지금 (실시간 · ${kst(Date.now())})</h4><div class="kv">
      <span>거래대금 배수 1시간 / 5분</span><span>${x(r.rvol_1h)} / ${x(r.rvol_5m)}</span>
      <span>최근 24시간 대비</span><span>${x(r.rvol_1h_recent)} / ${x(r.rvol_5m_recent)}</span>
      <span>5분 청산</span><span>$${fmtUsd(r.liq_5m)}</span>
      <span>준비 중 지표</span><span>${(r.warming || []).join(", ") || "없음"}</span></div>
      <div style="margin-top:8px">넘은 기준 ${hit}</div>
      <p class="dim" style="margin:8px 0 0">배수 = 관측값 ÷ 평소 수준. 확률·매매 권유가 아닙니다.</p>`;
  const key = w ? `w${w.pnl_pct}|${w.on.join()}|${w.peak}|${w.cond}|${(w.focus || []).join()}` : `add${S.conditions.length}`;
  if (D.trackKey !== key) {
    D.trackKey = key;
    const short = (c) => c.label.replace("추적: ", ""), cn = (id) => S.conditions.find((c) => c.id === id)?.name || id;
    const co = w?.conditions.find((c) => c.key === "watch_cond_off");
    $("dTrack").innerHTML = w ? `<h4>추적 중 · 매수가 ${fmtPrice(w.entry_price)} (${kstShort(w.entry_ms)})</h4>
      <div class="kv"><span>손익</span><span>${pct(w.pnl_pct)}%</span>
      <span>진입 후 최고가 대비</span><span>${pct(w.from_peak_pct)}% (최고 ${fmtPrice(w.peak)})</span>
      <span>찾은 조건</span><span>${w.cond ? `${esc(cn(w.cond))} · ${co?.on === null ? "판단 불가" : co?.on ? '<span class="down">벗어남</span>' : '<span class="up">지금도 해당</span>'}` : "없음"}</span>
      <span>알림 중인 중점 항목</span><span class="${w.alerts.length ? "down" : ""}">${w.alerts.length}개 (켜진 항목 ${w.on.length} / ${w.conditions.length})</span></div>
      ${w.conditions.filter((c) => c.on).map((c) => `<div class="cond on ${c.tone}"><span>●</span><span>${c.focus ? "🔔 " : ""}${short(c)}</span><span class="d">${esc(c.detail)}</span></div>`).join("")}
      <p class="dim" style="margin:6px 0 0">중점 항목 고르기·기준값·조건 대조 내역은 <a href="#/trades">추적관리</a>에서 봅니다.</p>`
      : `<h4>추적관리에 추가</h4><div class="addrow">
      <input id="dAddPx" inputmode="decimal" placeholder="매수가" value="${r.price != null ? fmtPrice(r.price) : ""}">
      <select id="dAddCond" title="이 종목을 찾은 조건"><option value="">찾은 조건 없음</option>${S.conditions.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("")}</select>
      <button id="dAdd" class="primary">추적 시작</button></div>
      <p class="dim" style="margin:6px 0 0">매수가를 기준으로 손실·매수세 감소·과열·반등·거래량·이슈를 지켜봅니다. 찾은 조건을 고르면 그 조건에서 벗어날 때도 알립니다. 주문은 하지 않습니다.</p>`;
  }
  if (d && D.evKey !== d.events.length) {
    D.evKey = d.events.length;
    $("dEvHead").textContent = `이 종목 신호 기록 (${d.events.length}건)`;
    $("dEvents").innerHTML = d.events.length ? d.events.slice(0, 30).map((e) => evHtml(e, false, false)).join("") : '<div class="empty">없음</div>';
    const hour = new Date().getUTCHours();
    $("dBaseHead").textContent = `평소 수준 (기준선 ${kstFull(b.as_of)})`;
    $("dBase").innerHTML = `<div class="kv" style="margin-top:8px">
      <span>이 시간대 평소 1시간 거래대금</span><span>$${fmtUsd(b.turnover_by_hour?.[hour] ?? b.turnover_all)}</span>
      <span>14일 중앙값</span><span>$${fmtUsd(b.turnover_all)}</span>
      <span>최근 24시간 중앙값</span><span>$${fmtUsd(b.turnover_recent)}</span>
      <span>펀딩비 90일 하위 1% / 상위 1%</span><span>${b.funding_low != null ? (b.funding_low * 100).toFixed(4) : "-"}% / ${b.funding_high != null ? (b.funding_high * 100).toFixed(4) : "-"}%</span>
      </div><p class="dim" style="margin:8px 0 0">${esc(d.data_kind)}</p>`;
  }
}
