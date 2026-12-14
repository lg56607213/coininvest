// 검색조건: 조건으로 지금 시장에서 종목을 찾는다. 새 조건은 [찾아보기]로 결과를 본 뒤 [추가]하면 사용자조건N으로 저장된다.
// 찾은 종목의 [추적]을 누르면 그 조건을 "찾은 조건"으로 적어 추적관리에 넣는다(조건에서 벗어나면 알림).
import { $, api, base, esc, fmtPrice, kstFull, postJSON } from "./util.js";
import { S, emit, openSymbol } from "./state.js";

let loaded = false, F = null, list = [], E = null, previewed = false;
const KIND = { custom: "직접 조합", gradual: "점진 매수세 방식", surge: "급등 매수세 방식" };
function metric(v) { return typeof v === "number" ? (Math.abs(v) >= 1000 ? Math.round(v).toLocaleString("en-US") : Math.abs(v) >= 10 ? v.toFixed(1) : +v.toFixed(4))
  : v === true ? "예" : v === false ? "아니오" : esc(v ?? "-"); }
const mlabel = (k) => F?.metric_labels?.[k] || k;

// ---- 설명: 왜 나왔나(항목별 지금 값·기준·뜻) · 과거 실측(조건 성립 뒤 24시간 오름·내림 비율과 표본 수) ----
const HIST = new Map(), PICKS = new Map(), timers = new Map();      // 조건 id → 과거 실측 응답 / 마지막 실행 결과 / 다시 묻기 타이머
const day = (ms) => ms ? new Date(ms).toLocaleDateString("ko-KR", { timeZone: "Asia/Seoul" }) : "-";
const pp = (v) => v == null ? "-" : `${v}%`;
function split(up, down) {           // 오름·내림 비율 막대(나머지는 변동 없음)
  return `<span class="split" role="img" aria-label="오름 ${up}%, 내림 ${down}%"><i class="u" style="width:${up}%"></i><i class="d" style="width:${down}%"></i></span>`;
}

function whyHtml(p, meaning) {
  if (!p.why?.length) return '<span class="dim">근거 항목을 불러오지 못했습니다.</span>';
  return p.why.map((i) => { const m = meaning?.[i.key];
    return `<div class="why ${i.ok === false ? "off" : i.ok === null ? "na" : ""}"><span class="mk">${i.ok ? "✓" : i.ok === false ? "×" : "?"}</span>
      <div><b>${esc(i.label)}</b> <span class="val">${esc(i.detail)}</span>${i.ok === null ? ' <span class="dim">판단 불가</span>' : ""}
      ${m ? `<p>${esc(m.what)} ${esc(m.why)}</p>` : ""}</div></div>`; }).join("");
}

function probHtml(cid, sym) {
  const h = HIST.get(cid), d = h?.data, pr = h?.probs?.[sym];
  if (!cid) return '<span class="dim">조건을 저장하면 저장된 과거 자료로 이 조건의 실측 비율을 계산해 보여 줍니다.</span>';
  if (!h || (h.status === "computing" && !d)) return '<span class="dim">저장된 과거 자료로 계산하는 중…</span>';
  if (h.status === "unsupported" || h.status === "error") return `<span class="dim">${esc(h.reason)}</span>`;
  if (!pr) return '<span class="dim">저장된 과거 기간에 이 조건이 성립한 사례가 없어 비율을 낼 수 없습니다(표본 0).</span>';
  const a = d.all, b = d.baseline;
  return `<div class="prob"><span class="pbig up">상승확률 ${pr.up_pct}%</span><span class="pbig down">하락확률 ${pr.down_pct}%</span>${split(pr.up_pct, pr.down_pct)}
      ${pr.thin ? '<span class="tag warn">표본 부족</span>' : ""}</div>
    <p>과거 ${day(d.span_ms[0])} ~ ${day(d.span_ms[1])} 동안 이 조건이 새로 성립한 뒤 ${d.horizon_text || d.horizon_h + "시간"}을 센 실측입니다.
      ${pr.n_sym ? `${base(sym)}에서는 <b>${pr.n_sym}번</b> 성립했고 그 뒤 오른 것이 ${pr.up_sym}번, 내린 것이 ${pr.down_sym}번이었습니다.`
        : `${base(sym)}에서는 이 기간에 성립한 적이 없습니다.`}
      전체 종목에서는 <b>${a.n.toLocaleString("en-US")}번</b> 중 오름 ${a.up_pct}% · 내림 ${a.down_pct}%였습니다.
      ${!pr.n_sym ? "그래서 전체 종목의 값을 그대로 보여 줍니다." : pr.n_sym < d.min_n ? `이 종목 표본이 ${d.min_n}번보다 적어 전체 값 쪽으로 당겨 계산했습니다.`
        : "이 종목 표본이 충분해 종목 자신의 기록에 가깝게 계산했습니다."}</p>
    <p>조건 없이 아무 때나 봤을 때는 오름 ${pp(b.up_pct)} · 내림 ${pp(b.down_pct)}였습니다. 이 종목의 상승확률은 그보다 <b>${
      Math.abs(pr.up_pct - b.up_pct).toFixed(1)}%p ${pr.up_pct >= b.up_pct ? "높습니다" : "낮습니다"}</b>.
      <span class="dim">과거 실측 기준이며 미래를 보장하지 않습니다. 매매 권유가 아닙니다.</span></p>`;
}

function histHtml(cid) {
  const h = HIST.get(cid), d = h?.data;
  if (!h || (h.status === "computing" && !d)) return '<div class="hist"><h5>과거 실측</h5><span class="dim">저장된 과거 자료로 계산하는 중… (보통 10~30초 걸립니다)</span></div>';
  if (h.status === "unsupported" || h.status === "error") return `<div class="hist"><h5>과거 실측</h5><span class="dim">${esc(h.reason)}</span></div>`;
  const a = d.all, b = d.baseline, head = `<h5>과거 실측 <span class="dim">· ${day(d.span_ms[0])} ~ ${day(d.span_ms[1])} · ${d.symbols}종목 · ${day(d.generated_at_ms)} 계산${h.refreshing ? " · 새로 계산하는 중" : ""}</span></h5>`;
  if (!a.n) return `<div class="hist">${head}<span class="dim">이 기간에 조건이 성립한 사례가 없습니다(표본 0). 비율을 낼 수 없습니다.</span></div>`;
  const diff = a.up_pct - b.up_pct;
  return `<div class="hist">${head}
    <p>이 조건이 새로 성립한 <b>${a.n.toLocaleString("en-US")}번</b>(종목 ${a.n_symbols}개) 뒤 ${d.horizon_text || d.horizon_h + "시간"} 동안 실제로:</p>
    <div class="prob"><span class="pbig up">오름 ${a.up_pct}%</span><span class="pbig down">내림 ${a.down_pct}%</span>${split(a.up_pct, a.down_pct)}</div>
    <p>평균 ${a.mean_pct > 0 ? "+" : ""}${a.mean_pct}% · 중앙값 ${a.median_pct > 0 ? "+" : ""}${a.median_pct}% · +${d.big_move_pct}% 이상 오른 경우 ${a.big_up_pct}% · -${d.big_move_pct}% 이하로 내린 경우 ${a.big_down_pct}%</p>
    <p>견줄 기준: 조건 없이 아무 때나 봤을 때 오름 ${pp(b.up_pct)} · 내림 ${pp(b.down_pct)}.
      이 조건은 기준보다 오름 비율이 <b>${Math.abs(diff).toFixed(1)}%p ${diff >= 0 ? "높았습니다" : "낮았습니다"}</b>. 이 차이가 조건의 실제 값어치입니다.</p>
    ${a.first.n && a.second.n ? `<p>기간을 ${day(d.split_ms)} 앞뒤로 나누면 앞쪽 오름 ${pp(a.first.up_pct)}(${a.first.n.toLocaleString("en-US")}번) · 뒤쪽 오름 ${pp(a.second.up_pct)}(${a.second.n.toLocaleString("en-US")}번). 두 값이 크게 다르면 시기에 따라 달랐다는 뜻입니다.</p>` : ""}
    <details><summary class="dim">계산 방법과 주의할 점</summary><ul>${d.notes.map((n) => `<li>${esc(n)}</li>`).join("")}
      <li>종목별 상승·하락 확률은 그 종목의 기록에 전체 기록 ${d.prior_n}번어치를 섞어 계산합니다(표본이 적은 종목이 우연한 값으로 튀지 않게).</li>
      <li>과거 실측이며 미래를 보장하지 않습니다.</li></ul></details></div>`;
}

function explainHtml(c) {
  const m = c.explain?.meaning || {};
  return `<div class="cexp"><p><b>이 조건이 찾는 것</b> — ${esc(c.explain?.story || "")}</p>
    <details><summary>조건에 쓰인 항목 ${Object.keys(m).length}개의 뜻</summary>${Object.entries(m).map(([k, v]) =>
      `<div class="mean"><b>${esc(mlabel(k) === k ? ({ funding_cool: "펀딩비가 과열선 아래", g_rise: "기간 상승폭", g_max_bar: "한 봉 최대 상승", g_up_bars: "양봉 수", g_higher_low: "저점이 높아짐",
        g_turnover: "거래대금이 늘어남", g_oi: "미결제약정 증가", g_oi_hours: "미결제약정이 늘어난 시간" }[k] || k) : mlabel(k))}</b><p>${esc(v.what)} ${esc(v.why)}</p></div>`).join("")}</details>
    <div id="hist-${esc(c.id)}">${histHtml(c.id)}</div></div>`;
}

async function loadHist(cid) {
  clearTimeout(timers.get(cid));
  if (!list.some((c) => c.id === cid)) return;
  const syms = (PICKS.get(cid)?.picks || []).map((p) => p.symbol).join(",");
  try { HIST.set(cid, await api(`/api/conditions/${cid}/history${syms ? `?symbols=${syms}` : ""}`)); }
  catch (e) { HIST.set(cid, { status: "error", reason: `과거 실측을 불러오지 못했습니다: ${e.message}` }); }
  const h = HIST.get(cid), box = $(`hist-${cid}`);
  if (box) box.innerHTML = histHtml(cid);
  for (const el of document.querySelectorAll(`[data-prob="${cid}"]`)) el.innerHTML = probHtml(cid, el.dataset.sym);
  if (h.status === "computing" || h.refreshing) timers.set(cid, setTimeout(() => loadHist(cid), 4000));
}

function resultHtml(r, cid) {
  const mean = r.explain?.meaning;
  return `<p class="dim" style="margin:10px 0 6px">${kstFull(r.ts)} 실행 · ${r.picks.length}종목 · 순위는 관측값 순서입니다. 아래 확률은 과거 실측 비율이며 매매 권유가 아닙니다</p>` +
    (r.note ? `<p class="down" style="margin:0 0 6px">${esc(r.note)}</p>` : "") +
    (r.picks.length ? r.picks.map((p, i) => `<div class="cpick">
        <div class="pickHead" data-s="${p.symbol}" title="눌러서 차트 보기"><span class="rk">${i + 1}</span><span class="sym">${base(p.symbol)}</span><span class="mono">${fmtPrice(p.price)}</span>
          <span class="metrics">${Object.entries(p.metrics || {}).filter(([k]) => k !== "ok").map(([k, v]) => `${esc(mlabel(k))} <b>${metric(v)}</b>`).join(" · ")}</span>
          ${cid ? `<button data-track="${p.symbol}" data-px="${p.price}" data-cid="${esc(cid)}">추적</button>` : ""}</div>
        <details class="pickWhy" open><summary>왜 나왔나 — 조건의 항목별 지금 값과 뜻</summary>${whyHtml(p, mean)}</details>
        <div class="pickProb"><h5>그래서 과거에는 어땠나</h5><div data-prob="${esc(cid || "")}" data-sym="${p.symbol}">${probHtml(cid, p.symbol)}</div></div></div>`).join("")
      : '<div class="empty">지금은 조건에 맞는 종목이 없습니다</div>');
}

function renderList() {
  $("condList").innerHTML = list.map((c) => `<div class="card"><div class="condcard">
      <span class="nm">${esc(c.name)}</span><span class="ds">${esc(c.desc)}<br><span class="dim">${KIND[c.kind]}${c.interval === "5" ? " · 5분봉 기준" : ""} · 상위 ${c.top}개 · 24시간 거래대금 ${Number(c.min_turnover_24h_usdt).toLocaleString("en-US")} USDT 이상${c.desc === c.summary ? "" : ` · ${esc(c.summary)}`}${c.auto ? `<br><span class="up">${c.auto.interval_min}분마다 자동 확인 · 휴대폰 알림([알림] 메뉴에서 설정)</span>${c.auto.last_ms ? ` · 마지막 확인 ${new Date(c.auto.last_ms).toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit" })}` : " · 첫 확인 대기"}${c.auto.last_error ? ` · <span class="down">확인 실패: ${esc(c.auto.last_error)}</span>` : ""}` : ""}</span></span>
      <button class="primary" data-run="${esc(c.id)}">지금 실행</button>${c.mine === false ? '<span class="dim">함께 쓰는 조건 (바꾸려면 같은 내용으로 새 조건을 만드세요)</span>'
        : `<button data-edit="${esc(c.id)}">고치기</button><button data-hide="${esc(c.id)}">숨기기</button>`}</div>
      ${explainHtml(c)}<div class="result" id="res-${esc(c.id)}"></div></div>`).join("") || '<div class="empty">저장된 조건이 없습니다. [+ 새 조건 만들기]로 추가하세요.</div>';
}

async function load() {
  try {
    [list, F] = await Promise.all([api("/api/conditions"), api("/api/conditions/fields")]);
    S.conditions = list.map(({ id, name, desc }) => ({ id, name, desc })); emit("conditions", S.conditions);
    renderList(); loaded = true;
    for (const c of list) loadHist(c.id);
  } catch (e) { $("condList").innerHTML = `<div class="empty">조건 목록을 불러오지 못했습니다: ${esc(e.message)}</div>`; }
}

async function run(id, btn) {
  const box = $(`res-${id}`); btn.disabled = true; btn.textContent = "찾는 중…";
  try { const r = await api(`/api/conditions/${id}/run`, { method: "POST" }); PICKS.set(id, r); box.innerHTML = resultHtml(r, id); loadHist(id); }
  catch (e) { box.innerHTML = `<div class="empty">실행 실패: ${esc(e.message)}</div>`; }
  btn.disabled = false; btn.textContent = "지금 실행";
}

// ---- 편집기 ----------------------------------------------------------------
const is5 = () => E?.spec?.interval === "5";
const fieldList = () => is5() ? F.fields_5m : F.fields;
const fieldOf = (k) => fieldList().find((f) => f.key === k) || fieldList()[0];
function fieldOpts(sel) {
  const opt = (f) => `<option value="${f.key}" ${f.key === sel ? "selected" : ""}>${esc(f.name)}</option>`, ta = new Set(F.ta_keys);
  if (is5()) return `<optgroup label="5분봉 기준 (확정 5분봉 · 펀딩비만 실시간)">${F.fields_5m.map(opt).join("")}</optgroup>`;
  return `<optgroup label="실시간 (가격·거래대금·미결제약정·펀딩)">${F.fields.filter((f) => !ta.has(f.key)).map(opt).join("")}</optgroup>
    <optgroup label="지표 (확정 1시간봉)">${F.fields.filter((f) => ta.has(f.key)).map(opt).join("")}</optgroup>`;
}
function ruleRow(r) {
  return `<div class="rule" data-rule><select class="f">${fieldOpts(r.field)}</select>
    <input class="v" inputmode="decimal" value="${r.value ?? ""}" placeholder="값"><span class="unit dim">${esc(fieldOf(r.field).unit)}</span>
    <select class="o"><option value=">=" ${r.op === ">=" ? "selected" : ""}>이상</option><option value="<=" ${r.op === "<=" ? "selected" : ""}>이하</option></select>
    <button data-rm title="이 항목 빼기">빼기</button></div>`;
}
function newSpec(kind, interval = "60") {
  const s = { kind, interval, name: "", desc: "", top: 5, min_turnover_24h_usdt: interval === "5" ? 10000000 : 1000000 };
  if (kind === "custom" && interval === "5") Object.assign(s, { rules: [{ field: "chg_15m", op: ">=", value: 1 }, { field: "rvol_1h_recent", op: ">=", value: 2 }], rank_by: "chg_15m", rank_desc: true });
  else if (kind === "custom") Object.assign(s, { rules: [{ field: "chg_1h", op: ">=", value: 2 }, { field: "oi_chg_1h", op: ">=", value: 1 }], rank_by: "chg_1h", rank_desc: true });
  else for (const g of F.gradual) s[g.key] = g.default;
  return s;
}

function drawEditor() {
  const s = E.spec, isNew = !E.id, box = $("condEditor");
  const body = s.kind === "custom" ? `<div class="edsec"><h5>찾을 조건 — 아래 항목을 모두 만족하는 종목</h5><div id="edRules">${s.rules.map(ruleRow).join("")}</div>
        <button id="edAddRule">+ 항목 추가</button>
        <div class="blocks" ${is5() ? "hidden" : ""}><span class="dim">자주 쓰는 조각 넣기:</span>${F.blocks.map((b, i) => `<button data-block="${i}" title="${esc(b.rules.map((r) => `${fieldOf(r.field).name} ${r.op === ">=" ? "≥" : "≤"} ${r.value}`).join(", "))}">+ ${esc(b.name)}</button>`).join("")}</div>
        <p class="dim" style="margin:0;flex-basis:100%">${esc(is5() ? F.note_5m : F.ta_note)} 값이 없는 종목은 판단 불가로 빠집니다(0으로 채우지 않음).</p></div>
      <div class="edsec"><h5>순위</h5><label>이 값이 <select id="edRank">${fieldOpts(s.rank_by || s.rules[0]?.field)}</select></label>
        <select id="edDir"><option value="1" ${s.rank_desc !== false ? "selected" : ""}>큰 순서</option><option value="0" ${s.rank_desc === false ? "selected" : ""}>작은 순서</option></select></div>`
    : s.kind === "gradual" ? `<div class="edsec"><h5>점진 매수세 — 계단식으로 오르고 미결제약정이 꾸준히 느는 종목 (값을 바꿔 보세요)</h5>
        <div class="gparams">${F.gradual.map((g) => `<label>${esc(g.name)} <input data-gp="${g.key}" inputmode="decimal" value="${s[g.key] ?? ""}"></label>`).join("")}</div></div>`
    : `<div class="edsec"><span class="dim">급등 매수세 방식은 5분·1시간 동시 상승 + 미결제약정 증가 + 펀딩 과열선 미만으로 고정입니다. 아래 공통 값만 고칠 수 있습니다.</span></div>`;
  box.hidden = false;
  box.innerHTML = `<div class="edhead"><b>${isNew ? `새 조건 — 추가하면 "${esc(F.next.name)}"으로 저장됩니다` : `${esc(s.name)} 고치기`}</b><button id="edClose">닫기</button></div>
    ${isNew ? `<div class="edsec"><label class="chk"><input type="radio" name="edKind" value="custom" ${s.kind === "custom" ? "checked" : ""}> 직접 조합 (항목 · 값 · 이상/이하)</label>
      <label class="chk"><input type="radio" name="edKind" value="gradual" ${s.kind === "gradual" ? "checked" : ""}> 점진 매수세 방식 (사용자조건2의 값을 바꿔서)</label></div>` : ""}
    ${isNew && s.kind === "custom" ? `<div class="edsec"><h5>봉 주기</h5>
      <label class="chk"><input type="radio" name="edIv" value="60" ${!is5() ? "checked" : ""}> 1시간봉 기준 (과거 실측은 24시간 뒤)</label>
      <label class="chk"><input type="radio" name="edIv" value="5" ${is5() ? "checked" : ""}> 5분봉 기준 — 단기 (과거 실측은 1시간 뒤)</label></div>`
      : s.kind === "custom" ? `<div class="edsec"><span class="dim">${is5() ? "5분봉 기준 조건" : "1시간봉 기준 조건"} (주기는 만든 뒤에는 바꿀 수 없습니다)</span></div>` : ""}
    ${body}
    <div class="edsec"><h5>공통</h5><label>보여 줄 종목 수 <input id="edTop" inputmode="numeric" value="${s.top}" style="width:60px"></label>
      <label>24시간 거래대금 최소 <input id="edTurn" inputmode="numeric" value="${s.min_turnover_24h_usdt}" style="width:120px"> USDT</label></div>
    <div class="edsec"><label>이름 <input id="edName" value="${esc(s.name)}" placeholder="${esc(isNew ? F.next.name : s.name)}" maxlength="30"></label>
      <label>한 줄 설명 <input id="edDesc" value="${esc(s.desc)}" placeholder="비워 두면 조건 내용으로 자동 작성" maxlength="200" style="width:min(420px,70vw)"></label></div>
    <div class="edsec"><button id="edPreview" class="primary">찾아보기</button>
      <button id="edSave" ${isNew && !previewed ? "disabled" : ""}>${isNew ? `${esc(F.next.name)}(으)로 추가` : "저장"}</button>
      <span class="dim">${isNew ? "먼저 [찾아보기]로 어떤 종목이 나오는지 확인한 뒤 추가합니다." : "저장하면 이 조건으로 추적 중인 종목의 대조 기준도 함께 바뀝니다."}</span></div>
    <div class="result" id="edResult"></div>`;
}

function readForm() {
  const s = E.spec, num = (v, name) => { const x = parseFloat(String(v).replace(/,/g, "")); if (!Number.isFinite(x)) throw new Error(`${name} 값을 숫자로 넣으세요`); return x; };
  const out = { kind: s.kind, interval: s.interval || "60", name: $("edName").value.trim(), desc: $("edDesc").value.trim(),
    top: Math.round(num($("edTop").value, "보여 줄 종목 수")), min_turnover_24h_usdt: num($("edTurn").value, "24시간 거래대금 최소") };
  if (s.kind === "custom") {
    out.rules = [...$("edRules").querySelectorAll("[data-rule]")].map((r) => { const f = r.querySelector(".f").value;
      return { field: f, op: r.querySelector(".o").value, value: num(r.querySelector(".v").value, fieldOf(f).name) }; });
    out.rank_by = $("edRank").value; out.rank_desc = $("edDir").value === "1";
  } else if (s.kind === "gradual") {
    for (const g of F.gradual) { const v = num($("condEditor").querySelector(`[data-gp=${g.key}]`).value, g.name);
      out[g.key] = ["bars", "min_up_bars", "min_oi_up_hours"].includes(g.key) ? Math.round(v) : v; }
  }
  return out;
}
function keep() { try { Object.assign(E.spec, readForm()); } catch { /* 입력 중인 값은 그대로 둔다 */ } }

async function preview() {
  const box = $("edResult"), btn = $("edPreview");
  try {
    const spec = readForm(); Object.assign(E.spec, spec);
    btn.disabled = true; btn.textContent = "찾는 중…";
    const r = await postJSON("/api/conditions/preview", spec);
    previewed = true; $("edSave").disabled = false;
    box.innerHTML = `<p style="margin:10px 0 0"><b>조건:</b> ${esc(r.summary)}</p>` + resultHtml(r, null);
  } catch (e) { box.innerHTML = `<div class="empty">찾아보기 실패: ${esc(e.message)}</div>`; }
  btn.disabled = false; btn.textContent = "찾아보기";
}

async function saveCond() {
  try {
    const spec = readForm();
    const c = E.id ? await api(`/api/conditions/${E.id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(spec) })
      : await postJSON("/api/conditions", spec);
    E = null; $("condEditor").hidden = true;
    await load();
    const card = $(`res-${c.id}`);
    if (card) { card.innerHTML = `<p class="up" style="margin:10px 0 0">${esc(c.name)} 저장됨 — [지금 실행]으로 찾을 수 있습니다.</p>`; card.scrollIntoView({ block: "center" }); }
  } catch (e) { alert(e.message); }
}

async function track(btn) {
  const sym = btn.dataset.track, cid = btn.dataset.cid;
  if (S.watch.some((w) => w.symbol === sym) && !confirm(`${base(sym)}은(는) 이미 추적 중입니다. 새 매수가로 다시 등록할까요?`)) return;
  const v = prompt(`${base(sym)} 매수가를 넣으세요 (지금 가격 ${fmtPrice(+btn.dataset.px)})`, btn.dataset.px);
  if (v == null) return;
  const px = parseFloat(v); if (!(px > 0)) return alert("매수가를 숫자로 넣으세요");
  try { await postJSON("/api/watch", { symbol: sym, entry_price: px, cond: cid }); location.hash = "#/trades"; } catch (e) { alert(e.message); }
}

export function init() {
  $("condNew").addEventListener("click", async () => { if (!F) await load(); if (!F) return;
    E = { id: null, spec: newSpec("custom") }; previewed = false; drawEditor(); $("condEditor").scrollIntoView({ block: "start" }); });
  $("condEditor").addEventListener("click", (e) => {
    const id = e.target.id;
    if (id === "edClose") { E = null; $("condEditor").hidden = true; }
    else if (id === "edAddRule") { keep(); E.spec.rules.push({ field: is5() ? "chg_5m" : "rvol_1h_recent", op: ">=", value: 2 }); previewed = false; drawEditor(); }
    else if (e.target.dataset.block !== undefined) { keep(); const have = new Set(E.spec.rules.map((r) => r.field + r.op));
      for (const r of F.blocks[+e.target.dataset.block].rules) if (!have.has(r.field + r.op)) E.spec.rules.push({ ...r });
      previewed = false; drawEditor(); }
    else if (e.target.dataset.rm !== undefined) { const row = e.target.closest("[data-rule]"), i = [...$("edRules").children].indexOf(row);
      keep(); E.spec.rules.splice(i, 1); previewed = false; drawEditor(); }
    else if (id === "edPreview") preview();
    else if (id === "edSave") saveCond();
    else { const s = e.target.closest("tr, .pickHead")?.dataset.s; if (s) openSymbol(s); }
  });
  $("condEditor").addEventListener("change", (e) => {
    if (e.target.name === "edIv") { const keepName = { name: $("edName").value, desc: $("edDesc").value };
      E.spec = Object.assign(newSpec("custom", e.target.value), keepName); previewed = false; return drawEditor(); }
    if (e.target.name === "edKind") { const keepName = { name: $("edName").value, desc: $("edDesc").value };
      E.spec = Object.assign(newSpec(e.target.value), keepName); previewed = false; return drawEditor(); }
    if (e.target.classList.contains("f")) e.target.closest("[data-rule]").querySelector(".unit").textContent = fieldOf(e.target.value).unit;
  });
  $("condEditor").addEventListener("input", (e) => { if (["edName", "edDesc"].includes(e.target.id)) return;
    previewed = false; if (E && !E.id && $("edSave")) $("edSave").disabled = true; });
  $("condList").addEventListener("click", async (e) => {
    const d = e.target.dataset || {};
    if (d.run) return run(d.run, e.target);
    if (d.track) return track(e.target);
    if (d.edit) { const c = list.find((x) => x.id === d.edit); E = { id: c.id, spec: structuredClone(c) }; previewed = true; drawEditor();
      return $("condEditor").scrollIntoView({ block: "start" }); }
    if (d.hide) { if (!confirm(`${d.hide} 조건을 목록에서 숨길까요? (기록은 남고, 이 조건으로 추적 중인 종목의 대조는 계속됩니다)`)) return;
      try { await api(`/api/conditions/${d.hide}`, { method: "DELETE" }); await load(); } catch (err) { alert(err.message); } return; }
    const s = e.target.closest("tr, .pickHead")?.dataset.s; if (s) openSymbol(s);
  });
}
export function show() { if (!loaded) load(); }
