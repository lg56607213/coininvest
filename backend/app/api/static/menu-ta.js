// 투자기법: 코인을 검색해 고르면 그 코인에 여러 기법을 한꺼번에 적용해 보여 준다.
//  - 한눈에: 기법별 지금 상태와 통념상 읽히는 방향
//  - 주기별 대조: 같은 지표 기법을 15분·1시간·4시간·일봉에 적용
//  - 기법 이야기 카드: 누가 왜 만들었나 · 보는 법 · 틀릴 때 + 고른 코인의 관측 수치와 통념상 해석(2026-12-26)
//  - 분석 의견: 위 기법들을 종합한 에이전트 의견(코인을 고르면 받는다. 최근에 받은 것이 있으면 그것을 보여 준다)
// 수치는 모두 서버가 확정봉으로 계산한 관측값이다. 신호별 과거 실측 비율(표본 수 포함)은 단계 B에서 붙인다.
import { $, api, base, esc, fmtPrice, kstShort, pct, postJSON } from "./util.js";
import { S, on, openSymbol } from "./state.js";
import { attach, recent, remember } from "./picker.js";
import * as advisor from "./advisor.js";

const LS = "cr.ta.sym";
const T = { sym: localStorage.getItem(LS), a: null, f: null, timer: null, seq: 0, op: null, opErr: "" };
const TONE = { up: ["up", "▲"], down: ["down", "▼"], hot: ["r2", "●"], cold: ["accent", "●"], neutral: ["dim", "■"], na: ["dim", "?"] };
const TONE_NAME = { up: "위쪽으로 읽힘", down: "아래쪽으로 읽힘", hot: "과열", cold: "과매도", neutral: "중립", na: "판단 불가" };
const IV = { "5": "5분봉", "15": "15분봉", "60": "1시간봉", "240": "4시간봉", "D": "일봉" };
let stories = null;                                   // 기법 이야기(/api/ta/stories, 공개 화면 /learn 과 같은 내용)
async function loadStories() {
  if (stories) return;
  try { stories = (await api("/api/ta/stories")).stories; body(); } catch { /* 이야기를 못 받아도 관측 카드는 그대로 보인다 */ }
}
// 이야기 카드. secs = 고른 코인의 관측 카드 중 이 이야기로 읽는 것(없으면 이야기만)
function storyCard(s, secs, bySec) {
  const now = secs.map((x) => `<div class="stNow">${mark(x.tone)} <span class="dim">${esc(x.title)}</span><b>${esc(x.state)}</b></div>`).join("");
  const own = secs.filter((x) => bySec.get(x.key) === s.id);           // 관측 수치는 대표 이야기 카드 한 곳에만 적는다
  return `<div class="card tech story"><h3>${esc(s.name)}</h3><div class="dim">${esc(s.who)}</div>${s.svg}
      <p class="stTag">${esc(s.tagline)}</p>
      ${secs.length ? `<div class="stBox"><h4>지금 ${base(T.sym)} 차트에서는</h4>${now}${own.map((x) => `<ul>${x.facts.map((v) => `<li>${esc(v)}</li>`).join("")}</ul>${x.reading ? `<p class="reading">${esc(x.reading)}</p>` : ""}`).join("")}</div>` : ""}
      <details data-story="${s.id}" ${openStory.has(s.id) ? "open" : ""}><summary>이야기와 보는 법</summary>
        <p>${esc(s.story)}</p><h4>차트에서는 이렇게 봅니다</h4><ol>${s.how.map((x) => `<li>${esc(x)}</li>`).join("")}</ol>
        <h4>이럴 때 틀립니다</h4><p>${esc(s.miss)}</p><p class="dim">참고: ${esc(s.src)}</p></details></div>`;
}
const openStory = new Set();                          // 펼쳐 둔 이야기(관측값이 새로 와도 접히지 않게)
function storyGrid(sections = []) {
  const bySec = new Map(), sec = new Map(sections.map((x) => [x.key, x]));
  for (const s of stories) if (s.id !== "livermore") for (const k of s.sections.slice(0, 1)) if (!bySec.has(k)) bySec.set(k, s.id);
  return `<div class="tagrid">${stories.map((s) => storyCard(s, s.sections.map((k) => sec.get(k)).filter(Boolean), bySec)).join("")}</div>
    <p class="dim" style="margin:0">그림은 설명하려고 그린 것이며 실제 시세가 아닙니다. 어느 방법도 늘 맞지는 않습니다.</p>`;
}
const mark = (tone) => `<span class="${TONE[tone][0]}" title="${TONE_NAME[tone]}">${TONE[tone][1]}</span>`;

function chips() {
  const seen = new Set(), list = [];
  for (const s of [...S.watch.map((w) => w.symbol), ...recent()]) if (S.rows.has(s) && !seen.has(s)) { seen.add(s); list.push(s); }
  $("taChips").innerHTML = list.slice(0, 10).map((s) => `<button class="coin ${s === T.sym ? "on" : ""}" data-ta="${s}"><b>${base(s)}</b></button>`).join("");
}

function head() {
  if (!T.sym) return;
  const r = S.rows.get(T.sym);
  $("taHead").innerHTML = `<span class="tasym">${base(T.sym)}</span>
    <span class="mono tapx">${r ? fmtPrice(r.price) : "-"}</span><span class="mono">24시간 ${pct(r?.chg_24h)}%</span><span class="mono">1시간 ${pct(r?.chg_1h)}%</span>
    <span class="wbtn"><button data-open="${T.sym}">차트 보기</button><button class="primary" data-adv="${T.sym}">이 코인 논의</button></span>`;
}

// 분석 의견. op = { latest, pending, ready, fresh, ttl_min } (서버 응답 그대로)
function opinion() {
  const box = $("taOpinion"), o = T.op;
  if (!T.sym) { box.innerHTML = ""; return; }
  const m = o?.latest;
  let text;
  if (!o) text = '<span class="dim">불러오는 중…</span>';
  else if (!o.ready && !m) text = '<span class="dim">AI 충전금이 있으면 [분석 의견 받기]로 기법들을 종합한 분석 의견을 받을 수 있습니다(1회 300원 부과). 충전은 계정 메뉴의 [이용권·충전]에서 합니다.</span>';
  else if (m) text = `<div class="wopText">${esc(m.text)}</div>${m.note ? `<div class="wopNote">${esc(m.note)}</div>` : ""}`;
  else text = o.pending ? '<span class="dim">기법들을 종합해 의견을 쓰는 중…</span>' : '<span class="dim">아직 분석 의견이 없습니다. [분석 의견 받기]를 누르세요.</span>';
  const h = `<div class="card wop taop"><div class="wopHead"><h4>분석 의견 · ${base(T.sym)}</h4>${
      m ? `<span class="dim">${kstShort(m.ts)} 기준</span>` : ""}${o?.pending && m ? '<span class="info">새 의견을 받는 중…</span>' : ""}
      <span class="wbtn"><button data-taop="${T.sym}" ${!o?.ready || o.pending ? "disabled" : ""}>${m ? "새로 받기" : "분석 의견 받기"}</button>${
      m ? `<button data-adv="${T.sym}">이어서 논의</button>` : ""}</span></div>${text}${
      T.opErr ? `<div class="wopNote">${esc(T.opErr)}</div>` : ""}
    <div class="dim wopFoot">아래 기법 관측값을 종합한 의견이며 예측·매매 권유가 아닙니다. 받을 때마다 사용료가 붙습니다${o ? ` (${o.ttl_min}분 안에 받은 것이 있으면 다시 부르지 않습니다)` : ""}.</div></div>`;
  if (box.dataset.h !== h) { box.innerHTML = h; box.dataset.h = h; }
}
// request: 코인을 직접 골랐을 때만 true — 최근 의견이 없으면 새로 받는다. force: [새로 받기]
async function loadOpinion(request = false, force = false) {
  const sym = T.sym; if (!sym) return opinion();
  try {
    const o = request ? await postJSON(`/api/advisor/${sym}/opinion`, { force }) : await api(`/api/advisor/${sym}/opinion`);
    if (sym !== T.sym) return;
    T.op = o; T.opErr = request && !o.queued && o.reason ? o.reason : "";
  } catch (e) { if (sym !== T.sym) return; T.op = T.op || { ready: false, ttl_min: "-" }; T.opErr = `분석 의견을 불러오지 못했습니다: ${e.message}`; }
  opinion();
}

function body() {
  const a = T.a, f = T.f, box = $("taBody");
  if (!T.sym) { box.innerHTML = `<div class="card"><div class="empty">위 검색칸(돋보기)에서 코인을 찾아 이름을 누르면, 아래 방법들을 그 코인의 차트에 그대로 대 봅니다.</div></div>${stories ? storyGrid() : ""}`; return; }
  if (!a) { box.innerHTML = `<div class="card"><div class="empty">${base(T.sym)}에 기법을 적용하는 중…</div></div>`; return; }
  if (a.error) { box.innerHTML = `<div class="card"><div class="empty">${esc(a.error)}</div></div>`; return; }
  const n = { up: 0, down: 0, hot: 0, cold: 0, neutral: 0, na: 0 }; for (const s of a.sections) n[s.tone]++;
  const tally = Object.entries(n).filter(([, v]) => v).map(([k, v]) => `${mark(k)} ${TONE_NAME[k]} ${v}`).join(" · ");
  const keys = f ? [...new Set(f.flatMap((x) => Object.keys(x.cells)))] : [];
  const title = (k) => f.map((x) => x.cells[k]?.title).find(Boolean) || k;
  const frames = !f ? `<div class="empty">주기별로 적용하는 중…</div>` :
    `<div class="tablewrap"><table class="frames"><thead><tr><th>기법</th>${f.map((x) => `<th>${IV[x.interval] || x.interval}${x.error ? "" : `<br><span class="dim">${kstShort(x.as_of_ms)} 마감</span>`}</th>`).join("")}</tr></thead>
      <tbody>${keys.map((k) => `<tr><td>${esc(title(k))}</td>${f.map((x) => { const c = x.cells[k];
        return `<td>${c ? `${mark(c.tone)} ${esc(c.state)}` : `<span class="dim">${esc(x.error || "없음")}</span>`}</td>`; }).join("")}</tr>`).join("")
        || `<tr><td colspan="${f.length + 1}" class="empty">${esc(f.map((x) => x.error).filter(Boolean)[0] || "값이 없습니다")}</td></tr>`}</tbody></table></div>
      ${f.some((x) => x.error && Object.keys(x.cells).length === 0 && keys.length) ? `<p class="dim" style="margin:8px 0 0">${f.filter((x) => x.error).map((x) => `${IV[x.interval] || x.interval}: ${esc(x.error)}`).join(" · ")}</p>` : ""}`;
  box.innerHTML = `<div class="tagrid2">
      <div class="card"><h4>한눈에 · ${a.sections.length}개 기법 (확정 1시간봉 ${kstShort(a.as_of_ms)} 마감 기준 · ${a.bars}봉${a.gaps ? ` · 빠진 봉 ${a.gaps}` : ""})</h4>
        <p class="tally">${tally}</p>
        ${a.sections.map((s) => `<div class="sumrow">${mark(s.tone)}<span>${esc(s.title.replace(/ ?\(.*/, ""))}</span><b>${esc(s.state)}</b></div>`).join("")}
        <p class="dim" style="margin:8px 0 0">개수는 기법이 통념상 읽히는 방향을 센 것일 뿐 점수·확률이 아닙니다. 해석은 통념이며 예측이 아닙니다.</p></div>
      <div class="card"><h4>주기별 대조 — 같은 기법을 봉 주기만 바꿔 적용</h4>${frames}
        <p class="dim" style="margin:8px 0 0">짧은 주기와 긴 주기가 엇갈리면 통념상 긴 주기 흐름 안의 되돌림인지, 방향이 바뀌는 중인지 구분해서 봅니다.</p></div></div>
    ${stories ? storyGrid(a.sections) : `<div class="tagrid">${a.sections.map((s) => `<div class="card tech"><div class="techHead">${mark(s.tone)} <span class="dim">${esc(s.title)}</span><b>${esc(s.state)}</b></div>
        <ul>${s.facts.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>${s.reading ? `<p class="reading">${esc(s.reading)}</p>` : ""}</div>`).join("")}</div>`}
    <p class="dim" style="margin:0">각 신호가 과거 2년 동안 실제로 어땠는지(실측 비율·표본 수)는 다음 단계에서 이 화면에 붙입니다. 그때까지 숫자를 임의로 채워 두지 않습니다.</p>`;
}

async function load() {
  const sym = T.sym; if (!sym || document.hidden || !$("view-ta").classList.contains("on")) return;
  const seq = ++T.seq, ok = () => seq === T.seq && sym === T.sym;
  api(`/api/symbol/${sym}/analysis`).then((a) => { if (ok()) { T.a = a; body(); } })
    .catch((e) => { if (ok()) { T.a = { error: `기법 분석을 불러오지 못했습니다: ${e.message}` }; body(); } });
  api(`/api/symbol/${sym}/frames`).then((d) => { if (ok()) { T.f = d.frames; body(); } })
    .catch((e) => { if (ok()) { T.f = [{ interval: "60", cells: {}, error: `불러오지 못했습니다: ${e.message}` }]; body(); } });
}

function choose(sym) {
  T.sym = sym; T.a = null; T.f = null; T.op = null; T.opErr = ""; localStorage.setItem(LS, sym); remember(sym);
  chips(); head(); opinion(); body(); load(); loadOpinion();           // 사용료 절약(2026-12-13): 코인을 골라도 자동으로 부르지 않는다. [분석 의견 받기]를 눌러야 부른다
}

export function init() {
  attach($("taQ"), { onPick: choose });
  $("taBody").addEventListener("toggle", (e) => { const id = e.target.dataset?.story; if (id) openStory[e.target.open ? "add" : "delete"](id); }, true);
  $("view-ta").addEventListener("click", (e) => {
    const t = e.target.closest("[data-ta], [data-open], [data-adv], [data-taop]"); if (!t) return;
    if (t.dataset.taop) loadOpinion(true, true); else if (t.dataset.ta) choose(t.dataset.ta); else if (t.dataset.open) openSymbol(t.dataset.open); else advisor.open(t.dataset.adv);
  });
  on("rows", () => { if ($("view-ta").classList.contains("on")) head(); });
  on("watch", () => { if ($("view-ta").classList.contains("on")) chips(); });
  on("advisor", (m) => { if (m.symbol !== T.sym || m.kind !== "ta") return;
    T.opErr = m.error ? `분석 의견을 받지 못했습니다: ${m.error}` : ""; loadOpinion().then(() => { if (m.error) { T.opErr = `분석 의견을 받지 못했습니다: ${m.error}`; opinion(); } }); });
}
export function show() {
  if (T.sym && S.rows.size && !S.rows.has(T.sym)) T.sym = null;       // 종목 목록을 받기 전에는 판단하지 않는다
  loadStories(); chips(); head(); opinion(); body(); load(); loadOpinion();        // 메뉴를 다시 열 때는 저장된 의견만 보여 준다(새로 부르지 않음)
  clearInterval(T.timer);
  T.timer = setInterval(load, (S.chart?.analysis_refresh_sec || 60) * 1000);
}
