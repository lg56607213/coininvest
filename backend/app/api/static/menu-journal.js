// 투자일지: 바이비트 API 키로 내 거래(끝난 포지션)를 가져와 기록하고, 건마다 복기 메모를 붙인다. 통계는 거래소가 준 값 그대로의 실측이다.
// 주문은 [주문] 메뉴(menu-order.js)에서 따로 낸다. 여기는 끝난 거래의 기록·통계·복기만 둔다.
import { $, api, esc } from "./util.js";
import { openSymbol } from "./state.js";

const TZ = "Asia/Seoul";
const SIDE = { long: "롱", short: "숏" };
const J = { v: null, tab: "log", days: 0, open: new Set(), busy: false };
const when = (ms) => (ms ? new Date(ms).toLocaleString("ko-KR", { timeZone: TZ, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "-");
const usd = (n, d = 2) => (n == null ? "-" : `${n < 0 ? "−" : ""}${Math.abs(n).toLocaleString("ko-KR", { maximumFractionDigits: d })}`);
const pct = (n) => (n == null ? "-" : `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(2)}%`);
const cls = (n) => (n > 0 ? "up" : n < 0 ? "down" : "");
const px = (n) => (n == null ? "-" : String(+Number(n).toPrecision(7)));
const tbl = (head, rows, empty) => (rows.length ? `<div class="ppScroll"><table class="pp"><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`
  : `<div class="empty">${empty}</div>`);
const send = (path, data, method = "POST") => api(path, { method, headers: { "Content-Type": "application/json", "X-Requested-With": "coin-radar" }, body: JSON.stringify(data ?? {}) });
function say(text, ok) { const el = $("jnMsg"); el.textContent = text; el.className = ok ? "up" : text ? "down" : "dim"; }

// ---- 키 연결 ---------------------------------------------------------------------------
function renderKey(v) {
  const s = v.status, ip = v.server_ip;
  if (!s.connected) {
    if ($("jnApiKey")) return;      // 입력하는 중에 다시 그려 지우지 않는다
    $("jnKey").innerHTML = `<h4>바이비트 연결</h4>
      <p style="margin:0 0 8px">바이비트 → 계정 → <b>API 관리</b>에서 키를 만들어 아래에 넣으면 거래 내역을 자동으로 가져옵니다(처음에는 최근 ${v.backfill_days}일, 그 뒤 ${v.sync_min}분마다).</p>
      <ul class="jnList"><li><b>기록만 볼 때</b>: 권한을 <b>읽기 전용</b>으로 만드세요. 주문·출금이 아예 되지 않는 키입니다.</li>
        ${v.allow_trade_key ? `<li><b>[주문] 메뉴에서 주문도 낼 때</b>: 읽기·쓰기 + <b>계약 거래(주문·포지션)</b> 권한만 켜고, IP 제한에 <b>${esc(ip)}</b> 만 넣으세요. 이 서버 밖에서는 쓸 수 없는 키가 됩니다.</li>` : ""}
        <li><b>지갑(출금·이체) 권한은 켜지 않는 것을 권합니다.</b> 코인인베스트는 출금·이체를 하지 않지만, 그 권한이 있는 키는 새어 나갔을 때 피해가 커집니다. IP 를 묶지 않은 키는 바이비트가 90일 뒤 만료시킵니다${ip ? ` — 읽기 전용 키도 ${esc(ip)} 에 묶어 두면 만료되지 않습니다` : ""}.</li>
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

// ---- 불러오기 ---------------------------------------------------------------------------
function render(v) {
  J.v = v;
  renderKey(v); kpi(v);
  $("jnTabs").innerHTML = [["log", `거래 기록(${v.total_rows})`], ["stats", "통계"]].map(([k, t]) => `<button data-jntab="${k}"${J.tab === k ? ' class="on"' : ""}>${t}</button>`).join("");
  $("jnLog").hidden = J.tab !== "log"; $("jnStats").hidden = J.tab !== "stats";
  if (J.tab === "log" && !$("jnLog").contains(document.activeElement)) renderLog(v);      // 메모를 적는 중에는 다시 그리지 않는다
  if (J.tab === "stats") renderStats(v);
  $("jnToOrder").hidden = !(v.trade_open && v.status.connected);
}
async function load() {
  try { render(await api(`/api/journal${J.days ? `?days=${J.days}` : ""}`)); } catch (e) { say(e.message); }
}
async function act(fn, done) {
  if (J.busy) return;
  J.busy = true; say("");
  try { const r = await fn(); if (done) say(typeof done === "function" ? done(r) : done, true); }
  catch (e) { say(e.message); }
  finally { J.busy = false; }
}

export function init() {
  $("jnDays").addEventListener("change", (e) => { J.days = Number(e.target.value); load(); });
  $("jnReload").addEventListener("click", () => act(async () => { const v = await send("/api/journal/sync"); render(v); return v.synced; }, (r) => `가져왔습니다 — 새 거래 ${r.new}건`));
  $("view-journal").addEventListener("click", async (e) => {
    const t = e.target, d = t.dataset || {};
    if (t.id === "jnKeySave") return act(async () => { const v = await send("/api/journal/key", { api_key: $("jnApiKey").value, api_secret: $("jnApiSecret").value }, "PUT"); $("jnKey").innerHTML = ""; render(v); }, "연결했습니다.");
    if (t.id === "jnKeyDrop") { if (confirm("저장된 바이비트 키를 지울까요? 이미 가져온 거래 기록과 메모는 남습니다.")) act(async () => { const v = await send("/api/journal/key", null, "DELETE"); $("jnKey").innerHTML = ""; render(v); }, "키를 지웠습니다."); return; }
    if (d.jntab) { J.tab = d.jntab; return render(J.v); }
    if (d.jnsave) { const box = t.closest(".jnRev");
      return act(async () => { await send("/api/journal/note", { order_id: d.jnsave, note: box.querySelector("textarea").value, tags: [...box.querySelectorAll("input:checked")].map((i) => i.value) }, "PUT"); document.activeElement?.blur(); await load(); }, "복기를 저장했습니다."); }
    if (d.jnchart) return openSymbol(d.jnchart);
    const tr = t.closest("tr[data-jnid]");
    if (tr && !t.closest("button")) { const id = tr.dataset.jnid; J.open.has(id) ? J.open.delete(id) : J.open.add(id); tr.classList.toggle("open"); tr.nextElementSibling.hidden = !J.open.has(id); }
  });
}
export function show() { load(); }
