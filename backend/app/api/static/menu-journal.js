// 투자일지: 바이비트 API 키로 내 거래(끝난 포지션)를 가져와 기록하고, 건마다 복기 메모를 붙인다. 통계는 거래소가 준 값 그대로의 실측이다.
// 주문 탭(관리자만): 잔고·포지션·걸린 주문·호가창을 보고 주문을 낸다. 주문은 [주문 확인] → 확인 창 → [주문 보내기] 두 번을 눌러야 나간다. 자동 주문은 없다.
import { $, api, esc } from "./util.js";
import { S, openSymbol } from "./state.js";

const TZ = "Asia/Seoul", ACCT_SEC = 5, BOOK_MS = 1000, BOOK_ROWS = 12;      // ACCT_SEC·BOOK_MS 는 실시간 통로가 끊겼을 때의 주기 조회 간격
const SIDE = { long: "롱", short: "숏" };
const ACT = { order: "주문", close: "정리", cancel: "취소", stops: "익절·손절", leverage: "배율" };
const J = { v: null, tab: "log", days: 0, open: new Set(), acct: null, book: null, sym: "BTCUSDT", pre: null, busy: false, es: null, esSym: null, live: { book: false, private: false, error: null } };
const when = (ms) => (ms ? new Date(ms).toLocaleString("ko-KR", { timeZone: TZ, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "-");
const usd = (n, d = 2) => (n == null ? "-" : `${n < 0 ? "−" : ""}${Math.abs(n).toLocaleString("ko-KR", { maximumFractionDigits: d })}`);
const pct = (n) => (n == null ? "-" : `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(2)}%`);
const cls = (n) => (n > 0 ? "up" : n < 0 ? "down" : "");
const px = (n) => (n == null ? "-" : String(+Number(n).toPrecision(7)));
const tbl = (head, rows, empty) => (rows.length ? `<div class="ppScroll"><table class="pp"><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`
  : `<div class="empty">${empty}</div>`);
const send = (path, data, method = "POST") => api(path, { method, headers: { "Content-Type": "application/json", "X-Requested-With": "coin-radar" }, body: JSON.stringify(data ?? {}) });
function say(text, ok) { const el = $("jnMsg"); el.textContent = text; el.className = ok ? "up" : text ? "down" : "dim"; }
const num = (id) => { const v = $(id).value.trim(); return v === "" ? null : Number(v); };

// ---- 키 연결 ---------------------------------------------------------------------------
function renderKey(v) {
  const s = v.status, ip = v.server_ip;
  if (!s.connected) {
    if ($("jnApiKey")) return;      // 입력하는 중에 다시 그려 지우지 않는다
    $("jnKey").innerHTML = `<h4>바이비트 연결</h4>
      <p style="margin:0 0 8px">바이비트 → 계정 → <b>API 관리</b>에서 키를 만들어 아래에 넣으면 거래 내역을 자동으로 가져옵니다(처음에는 최근 ${v.backfill_days}일, 그 뒤 ${v.sync_min}분마다).</p>
      <ul class="jnList"><li><b>기록만 볼 때</b>: 권한을 <b>읽기 전용</b>으로 만드세요. 주문·출금이 아예 되지 않는 키입니다.</li>
        ${v.allow_trade_key ? `<li><b>여기서 주문도 낼 때</b>: 읽기·쓰기 + <b>계약 거래(주문·포지션)</b> 권한만 켜고, IP 제한에 <b>${esc(ip)}</b> 만 넣으세요. 이 서버 밖에서는 쓸 수 없는 키가 됩니다.</li>` : ""}
        <li><b>지갑(출금·이체) 권한은 켜지 않는 것을 권합니다.</b> 코인레이더는 출금·이체를 하지 않지만, 그 권한이 있는 키는 새어 나갔을 때 피해가 커집니다. IP 를 묶지 않은 키는 바이비트가 90일 뒤 만료시킵니다${ip ? ` — 읽기 전용 키도 ${esc(ip)} 에 묶어 두면 만료되지 않습니다` : ""}.</li>
        <li>키는 암호화해 서버에만 저장하고 화면에는 끝 4자만 보입니다. 채팅·메신저에는 적지 마세요.</li></ul>
      <div class="ppRow"><input type="text" id="jnApiKey" placeholder="API 키" autocomplete="off" style="flex:1 1 220px">
        <input type="password" id="jnApiSecret" placeholder="API 비밀값(Secret)" autocomplete="new-password" style="flex:1 1 260px">
        <button id="jnKeySave" class="primary">연결</button></div>`;
    return;
  }
  const kind = s.read_only ? '<span class="ppTag">읽기 전용</span>' : s.can_trade ? '<span class="ppTag short">주문 가능</span>' : '<span class="ppTag">거래 권한 없음</span>';
  const exp = s.ips?.length ? `IP 묶음(${s.ips.map(esc).join(", ")}) · 만료 없음` : s.deadline_day != null ? `<span class="${s.deadline_day <= 14 ? "down" : ""}">IP 를 묶지 않아 ${s.deadline_day}일 뒤 만료</span>` : "만료 정보 없음";
  $("jnKey").innerHTML = `<div class="ppRow" style="margin:0"><b>바이비트 연결됨</b> <span class="dim">키 ····${esc(s.key_tail)}</span> ${kind} <span class="dim">${exp}</span>
      <span class="dim">마지막으로 가져온 시각 ${when(s.last_sync_ms)}</span><span style="flex:1"></span><button id="jnKeyDrop">키 지우기</button></div>
    ${s.last_error ? `<p class="down" style="margin:8px 0 0">${esc(s.last_error)}</p>` : ""}`;
}

// ---- 기록·복기 --------------------------------------------------------------------------
function kpi(v) {
  const t = v.stats.total, k = (label, big, small = "") => `<div class="ppK"><span>${label}</span><b>${big}</b><small>${small}</small></div>`;
  $("jnKpi").innerHTML = [
    k("실현 손익 합계", `<span class="${cls(t.pnl_usdt)}">${usd(t.pnl_usdt)}</span> <small>USDT</small>`, `${t.n}건${t.unknown ? ` · 손익 모름 ${t.unknown}건 제외` : ""}`),
    k("승률", t.win_rate == null ? "-" : `${t.win_rate}%`, `이익 ${t.wins} · 손실 ${t.losses}`),
    k("손익비", t.payoff == null ? "-" : `1 : ${t.payoff}`, `평균 이익 ${usd(t.avg_win)} · 평균 손실 ${usd(t.avg_loss)}`),
    k("가장 큰 이익 / 손실", `<span class="up">${usd(t.best)}</span> / <span class="down">${usd(t.worst)}</span>`, "USDT"),
    k("낸 수수료", usd(t.fee_usdt), "USDT · 진입+청산"),
    k("복기한 건", `${v.stats.reviewed} / ${v.total_rows}`, "메모를 적은 거래"),
  ].join("");
}
function tradeDetail(x, span, tags) {
  return `<tr class="ppDetail"${J.open.has(x.order_id) ? "" : " hidden"} data-jnfor="${esc(x.order_id)}"><td colspan="${span}"><div class="jnRev">
    <div><h5>복기 — 왜 들어갔고, 무엇이 맞았고 틀렸나</h5>
      <div class="jnTags">${tags.map((t) => `<label><input type="checkbox" value="${esc(t)}"${x.tags.includes(t) ? " checked" : ""}> ${esc(t)}</label>`).join("")}</div>
      <textarea rows="4" placeholder="예: 거래가 줄며 오르는데 추격해서 들어감. 매도세가 마르는 걸 확인하고 들어갔어야 했다.">${esc(x.note)}</textarea>
      <div class="ppRow"><button data-jnsave="${esc(x.order_id)}" class="primary">복기 저장</button><button data-jnchart="${esc(x.symbol)}">차트 열기</button>
        <span class="dim">${x.note_ms ? `${when(x.note_ms)}에 저장` : "아직 적지 않았습니다"}</span></div></div>
    <dl><dt>청산 시각</dt><dd>${when(x.closed_ms)}</dd><dt>포지션 금액</dt><dd>${usd(x.entry_value)} USDT</dd><dt>청산 주문</dt><dd>${esc(x.order_type || "-")} · ${esc(x.exec_type || "-")}</dd>
      <dt>진입 수수료</dt><dd>${usd(x.open_fee, 4)}</dd><dt>청산 수수료</dt><dd>${usd(x.close_fee, 4)}</dd><dt>증거금 대비(어림)</dt><dd class="${cls(x.roi_pct)}">${pct(x.roi_pct)}</dd>
      <dt>주문 번호</dt><dd class="dim">${esc(x.order_id.slice(0, 13))}…</dd></dl></div></td></tr>`;
}
function renderLog(v) {
  const head = ["계약", "청산 시각", "수량", "진입가", "청산가", "실현 손익", "수익률(금액 대비)", "수수료", "복기"];
  $("jnLog").innerHTML = tbl(head, v.trades.map((x) => {
    const fee = x.open_fee == null && x.close_fee == null ? null : (x.open_fee || 0) + (x.close_fee || 0);
    const cells = [`<b class="big">${esc(x.symbol)}</b><span class="ppTag ${x.side || ""}">${SIDE[x.side] || "?"}</span><span class="ppTag">${x.leverage ?? "-"}x</span>`,
      when(x.closed_ms), px(x.qty), px(x.entry), px(x.exit), `<b class="${cls(x.pnl)}">${usd(x.pnl)} USDT</b>`, `<span class="${cls(x.ret_pct)}">${pct(x.ret_pct)}</span>`, usd(fee, 4),
      x.note || x.tags.length ? `<span class="up">●</span> <small>${esc(x.tags.join(", ") || x.note.slice(0, 18))}</small>` : '<small class="dim">미작성</small>'];
    return `<tr class="ppPos ${x.side || ""}${J.open.has(x.order_id) ? " open" : ""}" data-jnid="${esc(x.order_id)}">${cells.map((c) => `<td>${c}</td>`).join("")}</tr>${tradeDetail(x, cells.length, v.tags)}`;
  }), v.status.connected ? "이 기간에 끝난 거래가 없습니다." : "바이비트를 연결하면 거래 내역이 여기에 쌓입니다.")
    + (v.total_rows > v.trades.length ? `<p class="dim" style="margin:8px 0 0">최근 ${v.trades.length}건만 보입니다(통계는 ${v.total_rows}건 전체).</p>` : "");
}
function renderStats(v) {
  const agg = (a) => [`${a.n}`, a.win_rate == null ? "-" : `${a.win_rate}%`, `<b class="${cls(a.pnl_usdt)}">${usd(a.pnl_usdt)}</b>`, usd(a.avg_win), usd(a.avg_loss), a.payoff == null ? "-" : `1 : ${a.payoff}`];
  const head = ["건수", "승률", "실현 손익(USDT)", "평균 이익", "평균 손실", "손익비"];
  const rows = (items, name) => items.map((a) => `<tr><td>${name(a)}</td>${agg(a).map((c) => `<td>${c}</td>`).join("")}</tr>`);
  const st = v.stats, sides = Object.entries(st.by_side).map(([k, a]) => ({ k, ...a }));
  $("jnStats").innerHTML = `<h4>방향별</h4>${tbl(["방향", ...head], rows(sides, (a) => SIDE[a.k] || a.k), "자료 없음")}
    <h4 style="margin-top:14px">종목별 <span class="dim">손실이 큰 순</span></h4>${tbl(["종목", ...head], rows(st.by_symbol, (a) => esc(a.symbol)), "자료 없음")}
    <h4 style="margin-top:14px">날짜별 <span class="dim">청산한 날(한국 시간)</span></h4>${tbl(["날짜", ...head], rows([...st.by_day].reverse(), (a) => a.day), "자료 없음")}`;
}

// ---- 주문 ------------------------------------------------------------------------------
function renderAcct() {
  const a = J.acct;
  if (!a) { $("jnAcct").innerHTML = '<div class="empty">계좌를 불러오는 중…</div>'; return; }
  const w = a.wallet, can = a.can_trade, k = (label, v, c = "") => `<div class="ppK"><span>${label}</span><b class="${c}">${v}</b></div>`;
  const pos = tbl(["계약", "수량", "포지션 가치", "진입가", "지금 가격", "청산가", "미실현 손익", "익절 / 손절", ""], a.positions.map((q) => {
    const now = S.rows.get(q.symbol), live = now && !now.stale && now.price && q.entry ? now.price : null;      // 레이더의 실시간 가격으로 손익을 바로 다시 센다(없으면 거래소가 준 값)
    const p = live ? { ...q, mark: live, upnl: (live - q.entry) * q.size * (q.side === "long" ? 1 : -1) } : q;
    return `<tr class="ppPos ${p.side}"><td><b class="big">${esc(p.symbol)}</b><span class="ppTag ${p.side}">${SIDE[p.side]}</span><span class="ppTag">${p.leverage ?? "-"}x</span></td>
      <td>${px(p.size)}</td><td>${usd(p.value)}</td><td>${px(p.entry)}</td><td>${px(p.mark)}</td><td>${px(p.liq)}</td><td><b class="${cls(p.upnl)}">${usd(p.upnl)} USDT</b></td>
      <td><span class="up">${px(p.tp)}</span> / <span class="down">${px(p.sl)}</span></td>
      <td><button data-jnpick="${esc(p.symbol)}">호가</button>${can ? ` <button data-jnstops="${esc(p.symbol)}|${p.side}">익절·손절</button> <button data-jnclose="${esc(p.symbol)}|${p.side}|0.5">절반 정리</button> <button data-jnclose="${esc(p.symbol)}|${p.side}|1">전부 정리</button>` : ""}</td></tr>`; }),
  "열려 있는 포지션이 없습니다.");
  const ord = tbl(["계약", "방식", "주문가", "수량(체결)", "발동가", "상태", "올린 시각", ""], a.orders.map((o) =>
    `<tr><td><b>${esc(o.symbol)}</b><span class="ppTag ${o.side || ""}">${o.side === "long" ? "매수" : "매도"}</span>${o.reduce_only ? '<span class="ppTag">정리 전용</span>' : ""}</td>
      <td>${esc(o.stop_type || o.type || "-")}</td><td>${px(o.price)}</td><td>${px(o.qty)} (${px(o.filled)})</td><td>${px(o.trigger)}</td><td>${esc(o.status || "-")}</td><td>${when(o.created_ms)}</td>
      <td>${can ? `<button data-jncancel="${esc(o.symbol)}|${esc(o.order_id)}">취소</button>` : ""}</td></tr>`), "걸려 있는 주문이 없습니다.");
  $("jnAcct").innerHTML = `<div class="ppKpi">${k("자산", usd(w.equity))}${k("쓸 수 있는 금액", usd(w.available))}${k("미실현 손익", usd(w.upnl), cls(w.upnl))}${k("쓰는 증거금", usd(w.margin_used))}</div>
    <h4 style="margin:14px 0 6px">포지션 (${a.positions.length})</h4>${pos}<h4 style="margin:14px 0 6px">걸린 주문 (${a.orders.length})</h4>${ord}`;
  $("jnForm").hidden = !can;
  $("jnNoTrade").hidden = can;
  const lv = J.live;
  $("jnLive").innerHTML = lv.private ? '<span class="up">● 실시간</span> <span class="dim">주문·체결·포지션 변동이 바뀌는 즉시 반영됩니다</span>'
    : `<span class="down">● 실시간 아님</span> <span class="dim">${esc(lv.error || "연결하는 중이거나 끊겼습니다")} — ${ACCT_SEC}초마다 다시 읽습니다</span>`;
  $("jnLimit").textContent = `한 번에 ${usd(a.limits.max_order_usdt, 0)} USDT · 배율 ${a.limits.max_leverage}배까지. 주문은 확인 창에서 한 번 더 눌러야 나갑니다.`;
}
function renderBook() {
  const b = J.book, row = S.rows.get(J.sym);
  $("jnBookSym").textContent = `${J.sym.replace(/USDT$/, "")} 호가${row?.price ? ` · 지금 ${px(row.price)}` : ""}`;
  if (!b || b.symbol !== J.sym) { $("jnBook").innerHTML = '<div class="empty">호가를 받는 중…</div>'; return; }
  const asks = b.asks.slice(0, BOOK_ROWS), bids = b.bids.slice(0, BOOK_ROWS), max = Math.max(1, ...asks.concat(bids).map(([p, q]) => p * q));
  const line = (kind) => ([p, q]) => `<div class="jnB ${kind}" data-jnprice="${p}"><i style="width:${(p * q / max * 100).toFixed(1)}%"></i><span>${px(p)}</span><span>${px(q)}</span><span>${usd(p * q, 0)}</span></div>`;
  const spread = asks[0] && bids[0] ? `${px(asks[0][0] - bids[0][0])} (${((asks[0][0] - bids[0][0]) / bids[0][0] * 100).toFixed(3)}%)` : "-";
  $("jnBook").innerHTML = `<div class="jnB head"><span>가격</span><span>수량</span><span>금액(USDT)</span></div>${[...asks].reverse().map(line("ask")).join("")}
    <div class="jnMid">매수·매도 차이 ${spread}</div>${bids.map(line("bid")).join("")}`;
}
function order() {
  return { symbol: J.sym, side: $("jnSide").value, type: $("jnType").value, price: $("jnType").value === "limit" ? num("jnPrice") : null,
    amount_usdt: num("jnAmount"), leverage: num("jnLev"), take_profit: num("jnTp"), stop_loss: num("jnSl") };
}
function renderConfirm() {
  const p = J.pre, box = $("jnConfirm");
  box.hidden = !p; if (!p) return;
  const rows = [["종목·방향", `<b>${esc(p.symbol)}</b> <span class="ppTag ${p.side}">${SIDE[p.side]}</span> ${p.type === "market" ? "시장가" : "지정가"}`],
    ["가격", `${px(p.price)}${p.price_is_estimate ? ' <small class="dim">(지금 가격으로 어림 — 실제 체결가는 다를 수 있음)</small>' : ""}`],
    ["수량", px(p.qty)], ["포지션 금액", `<b>${usd(p.notional_usdt)} USDT</b>`], p.leverage && ["배율 · 증거금", `${p.leverage}배 · ${usd(p.margin_usdt)} USDT`],
    p.take_profit && ["익절가", px(p.take_profit)], p.stop_loss && ["손절가", `${px(p.stop_loss)} <small class="down">(닿으면 약 −${usd(p.risk_usdt)} USDT)</small>`],
    ["예상 수수료", `${usd(p.fee_est_usdt)} USDT`], p.hedge_mode && ["포지션 방식", "양방향(헤지) 모드"]].filter(Boolean);
  box.innerHTML = `<h4>이 주문을 바이비트로 보냅니다 — 실제 돈이 움직입니다</h4><dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>
    ${p.stop_loss ? "" : '<p class="down" style="margin:8px 0 0">손절가 없이 나가는 주문입니다.</p>'}
    <div class="ppRow"><button id="jnPlace" class="primary">주문 보내기</button><button id="jnAbort">취소</button><span class="dim">${p.expires_sec}초 안에 눌러야 합니다</span></div>`;
}
function renderHist(items) {
  $("jnHist").innerHTML = tbl(["시각", "종류", "종목", "보낸 내용", "결과"], items.map((h) => {
    let q = {}; try { q = JSON.parse(h.request); } catch { /* 그대로 둔다 */ }
    const what = [q.side && (q.side === "Buy" ? "매수" : "매도"), q.orderType, q.qty && `수량 ${q.qty}`, q.price && `가격 ${q.price}`, q.takeProfit && `익절 ${q.takeProfit}`, q.stopLoss && `손절 ${q.stopLoss}`,
      q.reduceOnly && "정리 전용", q.order_id && `주문 ${String(q.order_id).slice(0, 8)}…`, q.leverage && `${q.leverage}배`].filter(Boolean).join(" · ");
    return `<tr><td>${when(h.ts)}</td><td>${ACT[h.action] || esc(h.action)}</td><td>${esc(h.symbol)}</td><td class="ppWrap">${esc(what)}</td><td class="ppWrap ${h.ok ? "up" : "down"}">${h.ok ? "거래소 접수" : esc(h.result)}</td></tr>`;
  }), "아직 이 화면에서 보낸 주문이 없습니다.");
}

// ---- 불러오기 ---------------------------------------------------------------------------
function render(v) {
  J.v = v;
  if (!(v.trade_open && v.status.connected) && J.tab === "trade") J.tab = "log";
  renderKey(v); kpi(v);
  const tabs = [["log", `거래 기록(${v.total_rows})`], ["stats", "통계"]].concat(v.trade_open && v.status.connected ? [["trade", "주문"]] : []);
  $("jnTabs").innerHTML = tabs.map(([k, t]) => `<button data-jntab="${k}"${J.tab === k ? ' class="on"' : ""}>${t}</button>`).join("");
  $("jnLog").hidden = J.tab !== "log"; $("jnStats").hidden = J.tab !== "stats"; $("jnTrade").hidden = J.tab !== "trade"; $("jnKpi").hidden = J.tab === "trade";
  if (J.tab === "log" && !$("jnLog").contains(document.activeElement)) renderLog(v);      // 메모를 적는 중에는 다시 그리지 않는다
  if (J.tab === "stats") renderStats(v);
  if (J.tab === "trade") { renderAcct(); renderBook(); loadAcct(); }
  stream();
}
// 실시간 통로: 주문 탭이 보이는 동안만 열어 둔다. 종목을 바꾸면 그 종목 호가로 다시 연다. 끊기면 브라우저가 알아서 다시 붙는다.
function stream() {
  const want = visible() && J.tab === "trade" && J.v?.trade_open && J.v.status.connected ? J.sym : null;
  if (want === J.esSym) return;
  J.es?.close(); J.es = null; J.esSym = want; J.live = { book: false, private: false, error: null };
  if (!want) return;
  const es = J.es = new EventSource(`/api/trade/stream?symbol=${encodeURIComponent(want)}`);
  const on = (name, fn) => es.addEventListener(name, (e) => { if (J.es === es) fn(JSON.parse(e.data)); });
  on("book", (b) => { J.book = b; renderBook(); });
  on("account", (a) => { J.acct = a; renderAcct(); });
  on("status", (s) => { J.live = s; if (J.acct) renderAcct(); });
  on("fail", (x) => say(x.message));
  on("denied", () => { es.close(); J.es = null; });
  es.onerror = () => { if (J.es === es) { J.live = { book: false, private: false, error: null }; if (J.acct) renderAcct(); } };
}
const visible = () => $("view-journal").classList.contains("on");
async function load() {
  try { render(await api(`/api/journal${J.days ? `?days=${J.days}` : ""}`)); } catch (e) { say(e.message); }
}
async function loadAcct() {
  if (J.busy) return;
  try { J.acct = await api("/api/trade/account"); renderAcct(); renderHist((await api("/api/trade/history")).items); } catch (e) { say(e.message); }
}
async function loadBook() {
  if (!visible() || J.tab !== "trade" || document.hidden || J.live.book) return;      // 실시간으로 받고 있으면 묻지 않는다
  try { J.book = await api(`/api/trade/book?symbol=${encodeURIComponent(J.sym)}`); renderBook(); } catch { /* 다음 차례에 다시 받는다 */ }
}
async function act(fn, done) {
  if (J.busy) return;
  J.busy = true; say("");
  try { const r = await fn(); if (done) say(typeof done === "function" ? done(r) : done, true); }
  catch (e) { say(e.message); }
  finally { J.busy = false; }
}
const refresh = () => { J.busy = false; return loadAcct(); };
function pick(sym) {
  sym = (sym || "").trim().toUpperCase(); if (!sym) return;
  J.sym = sym.endsWith("USDT") ? sym : `${sym}USDT`; J.book = null; J.pre = null;
  $("jnSym").value = J.sym; renderBook(); renderConfirm(); stream(); loadBook();
}
function usePrice(p) { $("jnType").value = "limit"; $("jnPrice").disabled = false; $("jnPrice").value = p; }

export function init() {
  $("jnDays").addEventListener("change", (e) => { J.days = Number(e.target.value); load(); });
  $("jnReload").addEventListener("click", () => act(async () => { const v = await send("/api/journal/sync"); render(v); return v.synced; }, (r) => `가져왔습니다 — 새 거래 ${r.new}건`));
  $("jnType").addEventListener("change", () => { $("jnPrice").disabled = $("jnType").value !== "limit"; });
  $("jnSym").addEventListener("change", (e) => pick(e.target.value));
  $("view-journal").addEventListener("click", async (e) => {
    const t = e.target, d = t.dataset || {};
    if (t.id === "jnKeySave") return act(async () => { const v = await send("/api/journal/key", { api_key: $("jnApiKey").value, api_secret: $("jnApiSecret").value }, "PUT"); $("jnKey").innerHTML = ""; render(v); }, "연결했습니다.");
    if (t.id === "jnKeyDrop") { if (confirm("저장된 바이비트 키를 지울까요? 이미 가져온 거래 기록과 메모는 남습니다.")) act(async () => { const v = await send("/api/journal/key", null, "DELETE"); $("jnKey").innerHTML = ""; render(v); }, "키를 지웠습니다."); return; }
    if (d.jntab) { J.tab = d.jntab; return render(J.v); }
    if (d.jnsave) { const box = t.closest(".jnRev");
      return act(async () => { await send("/api/journal/note", { order_id: d.jnsave, note: box.querySelector("textarea").value, tags: [...box.querySelectorAll("input:checked")].map((i) => i.value) }, "PUT"); document.activeElement?.blur(); await load(); }, "복기를 저장했습니다."); }
    if (d.jnchart) return openSymbol(d.jnchart);
    if (d.jnpick) return pick(d.jnpick);
    const hit = t.closest("[data-jnprice]"); if (hit) return usePrice(hit.dataset.jnprice);
    if (t.id === "jnPreview") return act(async () => { J.pre = await send("/api/trade/preview", order()); renderConfirm(); });
    if (t.id === "jnAbort") { J.pre = null; return renderConfirm(); }
    if (t.id === "jnPlace") { const tok = J.pre?.token; J.pre = null; renderConfirm();
      return act(async () => { const r = await send("/api/trade/place", { token: tok }); await refresh(); return r; }, (r) => `주문을 보냈습니다(${r.sent.symbol} ${SIDE[r.sent.side]} ${px(r.sent.qty)}). 체결 여부는 아래 표에서 확인하세요.`); }
    if (d.jnclose) { const [symbol, side, frac] = d.jnclose.split("|");
      if (!confirm(`${symbol} ${SIDE[side]} 포지션을 ${frac === "1" ? "전부" : "절반"} 시장가로 정리할까요? 실제 주문이 나갑니다.`)) return;
      return act(async () => { const r = await send("/api/trade/close", { symbol, side, frac: Number(frac) }); await refresh(); return r; }, (r) => `정리 주문을 보냈습니다(수량 ${px(r.qty)}).`); }
    if (d.jncancel) { const [symbol, order_id] = d.jncancel.split("|");
      return act(async () => { await send("/api/trade/cancel", { symbol, order_id }); await refresh(); }, "주문을 취소했습니다."); }
    if (d.jnstops) { const [symbol, side] = d.jnstops.split("|");
      const tp = prompt(`${symbol} ${SIDE[side]} 익절가 (그대로 두려면 비움, 지우려면 0)`, ""); if (tp === null) return;
      const sl = prompt(`${symbol} ${SIDE[side]} 손절가 (그대로 두려면 비움, 지우려면 0)`, ""); if (sl === null) return;
      const f = (s) => (s.trim() === "" ? null : Number(s));
      return act(async () => { await send("/api/trade/stops", { symbol, side, take_profit: f(tp), stop_loss: f(sl) }); await refresh(); }, "익절가·손절가를 바꿨습니다."); }
    const tr = t.closest("tr[data-jnid]");
    if (tr && !t.closest("button")) { const id = tr.dataset.jnid; J.open.has(id) ? J.open.delete(id) : J.open.add(id); tr.classList.toggle("open"); tr.nextElementSibling.hidden = !J.open.has(id); }
  });
  setInterval(() => { if (visible() && J.tab === "trade" && !document.hidden && !J.live.private) loadAcct(); }, ACCT_SEC * 1000);
  setInterval(() => { stream(); if (visible() && J.tab === "trade" && J.acct?.positions.length && !$("jnAcct").contains(document.activeElement)) renderAcct(); }, 1000);      // 손익을 실시간 가격으로 다시 센다. 다른 메뉴로 가면 통로를 닫는다
  setInterval(loadBook, BOOK_MS);
}
export function show() {
  $("jnSymList").innerHTML = [...S.rows.keys()].sort().map((s) => `<option value="${s}">`).join("");
  $("jnSym").value = J.sym;
  load();
}
