// AI투자조언: 코인·방향(롱/숏)·진입가를 넣으면 AI가 전체 분석을 해서 10점 만점 점수, 손절가·익절가, 먼저 정리할 신호를 준다.
//  - 점수·확률은 AI의 추정이다(과거 실측이 아님). 화면에 항상 그렇게 적는다. 손절가·익절가까지의 거리와 손익비는 서버가 계산한다.
//  - 열려 있는 포지션은 서버가 계속 감시한다: 손절가·익절가 도달, 거래가 늘며 꺾이는 조짐 → 알림 + 조언 다시 받기.
//  - 이 화면은 주문을 하지 않는다. 답은 글자 그대로 보여 준다(HTML로 해석하지 않음).
import { $, api, base, esc, fmtPrice, kstShort, postJSON, sign } from "./util.js";
import { S, on, openSymbol } from "./state.js";
import { attach } from "./picker.js";
import * as advisor from "./advisor.js";

const A = { data: null, side: "long", held: null, err: "", msg: "", timer: null, runs: {}, picker: null };
const SIDE = { long: "롱", short: "숏" };
const KIND = { new: "등록 때", manual: "직접 요청", auto: "감시가 다시 받음" };
const OUT = { tp1: "1차 익절가에 먼저 닿음", sl: "손절가에 먼저 닿음", replaced: "결과 전에 새 조언으로 바뀜", ungraded: "대조 불가(제시한 선이 이미 지나 있었음)" };
const scoreTone = (v) => v >= 7 ? "up" : v <= 4 ? "down" : "r1";
const actTone = (a) => a === "유지" || a === "진입 가능" ? "ok" : a === "진입 보류" ? "warn" : "bad";
const pctTxt = (v) => v == null ? "-" : `<span class="${v > 0 ? "up" : v < 0 ? "down" : ""}">${sign(v)}%</span>`;

function form() {
  const st = A.data?.status, sym = $("aSym").dataset.sym, r = sym && S.rows.get(sym);
  $("aNotice").textContent = st ? st.notice + (st.key_hint ? ` (키 ${st.key_hint} · ${st.model})` : "") : "";
  const pay = st?.pay, price = pay?.prices?.advice ?? 0, short = !!pay && pay.credit_won < price;
  $("aPay").hidden = !pay;
  if (pay) $("aPay").innerHTML = `AI투자조언은 <b>1회 ${price.toLocaleString("ko-KR")}원</b>이 충전금에서 부과됩니다. 지금 충전금 <b>${pay.credit_won.toLocaleString("ko-KR")}원</b>`
    + (short ? ` — <b class="down">충전금이 있어야 진행됩니다.</b> <a class="btnlink" href="${pay.subscribe}">충전하기</a>` : "") + " (답을 받지 못하면 돌려 드립니다)";
  $("aKey").hidden = !st || !st.enabled || st.ready || st.key_form === false;
  for (const b of document.querySelectorAll("#aSide button")) b.classList.toggle("on", b.dataset.side === A.side);
  for (const b of document.querySelectorAll("#aHeld button")) b.classList.toggle("on", A.held != null && (b.dataset.held === "1") === A.held);
  $("aNow").textContent = r ? `지금 가격 ${fmtPrice(r.price)} 넣기` : "지금 가격 넣기";
  $("aNow").disabled = !r;
  $("aGo").disabled = !st?.ready || short;
  $("aGo").textContent = pay ? `분석 받기 (${price.toLocaleString("ko-KR")}원)` : "분석 받기";
  $("aMsg").textContent = A.err || A.msg || (st && !st.enabled ? "AI투자조언이 설정에서 꺼져 있습니다." : "");
  $("aMsg").className = A.err ? "wopNote" : "dim";
  $("aMsg").hidden = !$("aMsg").textContent;
}

function record() {
  const r = A.data?.record, st = A.data?.status;
  if (!r) { $("aRecord").innerHTML = ""; return; }
  const body = r.decided
    ? `결과가 난 조언 ${r.decided}건 중 <b>1차 익절가에 먼저 닿은 것 ${r.tp1}건(${r.tp1_pct}%)</b> · 손절가에 먼저 닿은 것 ${r.sl}건` +
      (r.avg_est_pct != null ? ` · 그 조언들에서 AI가 추정한 확률 평균 ${r.avg_est_pct}%` : "")
    : "아직 결과가 난 조언이 없습니다. 조언의 익절가·손절가 중 어느 쪽에 먼저 닿는지 여기에 쌓입니다.";
  $("aRecord").innerHTML = `<h4>조언 사후 대조 (실측)</h4><div>${body}</div>
    ${leadRecord(r.lead)}
    <div class="dim" style="margin-top:4px">진행 중 ${r.open}건 · 결과 전에 새 조언으로 바뀐 것 ${r.replaced}건${r.ungraded ? ` · 대조 불가 ${r.ungraded}건` : ""}${
      st ? ` · 자동 재분석 최근 24시간 ${st.auto_used_24h}/${st.auto_daily_max}건(같은 포지션 ${st.auto_cooldown_min}분 간격)` : ""}</div>`;
}

// 선행 흐름별 실제 결과(실측). 조언 때의 3분봉 흐름이 포지션 방향과 같았는지에 따라 나눠 센다
function leadRecord(l) {
  const names = { with: "선행 흐름이 포지션 방향과 같았던 조언", against: "반대였던 조언", none: "뚜렷하지 않았던 조언" };
  const parts = Object.keys(names).map((k) => { const v = l?.[k], n = v ? v.tp1 + v.sl : 0;
    return n ? `${names[k]} ${n}건 중 익절 먼저 <b>${v.tp1}건</b>·손절 먼저 ${v.sl}건` : ""; }).filter(Boolean);
  return `<div style="margin-top:4px"><span class="dim">선행 관측별 결과(실측):</span> ${parts.length ? parts.join(" / ")
    : "아직 없습니다. 조언마다 그때의 선행 관측을 함께 저장하고, 결과가 나면 여기에 쌓여 다음 조언에 반영됩니다."}</div>`;
}

function level(name, lv, reason, cls) {
  if (!lv) return `<div class="alv"><span class="dim">${name}</span><b>-</b></div>`;
  return `<div class="alv ${cls}"><span class="dim">${name}</span><b class="mono">${fmtPrice(lv.price)}</b>
    <span class="mono">진입가 대비 ${pctTxt(lv.from_entry_pct)}${lv.from_now_pct != null ? ` · 지금에서 ${sign(lv.from_now_pct)}%` : ""}</span>
    ${lv.passed ? '<span class="r2">지금 가격이 이미 이 선을 지났습니다</span>' : ""}<p>${esc(reason || "")}</p></div>`;
}

function planHtml(p) {
  const d = p.plan, lv = p.levels;
  const mark = { "해당": '<span class="r2">● 해당</span>', "해당 아님": '<span class="dim">○ 해당 아님</span>', "판단 불가": '<span class="dim">? 판단 불가</span>' };
  const li = (xs) => (xs || []).map((x) => `<li>${esc(x)}</li>`).join("") || '<li class="dim">없음</li>';
  return `<div class="ascore"><div class="anum ${scoreTone(d.score)}"><b>${d.score.toFixed(1)}</b><span>/ 10</span></div>
      <div class="ahead"><div><span class="pill ${actTone(d.action)}">${esc(d.action)}</span> <span class="dim">포지션 평가: ${esc(d.stance)}</span></div>
        <div class="atitle">${esc(d.headline)}</div><div>${esc(d.action_reason)}</div></div></div>
    ${p.held ? "" : '<p class="dim" style="margin:8px 0 0">아직 진입 전입니다. 아래 손절가·익절가는 <b>들어간다면</b> 쓸 계획입니다.</p>'}
    ${lv.entry ? `<div class="aswing"><span class="dim">${p.held ? "더 들어가거나 다시 들어간다면 볼 가격" : "미리 걸어 둘 진입가"}(AI 추정)</span>
      <b class="mono">${fmtPrice(lv.entry.price)}</b>${lv.entry.from_now_pct != null ? ` <span class="mono dim">지금에서 ${sign(lv.entry.from_now_pct)}%</span>` : ""}${lv.entry.far ? ' <span class="r2">지금 가격에서 멀어 닿지 않을 수 있습니다</span>' : ""}
      <div>${esc(d.entry_suggest?.reason || "")}</div></div>` : ""}
    ${lv.reverse ? `<div class="aswing warn"><span class="dim">반대 방향 제안 · ${lv.reverse.side === "short" ? "숏" : "롱"} 진입가(AI 추정)</span>
      <b class="mono">${fmtPrice(lv.reverse.price)}</b>${lv.reverse.from_now_pct != null ? ` <span class="mono dim">지금에서 ${sign(lv.reverse.from_now_pct)}%</span>` : ""}
      <div>${esc(d.reverse_suggest?.reason || "")}</div></div>` : ""}
    <div class="alevels">${level(p.held ? "손절가" : "진입한다면 손절가", lv.sl, d.stop_loss?.reason, "sl")}${level(p.held ? "1차 익절가" : "진입한다면 1차 익절가", lv.tp1, d.take_profit_1?.reason, "tp")}${
      level("2차 익절가", lv.tp2, d.take_profit_2?.reason, "tp")}
      <div class="alv"><span class="dim">AI 추정 확률</span><b>${d.win_prob_pct}%</b>
        <span>손절가보다 1차 익절가에 먼저 닿을 가능성${lv.rr != null ? ` · 지금 기준 손익비 ${lv.rr}` : ""}</span>
        <p>${esc(d.prob_basis)}</p>${p.lead?.baseline ? `<p><span class="dim">실측 기준선</span> ${esc(p.lead.baseline.text)}</p>` : ""}<p class="dim">AI의 추정이며 과거 실측으로 검증된 값이 아닙니다.</p></div></div>
    ${p.swing ? `<div class="aswing ${p.swing.state === "turn" ? "warn" : ""}"><span class="dim">되밀림 관측(5분봉, 실측)</span> ${esc(p.swing.text)}</div>` : ""}
    ${p.lead ? `<div class="aswing ${p.lead.align === "against" ? "warn" : ""}"><span class="dim">선행 관측(조언 때 · 3분봉·5분봉, 실측)</span>
      <ul class="alead">${p.lead.lines.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>` : ""}
    ${p.lead?.extra ? `<div class="aswing"><span class="dim">추가 관측(조언 때 · 실제 체결·미결제약정·비트코인·매물대·과거 실측)</span>
      <ul class="alead">${p.lead.extra.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>` : ""}
    <h5>${p.held ? "먼저 정리를 생각할 신호" : "진입을 미루거나 접을 신호"}</h5>
    <div class="aexit">${(d.early_exit || []).map((e) => `<div>${mark[e.now] || esc(e.now)}<b>${esc(e.signal)}</b><span>${esc(e.detail)}</span></div>`).join("")
      || '<div class="dim">없음</div>'}</div>
    <div class="acols"><div><h5>유리한 근거</h5><ul>${li(d.supports)}</ul></div><div><h5>불리한 근거·위험</h5><ul>${li(d.risks)}</ul></div></div>
    <h5>전체 분석</h5><div class="wopText atext">${esc(d.analysis)}</div>
    ${d.unknowns ? `<p class="dim" style="margin:6px 0 0">이 자료로 알 수 없는 것: ${esc(Array.isArray(d.unknowns) ? d.unknowns.join(", ") : d.unknowns)}</p>` : ""}
    ${p.plan_note ? `<div class="wopNote">${esc(p.plan_note)}</div>` : ""}
    <div class="dim wopFoot">${kstShort(p.plan_ms)} 조언(${KIND[p.plan_kind] || p.plan_kind}) · 그때 가격 ${fmtPrice(p.plan_price)} · ${esc(p.plan_model || "")}${
      p.outcome ? ` · <b class="${p.outcome === "tp1" ? "up" : p.outcome === "sl" ? "down" : ""}">이 조언 뒤 ${OUT[p.outcome] || p.outcome} (${kstShort(p.outcome_ms)})</b>` : ""}
      · 지금까지 조언 ${p.runs}회</div>`;
}

function runsHtml(id) {
  const rs = A.runs[id]; if (!rs) return "";
  return `<div class="aruns"><h5>이 포지션의 조언 기록</h5>${rs.map((r) => `<div><span class="dim">${kstShort(r.ts)} · ${KIND[r.kind] || r.kind}</span>${
    r.plan ? `<b class="${scoreTone(r.plan.score)}">${r.plan.score.toFixed(1)}점</b><span>${esc(r.plan.action)}</span>
      <span class="mono dim">손절 ${fmtPrice(r.plan.stop_loss.price)} · 익절 ${fmtPrice(r.plan.take_profit_1.price)} · 추정 ${r.plan.win_prob_pct}%</span>
      <span>${r.outcome ? OUT[r.outcome] || r.outcome : "진행 중"}</span>` : `<span class="down">실패: ${esc(r.error || "")}</span>`}</div>`).join("") || '<div class="dim">없음</div>'}</div>`;
}

function cards() {
  const box = $("aCards"), ps = A.data?.positions;
  if (!ps) { box.innerHTML = '<div class="empty">불러오는 중…</div>'; return; }
  const h = ps.map((p) => `<div class="card acard" data-id="${p.id}">
      <div class="acHead"><b class="asym">${esc(base(p.symbol))}</b><span class="pill ${p.side === "long" ? "ok" : "bad"}">${SIDE[p.side]}</span>
        <span class="dim">${p.held ? "보유 중" : "진입 전(검토)"}</span>
        <span class="mono">진입가 ${fmtPrice(p.entry_price)}</span><span class="mono" data-px="${p.id}"></span>
        <span class="wbtn"><button data-act="refresh" ${p.pending || !A.data.status.ready ? "disabled" : ""}>다시 분석${A.data.status.pay ? ` (${A.data.status.pay.prices.advice.toLocaleString("ko-KR")}원)` : ""}</button>
          <button data-act="held">${p.held ? "진입 전으로" : "보유 중으로"}</button><button data-act="entry">진입가 수정</button>
          <button data-act="runs">${A.runs[p.id] ? "기록 접기" : "조언 기록"}</button><button data-act="chart">차트</button>
          <button data-act="talk">논의</button><button data-act="close">닫기</button></span></div>
      ${p.note ? `<div class="dim">내 메모: ${esc(p.note)}</div>` : ""}
      ${p.pending ? `<div class="info apend">AI가 자료를 모아 분석하는 중입니다… 보통 1~3분 걸립니다. 화면을 닫아도 계속됩니다.</div>` : ""}
      ${p.error && !p.pending ? `<div class="wopNote">마지막 분석 실패(${kstShort(p.error_ms)}): ${esc(p.error)}</div>` : ""}
      ${p.plan ? planHtml(p) : p.pending ? "" : '<div class="dim">아직 조언이 없습니다. [다시 분석]을 누르세요.</div>'}
      ${runsHtml(p.id)}</div>`).join("") || '<div class="card"><div class="empty">분석할 포지션을 위에서 넣으세요.<br>코인을 고르고 롱·숏과 진입가를 넣으면 AI가 점수·손절가·익절가·먼저 정리할 신호를 정리해 줍니다.</div></div>';
  if (box.dataset.h !== h) { box.innerHTML = h; box.dataset.h = h; }
  prices();
}

// 실시간 가격·손익은 조언을 다시 받지 않고 화면에서 바로 갱신한다
function prices() {
  for (const p of A.data?.positions || []) {
    const el = document.querySelector(`[data-px="${p.id}"]`), r = S.rows.get(p.symbol); if (!el) continue;
    const px = r?.price ?? p.price, pnl = px == null ? null : (px / p.entry_price - 1) * 100 * (p.side === "long" ? 1 : -1);
    el.innerHTML = `지금 ${fmtPrice(px)} · 평가 손익 ${pctTxt(pnl == null ? null : Math.round(pnl * 100) / 100)}${r?.stale ? ' <span class="r1">(지연)</span>' : ""}`;
  }
}

async function load() {
  if (!$("view-advice").classList.contains("on") || document.hidden) return;
  try { A.data = await api("/api/advice"); A.err = ""; }
  catch (e) { A.err = `불러오지 못했습니다: ${e.message}`; }
  form(); record(); cards();
}

async function submit() {
  const sym = $("aSym").dataset.sym, px = parseFloat($("aPx").value.replace(/,/g, ""));
  A.msg = "";
  if (!sym) { A.err = "코인을 검색해서 목록에서 고르세요."; return form(); }
  if (!(px > 0)) { A.err = "진입가를 숫자로 넣으세요."; return form(); }
  if (A.held == null) { A.err = "[들어갈지 검토 중]인지 [이미 보유 중]인지 골라 주세요. 검토 중이면 들어가도 되는지와 타이밍을, 보유 중이면 유지·정리를 답합니다."; return form(); }
  try {
    const r = await postJSON("/api/advice", { symbol: sym, side: A.side, entry_price: px, held: A.held, note: $("aNote").value.trim() });
    A.err = r.queued ? "" : r.reason; A.msg = r.queued ? "등록했습니다. 분석이 끝나면 아래 카드에 나옵니다." : "";
    $("aPx").value = ""; $("aNote").value = ""; A.picker.clear(); A.held = null;
  } catch (e) { A.err = e.message; }
  load();
}

async function act(id, what) {
  const p = A.data.positions.find((x) => x.id === id); if (!p) return;
  try {
    if (what === "refresh") { const r = await postJSON(`/api/advice/${id}/refresh`, {}); A.err = r.queued ? "" : r.reason; }
    else if (what === "held") await api(`/api/advice/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ held: !p.held }) });
    else if (what === "entry") { const v = prompt(`${base(p.symbol)} ${SIDE[p.side]} 진입가`, p.entry_price); if (v == null) return;
      const n = parseFloat(v.replace(/,/g, "")); if (!(n > 0)) { A.err = "진입가를 숫자로 넣으세요."; return form(); }
      await api(`/api/advice/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ entry_price: n }) }); }
    else if (what === "runs") { if (A.runs[id]) delete A.runs[id]; else A.runs[id] = (await api(`/api/advice/${id}/runs`)).runs; return cards(); }
    else if (what === "chart") return openSymbol(p.symbol);
    else if (what === "talk") return advisor.open(p.symbol);
    else if (what === "close") { if (!confirm(`${base(p.symbol)} ${SIDE[p.side]} 포지션을 목록에서 닫을까요? 조언 기록은 남습니다.`)) return;
      await api(`/api/advice/${id}`, { method: "DELETE" }); delete A.runs[id]; }
  } catch (e) { A.err = e.message; }
  load();
}

export function init() {
  A.picker = attach($("aSym"), { keep: true, onPick: () => { A.err = ""; form(); } });
  $("aSide").addEventListener("click", (e) => { const s = e.target.dataset?.side; if (s) { A.side = s; form(); } });
  $("aHeld").addEventListener("click", (e) => { const h = e.target.dataset?.held; if (h != null) { A.held = h === "1"; form(); } });
  $("aNow").addEventListener("click", () => { const r = S.rows.get($("aSym").dataset.sym); if (r) $("aPx").value = r.price; });
  $("aForm").addEventListener("submit", (e) => { e.preventDefault(); submit(); });
  $("aKey").addEventListener("submit", async (e) => { e.preventDefault(); const v = $("aKeyIn").value.trim(); if (!v) return;
    try { await postJSON("/api/advisor/key", { key: v }); $("aKeyIn").value = ""; A.err = ""; } catch (err) { A.err = err.message; } load(); });
  $("aCards").addEventListener("click", (e) => { const b = e.target.closest("[data-act]"); if (b) act(+b.closest("[data-id]").dataset.id, b.dataset.act); });
  on("rows", () => { if ($("view-advice").classList.contains("on")) prices(); });
  on("advice", (m) => { for (const id of Object.keys(A.runs)) if (+id === m.id) delete A.runs[id]; load(); });
}
export function show() {
  form(); record(); cards(); load();
  clearInterval(A.timer);
  A.timer = setInterval(load, 20000);
}
