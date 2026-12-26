// 코인 일정: 달력에 물량 해제 · 상장폐지 · 상장 · 경제지표와 직접 넣은 일정을 얹고, 날짜를 누르면 그날 일정과 뉴스 제목을 보인다.
// 날짜와 시각은 모두 한국 시간. 시각을 모르는 일정은 시각을 적지 않는다.
import { $, api, base, esc, kst, postJSON } from "./util.js";
import { S } from "./state.js";

const WEEK = ["일", "월", "화", "수", "목", "금", "토"], CHIPS = 3;
const dayOf = (ms) => new Date(ms + 9 * 36e5).toISOString().slice(0, 10);       // 한국 날짜
const today = () => dayOf(Date.now());
const hm = (ms) => new Date(ms + 9 * 36e5).toISOString().slice(11, 16);
const dayName = (d) => `${Number(d.slice(5, 7))}월 ${Number(d.slice(8))}일 (${WEEK[new Date(d + "T00:00:00Z").getUTCDay()]})`;
const link = (u, t) => `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${t}</a>`;
let D = null, month = today().slice(0, 7), picked = today(), off = new Set(), onlyWatch = false, seq = 0;
const say = (t, ok) => { $("clMsg").textContent = t || ""; $("clMsg").className = ok ? "dim" : "down"; };

const watched = () => new Set(S.watch.map((w) => coinOf(w.symbol)));
const coinOf = (sym) => base(sym).replace(/^10{3,}(?=[A-Z])|10{3,}$/, "") || base(sym);     // 1000PEPE → PEPE (서버 base_of 와 같다)
const symbolOf = (coin) => coin && [...S.rows.keys()].find((s) => coinOf(s) === coin);
function shown() { const w = watched(); return D.events.filter((e) => !off.has(e.kind) && (!onlyWatch || w.has(e.coin))); }
function byDay(rows, key) { const m = new Map(); for (const r of rows) { const d = dayOf(r[key]); if (!m.has(d)) m.set(d, []); m.get(d).push(r); } return m; }

function grid() {
  const first = new Date(`${month}-01T00:00:00Z`), lead = first.getUTCDay(), last = new Date(Date.UTC(first.getUTCFullYear(), first.getUTCMonth() + 1, 0)).getUTCDate();
  const ev = byDay(shown(), "start_ms"), nw = off.has("news") || onlyWatch ? new Map() : byDay(D.news, "ms"), w = watched(), cells = [];
  for (let i = 0; i < lead; i++) cells.push('<div class="clPad"></div>');
  for (let n = 1; n <= last; n++) {
    const d = `${month}-${String(n).padStart(2, "0")}`, es = ev.get(d) || [], c = (nw.get(d) || []).length;
    cells.push(`<button type="button" class="clDay${d === today() ? " today" : ""}${d === picked ? " on" : ""}" data-day="${d}" aria-pressed="${d === picked}" aria-label="${dayName(d)} 일정 ${es.length}건, 뉴스 ${c}건">
      <b>${n}</b>${es.slice(0, CHIPS).map((e) => `<span class="clChip k-${e.kind}${w.has(e.coin) ? " mine" : ""}">${esc(e.coin || e.title.replace(/^미국 /, ""))}<i> ${e.coin ? esc(D.kinds[e.kind]) : ""}</i></span>`).join("")}
      ${es.length > CHIPS ? `<small>외 ${es.length - CHIPS}건</small>` : ""}${c ? `<small class="clNews">뉴스 ${c}</small>` : ""}</button>`);
  }
  while (cells.length % 7) cells.push('<div class="clPad"></div>');
  $("clGrid").innerHTML = WEEK.map((x) => `<div class="clWeek">${x}</div>`).join("") + cells.join("");
}

function row(e, withDay) {
  const sym = symbolOf(e.coin), name = esc(e.title);
  return `<div class="clRow"><span class="clTag k-${e.kind}">${esc(D.kinds[e.kind])}</span><div>
      <p><b>${withDay ? dayName(dayOf(e.start_ms)) + " " : ""}${e.all_day ? "" : hm(e.start_ms) + " "}</b>${sym ? `<a href="#/s/${esc(sym)}">${name}</a>` : name}${e.sure ? "" : ' <span class="r1">날짜 확인 필요</span>'}</p>
      ${e.note ? `<p class="dim">${esc(e.note)}</p>` : ""}
      <p class="dim">${esc(e.source)}${e.url ? `, ${link(e.url, "출처 보기")}` : ""}</p></div>
    ${e.mine ? `<button type="button" data-del="${e.id}" aria-label="${name} 지우기">지우기</button>` : ""}</div>`;
}

function panels() {
  const es = shown(), on = es.filter((e) => dayOf(e.start_ms) === picked), nw = off.has("news") || onlyWatch ? [] : D.news.filter((n) => dayOf(n.ms) === picked);
  $("clDayName").textContent = dayName(picked);
  $("clDay").innerHTML = (on.map((e) => row(e)).join("") + nw.map((n) => `<div class="clRow"><span class="clTag k-news">뉴스</span><div><p><b>${hm(n.ms)}</b> ${link(n.url, esc(n.title))}</p><p class="dim">${esc(n.source)}</p></div></div>`).join(""))
    || '<div class="empty">이날 들어온 일정이 없습니다.</div>';
  const next = es.filter((e) => (e.all_day ? dayOf(e.start_ms) >= today() : e.start_ms >= Date.now()) && dayOf(e.start_ms) !== picked);
  $("clNext").innerHTML = next.map((e) => row(e, true)).join("") || '<div class="empty">이 달에 남은 일정이 없습니다.</div>';
}

function render() {
  $("clMonth").textContent = `${month.slice(0, 4)}년 ${Number(month.slice(5))}월`;
  $("clKinds").innerHTML = Object.entries(D.kinds).map(([k, n]) => `<button type="button" class="k-${k}${off.has(k) ? "" : " on"}" data-kind="${k}" aria-pressed="${!off.has(k)}">${esc(n)}</button>`).join("")
    + `<button type="button" id="clWatch" class="${onlyWatch ? "on" : ""}" aria-pressed="${onlyWatch}">추적 중인 코인만</button>`;
  const sel = $("clAdd").kind;
  if (!sel.options.length) sel.innerHTML = Object.entries(D.kinds).map(([k, n]) => `<option value="${k}">${esc(n)}</option>`).join("");
  for (const el of document.querySelectorAll("#view-calendar .clShared")) el.hidden = !D.admin;
  $("clFrom").textContent = `뉴스 출처: ${D.sources.join(", ")}${D.checked_ms ? `. 마지막 확인 ${kst(D.checked_ms)}` : ". 아직 확인 전"}`;
  $("clErr").textContent = D.errors.join(" ");
  grid(); panels();
}

async function load() {
  const my = ++seq;
  try { const d = await api(`/api/calendar?month=${month}`); if (my !== seq) return; D = d; render(); } catch (e) { if (my === seq) say(e.message); }
}
function go(step) {
  const d = new Date(`${month}-01T00:00:00Z`); d.setUTCMonth(d.getUTCMonth() + step);
  month = step ? d.toISOString().slice(0, 7) : today().slice(0, 7);
  picked = month === today().slice(0, 7) ? today() : `${month}-01`; say(""); load();
}
async function submit(f, path, data, jump) {
  const b = f.querySelector("[type=submit]"); b.disabled = true; say("");
  try {
    const r = await postJSON(path, data);
    if (jump) { month = jump.slice(0, 7); picked = jump; }
    f.reset(); f.closest("details").open = false;
    await load(); say(`일정 ${r.added}건을 넣었습니다.${r.same ? ` 이미 있던 ${r.same}건은 건너뛰었습니다.` : ""}`, true);
  } catch (e) { say(e.message); } finally { b.disabled = false; }
}

export function init() {
  $("clPrev").addEventListener("click", () => go(-1));
  $("clToday").addEventListener("click", () => go(0));
  $("clNextM").addEventListener("click", () => go(1));
  $("clGrid").addEventListener("click", (e) => { const b = e.target.closest("[data-day]"); if (!b) return; picked = b.dataset.day; grid(); panels();
    $("clGrid").querySelector(`[data-day="${picked}"]`).focus({ preventScroll: true });
    if (matchMedia("(max-width: 720px)").matches) $("clDayCard").scrollIntoView({ block: "nearest" }); });
  $("clKinds").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return;
    if (b.id === "clWatch") onlyWatch = !onlyWatch; else if (!off.delete(b.dataset.kind)) off.add(b.dataset.kind);
    render(); });
  $("clAdd").addEventListener("submit", (e) => { e.preventDefault(); const f = e.target;
    submit(f, "/api/calendar/events", { when: `${f.day.value}${f.time.value ? " " + f.time.value : ""}`, kind: f.kind.value, coin: f.coin.value, title: f.title.value, url: f.url.value, note: f.note.value, shared: f.shared.checked }, f.day.value); });
  $("clPaste").addEventListener("submit", (e) => { e.preventDefault(); const f = e.target; submit(f, "/api/calendar/paste", { text: f.text.value, shared: f.shared.checked }); });
  $("view-calendar").addEventListener("click", async (e) => { const b = e.target.closest("[data-del]"); if (!b || !confirm("이 일정을 지울까요?")) return;
    try { await api(`/api/calendar/events/${b.dataset.del}`, { method: "DELETE" }); say(""); await load(); } catch (err) { say(err.message); } });
}
export function show() { load(); }
