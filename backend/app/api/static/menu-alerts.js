// 알림: 휴대폰으로 보낸 알림만 모아 본다(최근 것부터). 줄을 누르면 그 코인(또는 AI투자조언)으로 간다.
import { $, api, esc } from "./util.js";
import { on } from "./state.js";

const TZ = "Asia/Seoul";
let timer = null;
const day = (ms) => new Date(ms).toLocaleDateString("ko-KR", { timeZone: TZ, month: "long", day: "numeric", weekday: "short" });
const time = (ms) => new Date(ms).toLocaleTimeString("ko-KR", { timeZone: TZ, hour12: false, hour: "2-digit", minute: "2-digit" });

function sentTag(a) {
  if (a.sent == null) return '<span class="dim">이전 기록(전달 여부 기록 없음)</span>';
  if (a.sent > 0) return `<span class="up">기기 ${a.sent}대 전달</span>${a.failed ? ` <span class="down">· ${a.failed}대 실패</span>` : ""}`;
  return `<span class="down">전달된 기기 없음</span>${a.radar ? ' <span class="dim">(레이더 신호 받기를 켠 기기 없음)</span>' : ""}`;
}

function render(d) {
  const items = d.items, p = d.push || {};
  $("alCount").textContent = items.length ? `최근 ${items.length}건` : "";
  $("alNotice").textContent = p.enabled === false ? "서버 푸시가 꺼져 있어 알림을 보내지 못합니다." : "";
  if (!items.length) { $("alList").innerHTML = '<div class="card"><div class="empty">아직 보낸 알림이 없습니다.</div></div>'; return; }
  let last = "", h = "";
  for (const a of items) {
    const d0 = day(a.ts);
    if (d0 !== last) { h += `${last ? "</div>" : ""}<div class="card alDay"><h4>${d0}</h4>`; last = d0; }
    const body = String(a.body || "").replace("\n(관측값, 매매 권유 아님)", "");
    h += `<a class="alRow" href="${esc((a.url || "/#/alerts").replace(/^\//, ""))}"><span class="alTime">${time(a.ts)}</span>
      <span class="alMain"><b>${esc(a.title)}</b>${a.radar ? ' <span class="pill">레이더</span>' : ""}<br><span>${esc(body)}</span><br><span class="alSent">${sentTag(a)}</span></span></a>`;
  }
  $("alList").innerHTML = h + "</div>";
}

async function load() {
  try { render(await api("/api/alerts")); }
  catch (e) { $("alList").innerHTML = `<div class="card"><div class="empty">알림 기록을 불러오지 못했습니다: ${esc(e.message)}</div></div>`; }
}

export function show() { load(); }

$("alReload").addEventListener("click", load);
on("signals", (evs) => {                       // 새 알림이 울리면 조금 뒤(전송이 끝난 뒤) 다시 읽는다
  if (!$("view-alerts").classList.contains("on") || !evs.some((e) => e.notify)) return;
  clearTimeout(timer); timer = setTimeout(load, 4000);
});
