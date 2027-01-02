// 모의투자: 내 투자 기준을 적어 두면 그 기준으로 고른 모의 포지션이 가짜 자산(처음 1만 USDT) 장부에 들어오고, 손절·익절은 실시간 가격에 따라 서버가 처리한다.
// 실제 주문은 없다. 수익률을 보면서 기준을 고쳐 가는 용도. [초기화]는 열린 건을 닫고 처음 금액으로 새 회차를 시작한다(지난 회차 결과는 남는다).
import { $, api, esc, postJSON } from "./util.js";

const TZ = "Asia/Seoul", EVERY_SEC = 10;
const SIDE = { long: "롱", short: "숏" };
const LEG = { stop: "1차 손절", stop2: "2차 손절", tp1: "1차 익절", tp2: "2차 익절", time: "기한 정리", manual: "직접 정리", funding: "펀딩비", add: "더함", trail: "따라 올린 손절선", idle: "움직이지 않아 정리" };
let V = null;
const when = (ms) => (ms ? new Date(ms).toLocaleString("ko-KR", { timeZone: TZ, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "-");
const usd = (n) => (n == null ? "-" : `${n < 0 ? "−" : ""}${Math.abs(n).toLocaleString("ko-KR", { maximumFractionDigits: 2 })}`);
const pct = (n) => (n == null ? "-" : `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(2)}%`);
const cls = (n) => (n > 0 ? "up" : n < 0 ? "down" : "");
const px = (n) => (n == null ? "-" : String(+Number(n).toPrecision(6)));
const tbl = (head, rows, empty) => (rows.length ? `<div class="ppScroll"><table class="pp"><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`
  : `<div class="empty">${empty}</div>`);

// 줄을 누르면 펼쳐지는 분석: 왜 들어갔는지(AI 점수·추정 확률은 추정이며 실측 아님), 계획(진입·손절·익절·손익비), 비용(수수료·펀딩비), 진행 내역
const opened = new Set();
let tab = "pos";
const dl = (rows) => `<dl>${rows.filter(Boolean).map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
function detail(x, span) {
  const e = x.fill_price ?? x.entry, d = x.side === "long" ? 1 : -1, gap = (to) => (to == null || !e ? "" : ` <small class="dim">(${pct((to - e) / e * 100 * d)})</small>`);
  const far = x.batch === "livermore";                // 목표가를 두지 않는 방식(장부 칸에는 닿지 않을 값이 들어 있다)
  const rr = !far && x.stop0 != null && e !== x.stop0 ? Math.abs(x.tp1 - e) / Math.abs(e - x.stop0) : null;
  const legs = (x.legs || []).map((l) => `<li>${when(l.ms)} · ${LEG[l.reason] || l.reason}${l.reason === "funding" ? ` ${l.rate_pct}%` : ` ${px(l.price)}`} · <span class="${cls(l.pnl_usdt)}">${usd(l.pnl_usdt)} USDT</span></li>`).join("");
  const head = [x.score != null ? `AI 점수(추정) ${x.score}` : "", x.prob != null ? `1차 익절 먼저 닿을 추정 ${x.prob}%` : "", x.action ? esc(x.action) : ""].filter(Boolean).join(" · ");
  return `<tr class="ppDetail"${opened.has(x.id) ? "" : " hidden"} data-ppfor="${x.id}"><td colspan="${span}"><div class="ppD">
    <div><h5>왜 들어갔나</h5>${head ? `<p><b>${head}</b></p>` : ""}<p>${x.note ? esc(x.note) : '<span class="dim">적어 둔 근거가 없습니다.</span>'}</p>${x.rule ? `<p class="dim" style="margin-top:6px">기준: ${esc(x.rule)}</p>` : ""}</div>
    <div><h5>계획</h5>${dl([["올린 시각", when(x.created_ms)], ["그때 가격", px(x.price_at)], ["진입가", px(x.entry)], ["손절가(처음)", px(x.stop0) + gap(x.stop0)],
      ["1차 익절가", far ? "없음(추세가 꺾일 때까지)" : px(x.tp1) + gap(x.tp1)], x.tp2 != null && ["2차 익절가", px(x.tp2) + gap(x.tp2)], rr != null && ["손익비(1차)", `1 : ${rr.toFixed(2)}`],
      ["손절 시 손실", `${usd(-Math.abs(x.risk_usdt))} USDT`], x.status === "pending" && ["진입 기한", when(x.expire_ms)], x.status === "open" && ["보유 기한", when(x.deadline_ms)]])}</div>
    <div><h5>비용·실현</h5>${dl([["체결 시각", when(x.filled_ms)], ["낸 수수료", `${usd(x.fee_usdt)} USDT${x.status === "open" ? ' <small class="dim">(정리할 때 빠짐)</small>' : ""}`], ["펀딩비", `<span class="${cls(x.funding_usdt)}">${usd(x.funding_usdt || 0)} USDT</span>`],
      x.status === "open" && ["다음 펀딩 정산", when(x.fund_next_ms)], ["실현 손익", `<span class="${cls(x.realized_usdt)}">${usd(x.realized_usdt)} USDT</span>`]])}</div>
    <div><h5>진행 내역</h5>${legs ? `<ol>${legs}</ol>` : '<p class="dim">아직 정리된 수량이 없습니다.</p>'}</div></div></td></tr>`;
}
const row = (x, cells) => `<tr class="ppPos ${x.side}${opened.has(x.id) ? " open" : ""}" data-ppid="${x.id}">${cells.map((c) => `<td>${c}</td>`).join("")}</tr>${detail(x, cells.length)}`;
const name = (x) => `<b class="big">${esc(x.symbol)}</b><span class="ppTag ${x.side}">${SIDE[x.side]}</span><span class="ppTag">${x.leverage || "-"}x</span>`;
const tpsl = (x) => `<span class="up">${x.batch === "livermore" ? "목표가 없음" : px(x.tp1)}${x.tp2 != null ? ` / ${px(x.tp2)}` : ""}</span><small class="down">${px(x.stop)}${x.tp1_ms ? " (진입가로 옮김)" : ""}</small>`;

function renderBook(v, ro) {
  const pos = v.live.filter((x) => x.status === "open"), ord = v.live.filter((x) => x.status === "pending");
  $("ppTabs").innerHTML = [["pos", `포지션(${pos.length})`], ["ord", `대기 주문(${ord.length})`], ["done", `끝난 건(${v.closed.length})`]]
    .map(([k, t]) => `<button data-pptab="${k}"${tab === k ? ' class="on"' : ""}>${t}</button>`).join("");
  $("ppLive").hidden = tab !== "pos"; $("ppOrd").hidden = tab !== "ord"; $("ppDone").hidden = tab !== "done";
  const btn = (x, t) => (ro ? "" : `<button data-ppclose="${x.id}">${t}</button>`);
  $("ppLive").innerHTML = tbl(["계약", "수량", "포지션 가치", "진입가", "시장가", "청산가(추정)", "증거금", "미실현 손익(수익률)", "실현 손익", "익절 / 손절", ""], pos.map((x) => {
    const part = x.qty ? x.qty_open / x.qty : 1, m = (x.margin_usdt || 0) * part, d = x.side === "long" ? 1 : -1;
    return row(x, [name(x), `<span class="${x.side === "long" ? "up" : "down"}">${px(x.qty_open)}</span>${x.tp1_ms ? "<small>1차 익절 뒤</small>" : ""}`, x.price ? usd(x.qty_open * x.price) : "-", px(x.fill_price), px(x.price),
      x.leverage ? px(x.fill_price * (1 - d / x.leverage)) : "-", usd(m),
      `<b class="${cls(x.unrealized_usdt)}">${usd(x.unrealized_usdt)} USDT</b><small class="${cls(x.unrealized_usdt)}">${x.unrealized_usdt != null && m ? pct(x.unrealized_usdt / m * 100) : "-"}</small>`,
      `<span class="${cls(x.realized_usdt)}">${usd(x.realized_usdt)}</span>`, tpsl(x), btn(x, "시장가 정리")]);
  }), "열려 있는 포지션이 없습니다.");
  $("ppOrd").innerHTML = tbl(["계약", "수량", "주문 가치", "주문가(지정가)", "시장가", "진입가까지", "증거금", "익절 / 손절", "올린 시각", "취소 기한", ""], ord.map((x) =>
    row(x, [name(x), px(x.qty), usd(x.qty * x.entry), px(x.entry), px(x.price), x.price ? pct((x.entry - x.price) / x.price * 100) : "-", usd(x.margin_usdt), tpsl(x), when(x.created_ms), when(x.expire_ms), btn(x, "취소")])),
    "진입가를 기다리는 주문이 없습니다.");
  $("ppDone").innerHTML = tbl(["계약", "끝난 시각", "진입가", "결과", "실현 손익", "수익률(증거금 대비)", "수수료", "펀딩비"], v.closed.map((x) => {
    const ok = x.status === "closed";
    return row(x, [name(x), when(x.closed_ms), px(x.fill_price ?? x.entry), `${esc(x.reason_text)}${x.tp1_ms && x.exit_reason !== "tp1" ? "<small>1차 익절 뒤</small>" : ""}`,
      ok ? `<b class="${cls(x.realized_usdt)}">${usd(x.realized_usdt)} USDT</b>` : "-", ok && x.margin_usdt ? `<span class="${cls(x.realized_usdt)}">${pct(x.realized_usdt / x.margin_usdt * 100)}</span>` : "-",
      ok ? usd(x.fee_usdt) : "-", ok ? `<span class="${cls(x.funding_usdt)}">${usd(x.funding_usdt || 0)}</span>` : "-"]);
  }), "아직 끝난 건이 없습니다.");
}

// 조건 자동 진입: 조건마다 켬·방향·배율·증거금·손절·익절 폭·확인 간격. 고치는 중에는 10초 갱신이 입력값을 덮지 않는다.
let autoDirty = false;
function renderAuto(v) {
  $("ppAutoCard").hidden = Boolean(v.readonly);
  if (!v.auto || v.readonly || autoDirty || $("ppAuto").contains(document.activeElement)) return;
  const num = (k, x, step, w) => `<input type="number" data-k="${k}" value="${x ?? ""}" step="${step}" min="0" style="width:${w || 62}px">`;
  const SIG = { waiting: "분석 대기", done: "분석함", expired: "늦어서 버림" };
  $("ppSig").innerHTML = (v.signals || []).length ? `최근 포착: ${v.signals.map((s) => `${when(s.created_ms)} <b>${esc(s.symbol.replace(/USDT$/, ""))}</b> ${esc(s.name)} — ${SIG[s.status] || s.status}${s.note ? ` (${esc(s.note)})` : ""}`).join(" · ")}` : "";
  $("ppAuto").innerHTML = tbl(["조건", "켬", "진입 방식", "방향", "배율", "증거금 %", "손절 %", "1차 익절 %", "2차 익절 %", "확인 간격(분)", "마지막 확인", ""], v.auto.map((a) =>
    `<tr data-cond="${esc(a.cond)}"><td><b>${esc(a.name)}</b>${a.desc ? `<br><small class="dim">${esc(a.desc)}</small>` : ""}</td>
      <td><input type="checkbox" data-k="enabled"${a.enabled ? " checked" : ""}></td>
      <td><select data-k="mode"><option value="ai"${a.mode !== "fixed" ? " selected" : ""}>AI 판단</option><option value="fixed"${a.mode === "fixed" ? " selected" : ""}>정해 둔 폭</option></select></td>
      <td><select data-k="side"><option value="long"${a.side === "long" ? " selected" : ""}>롱</option><option value="short"${a.side === "short" ? " selected" : ""}>숏</option></select></td>
      <td>${num("leverage", a.leverage, 1)}</td><td>${num("margin_pct", a.margin_pct, 0.5)}</td><td>${num("stop_pct", a.stop_pct, 0.1)}</td>
      <td>${num("tp1_pct", a.tp1_pct, 0.1)}</td><td>${num("tp2_pct", a.tp2_pct, 0.1)}</td><td>${num("interval_min", a.interval_min, 1)}</td>
      <td><small>${a.enabled && !a.check_on ? '<span class="down">조건 확인이 꺼져 있음</span>' : a.last_error ? `<span class="down">${esc(a.last_error)}</span>` : a.last_ms ? `${when(a.last_ms)} · ${a.last_found ?? 0}종목` : "-"}</small></td>
      <td><button data-ppauto="${esc(a.cond)}">저장</button></td></tr>`), "조건이 없습니다. [조건] 메뉴에서 먼저 조건을 만들어 주세요.");
}

// 리버모어식 모의투자(app.live.livermore): 켬 · 끔, 마지막 확인에서 본 것
async function loadLv() {
  let s;
  try { s = await api("/api/paper/livermore"); } catch { $("ppLvCard").hidden = true; return; }      // 대표 장부가 아니면 보이지 않는다
  const l = s.last, d = s.done;
  $("ppLvCard").hidden = false;
  $("ppLvBtn").textContent = s.enabled ? "새 진입 멈추기" : "시작하기"; $("ppLvBtn").className = s.enabled ? "" : "primary"; $("ppLvBtn").dataset.on = s.enabled ? "1" : "";
  $("ppLvState").textContent = `${s.enabled ? "켜짐" : "꺼짐"} · 끝난 건 ${d.n}건${d.n ? `, 이익 ${d.wins}건, 손익 ${usd(d.pnl_usdt)} USDT` : ""}`;
  $("ppLvLast").textContent = !l.ms ? "매시 정각 직후에 확인합니다." : `마지막 확인 ${when(l.ms)} · ${l.direction ? `시장 방향 ${SIDE[l.direction]} · ` : ""}${l.note || l.picks.map((p) => `${p.symbol.replace(/USDT$/, "")} ${p.entered ? "들어감" : `건너뜀(${p.why})`}`).join(", ")}`;
}

function render(v) {
  V = v;
  renderAuto(v);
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
    ["모의 자산", `<b>${usd(v.equity_usdt)}</b> <small>USDT</small>`, `처음 ${usd(v.start_equity_usdt)} · 평가 손익 <span class="${cls(v.unrealized_usdt)}">${usd(v.unrealized_usdt)}</span><br>낸 수수료 ${usd(v.fee_usdt)} · 펀딩비 <span class="${cls(v.funding_usdt)}">${usd(v.funding_usdt)}</span>`],
    ["끝난 건", `<b>${t.n}</b> <small>건</small>`, `이익 ${t.wins} · 승률 ${t.win_rate ?? "-"}${t.n ? "%" : ""} · 진입 안 됨 ${v.unfilled}`],
    ["열린 건", `<b>${v.live.length}</b> <small>건</small>`, `쓰는 증거금 ${usd(v.margin_used_usdt)} USDT`],
  ].map(([a, b, c]) => `<div class="ppK"><span>${a}</span><div>${b}</div><small>${c}</small></div>`).join("");
  renderBook(v, ro);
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

export function show() { load(); loadLv(); }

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
  $("ppLvBtn").addEventListener("click", async (e) => {
    const on = !e.target.dataset.on;
    try { await api("/api/paper/livermore", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: on }) }); await loadLv();
      say(on ? "켰습니다. 매시 정각 직후에 확인해 조건에 맞으면 모의 장부에 넣습니다." : "새 진입을 멈췄습니다. 열린 건은 규칙대로 끝까지 봅니다.", true); }
    catch (err) { say(err.message); }
  });
  $("ppAuto").addEventListener("input", () => { autoDirty = true; });
  $("ppAuto").addEventListener("click", async (e) => {
    const cond = e.target.dataset?.ppauto;
    if (!cond) return;
    const tr = e.target.closest("tr"), f = (k) => tr.querySelector(`[data-k="${k}"]`), n = (k) => (f(k).value === "" ? null : Number(f(k).value));
    const body = { cond, enabled: f("enabled").checked, mode: f("mode").value, side: f("side").value, leverage: n("leverage"), margin_pct: n("margin_pct"), stop_pct: n("stop_pct"),
      tp1_pct: n("tp1_pct"), tp2_pct: n("tp2_pct"), interval_min: n("interval_min") };
    try {
      const v = await api("/api/paper/auto", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      autoDirty = false; document.activeElement?.blur(); render(v);
      say(!body.enabled ? "저장했습니다(자동 진입 꺼짐)." : body.mode === "ai" ? "켰습니다. 이 조건에 새로 걸리는 종목은 AI 분석을 거쳐 방향·크기·손절·익절이 정해져 들어옵니다."
        : "켰습니다. 이 조건에 새로 걸리는 종목은 정해 둔 방향·폭으로 바로 들어옵니다.", true);
    } catch (err) { say(err.message); }
  });
  $("ppReset").addEventListener("click", async () => {
    if (!V || !confirm(`모의투자를 초기화할까요?\n\n열려 있는 ${V.live.length}건을 닫고, 자산을 ${usd(V.start_equity_usdt)} USDT로 되돌려 새 회차를 시작합니다.\n이번 회차의 수익률(${pct(V.return_pct)})은 [지난 회차]에 남습니다.`)) return;
    try { render(await postJSON("/api/paper/reset", {})); say("초기화했습니다. 처음 금액으로 다시 시작합니다.", true); }
    catch (e) { say(e.message); }
  });
  $("view-paper").addEventListener("click", async (e) => {
    const tb = e.target.closest("button[data-pptab]");
    if (tb) { tab = tb.dataset.pptab; if (V) renderBook(V, Boolean(V.readonly)); return; }
    const tr = e.target.closest("tr.ppPos");
    if (tr && !e.target.closest("a, button")) {                     // 줄을 누르면 분석을 펼치고 접는다(10초 갱신에도 펼친 상태 유지)
      const id = Number(tr.dataset.ppid), on = !opened.has(id);
      on ? opened.add(id) : opened.delete(id);
      tr.classList.toggle("open", on); tr.nextElementSibling.hidden = !on; return;
    }
    const b = e.target.closest("button[data-ppclose]"); if (!b) return;
    if (!confirm("이 모의 포지션을 닫을까요? 진입 대기는 취소되고, 보유 중이면 지금 가격으로 정리됩니다.")) return;
    try { render(await postJSON(`/api/paper/${b.dataset.ppclose}/close`, {})); say("닫았습니다.", true); }
    catch (err) { say(err.message); }
  });
  setInterval(() => { if ($("view-paper").classList.contains("on")) { load(); loadLv(); } }, EVERY_SEC * 1000);
}
