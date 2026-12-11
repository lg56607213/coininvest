// 투자기법: 코인을 검색해 고르면 그 코인에 여러 기법을 한꺼번에 적용해 보여 준다.
//  - 한눈에: 기법별 지금 상태와 통념상 읽히는 방향
//  - 주기별 대조: 같은 지표 기법을 15분·1시간·4시간·일봉에 적용
//  - 기법 카드: 관측 수치와 통념상 해석
// 수치는 모두 서버가 확정봉으로 계산한 관측값이다. 신호별 과거 실측 비율(표본 수 포함)은 단계 B에서 붙인다.
import { $, api, base, esc, fmtPrice, kstShort, pct } from "./util.js";
import { S, on, openSymbol } from "./state.js";
import { attach, recent, remember } from "./picker.js";
import * as advisor from "./advisor.js";

const LS = "cr.ta.sym";
const T = { sym: localStorage.getItem(LS), a: null, f: null, timer: null, seq: 0 };
const TONE = { up: ["up", "▲"], down: ["down", "▼"], hot: ["r2", "●"], cold: ["accent", "●"], neutral: ["dim", "■"], na: ["dim", "?"] };
const TONE_NAME = { up: "위쪽으로 읽힘", down: "아래쪽으로 읽힘", hot: "과열", cold: "과매도", neutral: "중립", na: "판단 불가" };
const IV = { "5": "5분봉", "15": "15분봉", "60": "1시간봉", "240": "4시간봉", "D": "일봉" };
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

function body() {
  const a = T.a, f = T.f, box = $("taBody");
  if (!T.sym) { box.innerHTML = `<div class="card"><div class="empty">위 검색칸(돋보기)에서 코인을 찾아 이름을 누르세요.<br>
      이동평균·볼린저밴드·RSI·MACD·스토캐스틱·일목균형표·매물대·가격 채널·파동 구조·피보나치 되돌림·매수세를 그 코인에 적용해 보여 줍니다.</div></div>`; return; }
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
    <div class="tagrid">${a.sections.map((s) => `<div class="card tech"><div class="techHead">${mark(s.tone)} <span class="dim">${esc(s.title)}</span><b>${esc(s.state)}</b></div>
        <ul>${s.facts.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>${s.reading ? `<p class="reading">${esc(s.reading)}</p>` : ""}</div>`).join("")}</div>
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
  T.sym = sym; T.a = null; T.f = null; localStorage.setItem(LS, sym); remember(sym);
  chips(); head(); body(); load();
}

export function init() {
  attach($("taQ"), { onPick: choose });
  $("view-ta").addEventListener("click", (e) => {
    const t = e.target.closest("[data-ta], [data-open], [data-adv]"); if (!t) return;
    if (t.dataset.ta) choose(t.dataset.ta); else if (t.dataset.open) openSymbol(t.dataset.open); else advisor.open(t.dataset.adv);
  });
  on("rows", () => { if ($("view-ta").classList.contains("on")) head(); });
  on("watch", () => { if ($("view-ta").classList.contains("on")) chips(); });
}
export function show() {
  if (T.sym && S.rows.size && !S.rows.has(T.sym)) T.sym = null;       // 종목 목록을 받기 전에는 판단하지 않는다
  chips(); head(); body(); load();
  clearInterval(T.timer);
  T.timer = setInterval(load, (S.chart?.analysis_refresh_sec || 60) * 1000);
}
