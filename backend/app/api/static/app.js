// 진입점: 실시간 연결(SSE), 탭 전환, 연결 상태 표시. 메뉴별 화면은 menu-*.js, 코인 상세는 detail.js.
import { $, kst } from "./util.js";
import { S, on, emit } from "./state.js";
import * as home from "./menu-home.js";
import * as radar from "./menu-radar.js";
import * as calendar from "./menu-calendar.js";
import * as ta from "./menu-ta.js";
import * as conditions from "./menu-conditions.js";
import * as trades from "./menu-trades.js";
import * as advice from "./menu-advice.js";
import * as alerts from "./menu-alerts.js";
import * as paper from "./menu-paper.js";
import * as diary from "./menu-diary.js";
import * as club from "./menu-club.js";
import * as journal from "./menu-journal.js";
import * as order from "./menu-order.js";
import * as detail from "./detail.js";
import * as push from "./push.js";
import * as account from "./account.js";

const VIEWS = { home, radar, calendar, ta, conditions, trades, advice, paper, order, journal, diary, club, alerts };
let current = null, lastTab = "#/home", ready = false;

function route() {
  const h = location.hash || "#/home";
  const m = h.match(/^#\/s\/([A-Z0-9]+)$/i);
  const tab = m ? "detail" : (h.slice(2) in VIEWS ? h.slice(2) : "home");
  if (current === "detail") detail.hide();
  for (const el of document.querySelectorAll(".view")) el.classList.toggle("on", el.id === `view-${tab}`);
  for (const a of document.querySelectorAll("#tabs a")) a.classList.toggle("on", a.dataset.tab === (m ? lastTab.slice(2) : tab));
  current = tab;
  if (m) { if (ready) { home.remember(m[1].toUpperCase()); detail.show(m[1].toUpperCase(), lastTab); } }
  else { lastTab = `#/${tab}`; document.title = "Coin Radar"; VIEWS[tab].show(); }
}

function renderStatus(s) {
  if (!s) return;
  const conns = s.connections.length, pills = [], lag = s.lag_ms, sy = s.sync, c = s.ws_rest_check;
  const wsOk = s.connected === conns && conns > 0;
  pills.push(`<span class="pill ${wsOk ? "ok" : "bad"}">WS ${s.connected}/${conns}</span>`);
  pills.push(`<span class="pill">${s.symbols}종목 · ${s.msgs_per_sec}건/초</span>`);
  if (lag && lag.p50 != null) pills.push(`<span class="pill ${lag.p95 > 2000 ? "warn" : "ok"}">지연 p50 ${(lag.p50 / 1000).toFixed(2)}s · p95 ${(lag.p95 / 1000).toFixed(2)}s</span>`);
  pills.push(`<span class="pill ${s.stale ? "warn" : "ok"}">지연 종목 ${s.stale}</span>`);
  pills.push(`<span class="pill ${s.triggered ? "warn" : ""}">기준 넘음 ${s.triggered}</span>`);
  pills.push(`<span class="pill ${sy.last_error ? "bad" : sy.running ? "warn" : "ok"}" title="${sy.last_error || ""}">` +
    (sy.running ? "REST 동기화 중…" : sy.last_end_ms ? `동기화 ${kst(sy.last_end_ms)}` : "동기화 대기") + "</span>");
  if (s.oi_warm.total && s.oi_warm.done < s.oi_warm.total) pills.push(`<span class="pill warn">OI 이력 준비 ${s.oi_warm.done}/${s.oi_warm.total}</span>`);
  if (c.checked) pills.push(`<span class="pill ${c.mismatch ? "bad" : "ok"}" title="WS 확정 1시간봉 vs REST">WS/REST 일치 ${c.match}/${c.checked}</span>`);
  if (s.clock_offset_ms != null && Math.abs(s.clock_offset_ms) >= 500)
    pills.push(`<span class="pill warn">서버 시계 ${s.clock_offset_ms > 0 ? "+" : ""}${(s.clock_offset_ms / 1000).toFixed(1)}s</span>`);
  pills.push(`<span class="pill">기준선 ${kst(s.baseline_as_of)}</span>`);
  $("pills").innerHTML = pills.join("");
  const bad = !wsOk || sy.last_error || c.mismatch, warn = s.stale > 0 || (lag && lag.p95 > 2000);
  $("conn").className = bad ? "bad" : warn ? "warn" : "ok";
  $("connText").textContent = bad ? "연결 문제" : warn ? `실시간 · 지연 종목 ${s.stale}` : "실시간";
}

// 화면이 열려 있을 때의 알림. 이 기기가 푸시를 받고 있으면 같은 알림이 두 번 뜨지 않게 푸시에 맡긴다.
function notify(evs) {
  if (S.pushOn || !("Notification" in window) || Notification.permission !== "granted") return;
  for (const ev of evs.filter((e) => e.notify)) {
    try { new Notification(`${ev.symbol} · ${S.labels[ev.rule] || ev.rule}`, { body: ev.message + " (관측값, 매매 권유 아님)", tag: ev.symbol }); }
    catch { /* 일부 휴대폰 브라우저는 화면 안에서 직접 알림을 못 띄운다 */ }
  }
}

// 보고 있지 않은 창(최소화 · 다른 탭 · 완전히 가려짐)에는 시세 표를 보내지 말라고 서버에 알린다. 신호와 알림은 계속 온다.
// 잠깐 가려진 것은 치지 않는다. 다시 보면 서버가 지금 값을 통째로 보내 준다.
const REST_AFTER_MS = 5000;
let streamId = null, resting = false, telling = false, restTimer = 0;
async function tellView(hidden) {
  const id = streamId; if (!id || telling || resting === hidden) return;
  telling = true;                                       // 한 번에 하나씩: 가렸다 바로 다시 볼 때 순서가 뒤바뀌지 않게
  const r = await fetch("/api/stream/view", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id, hidden }) }).catch(() => null);
  telling = false;
  if (id !== streamId) return watchView();              // 그사이 새로 연결됐다
  if (r?.ok) { resting = hidden; return watchView(); }
  if (!hidden) { source.close(); connect(); }           // 다시 보는데 알리지 못했으면 새로 연결해 지금 값을 받는다
}
function watchView() {
  clearTimeout(restTimer);
  if (document.hidden) restTimer = setTimeout(() => tellView(true), REST_AFTER_MS); else tellView(false);
}
document.addEventListener("visibilitychange", watchView);

let source = null;
function connect() {
  const es = source = new EventSource("/api/stream");
  es.addEventListener("snapshot", (e) => {
    const d = JSON.parse(e.data);
    streamId = d.stream; resting = false; watchView();
    Object.assign(S, { labels: d.labels, rows: new Map(d.rows.map((r) => [r.symbol, r])), events: d.events, watch: d.watch || [], chart: d.chart, status: d.status,
      conditions: d.conditions || [], watchGroups: d.watch_groups || [] });
    renderStatus(d.status); emit("snapshot", d); emit("watch", S.watch);
    if (!ready) { ready = true; route(); }
  });
  es.addEventListener("watch", (e) => { S.watch = JSON.parse(e.data) || []; emit("watch", S.watch); });
  es.addEventListener("rows", (e) => { const rows = JSON.parse(e.data); for (const r of rows) S.rows.set(r.symbol, r); emit("rows", rows); });
  es.addEventListener("signals", (e) => { const evs = JSON.parse(e.data).reverse(); S.events = evs.concat(S.events).slice(0, 1000); emit("signals", evs); notify(evs); });
  es.addEventListener("advisor", (e) => emit("advisor", JSON.parse(e.data)));
  es.addEventListener("advice", (e) => emit("advice", JSON.parse(e.data)));
  es.addEventListener("status", (e) => { S.status = JSON.parse(e.data); renderStatus(S.status); });
  es.onerror = () => { $("conn").className = "bad"; $("connText").textContent = "연결 끊김 — 재시도 중";
    fetch("/api/health").then((r) => { if (r.status === 401) location.href = "/login"; }).catch(() => {}); };
}

for (const v of Object.values(VIEWS)) v.init();
detail.init();
$("conn").addEventListener("click", () => { $("connPop").hidden = !$("connPop").hidden; });
document.addEventListener("click", (e) => { if (!e.target.closest("#conn, #connPop")) $("connPop").hidden = true; });
account.init();
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && current === "detail") location.hash = lastTab; });
window.addEventListener("hashchange", route);
route(); connect(); push.init();
