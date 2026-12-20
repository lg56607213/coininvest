// 모의투자: 내 투자 기준을 적어 두면 그 기준으로 고른 모의 포지션이 가짜 자산(처음 1만 USDT) 장부에 들어오고, 손절·익절은 실시간 가격에 따라 서버가 처리한다.
// 실제 주문은 없다. 수익률을 보면서 기준을 고쳐 가는 용도. [초기화]는 열린 건을 닫고 처음 금액으로 새 회차를 시작한다(지난 회차 결과는 남는다).
import { $, api, esc, postJSON } from "./util.js";

const TZ = "Asia/Seoul", EVERY_SEC = 10;
const SIDE = { long: "롱", short: "숏" }, STATE = { pending: "진입 대기", open: "보유 중" };
const LEG = { stop: "1차 손절", stop2: "2차 손절", tp1: "1차 익절", tp2: "2차 익절", time: "기한 정리", manual: "직접 정리" };
let V = null;
const when = (ms) => (ms ? new Date(ms).toLocaleString("ko-KR", { timeZone: TZ, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "-");
const usd = (n) => (n == null ? "-" : `${n < 0 ? "−" : ""}${Math.abs(n).toLocaleString("ko-KR", { maximumFractionDigits: 2 })}`);
const pct = (n) => (n == null ? "-" : `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(2)}%`);
const cls = (n) => (n > 0 ? "up" : n < 0 ? "down" : "");
const px = (n) => (n == null ? "-" : String(+Number(n).toPrecision(6)));
const tbl = (head, rows, empty) => (rows.length ? `<div class="ppScroll"><table class="pp"><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`
  : `<div class="empty">${empty}</div>`);
const sym = (x) => `<a href="#/s/${esc(x.symbol)}"><b>${esc(x.symbol.replace(/USDT$/, ""))}</b></a> <span class="${x.side === "long" ? "up" : "down"}">${SIDE[x.side]}</span>`;

// 건마다 왜 들어갔는지: AI 점수·추정 확률(추정이며 실측 아님), 근거, 그때의 투자 기준, 올린 시각과 그때 가격, 나눠 정리한 내역
function why(x, span) {
  const legs = (x.legs || []).map((l) => `${when(l.ms)} ${px(l.price)}에 ${LEG[l.reason] || l.reason} (${usd(l.pnl_usdt)})`).join(" → ");
  const head = [x.score != null ? `AI 점수(추정) ${x.score}` : "", x.prob != null ? `1차 익절 먼저 닿을 추정 ${x.prob}%` : "", x.action ? esc(x.action) : ""].filter(Boolean).join(" · ");
  return `<tr class="ppWhy"><td colspan="${span}">${head ? `<b>${head}</b><br>` : ""}${x.note ? `근거: ${esc(x.note)}<br>` : ""}${x.rule ? `기준: ${esc(x.rule)}<br>` : ""}
    <span class="dim">${when(x.created_ms)}에 올림 · 그때 가격 ${px(x.price_at)} · 손절가 ${px(x.stop0)} · 익절가 ${px(x.tp1)}${x.tp2 != null ? ` / ${px(x.tp2)}` : ""}${legs ? ` · 정리: ${legs}` : ""}</span></td></tr>`;
}

function render(v) {
  V = v;
  const ro = Boolean(v.readonly);
  $("ppShared").hidden = !ro;
  $("ppShared").textContent = ro ? `${v.owner_name} 님이 공유한 모의투자입니다(보기 전용).` : "";
  $("ppRuleTitle").textContent = ro ? "투자 기준" : "내 투자 기준 — 투자할 때 중점으로 보는 것을 적어 주세요";
  $("ppRule").readOnly = ro; $("ppBtns").hidden = ro; $("ppReset").hidden = ro; $("ppReq").hidden = ro;
  const t = v.total, r = v.rules, days = Math.max(0, (v.now - v.start_ms) / 86400000);
  $("ppRound").textContent = `${v.round}회차 · ${when(v.start_ms)} 시작 · ${days.toFixed(1)}일째`;
  if (document.activeElement !== $("ppRule")) $("ppRule").value = v.rule || "";
  $("ppRule").maxLength = v.rule_chars;
  $("ppRuleAt").textContent = v.rule_ms ? `${when(v.rule_ms)}에 저장` : "아직 적지 않았습니다(적지 않으면 조건 없이 고릅니다)";
  const q = v.request;
  $("ppStart").disabled = q?.status === "waiting";
  $("ppReq").innerHTML = !q ? '<span class="dim">[모의투자 시작]을 누르면 위 기준으로 종목을 채점해 모의 포지션을 넣습니다. 채점이 돌 때까지 기다려야 하며 바로 들어오지는 않습니다.</span>'
    : q.status === "waiting" ? `<b class="up">요청 접수됨</b> <span class="dim">${when(q.created_ms)} · 채점이 끝나면 포지션이 들어옵니다. 기준: ${esc(q.rule || "조건 없음")}</span>`
    : q.status === "done" ? `<span class="dim">마지막 실행 ${when(q.done_ms)} · ${q.placed}건 넣음${q.note ? ` · ${esc(q.note)}` : ""} · 다시 넣으려면 [모의투자 시작]을 누르세요.</span>`
    : `<span class="dim">요청이 취소됐습니다${q.note ? ` (${esc(q.note)})` : ""}.</span>`;
  $("ppKpi").innerHTML = [
    ["수익률", `<b class="${cls(v.return_pct)}">${pct(v.return_pct)}</b>`, `열린 건 평가 포함 <span class="${cls(v.return_with_open_pct)}">${pct(v.return_with_open_pct)}</span>`],
    ["모의 자산", `<b>${usd(v.equity_usdt)}</b> <small>USDT</small>`, `처음 ${usd(v.start_equity_usdt)} · 평가 손익 <span class="${cls(v.unrealized_usdt)}">${usd(v.unrealized_usdt)}</span>`],
    ["끝난 건", `<b>${t.n}</b> <small>건</small>`, `이익 ${t.wins} · 승률 ${t.win_rate ?? "-"}${t.n ? "%" : ""} · 진입 안 됨 ${v.unfilled}`],
    ["열린 건", `<b>${v.live.length}</b> <small>건</small>`, `쓰는 증거금 ${usd(v.margin_used_usdt)} USDT`],
  ].map(([a, b, c]) => `<div class="ppK"><span>${a}</span><div>${b}</div><small>${c}</small></div>`).join("");
  $("ppLive").innerHTML = tbl(["종목", "상태", "배율", "증거금", "진입가", "지금", "손절가", "1차 익절", "2차 익절", "평가 손익", ""], v.live.map((x) =>
    `<tr><td>${sym(x)}</td><td>${STATE[x.status]}${x.tp1_ms ? "<br><small>1차 익절 뒤</small>" : ""}</td><td>${x.leverage ? `${x.leverage}배` : "-"}</td><td>${usd(x.margin_usdt)}</td>
      <td>${px(x.fill_price ?? x.entry)}</td><td>${px(x.price)}</td><td>${px(x.stop)}</td><td>${px(x.tp1)}</td><td>${px(x.tp2)}</td>
      <td class="${cls(x.unrealized_usdt)}">${usd(x.unrealized_usdt)}</td><td>${ro ? "" : `<button data-ppclose="${x.id}">${x.status === "pending" ? "취소" : "지금 정리"}</button>`}</td></tr>${why(x, 11)}`),
    "열려 있는 모의 포지션이 없습니다.");
  $("ppDone").innerHTML = tbl(["끝난 시각", "종목", "배율", "진입가", "결과", "손익(USDT)", "증거금 대비"], v.closed.map((x) =>
    `<tr><td>${when(x.closed_ms)}</td><td>${sym(x)}</td><td>${x.leverage ? `${x.leverage}배` : "-"}</td><td>${px(x.fill_price ?? x.entry)}</td>
      <td>${esc(x.reason_text)}${x.tp1_ms && x.exit_reason !== "tp1" ? " <small>(1차 익절 뒤)</small>" : ""}</td>
      <td class="${cls(x.realized_usdt)}">${x.status === "closed" ? usd(x.realized_usdt) : "-"}</td>
      <td class="${cls(x.realized_usdt)}">${x.status === "closed" && x.margin_usdt ? pct(x.realized_usdt / x.margin_usdt * 100) : "-"}</td></tr>${why(x, 7)}`),
    "아직 끝난 건이 없습니다.");
  $("ppRounds").innerHTML = tbl(["회차", "기간", "그때의 투자 기준", "끝난 건", "수익률", "마지막 자산"], v.rounds.map((x) =>
    `<tr><td>${x.epoch + 1}회차</td><td>${when(x.start_ms)} ~ ${when(x.end_ms)}</td><td class="ppWrap">${esc(x.rule || "조건 없음")}</td><td>${x.n}건 (이익 ${x.wins})</td>
      <td class="${cls(x.return_pct)}">${pct(x.return_pct)}</td><td>${usd(x.equity_usdt)}</td></tr>`), "초기화한 적이 없습니다. 초기화하면 그 회차의 결과가 여기에 남습니다.");
  $("ppRules").textContent = `한 건의 기본 크기는 손절에 닿으면 자산의 ${r.risk_pct}%를 잃는 수량(건마다 다를 수 있음) · 1차 익절가에서 ${r.tp1_frac * 100}% 정리${r.stop_to_entry ? " 뒤 남은 수량의 손절가를 진입가로" : ""} · 수수료 ${r.fee_pct}% · 진입가에 ${r.pending_ttl_min}분 안에 닿지 않으면 취소 · 최대 ${r.max_hold_hours}시간 보유`;
}

const say = (text, ok) => { $("ppMsg").textContent = text || ""; $("ppMsg").className = ok ? "up" : "down"; };
// 서버가 잠깐 끊기면(재시작 등) 안내를 띄우고, 다음에 다시 읽히면 그 안내를 지운다. 저장·시작 같은 다른 안내는 건드리지 않는다.
let failed = false;
async function load() {
  try { render(await api("/api/paper")); if (failed) { failed = false; say(""); } }
  catch (e) { failed = true; say(`모의투자 장부를 잠시 불러오지 못했습니다(${e.message}). ${EVERY_SEC}초마다 다시 시도합니다.`); }
}

export function show() { load(); }

export function init() {
  $("ppReload").addEventListener("click", () => { say(""); load(); });
  $("ppSave").addEventListener("click", async () => {
    try { render(await api("/api/paper/rule", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: $("ppRule").value }) })); say("투자 기준을 저장했습니다. 다음 모의 진입부터 이 기준으로 고릅니다.", true); }
    catch (e) { say(e.message); }
  });
  $("ppStart").addEventListener("click", async () => {
    if ($("ppRule").value.trim() !== (V?.rule || "")) { say("기준을 고쳤으면 먼저 [기준 저장]을 눌러 주세요."); return; }
    try { render(await postJSON("/api/paper/start", {})); say("요청을 접수했습니다. 채점이 끝나면 포지션이 들어옵니다.", true); }
    catch (e) { say(e.message); }
  });
  $("ppReset").addEventListener("click", async () => {
    if (!V || !confirm(`모의투자를 초기화할까요?\n\n열려 있는 ${V.live.length}건을 닫고, 자산을 ${usd(V.start_equity_usdt)} USDT로 되돌려 새 회차를 시작합니다.\n이번 회차의 수익률(${pct(V.return_pct)})은 [지난 회차]에 남습니다.`)) return;
    try { render(await postJSON("/api/paper/reset", {})); say("초기화했습니다. 처음 금액으로 다시 시작합니다.", true); }
    catch (e) { say(e.message); }
  });
  $("view-paper").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-ppclose]"); if (!b) return;
    if (!confirm("이 모의 포지션을 닫을까요? 진입 대기는 취소되고, 보유 중이면 지금 가격으로 정리됩니다.")) return;
    try { render(await postJSON(`/api/paper/${b.dataset.ppclose}/close`, {})); say("닫았습니다.", true); }
    catch (err) { say(err.message); }
  });
  setInterval(() => { if ($("view-paper").classList.contains("on")) load(); }, EVERY_SEC * 1000);
}
