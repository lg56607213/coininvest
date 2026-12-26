// 레이더: 전 종목 실시간 표 + 신호 타임라인. 기본은 "주목 상위"와 핵심 열만 보여 준다.
import { $, base, fmtPrice, fmtUsd, pct, kst } from "./util.js";
import { S, on, evHtml, openSymbol } from "./state.js";

const ALL = [["symbol", "종목"], ["price", "가격"], ["chg_24h", "24시간%"], ["chg_1h", "1시간%"], ["chg_5m", "5분%"],
  ["climb_pct", "30분 상승(5분봉)"], ["run3_pct", "15분 흐름(3분봉)"],
  ["rvol_1h", "거래대금 배수(1시간)"], ["rvol_5m", "배수(5분)"], ["oi_chg_1h", "미결제약정 1시간%"], ["funding", "펀딩비"],
  ["liq_5m", "5분 청산"], ["turnover_24h", "24시간 거래대금"], ["score", "점수"], ["triggered", "넘은 기준"]];
const SIMPLE = new Set(["symbol", "price", "chg_24h", "chg_1h", "rvol_1h", "oi_chg_1h", "triggered"]);
const RULE_OF = { chg_5m: "price_5m", chg_1h: "price_1h", rvol_1h: "rvol_1h", rvol_5m: "rvol_5m", oi_chg_1h: "oi_1h", funding: "funding", liq_5m: "liq_5m", climb_pct: "climb_5m" };
let FUND_MIN = Infinity;  // "숏펀비"·"롱펀비" 보기의 펀딩비 절댓값 하한(비율, 0.01 = 1%). 값은 서버 설정(rules.funding_view_min_pct)에서 받는다
let VOL_MIN = Infinity;  // "거래대금 급증" 보기의 24시간 거래대금 하한(USDT). 값은 서버 설정(rules.vol_view_min_turnover_24h_usdt)에서 받는다
// 보기 묶음: [이름, 정렬 열, 내림차순, 절댓값 정렬, 상위 N(0=전부), 거르기]
const VIEWS = {
  top: ["주목 상위 30", "score", true, false, 30, null],
  hit: ["기준 넘음", "score", true, false, 0, (r) => r.triggered.length > 0],
  climb: ["꾸준한 상승(5분봉)", "climb_pct", true, false, 0, (r) => r.triggered.includes("climb_5m")],
  runup: ["연속 상승·거래 증가(3분봉)", "run3_pct", true, false, 0, (r) => r.triggered.includes("run3_up")],
  rundown: ["연속 하락·거래 증가(3분봉)", "run3_pct", false, false, 0, (r) => r.triggered.includes("run3_down")],
  up: ["상승률", "chg_24h", true, false, 30, (r) => r.chg_24h != null],
  down: ["하락률", "chg_24h", false, false, 30, (r) => r.chg_24h != null],
  vol: ["거래대금 급증", "rvol_1h", true, false, 30, (r) => r.rvol_1h != null && r.turnover_24h >= VOL_MIN],
  oi: ["미결제약정 증가", "oi_chg_1h", true, false, 30, (r) => r.oi_chg_1h != null],
  fshort: ["숏펀비", "funding", false, false, 0, (r) => r.funding != null && r.funding <= -FUND_MIN],
  flong: ["롱펀비", "funding", true, false, 0, (r) => r.funding != null && r.funding >= FUND_MIN],
  all: ["전체", "score", true, false, 0, null],
};
// 펀딩비 보기: 거래가 적은 종목도 빼지 않는다(24시간 거래대금 열을 함께 보인다). 버튼에 지금 몇 종목인지 적는다
const FUND = { fshort: "숏이 롱에게 내는 펀딩비(음수)", flong: "롱이 숏에게 내는 펀딩비(양수)" };
const R = { view: localStorage.getItem("cr.view") || "top", sort: null, desc: true, abs: false, dirty: true,
  full: localStorage.getItem("cr.cols") === "1", tl: localStorage.getItem("cr.tl") !== "0" };
if (!VIEWS[R.view]) R.view = "top";

function cols() { const c = pickCols(); if (!FUND[R.view]) return c;
  const f = c.filter(([k]) => k === "funding"), rest = c.filter(([k]) => k !== "funding"); return [rest[0], ...f, ...rest.slice(1)]; }   // 휴대폰에서도 바로 보이게 종목 옆에 둔다
function pickCols() { return R.full ? ALL : ALL.filter(([k]) => SIMPLE.has(k) || (k === "climb_pct" && R.view === "climb") || (k === "run3_pct" && (R.view === "runup" || R.view === "rundown")) || (FUND[R.view] && (k === "funding" || k === "turnover_24h"))); }
function ratioCls(r) { return r == null ? "" : r >= 1.5 ? "r2" : r >= 1 ? "r1" : ""; }
function cell(r, key) {
  const c = ratioCls(r.ratios ? r.ratios[RULE_OF[key]] : null);
  switch (key) {
    case "symbol": return `<span class="sym">${base(r.symbol)}</span>`;
    case "price": return fmtPrice(r.price);
    case "chg_5m": case "chg_1h": case "chg_24h": case "oi_chg_1h":
      return r[key] == null ? '<span class="dim">…</span>' : `<span class="${c}">${pct(r[key])}</span>`;
    case "climb_pct": return r.climb_pct == null ? '<span class="dim">…</span>'
      : `<span class="${c}" title="거래대금 최근 24시간 평소의 ${r.climb_vol != null ? r.climb_vol.toFixed(1) + "배" : "-"}">${pct(r.climb_pct)} · 양봉 ${r.climb_up}/${r.climb_bars}</span>`;
    case "run3_pct": { if (r.run3_pct == null) return '<span class="dim">…</span>';
      const rc = ratioCls(Math.max(r.ratios?.run3_up ?? 0, r.ratios?.run3_down ?? 0));
      return `<span class="${rc}" title="3분봉 ${r.run3_bars}개 · 거래대금 직전 ${r.run3_bars * 3}분의 ${r.run3_vol.toFixed(1)}배">${pct(r.run3_pct)} · 양봉 ${r.run3_up}·음봉 ${r.run3_down} · 거래 ${r.run3_vol.toFixed(1)}×</span>`; }
    case "rvol_1h": case "rvol_5m": { const rec = r[key + "_recent"];
      return r[key] == null ? '<span class="dim">…</span>' : `<span class="${c}" title="최근 24시간 대비 ${rec != null ? rec.toFixed(1) + "×" : "-"}">${r[key].toFixed(1)}×</span>`; }
    case "funding": { if (r.funding == null) return "-";
      const v = `<span class="${c}">${(r.funding * 100).toFixed(4)}%</span>`; if (!FUND[R.view]) return v;
      const left = r.next_funding_ms ? Math.max(0, Math.ceil((r.next_funding_ms - Date.now()) / 60000)) : null;
      const when = [r.funding_min ? `${r.funding_min / 60}시간마다` : "", left == null ? "" : left >= 60 ? `${Math.floor(left / 60)}시간 ${left % 60}분 뒤 정산` : `${left}분 뒤 정산`].filter(Boolean).join(" · ");
      return `${v}${when ? ` <span class="dim">${when}</span>` : ""}`; }
    case "liq_5m": return r.liq_5m ? `<span class="${c}">${fmtUsd(r.liq_5m)}</span>` : '<span class="dim">0</span>';
    case "turnover_24h": return fmtUsd(r.turnover_24h);
    case "score": return r.score.toFixed(1);
    case "triggered": { let t = r.triggered.map((k) => `<span class="tag">${S.labels[k] || k}</span>`).join("");
      if (r.moved) t += '<span class="tag moved">이미 움직임</span>';
      if (r.stale) t += '<span class="tag stale">지연·분석 불가</span>';
      return t; }
  }
  return "";
}
function setView(v) { const [, sort, desc, abs] = VIEWS[v]; Object.assign(R, { view: v, sort, desc, abs, dirty: true });
  localStorage.setItem("cr.view", v); renderChips(); renderHead(); render(); }
function renderChips() { $("views").innerHTML = Object.entries(VIEWS).map(([k, v]) => `<button data-v="${k}" class="${k === R.view ? "on" : ""}"${FUND[k] ? ` title="${FUND[k]}"` : ""}>${v[0]}${FUND[k] ? fundCount(k) : ""}</button>`).join(""); }
function fundCount(k) { return Number.isFinite(FUND_MIN) ? ` ${+(FUND_MIN * 100).toFixed(2)}%↑ <b>${[...S.rows.values()].filter((r) => !r.stale && VIEWS[k][5](r)).length}</b>` : ""; }
function renderFundChips() { for (const k in FUND) { const b = $("views").querySelector(`[data-v="${k}"]`), h = VIEWS[k][0] + fundCount(k); if (b && b.innerHTML !== h) b.innerHTML = h; } }
function renderHead() { $("thead").innerHTML = cols().map(([k, l]) =>
  `<th data-k="${k}" class="${R.sort === k ? "sorted" : ""}">${l}${R.sort === k ? (R.desc ? " ▼" : " ▲") : ""}</th>`).join(""); }
function sortVal(r, k) { if (k === "symbol") return r.symbol; const v = r[k]; if (v == null) return -Infinity; return R.abs ? Math.abs(v) : v; }

function render() {
  if (!R.dirty || !$("view-radar").classList.contains("on")) return; R.dirty = false; renderFundChips();
  const q = $("q").value.trim().toUpperCase(), [, , , , top, pred] = VIEWS[R.view];
  let rows = [...S.rows.values()].filter((r) => (!q || r.symbol.includes(q)) && (q || (!r.stale && (r.eligible || FUND[R.view]))) && (!pred || q || pred(r)));
  const k = R.sort, d = R.desc ? -1 : 1;
  rows.sort((a, b) => { const x = sortVal(a, k), y = sortVal(b, k); return x < y ? -d : x > y ? d : 0; });
  const total = rows.length; if (top && !q) rows = rows.slice(0, top);
  $("count").textContent = `${rows.length}${total > rows.length ? ` / ${total}` : ""}종목 · 감시 ${S.rows.size}`;
  const n = cols().length;
  if (!rows.length) { $("tbody").innerHTML = `<tr><td class="empty" colspan="${n}">${S.rows.size ? "지금은 해당하는 종목이 없습니다" : "데이터를 받는 중…"}</td></tr>`; return; }
  $("tbody").innerHTML = rows.map((r) => `<tr data-s="${r.symbol}" class="${r.stale ? "stale" : ""}">` +
    cols().map(([key]) => `<td>${cell(r, key)}</td>`).join("") + "</tr>").join("");
}
function renderTimeline(newOnes = []) {
  $("timelineBox").hidden = !R.tl; $("tlToggle").textContent = R.tl ? "신호 숨기기" : `신호 보기 (${S.events.length})`;
  if (!R.tl) return;
  const ids = new Set(newOnes.map((e) => e.id));
  $("timeline").innerHTML = S.events.length ? S.events.slice(0, 200).map((e) => evHtml(e, ids.has(e.id))).join("") : '<div class="empty">아직 신호가 없습니다</div>';
  $("evcount").textContent = `${S.events.length}건`;
}

export function init() {
  const [, sort, desc, abs] = VIEWS[R.view]; Object.assign(R, { sort, desc, abs });
  renderChips(); renderHead(); $("colToggle").checked = R.full;
  $("views").addEventListener("click", (e) => { const v = e.target.closest("button")?.dataset.v; if (v) setView(v); });
  $("thead").addEventListener("click", (e) => { const k = e.target.closest("th")?.dataset.k; if (!k || k === "triggered") return;
    if (R.sort === k) R.desc = !R.desc; else { R.sort = k; R.desc = k !== "symbol"; R.abs = false; }
    renderHead(); R.dirty = true; render(); });
  $("tbody").addEventListener("click", (e) => { const s = e.target.closest("tr")?.dataset.s; if (s) openSymbol(s); });
  $("q").addEventListener("input", () => { R.dirty = true; render(); });
  $("colToggle").addEventListener("change", (e) => { R.full = e.target.checked; localStorage.setItem("cr.cols", R.full ? "1" : "0"); renderHead(); R.dirty = true; render(); });
  $("tlToggle").addEventListener("click", () => { R.tl = !R.tl; localStorage.setItem("cr.tl", R.tl ? "1" : "0");
    $("timelineBox").classList.toggle("show", R.tl); renderTimeline(); });
  $("timeline").addEventListener("click", (e) => { const s = e.target.closest(".ev")?.dataset.s; if (s) openSymbol(s); });
  on("snapshot", (d) => { if (d?.rules?.vol_view_min_turnover_24h_usdt != null) VOL_MIN = d.rules.vol_view_min_turnover_24h_usdt;
    if (d?.rules?.funding_view_min_pct != null) FUND_MIN = d.rules.funding_view_min_pct / 100; R.dirty = true; render(); renderTimeline(); });
  on("rows", () => { R.dirty = true; });
  on("signals", (evs) => renderTimeline(evs));
  setInterval(render, 1000);
}
export function show() { R.dirty = true; render(); renderTimeline(); }
