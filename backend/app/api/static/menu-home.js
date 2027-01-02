// 첫 화면: 코인 검색. 고르면 코인 상세(차트 + 소개 + 주요 일정)로 간다.
import { $, api, base, esc, fmtPrice, pct, postJSON } from "./util.js";
import { S, on, openSymbol } from "./state.js";
import { matches, recent, remember } from "./picker.js";
import { P, canPush, installHow } from "./push.js";
export { remember };

// 처음 온 회원 안내(2027-01-02 지시, §9.54): 코인 고르기 · 조건 하나 켜기 · 알림 받기. 셋을 다 하거나 [닫기]를 누르면 다시 보이지 않는다.
const START_SEEN = "start_seen";
let conds = null, startMsg = "", startHtml = "", hadSteps = false;
async function loadConds() {
  try { const d = await api("/api/alerts"); conds = d.auto.enabled ? d.conds : []; } catch { conds = null; }      // 읽지 못하면 안내를 띄우지 않는다
  renderStart();
}
function step(n, done, name, body) {
  return `<li class="${done ? "done" : ""}"><span class="stN">${done ? "✓" : n}</span><div><b>${name}</b>${done ? "" : body}</div></li>`;
}
function renderStart() {
  const box = $("homeStart"), c = conds?.[0];
  if (!conds || !P.server || localStorage.getItem(START_SEEN)) { box.hidden = true; return; }
  const s1 = recent().length > 0 || S.watch.length > 0, s2 = conds.some((x) => x.enabled), s3 = S.pushOn;
  if (s1 && s2 && s3) {
    localStorage.setItem(START_SEEN, "1");
    if (hadSteps) { box.innerHTML = '<p class="stEnd"><b>준비가 끝났습니다.</b> 조건에 맞는 종목이 나오면 이 기기로 알려 드립니다.</p>'; box.hidden = false; } else box.hidden = true;
    return;
  }
  hadSteps = true;
  const html = `<div class="stHead"><h3>처음이시면 이 세 가지만 해 두세요</h3><button data-start="close">닫기</button></div><ol>
    ${step(1, s1, "내가 보는 코인 고르기", `<p>코인 이름을 찾아 누르면 차트와 일정이 열립니다.</p><button data-start="pick" class="primary">코인 찾기</button>`)}
    ${step(2, s2, "조건 하나 켜기", c ? `<p>${esc(c.name)}. ${c.id === "u1" ? "짧은 사이에 가격과 거래대금이 함께 뛰는 종목을 찾는 조건입니다" : esc(c.desc)}. ${c.interval_min}분마다 전 종목에서 찾습니다. AI 충전금은 쓰지 않습니다.</p><button data-start="cond" class="primary">이 조건 켜기</button> <a href="#/conditions">다른 조건 보기</a>`
      : `<p>찾고 싶은 모양을 조건으로 만들어 두면 서버가 대신 찾아봅니다.</p><a href="#/conditions">조건 만들기</a>`)}
    ${step(3, s3, "알림 받기", canPush() && P.server.enabled ? `<p>화면을 닫아 두어도 맞는 종목이 나오면 알려 드립니다.</p><button data-push="on" class="primary">알림 켜기</button>`
      : `<p>${P.server.enabled ? installHow() : "지금은 서버에서 알림을 보내지 못합니다."}</p>`)}</ol>
    ${startMsg || P.msg ? `<p class="dim">${esc(startMsg || P.msg)}</p>` : ""}`;
  if (html !== startHtml || box.hidden) { startHtml = html; box.innerHTML = html; }
  box.hidden = false;
}
async function startClick(what) {
  if (what === "close") { localStorage.setItem(START_SEEN, "1"); renderStart(); return; }
  if (what === "pick") { $("hq").focus(); $("hq").scrollIntoView({ block: "center" }); return; }
  try { await postJSON(`/api/alerts/cond/${conds[0].id}`, { enabled: true }); startMsg = ""; } catch (e) { startMsg = e.message; }
  await loadConds();
}

function chip(sym) { const r = S.rows.get(sym);
  return `<button class="coin" data-s="${sym}"><b>${base(sym)}</b> ${r ? `<span class="mono">${fmtPrice(r.price)} ${pct(r.chg_24h)}%</span>` : ""}</button>`; }

function render() {
  if (!$("view-home").classList.contains("on")) return;
  const q = $("hq").value.trim().toUpperCase().replace(/USDT$/, "");
  $("hSuggest").innerHTML = !q ? "" : (matches(q).map((r) => `<div class="sg" data-s="${r.symbol}"><b>${base(r.symbol)}</b>
      <span class="dim">${r.symbol} 무기한</span><span class="mono">${fmtPrice(r.price)}</span><span class="mono">${pct(r.chg_24h)}%</span></div>`).join("")
    || `<div class="empty">${S.rows.size ? `"${q}" — Bybit USDT 무기한 감시 종목에 없습니다` : "종목 목록을 받는 중…"}</div>`);
  const rec = recent().filter((s) => S.rows.has(s));
  $("hRecent").innerHTML = rec.length ? `<h4>최근 본 코인</h4><div class="coins">${rec.map(chip).join("")}</div>` : "";
  $("hHold").innerHTML = S.watch.length ? `<h4>추적 중</h4><div class="coins">${S.watch.map((w) => chip(w.symbol)).join("")}</div>` : "";
  renderStart();
}

export function init() {
  $("hq").addEventListener("input", render);
  $("hq").addEventListener("keydown", (e) => { if (e.key !== "Enter") return;
    const first = $("hSuggest").querySelector("[data-s]"); if (first) openSymbol(first.dataset.s); });
  $("view-home").addEventListener("click", (e) => { const st = e.target.closest("[data-start]")?.dataset.start; if (st) { startClick(st); return; }
    const s = e.target.closest("[data-s]")?.dataset.s; if (s) openSymbol(s); });
  on("snapshot", render); on("watch", render); on("push", renderStart);
  setInterval(render, 3000);
}
export function show() { render(); if (!localStorage.getItem(START_SEEN)) loadConds(); $("hq").focus({ preventScroll: true }); }
