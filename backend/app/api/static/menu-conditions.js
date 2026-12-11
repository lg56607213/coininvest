// 검색조건: 지금은 저장된 사용자조건을 화면에서 바로 실행한다. 조건 편집기·자동 실행·사후 대조 표는 단계 C.
import { $, api, base, esc, fmtPrice, kstFull } from "./util.js";
import { openSymbol } from "./state.js";

let loaded = false;
function metric(v) { return typeof v === "number" ? (Math.abs(v) >= 1000 ? v.toFixed(0) : Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(2)) : esc(v); }

async function load() {
  try {
    const list = await api("/api/conditions");
    $("condList").innerHTML = list.map((c) => `<div class="card"><div class="condcard">
      <span class="nm">${esc(c.name)}</span><span class="ds">${esc(c.desc)}</span>
      <button class="primary" data-run="${esc(c.id)}">지금 실행</button></div><div class="result" id="res-${esc(c.id)}"></div></div>`).join("")
      || '<div class="empty">저장된 조건이 없습니다</div>';
    loaded = true;
  } catch (e) { $("condList").innerHTML = `<div class="empty">조건 목록을 불러오지 못했습니다: ${esc(e.message)}</div>`; }
}

async function run(id, btn) {
  const box = $(`res-${id}`); btn.disabled = true; btn.textContent = "찾는 중…";
  try {
    const r = await api(`/api/conditions/${id}/run`, { method: "POST" });
    box.innerHTML = `<p class="dim" style="margin:10px 0 6px">${kstFull(r.ts)} 실행 · ${r.picks.length}종목 · 관측값 순위이며 확률·매매 권유가 아닙니다</p>` +
      (r.picks.length ? `<div class="tablewrap"><table><thead><tr><th>순위</th><th>종목</th><th>현재가</th><th>조건에 쓰인 관측값</th></tr></thead><tbody>` +
        r.picks.map((p, i) => `<tr data-s="${p.symbol}"><td>${i + 1}</td><td><span class="sym">${base(p.symbol)}</span></td><td>${fmtPrice(p.price)}</td>
          <td class="metrics">${Object.entries(p.metrics || {}).map(([k, v]) => `${esc(k)} <b>${metric(v)}</b>`).join(" · ")}</td></tr>`).join("") +
        "</tbody></table></div>" : '<div class="empty">지금은 조건에 맞는 종목이 없습니다</div>');
  } catch (e) { box.innerHTML = `<div class="empty">실행 실패: ${esc(e.message)}</div>`; }
  btn.disabled = false; btn.textContent = "지금 실행";
}

export function init() {
  $("condList").addEventListener("click", (e) => {
    const id = e.target.dataset?.run; if (id) return run(id, e.target);
    const s = e.target.closest("tr")?.dataset.s; if (s) openSymbol(s);
  });
}
export function show() { if (!loaded) load(); }
