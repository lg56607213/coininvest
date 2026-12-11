// 검색조건: 조건으로 지금 시장에서 종목을 찾는다. 새 조건은 [찾아보기]로 결과를 본 뒤 [추가]하면 사용자조건N으로 저장된다.
// 찾은 종목의 [추적]을 누르면 그 조건을 "찾은 조건"으로 적어 추적관리에 넣는다(조건에서 벗어나면 알림).
import { $, api, base, esc, fmtPrice, kstFull, postJSON } from "./util.js";
import { S, emit, openSymbol } from "./state.js";

let loaded = false, F = null, list = [], E = null, previewed = false;
const KIND = { custom: "직접 조합", gradual: "점진 매수세 방식", surge: "급등 매수세 방식" };
function metric(v) { return typeof v === "number" ? (Math.abs(v) >= 1000 ? Math.round(v).toLocaleString("en-US") : Math.abs(v) >= 10 ? v.toFixed(1) : +v.toFixed(4))
  : v === true ? "예" : v === false ? "아니오" : esc(v ?? "-"); }
const mlabel = (k) => F?.metric_labels?.[k] || k;

function resultHtml(r, cid) {
  return `<p class="dim" style="margin:10px 0 6px">${kstFull(r.ts)} 실행 · ${r.picks.length}종목 · 관측값 순위이며 확률·매매 권유가 아닙니다</p>` +
    (r.picks.length ? `<div class="tablewrap"><table><thead><tr><th>순위</th><th>종목</th><th>현재가</th><th>조건에 쓰인 관측값</th>${cid ? "<th></th>" : ""}</tr></thead><tbody>` +
      r.picks.map((p, i) => `<tr data-s="${p.symbol}"><td>${i + 1}</td><td><span class="sym">${base(p.symbol)}</span></td><td>${fmtPrice(p.price)}</td>
        <td class="metrics">${Object.entries(p.metrics || {}).filter(([k]) => k !== "ok").map(([k, v]) => `${esc(mlabel(k))} <b>${metric(v)}</b>`).join(" · ")}</td>
        ${cid ? `<td><button data-track="${p.symbol}" data-px="${p.price}" data-cid="${esc(cid)}">추적</button></td>` : ""}</tr>`).join("") +
      "</tbody></table></div>" : '<div class="empty">지금은 조건에 맞는 종목이 없습니다</div>');
}

function renderList() {
  $("condList").innerHTML = list.map((c) => `<div class="card"><div class="condcard">
      <span class="nm">${esc(c.name)}</span><span class="ds">${esc(c.desc)}<br><span class="dim">${KIND[c.kind]} · 상위 ${c.top}개 · 24시간 거래대금 ${Number(c.min_turnover_24h_usdt).toLocaleString("en-US")} USDT 이상${c.desc === c.summary ? "" : ` · ${esc(c.summary)}`}</span></span>
      <button class="primary" data-run="${esc(c.id)}">지금 실행</button><button data-edit="${esc(c.id)}">고치기</button><button data-hide="${esc(c.id)}">숨기기</button></div>
      <div class="result" id="res-${esc(c.id)}"></div></div>`).join("") || '<div class="empty">저장된 조건이 없습니다. [+ 새 조건 만들기]로 추가하세요.</div>';
}

async function load() {
  try {
    [list, F] = await Promise.all([api("/api/conditions"), api("/api/conditions/fields")]);
    S.conditions = list.map(({ id, name, desc }) => ({ id, name, desc })); emit("conditions", S.conditions);
    renderList(); loaded = true;
  } catch (e) { $("condList").innerHTML = `<div class="empty">조건 목록을 불러오지 못했습니다: ${esc(e.message)}</div>`; }
}

async function run(id, btn) {
  const box = $(`res-${id}`); btn.disabled = true; btn.textContent = "찾는 중…";
  try { box.innerHTML = resultHtml(await api(`/api/conditions/${id}/run`, { method: "POST" }), id); }
  catch (e) { box.innerHTML = `<div class="empty">실행 실패: ${esc(e.message)}</div>`; }
  btn.disabled = false; btn.textContent = "지금 실행";
}

// ---- 편집기 ----------------------------------------------------------------
const fieldOf = (k) => F.fields.find((f) => f.key === k) || F.fields[0];
function fieldOpts(sel) {
  const opt = (f) => `<option value="${f.key}" ${f.key === sel ? "selected" : ""}>${esc(f.name)}</option>`, ta = new Set(F.ta_keys);
  return `<optgroup label="실시간 (가격·거래대금·미결제약정·펀딩)">${F.fields.filter((f) => !ta.has(f.key)).map(opt).join("")}</optgroup>
    <optgroup label="지표 (확정 1시간봉)">${F.fields.filter((f) => ta.has(f.key)).map(opt).join("")}</optgroup>`;
}
function ruleRow(r) {
  return `<div class="rule" data-rule><select class="f">${fieldOpts(r.field)}</select>
    <input class="v" inputmode="decimal" value="${r.value ?? ""}" placeholder="값"><span class="unit dim">${esc(fieldOf(r.field).unit)}</span>
    <select class="o"><option value=">=" ${r.op === ">=" ? "selected" : ""}>이상</option><option value="<=" ${r.op === "<=" ? "selected" : ""}>이하</option></select>
    <button data-rm title="이 항목 빼기">빼기</button></div>`;
}
function newSpec(kind) {
  const s = { kind, name: "", desc: "", top: 5, min_turnover_24h_usdt: 1000000 };
  if (kind === "custom") Object.assign(s, { rules: [{ field: "chg_1h", op: ">=", value: 2 }, { field: "oi_chg_1h", op: ">=", value: 1 }], rank_by: "chg_1h", rank_desc: true });
  else for (const g of F.gradual) s[g.key] = g.default;
  return s;
}

function drawEditor() {
  const s = E.spec, isNew = !E.id, box = $("condEditor");
  const body = s.kind === "custom" ? `<div class="edsec"><h5>찾을 조건 — 아래 항목을 모두 만족하는 종목</h5><div id="edRules">${s.rules.map(ruleRow).join("")}</div>
        <button id="edAddRule">+ 항목 추가</button>
        <div class="blocks"><span class="dim">자주 쓰는 조각 넣기:</span>${F.blocks.map((b, i) => `<button data-block="${i}" title="${esc(b.rules.map((r) => `${fieldOf(r.field).name} ${r.op === ">=" ? "≥" : "≤"} ${r.value}`).join(", "))}">+ ${esc(b.name)}</button>`).join("")}</div>
        <p class="dim" style="margin:0;flex-basis:100%">${esc(F.ta_note)} 값이 없는 종목은 판단 불가로 빠집니다(0으로 채우지 않음).</p></div>
      <div class="edsec"><h5>순위</h5><label>이 값이 <select id="edRank">${fieldOpts(s.rank_by || s.rules[0]?.field)}</select></label>
        <select id="edDir"><option value="1" ${s.rank_desc !== false ? "selected" : ""}>큰 순서</option><option value="0" ${s.rank_desc === false ? "selected" : ""}>작은 순서</option></select></div>`
    : s.kind === "gradual" ? `<div class="edsec"><h5>점진 매수세 — 계단식으로 오르고 미결제약정이 꾸준히 느는 종목 (값을 바꿔 보세요)</h5>
        <div class="gparams">${F.gradual.map((g) => `<label>${esc(g.name)} <input data-gp="${g.key}" inputmode="decimal" value="${s[g.key] ?? ""}"></label>`).join("")}</div></div>`
    : `<div class="edsec"><span class="dim">급등 매수세 방식은 5분·1시간 동시 상승 + 미결제약정 증가 + 펀딩 과열선 미만으로 고정입니다. 아래 공통 값만 고칠 수 있습니다.</span></div>`;
  box.hidden = false;
  box.innerHTML = `<div class="edhead"><b>${isNew ? `새 조건 — 추가하면 "${esc(F.next.name)}"으로 저장됩니다` : `${esc(s.name)} 고치기`}</b><button id="edClose">닫기</button></div>
    ${isNew ? `<div class="edsec"><label class="chk"><input type="radio" name="edKind" value="custom" ${s.kind === "custom" ? "checked" : ""}> 직접 조합 (항목 · 값 · 이상/이하)</label>
      <label class="chk"><input type="radio" name="edKind" value="gradual" ${s.kind === "gradual" ? "checked" : ""}> 점진 매수세 방식 (사용자조건2의 값을 바꿔서)</label></div>` : ""}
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
  const out = { kind: s.kind, name: $("edName").value.trim(), desc: $("edDesc").value.trim(),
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
    else if (id === "edAddRule") { keep(); E.spec.rules.push({ field: "rvol_1h_recent", op: ">=", value: 2 }); previewed = false; drawEditor(); }
    else if (e.target.dataset.block !== undefined) { keep(); const have = new Set(E.spec.rules.map((r) => r.field + r.op));
      for (const r of F.blocks[+e.target.dataset.block].rules) if (!have.has(r.field + r.op)) E.spec.rules.push({ ...r });
      previewed = false; drawEditor(); }
    else if (e.target.dataset.rm !== undefined) { const row = e.target.closest("[data-rule]"), i = [...$("edRules").children].indexOf(row);
      keep(); E.spec.rules.splice(i, 1); previewed = false; drawEditor(); }
    else if (id === "edPreview") preview();
    else if (id === "edSave") saveCond();
    else { const s = e.target.closest("tr")?.dataset.s; if (s) openSymbol(s); }
  });
  $("condEditor").addEventListener("change", (e) => {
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
    const s = e.target.closest("tr")?.dataset.s; if (s) openSymbol(s);
  });
}
export function show() { if (!loaded) load(); }
