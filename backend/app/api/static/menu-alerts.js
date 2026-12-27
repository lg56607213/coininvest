// 알림: 이 기기 알림 켜기·끄기(push.js 의 pushCard), 받을 알림 종류, 사용자조건 자동 조회 간격, 휴대폰으로 보낸 알림 기록(최근 것부터).
import { $, api, esc, postJSON } from "./util.js";
import { on } from "./state.js";

const TZ = "Asia/Seoul";
let timer = null;
const day = (ms) => new Date(ms).toLocaleDateString("ko-KR", { timeZone: TZ, month: "long", day: "numeric", weekday: "short" });
const time = (ms) => new Date(ms).toLocaleTimeString("ko-KR", { timeZone: TZ, hour12: false, hour: "2-digit", minute: "2-digit" });

function sentTag(a) {
  if (a.sent == null) return '<span class="dim">이전 기록(전달 여부 기록 없음)</span>';
  return `<span class="up">기기 ${a.sent}대 전달</span>${a.failed ? ` <span class="down">· ${a.failed}대 실패</span>` : ""}`;
}

function settings(d) {
  const lim = d.auto, box = $("alSet");
  if (document.activeElement && box.contains(document.activeElement) && document.activeElement.tagName === "INPUT" && document.activeElement.type === "number") return;   // 입력 중이면 덮어쓰지 않는다
  const kinds = d.kinds.map((k) => `<label class="chk"><input type="checkbox" data-alkind="${k.key}" ${k.on ? "checked" : ""}> ${esc(k.name)}</label>`).join("");
  const conds = d.conds.map((c) => {
    const last = c.last_ms ? `마지막 확인 ${time(c.last_ms)} · ${c.last_error ? `<span class="down">실패: ${esc(c.last_error)}</span>` : c.last_found ? `<span class="up">${c.last_found}종목</span>` : "조회 없음"}` : (c.enabled ? "첫 확인 대기" : "");
    return `<div class="alCond"><label class="chk"><input type="checkbox" data-alcond="${esc(c.id)}" data-f="enabled" ${c.enabled ? "checked" : ""}> <b>${esc(c.name)}</b></label>
      <label><input type="number" data-alcond="${esc(c.id)}" data-f="interval_min" value="${c.interval_min}" min="${lim.min_interval_min}" max="${lim.max_interval_min}" step="1" inputmode="numeric">분마다</label>
      <label class="chk"><input type="checkbox" data-alcond="${esc(c.id)}" data-f="notify_empty" ${c.notify_empty ? "checked" : ""}> 없을 때도 "조회 없음" 알림</label>
      <span class="dim alCondInfo">${esc(c.desc)}${last ? `<br>${last}` : ""}</span></div>`; }).join("");
  box.innerHTML = `<h4>받을 알림 고르기 (모든 기기 공통)</h4><div class="alKinds">${kinds}</div>
    <p class="dim" style="margin:4px 0 10px">레이더 특이 신호는 위 "이 기기 알림"의 체크로 기기마다 켜고 끕니다. 전부 끄고 사용자조건 알림만 받을 수도 있습니다.</p>
    <h4>사용자조건 자동 조회 — 조건마다 켜고 간격(분)을 넣으세요</h4>
    ${lim.enabled ? conds || '<div class="empty">저장된 조건이 없습니다.</div>' : '<div class="empty">서버 설정에서 자동 조회가 꺼져 있습니다.</div>'}
    <p class="dim" style="margin:8px 0 0">정한 간격마다 서버가 조건을 조회해, 맞는 종목이 있으면 종목을, 없으면 "조회 없음"을 알립니다. 서버 자체 계산이라 AI 사용료가 붙지 않습니다.<span id="alSetMsg" class="down"></span></p>`;
}

async function saveKind(el) {
  try { await postJSON("/api/alerts/kind", { kind: el.dataset.alkind, on: el.checked }); } catch (e) { el.checked = !el.checked; $("alSetMsg").textContent = " " + e.message; }
}

async function saveCond(el) {
  const f = el.dataset.f, v = f === "interval_min" ? Number(el.value) : el.checked;
  try { await postJSON(`/api/alerts/cond/${el.dataset.alcond}`, { [f]: v }); $("alSetMsg").textContent = ""; if (f !== "interval_min") load(); }
  catch (e) { $("alSetMsg").textContent = " " + e.message; if (f !== "interval_min") el.checked = !el.checked; }
}

const LV_END = { fired: '<span class="up">닿음</span>', broken: "깨지는 가격을 먼저 지남", expired: "시한 지남" };

function levels(d) {
  const row = (a, right) => `<div class="alCond"><b>${esc(a.symbol.replace(/USDT$/, ""))} ${a.side === "long" ? "롱" : "숏"}</b><span>${esc(a.where)}</span>
    ${a.stop != null ? `<span class="dim">깨지는 가격 ${esc(a.stop)}</span>` : ""}${right}${a.note ? `<span class="dim alCondInfo">${esc(a.note)}</span>` : ""}</div>`;
  const now = d.items.map((a) => row(a, `<span class="dim">${day(a.expires_ms)} ${time(a.expires_ms)}까지</span><button data-allevel="${a.id}">그만 보기</button>`)).join("");
  const past = d.recent.map((a) => row(a, `<span class="dim">${day(a.done_ms)} ${time(a.done_ms)}</span><span>${LV_END[a.state]}</span>`)).join("");
  $("alLevels").innerHTML = `<h4>가격 도달 알림</h4>${now || '<div class="empty">지금 감시 중인 가격이 없습니다.</div>'}
    ${past ? `<details><summary>끝난 것 ${d.recent.length}건</summary>${past}</details>` : ""}<span id="alLvMsg" class="down"></span>`;
  $("alLevels").hidden = !now && !past;
}

async function loadLevels() {
  try { levels(await api("/api/price-alerts")); } catch { $("alLevels").hidden = true; }      // 서버에서 꺼 두면 칸을 보이지 않는다
}

async function cancelLevel(id) {
  try { await api(`/api/price-alerts/${id}`, { method: "DELETE" }); await loadLevels(); } catch (e) { $("alLvMsg").textContent = e.message; }
}

function render(d) {
  const items = d.items, p = d.push || {};
  settings(d);
  $("alCount").textContent = items.length ? `최근 ${items.length}건` : "";
  $("alNotice").textContent = p.enabled === false ? "서버 푸시가 꺼져 있어 알림을 보내지 못합니다." : "";
  if (!items.length) { $("alList").innerHTML = '<div class="card"><div class="empty">휴대폰에 전달된 알림이 아직 없습니다.</div></div>'; return; }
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
  loadLevels();
  try { render(await api("/api/alerts")); }
  catch (e) { $("alList").innerHTML = `<div class="card"><div class="empty">알림 기록을 불러오지 못했습니다: ${esc(e.message)}</div></div>`; }
}

export function show() { load(); }

export function init() {
  $("alReload").addEventListener("click", load);
  $("alLevels").addEventListener("click", (e) => { const b = e.target.closest("[data-allevel]"); if (b) cancelLevel(b.dataset.allevel); });
  $("alSet").addEventListener("change", (e) => { const t = e.target; if (t.dataset.alkind) saveKind(t); else if (t.dataset.alcond) saveCond(t); });
  setInterval(() => { if ($("view-alerts").classList.contains("on")) load(); }, 60_000);       // 조건 조회 알림은 신호 없이도 오므로 주기적으로 다시 읽는다
  on("signals", (evs) => {                       // 새 알림이 울리면 조금 뒤(전송이 끝난 뒤) 다시 읽는다
    if (!$("view-alerts").classList.contains("on") || !evs.some((e) => e.notify)) return;
    clearTimeout(timer); timer = setTimeout(load, 4000);
  });
}
