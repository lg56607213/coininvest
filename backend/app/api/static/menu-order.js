// 주문(관리자만): 바이비트 선물 화면처럼 차트·호가·주문 패널을 한 화면에 두고, 아래에 포지션·걸린 주문·보낸 기록을 둔다.
// 주문은 [매수 / 롱]·[매도 / 숏] → 확인 창 → [주문 보내기] 를 눌러야 나간다. 자동 주문은 없다. 끝난 거래의 기록과 복기는 [투자일지]에 쌓인다.
import { $, api, esc, fmtUsd } from "./util.js";
import { S, on } from "./state.js";
import { SymbolChart } from "./chart.js";
import * as guard from "./guard.js";

const TZ = "Asia/Seoul", ACCT_SEC = 5, BOOK_MS = 1000, BOOK_ROWS = 11;      // ACCT_SEC·BOOK_MS 는 실시간 통로가 끊겼을 때의 주기 조회 간격
const NARROW = matchMedia("(max-width: 720px)"), BOOK_ROWS_NARROW = 8;      // 휴대폰 폭: 주문 칸과 호가를 나란히 두고 표 대신 카드로 보여 준다
const narrow = () => NARROW.matches;
const PCTS_ROOM = 0.95;                                                    // 비율 단추: 쓸 수 있는 금액 × 배율의 몇 %. 수수료·가격 움직임 몫으로 5%를 남긴다
const SHOW = { ma_f: true, ma_s: true, ma_l: true, vol: true };
const IV_LABEL = { "1": "1분", "5": "5분", "15": "15분", "30": "30분", "60": "1시간", "240": "4시간", "D": "1일" };
const SIDE = { long: "롱", short: "숏" };
const ACT = { order: "주문", close: "정리", cancel: "취소", stops: "익절·손절", leverage: "배율" };
const recall = (k) => { try { return localStorage.getItem(k); } catch { return null; } };
const remember = (k, v) => { try { localStorage.setItem(k, v); } catch { /* 저장이 막힌 브라우저에서는 기억하지 않는다 */ } };
const O = { acct: null, book: null, hist: [], sym: recall("od_sym") || "BTCUSDT", type: "limit", tab: "pos", tpsl: false, pre: null, stops: null, busy: false, need: null, down: false, late: false,
  es: null, esSym: null, live: { book: false, private: false, error: null }, chart: null, data: null, iv: recall("od_iv"), seq: 0, cbusy: false };
const when = (ms) => (ms ? new Date(ms).toLocaleString("ko-KR", { timeZone: TZ, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "-");
const usd = (n, d = 2) => (n == null ? "-" : `${n < 0 ? "−" : ""}${Math.abs(n).toLocaleString("ko-KR", { maximumFractionDigits: d })}`);
const pct = (n) => (n == null ? "-" : `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(2)}%`);
const cls = (n) => (n > 0 ? "up" : n < 0 ? "down" : "");
const px = (n) => (n == null ? "-" : String(+Number(n).toPrecision(7)));
const tbl = (head, rows, empty) => (rows.length ? `<div class="ppScroll"><table class="pp"><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`
  : `<div class="empty">${empty}</div>`);
const send = (path, data) => api(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "coin-radar" }, body: JSON.stringify(data ?? {}) });
const num = (id) => { const v = $(id).value.trim(); return v === "" ? null : Number(v); };
const visible = () => $("view-order").classList.contains("on");
const coin = (sym) => sym.replace(/USDT$/, "");
let sayT = 0;
// 알림은 화면 아래에 잠깐 떠 있다 사라진다(어디까지 내려와 있든 보이게)
function say(text, ok) { const el = $("odMsg"); el.textContent = text; el.className = ok ? "up" : text ? "down" : "dim"; clearTimeout(sayT); if (text) sayT = setTimeout(() => { el.textContent = ""; }, ok ? 6000 : 10000); }
// 레이더의 실시간 가격으로 포지션 손익을 바로 다시 센다(없으면 거래소가 준 값). 기준이 마지막 체결가라 거래소 표시와 조금 다를 수 있다
function livePos(q) {
  const now = S.rows.get(q.symbol), p = now && !now.stale && now.price && q.entry ? now.price : null;
  return p ? { ...q, mark: p, upnl: (p - q.entry) * q.size * (q.side === "long" ? 1 : -1) } : q;
}
const myPos = () => (O.acct?.positions || []).filter((p) => p.symbol === O.sym);

// ---- 머리줄: 종목·가격·24시간 ------------------------------------------------------------
function head() {
  const r = S.rows.get(O.sym), el = $("odPx");
  el.textContent = r?.price != null ? px(r.price) : "-"; el.className = `odPx ${cls(r?.chg_24h ?? 0)}`;
  $("odChg").textContent = r ? pct(r.chg_24h) : ""; $("odChg").className = `odChg ${cls(r?.chg_24h ?? 0)}`;
  const left = r?.next_funding_ms ? Math.max(0, r.next_funding_ms - Date.now()) : null, two = (n) => String(Math.floor(n)).padStart(2, "0");
  const cd = left == null ? "-" : `${two(left / 3.6e6)}:${two(left % 3.6e6 / 6e4)}:${two(left % 6e4 / 1e3)}`;
  const st = (label, html) => `<div><small>${label}</small><span>${html}</span></div>`;
  $("odStats").innerHTML = !r ? '<span class="dim odNote">감시 대상이 아닌 종목은 가격·차트가 나오지 않습니다(호가와 주문은 됩니다).</span>'
    : st("24시간 거래대금", fmtUsd(r.turnover_24h)) + st("미결제약정", fmtUsd(r.oi_value))
      + st("펀딩비 / 정산까지", `<span class="${cls(r.funding)}">${r.funding != null ? (r.funding * 100).toFixed(4) + "%" : "-"}</span> / ${cd}`) + (r.stale ? st("상태", '<span class="down">데이터 지연</span>') : "");
  const lv = O.live;
  $("odLive").innerHTML = lv.private ? `<span class="up" title="실시간으로 받는 중">●${narrow() ? "" : " 실시간"}</span>` : `<span class="down" title="${esc(lv.error || "연결하는 중이거나 끊겼습니다")} — ${ACCT_SEC}초마다 다시 읽습니다">●${narrow() ? " 지연" : " 실시간 아님"}</span>`;
}

// ---- 차트 ------------------------------------------------------------------------------
const interval = () => (S.chart?.intervals.includes(O.iv) ? O.iv : S.chart?.default_interval);
const chartOn = () => !narrow() || recall("od_chart") === "1";      // 휴대폰에서는 차트를 접어 두고 [차트 보기]로 편다
function chartBox() { const on = chartOn(); $("odDesk").classList.toggle("nochart", !on); $("odChartTog").textContent = on ? "차트 ▴" : "차트 ▾"; return on; }
async function loadChart() {
  if (!chartBox()) { if (O.data) { O.data = null; O.seq++; O.chart.destroy(); } return; }
  if (!S.chart) return;
  const sym = O.sym, iv = interval(), seq = ++O.seq;
  $("odIv").innerHTML = S.chart.intervals.map((k) => `<button data-odiv="${k}"${k === iv ? ' class="on"' : ""}>${IV_LABEL[k] || k}</button>`).join("");
  $("odChartMsg").textContent = "차트를 불러오는 중…";
  try {
    const d = await api(`/api/klines?symbol=${sym}&interval=${iv}&limit=${S.chart.default_limit}`);
    if (seq !== O.seq || !visible()) return;
    O.data = d; O.chart.render(d, SHOW); entryLine();
    $("odChartMsg").textContent = d.bars.length ? "" : "표시할 봉이 없습니다";
  } catch (e) { if (seq === O.seq) { O.data = null; O.chart.destroy(); $("odLegend").textContent = ""; $("odChartMsg").textContent = `차트를 불러오지 못했습니다: ${e.message}`; } }
}
async function tailChart() {
  if (!visible() || !O.data || O.cbusy || document.hidden) return;
  const seq = O.seq; O.cbusy = true;
  try { const t = await api(`/api/klines?symbol=${O.sym}&interval=${O.data.interval}&limit=2`); if (seq === O.seq && O.data) O.chart.applyTail(t); }
  catch { /* 다음 차례에 다시 받는다 */ } finally { O.cbusy = false; }
}
function entryLine() { if (O.data) O.chart.setEntry(myPos()[0]?.entry ?? null); }      // 이 종목에 포지션이 있으면 진입가에 줄을 긋는다

// ---- 호가 ------------------------------------------------------------------------------
function renderBook() {
  if (O.down) { O.late = true; return; }      // 누르고 있는 동안 줄을 바꾸면 누른 것이 사라진다
  const b = O.book, r = S.rows.get(O.sym), n = narrow();
  if (!b || b.symbol !== O.sym) { $("odBook").innerHTML = '<div class="empty">호가를 받는 중…</div>'; return; }
  const acc = (rows) => { let s = 0; return rows.map(([p, q]) => [p, q, (s += q)]); }, rowsN = n ? BOOK_ROWS_NARROW : BOOK_ROWS;
  const asks = acc(b.asks.slice(0, rowsN)), bids = acc(b.bids.slice(0, rowsN)), max = Math.max(1e-12, asks.at(-1)?.[2] || 0, bids.at(-1)?.[2] || 0);
  const qty = (q) => (!n ? px(q) : q >= 1e6 ? `${(q / 1e6).toFixed(2)}M` : q >= 1e4 ? `${(q / 1e3).toFixed(1)}K` : String(+Number(q).toPrecision(5)));
  const line = (kind) => ([p, q, s]) => `<div class="odB ${kind}" data-odprice="${p}"><i style="width:${(s / max * 100).toFixed(1)}%"></i><span>${px(p)}</span><span>${qty(q)}</span><span>${px(s)}</span></div>`;
  const diff = asks[0] && bids[0] ? asks[0][0] - bids[0][0] : null;
  const gap = diff == null ? "-" : n ? px(diff) : `${px(diff)} (${(diff / bids[0][0] * 100).toFixed(3)}%)`;
  $("odBook").innerHTML = `<div class="odB head"><span>${n ? "가격" : "가격(USDT)"}</span><span>${n ? "수량" : `수량(${esc(coin(O.sym))})`}</span><span>누적</span></div>${[...asks].reverse().map(line("ask")).join("")}
    <div class="odMid"><b class="${cls(r?.chg_24h ?? 0)}">${r?.price != null ? px(r.price) : "-"}</b><small>${n ? "차이" : "매수·매도 차이"} ${gap}</small></div>${bids.map(line("bid")).join("")}`;
}

// ---- 주문 패널 ---------------------------------------------------------------------------
function renderPanel() {
  const a = O.acct, can = !!a?.can_trade, w = a?.wallet, limit = O.type === "limit";
  for (const b of $("odType").children) b.classList.toggle("on", b.dataset.odtype === O.type);
  $("odPriceRow").hidden = !limit; $("odTpSl").hidden = !O.tpsl; $("odTpSlOn").checked = O.tpsl;
  $("odBuy").disabled = $("odSell").disabled = !can;
  $("odNoTrade").hidden = !a || can;
  $("odAvail").textContent = w ? `${usd(w.available)} USDT` : "-";
  $("odWallet").innerHTML = w ? [["자산", usd(w.equity), ""], ["주문 가능", usd(w.available), ""], ["미실현 손익", usd(w.upnl), cls(w.upnl)], ["쓰는 증거금", usd(w.margin_used), ""]]
    .map(([k, v, c]) => `<div><span>${k}</span><b class="${c}">${v} <small>USDT</small></b></div>`).join("") : "";
  $("odLimit").textContent = a ? `한 번에 ${usd(a.limits.max_order_usdt, 0)} USDT · 배율 ${a.limits.max_leverage}배까지` : "";
  estimate();
}
function estimate() {      // 넣은 금액이 수량·증거금으로 얼마쯤인지(어림). 실제 값은 확인 창에서 서버가 계산해 보여 준다
  const amt = num("odAmount"), lev = num("odLev") || myPos()[0]?.leverage || null, p = O.type === "limit" ? num("odPrice") : S.rows.get(O.sym)?.price;
  $("odEst").textContent = amt && p ? `수량 약 ${px(amt / p)} ${coin(O.sym)}${lev ? ` · 증거금 약 ${usd(amt / lev)} USDT(${lev}배)` : ""}` : "";
}
function usePct(n) {
  const a = O.acct, lev = num("odLev") || myPos()[0]?.leverage;
  if (!a) return;
  if (!lev) { say("비율로 넣으려면 배율을 먼저 적어 주세요."); return $("odLev").focus(); }
  $("odAmount").value = Math.floor(Math.min(a.wallet.available * lev * n / 100 * PCTS_ROOM, a.limits.max_order_usdt) * 100) / 100;
  say(""); estimate();
}
function order(side) {
  return { symbol: O.sym, side, type: O.type, price: O.type === "limit" ? num("odPrice") : null, amount_usdt: num("odAmount"), leverage: num("odLev"),
    take_profit: O.tpsl ? num("odTp") : null, stop_loss: O.tpsl ? num("odSl") : null };
}

// ---- 창: 주문 확인 · 익절/손절 -------------------------------------------------------------
function renderModal() {
  const p = O.pre, s = O.stops, box = $("odModal");
  box.hidden = !(p || s); if (box.hidden) return;
  if (p) {
    const rows = [["종목·방향", `<b>${esc(p.symbol)}</b> <span class="ppTag ${p.side}">${SIDE[p.side]}</span> ${p.type === "market" ? "시장가" : "지정가"}`],
      ["가격", `${px(p.price)}${p.price_is_estimate ? ' <small class="dim">(지금 가격으로 어림 — 실제 체결가는 다를 수 있음)</small>' : ""}`],
      ["수량", `${px(p.qty)} ${esc(coin(p.symbol))}`], ["포지션 금액", `<b>${usd(p.notional_usdt)} USDT</b>`], p.leverage && ["배율 · 증거금", `${p.leverage}배 · ${usd(p.margin_usdt)} USDT`],
      p.take_profit && ["익절가", px(p.take_profit)], p.stop_loss && ["손절가", `${px(p.stop_loss)} <small class="down">(닿으면 약 −${usd(p.risk_usdt)} USDT)</small>`],
      ["예상 수수료", `${usd(p.fee_est_usdt)} USDT`], p.hedge_mode && ["포지션 방식", "양방향(헤지) 모드"]].filter(Boolean);
    $("odModalBox").innerHTML = `<h4>주문 확인 — 바이비트로 실제 주문이 나갑니다</h4><dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>
      ${p.stop_loss ? "" : '<p class="down" style="margin:10px 0 0">손절가 없이 나가는 주문입니다.</p>'}
      <div class="odBtns"><button id="odPlace" class="${p.side === "long" ? "odLong" : "odShort"}">${p.side === "long" ? "매수 / 롱" : "매도 / 숏"} 주문 보내기</button><button id="odAbort">취소</button></div>
      <p class="dim" style="margin:8px 0 0">${p.expires_sec}초 안에 눌러야 합니다.</p>`;
    return;
  }
  $("odModalBox").innerHTML = `<h4>${esc(s.symbol)} ${SIDE[s.side]} — 익절 / 손절</h4>
    <p class="dim" style="margin:0 0 10px">진입가 ${px(s.entry)} · 수량 ${px(s.size)}. 포지션 전체에 겁니다. 비워 두면 그대로 두고, 0 을 넣으면 지웁니다.</p>
    <label class="odF">익절가<input type="number" id="odSetTp" step="any" min="0" placeholder="${s.tp ? `지금 ${px(s.tp)}` : "없음"}"></label>
    <label class="odF">손절가<input type="number" id="odSetSl" step="any" min="0" placeholder="${s.sl ? `지금 ${px(s.sl)}` : "없음"}"></label>
    <div class="odBtns"><button id="odStopsSave" class="primary">확인</button><button id="odAbort">취소</button></div>`;
}

// ---- 아래: 포지션 · 걸린 주문 · 보낸 기록 (넓은 화면은 표, 휴대폰은 카드) ---------------------------
const kv = (items) => `<div class="odKv">${items.map(([k, v]) => `<div><small>${k}</small><span>${v}</span></div>`).join("")}</div>`;
const cards = (rows, empty) => (rows.length ? `<div class="odCards">${rows.join("")}</div>` : `<div class="empty">${empty}</div>`);
function renderTables() {
  if (O.down) { O.late = true; return; }
  const a = O.acct, can = !!a?.can_trade, pos = a?.positions || [], ord = a?.orders || [], n = narrow();
  $("odTabs").innerHTML = [["pos", `포지션(${pos.length})`], ["ord", `현재 주문(${ord.length})`], ["hist", "보낸 기록"]]
    .map(([k, t]) => `<button data-odtab="${k}"${O.tab === k ? ' class="on"' : ""}>${t}</button>`).join("");
  $("odPos").hidden = O.tab !== "pos"; $("odOrd").hidden = O.tab !== "ord"; $("odHist").hidden = O.tab !== "hist";
  if (!a) { $("odPos").innerHTML = `<div class="empty">${O.need ? "" : "계좌를 불러오는 중…"}</div>`; return; }
  const P = pos.map((q) => { const p = livePos(q), margin = p.value && p.leverage ? p.value / p.leverage : null; return { p, margin, roi: margin ? p.upnl / margin * 100 : null, key: `${esc(p.symbol)}|${p.side}` }; });
  const tags = (p) => `<span class="ppTag ${p.side}">${SIDE[p.side]}</span><span class="ppTag">${p.leverage ?? "-"}x</span>`;
  const tpsl = (p) => `<span class="up">${px(p.tp)}</span> / <span class="down">${px(p.sl)}</span>`;
  const noPos = "열려 있는 포지션이 없습니다.";
  $("odPos").innerHTML = n ? cards(P.map(({ p, margin, roi, key }) => `<div class="odCard ${p.side}${p.symbol === O.sym ? " open" : ""}">
      <div class="odCardH" data-odpick="${esc(p.symbol)}"><b>${esc(p.symbol)}</b>${tags(p)}</div>
      <div class="odPnl"><div><small>미실현 손익(USDT)</small><b class="${cls(p.upnl)}">${usd(p.upnl)}</b></div><div><small>수익률</small><b class="${cls(roi)}">${pct(roi)}</b></div></div>
      ${kv([["수량", px(p.size)], ["진입가", px(p.entry)], ["지금 가격", px(p.mark)], ["증거금(USDT)", usd(margin)], ["청산 예상가", `<span class="odLiq">${px(p.liq)}</span>`], ["익절 / 손절", tpsl(p)]])}
      ${can ? `<div class="odActs"><button data-odstops="${key}">익절·손절</button><button data-odclose="${key}|0.5">절반 정리</button><button data-odclose="${key}|1">시장가 전부</button></div>` : ""}</div>`), noPos)
    : tbl(["계약", "수량", "포지션 가치", "진입가", "지금 가격", "청산 예상가", "증거금", "미실현 손익(수익률)", "익절 / 손절", "정리"], P.map(({ p, margin, roi, key }) =>
      `<tr class="ppPos ${p.side}${p.symbol === O.sym ? " open" : ""}" data-odpick="${esc(p.symbol)}"><td><b class="big">${esc(p.symbol)}</b>${tags(p)}</td>
      <td class="${cls(p.side === "long" ? 1 : -1)}">${px(p.size)}</td><td>${usd(p.value)}</td><td>${px(p.entry)}</td><td>${px(p.mark)}</td><td class="odLiq">${px(p.liq)}</td><td>${usd(margin)}</td>
      <td><b class="${cls(p.upnl)}">${usd(p.upnl)} USDT</b> <span class="${cls(roi)}">(${pct(roi)})</span></td>
      <td>${tpsl(p)}${can ? ` <button data-odstops="${key}">설정</button>` : ""}</td>
      <td>${can ? `<button data-odclose="${key}|0.5">절반</button> <button data-odclose="${key}|1">시장가 전부</button>` : ""}</td></tr>`), noPos);
  const otags = (o) => `<span class="ppTag ${o.side || ""}">${o.side === "long" ? "매수" : "매도"}</span>${o.reduce_only ? '<span class="ppTag">정리 전용</span>' : ""}`;
  const cancel = (o) => (can ? `<button data-odcancel="${esc(o.symbol)}|${esc(o.order_id)}">취소</button>` : "");
  const noOrd = "걸려 있는 주문이 없습니다.";
  $("odOrd").innerHTML = n ? cards(ord.map((o) => `<div class="odCard ${o.side || ""}"><div class="odCardH"><b>${esc(o.symbol)}</b>${otags(o)}<span class="odCardR">${cancel(o)}</span></div>
      ${kv([["주문가", px(o.price)], ["수량(체결)", `${px(o.qty)} (${px(o.filled)})`], ["발동가", px(o.trigger)], ["방식", esc(o.stop_type || o.type || "-")], ["상태", esc(o.status || "-")], ["올린 시각", when(o.created_ms)]])}</div>`), noOrd)
    : tbl(["계약", "방식", "주문가", "수량(체결)", "발동가", "상태", "올린 시각", ""], ord.map((o) =>
      `<tr><td><b>${esc(o.symbol)}</b>${otags(o)}</td>
      <td>${esc(o.stop_type || o.type || "-")}</td><td>${px(o.price)}</td><td>${px(o.qty)} (${px(o.filled)})</td><td>${px(o.trigger)}</td><td>${esc(o.status || "-")}</td><td>${when(o.created_ms)}</td>
      <td>${cancel(o)}</td></tr>`), noOrd);
  const H = O.hist.map((h) => {
    let q = {}; try { q = JSON.parse(h.request); } catch { /* 그대로 둔다 */ }
    const what = [q.side && (q.side === "Buy" ? "매수" : "매도"), q.orderType, q.qty && `수량 ${q.qty}`, q.price && `가격 ${q.price}`, q.takeProfit && `익절 ${q.takeProfit}`, q.stopLoss && `손절 ${q.stopLoss}`,
      q.reduceOnly && "정리 전용", q.order_id && `주문 ${String(q.order_id).slice(0, 8)}…`, q.leverage && `${q.leverage}배`].filter(Boolean).join(" · ");
    return { h, what };
  });
  const noHist = "아직 이 화면에서 보낸 주문이 없습니다.";
  $("odHist").innerHTML = n ? cards(H.map(({ h, what }) => `<div class="odCard"><div class="odCardH"><b>${ACT[h.action] || esc(h.action)} · ${esc(h.symbol)}</b><span class="odCardR dim">${when(h.ts)}</span></div>
      <p>${esc(what)}</p><p class="${h.ok ? "up" : "down"}">${h.ok ? "거래소 접수" : esc(h.result)}</p></div>`), noHist)
    : tbl(["시각", "종류", "종목", "보낸 내용", "결과"], H.map(({ h, what }) =>
      `<tr><td>${when(h.ts)}</td><td>${ACT[h.action] || esc(h.action)}</td><td>${esc(h.symbol)}</td><td class="ppWrap">${esc(what)}</td><td class="ppWrap ${h.ok ? "up" : "down"}">${h.ok ? "거래소 접수" : esc(h.result)}</td></tr>`), noHist);
}
function renderAcct() { $("odNeed").hidden = !O.need; if (O.need) $("odNeedText").textContent = O.need; renderPanel(); renderTables(); entryLine(); head(); }

// ---- 불러오기 · 실시간 --------------------------------------------------------------------
async function loadAcct() {
  if (O.busy) return;
  try {
    O.acct = await api("/api/trade/account"); O.need = null;
    O.hist = (await api("/api/trade/history")).items;
  } catch (e) { if (!O.acct) O.need = e.message; else say(e.message); }
  renderAcct(); stream();
}
async function loadBook() {
  if (!visible() || document.hidden || O.live.book) return;      // 실시간으로 받고 있으면 묻지 않는다
  try { O.book = await api(`/api/trade/book?symbol=${encodeURIComponent(O.sym)}`); renderBook(); } catch { /* 다음 차례에 다시 받는다 */ }
}
// 실시간 통로: 이 메뉴가 보이는 동안만 열어 둔다. 종목을 바꾸면 그 종목 호가로 다시 연다. 끊기면 브라우저가 알아서 다시 붙는다.
function stream() {
  const want = visible() && O.acct ? O.sym : null;
  if (want === O.esSym) return;
  O.es?.close(); O.es = null; O.esSym = want; O.live = { book: false, private: false, error: null };
  if (!want) return;
  const es = O.es = new EventSource(`/api/trade/stream?symbol=${encodeURIComponent(want)}`);
  const hear = (name, fn) => es.addEventListener(name, (e) => { if (O.es === es) fn(JSON.parse(e.data)); });
  hear("book", (b) => { O.book = b; renderBook(); });
  hear("account", (a) => { O.acct = a; if (!$("odPos").contains(document.activeElement)) renderAcct(); });
  hear("status", (s) => { O.live = s; head(); });
  hear("fail", (x) => say(x.message));
  hear("denied", () => { es.close(); O.es = null; });
  es.onerror = () => { if (O.es === es) { O.live = { book: false, private: false, error: null }; head(); } };
}
async function act(fn, done) {
  if (O.busy) return;
  O.busy = true; say("");
  try { const r = await fn(); if (done) say(typeof done === "function" ? done(r) : done, true); }
  catch (e) { say(e.message); }
  finally { O.busy = false; }
}
const refresh = () => { O.busy = false; return loadAcct(); };
function pick(sym) {
  sym = (sym || "").trim().toUpperCase(); if (!sym) return;
  sym = sym.endsWith("USDT") ? sym : `${sym}USDT`;
  $("odSym").value = sym;
  if (sym === O.sym) return;
  O.sym = sym; O.book = null; O.pre = null; O.stops = null; remember("od_sym", sym);
  $("odPrice").value = ""; $("odTp").value = ""; $("odSl").value = "";
  head(); renderBook(); renderModal(); renderAcct(); stream(); loadBook(); loadChart();
}

// 손실 지킴이의 [손절 넣기]: 손절가를 채운 창만 띄운다. [확인]을 눌러야 나간다
function openStops(symbol, side, sl) {
  const p = O.acct?.positions.find((x) => x.symbol === symbol && x.side === side);
  if (!p || !O.acct.can_trade) return say(p ? "지금 키로는 손절가를 걸 수 없습니다." : "열려 있는 포지션이 아닙니다.");
  O.pre = null; O.stops = p; renderModal(); $("odSetSl").value = sl; $("odSetSl").focus();
}

export function init() {
  guard.init(openStops);
  O.chart = new SymbolChart($("odChart"), $("odLegend"));
  $("odSym").addEventListener("change", (e) => pick(e.target.value));
  $("odSym").addEventListener("focus", (e) => e.target.select());
  $("odTpSlOn").addEventListener("change", (e) => { O.tpsl = e.target.checked; renderPanel(); });
  for (const id of ["odAmount", "odLev", "odPrice"]) $(id).addEventListener("input", estimate);
  $("view-order").addEventListener("click", async (e) => {
    const t = e.target, d = t.dataset || {};
    if (d.odiv) { O.iv = d.odiv; remember("od_iv", d.odiv); return loadChart(); }
    if (d.odtype) { O.type = d.odtype; return renderPanel(); }
    if (d.odpct) return usePct(Number(d.odpct));
    if (d.odtab) { O.tab = d.odtab; return renderTables(); }
    if (t.id === "odChartTog") { remember("od_chart", chartOn() ? "0" : "1"); return loadChart(); }
    if (t.id === "odLast") { const p = S.rows.get(O.sym)?.price ?? O.book?.bids[0]?.[0]; if (p != null) { $("odPrice").value = p; estimate(); } return; }
    const hit = t.closest("[data-odprice]"); if (hit) { O.type = "limit"; $("odPrice").value = hit.dataset.odprice; return renderPanel(); }
    if (t.id === "odBuy" || t.id === "odSell") return act(async () => { O.pre = await send("/api/trade/preview", order(t.id === "odBuy" ? "long" : "short")); renderModal(); });
    if (t.id === "odAbort" || t.id === "odModal") { O.pre = null; O.stops = null; return renderModal(); }
    if (t.id === "odPlace") { const tok = O.pre?.token; O.pre = null; renderModal();
      return act(async () => { const r = await send("/api/trade/place", { token: tok }); await refresh(); return r; }, (r) => `주문을 보냈습니다(${r.sent.symbol} ${SIDE[r.sent.side]} ${px(r.sent.qty)}). 체결 여부는 아래 표에서 확인하세요.`); }
    if (d.odstops) { const [symbol, side] = d.odstops.split("|"), p = O.acct.positions.find((x) => x.symbol === symbol && x.side === side);
      if (p) { O.stops = p; renderModal(); $("odSetTp").focus(); } return; }
    if (t.id === "odStopsSave") { const s = O.stops, tp = num("odSetTp"), sl = num("odSetSl"); O.stops = null; renderModal();
      if (tp == null && sl == null) return;
      return act(async () => { await send("/api/trade/stops", { symbol: s.symbol, side: s.side, take_profit: tp, stop_loss: sl }); await refresh(); }, "익절가·손절가를 바꿨습니다."); }
    if (d.odclose) { const [symbol, side, frac] = d.odclose.split("|");
      if (!confirm(`${symbol} ${SIDE[side]} 포지션을 ${frac === "1" ? "전부" : "절반"} 시장가로 정리할까요? 실제 주문이 나갑니다.`)) return;
      return act(async () => { const r = await send("/api/trade/close", { symbol, side, frac: Number(frac) }); await refresh(); return r; }, (r) => `정리 주문을 보냈습니다(수량 ${px(r.qty)}).`); }
    if (d.odcancel) { const [symbol, order_id] = d.odcancel.split("|");
      return act(async () => { await send("/api/trade/cancel", { symbol, order_id }); await refresh(); }, "주문을 취소했습니다."); }
    const row = t.closest("[data-odpick]"); if (row && !t.closest("button")) return pick(row.dataset.odpick);      // 포지션 줄을 누르면 그 종목으로 바꾼다
  });
  // 누르고 있는 동안에는 호가·표를 다시 그리지 않는다(다시 그리면 누른 줄이 바뀌어 눌림이 사라진다). 손을 떼면 밀린 것을 그린다
  $("view-order").addEventListener("pointerdown", () => { O.down = true; });
  for (const ev of ["pointerup", "pointercancel"]) window.addEventListener(ev, () => { O.down = false; if (O.late) setTimeout(() => { if (O.down) return; O.late = false; renderBook(); renderTables(); }, 60); });
  NARROW.addEventListener("change", () => { if (visible()) { renderBook(); renderTables(); loadChart(); } });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && visible() && !$("odModal").hidden) { O.pre = null; O.stops = null; renderModal(); } });
  on("rows", (rows) => { if (!visible()) return; const r = rows.find((x) => x.symbol === O.sym); if (r) { head(); if (O.data) O.chart.setPrice(r.price); } });
  setInterval(() => { if (visible() && !document.hidden && !O.live.private) loadAcct(); }, ACCT_SEC * 1000);
  setInterval(() => {      // 다른 메뉴로 가면 통로와 차트를 닫는다. 보이는 동안은 손익·남은 시간을 실시간 가격으로 다시 센다
    stream();
    if (!visible()) { if (O.data) { O.data = null; O.seq++; O.chart.destroy(); } return; }
    head(); if (O.book) renderBook();
    if (O.acct?.positions.length && O.tab === "pos" && !$("odPos").contains(document.activeElement)) renderTables();
  }, 1000);
  setInterval(loadBook, BOOK_MS);
  setInterval(tailChart, 4000);
}
export function show() {
  $("odSymList").innerHTML = [...S.rows.keys()].sort().map((s) => `<option value="${s}">`).join("");
  $("odSym").value = O.sym;
  head(); renderBook(); renderAcct(); loadAcct(); loadBook(); loadChart(); guard.load();
}
