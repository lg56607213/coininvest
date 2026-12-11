// 추적관리: 지금은 보유 종목 추적(매수가 기준 점검 조건). 거래 기록·이력·손익 합계는 단계 D에서 붙인다.
import { $, api, base, fmtPrice, kstShort, pct, postJSON } from "./util.js";
import { S, on, openSymbol } from "./state.js";

function render() {
  $("wcards").innerHTML = S.watch.length ? S.watch.map((w) => {
    const conds = w.conditions.map((c) => {
      const cls = c.on ? "on" : c.on === null ? "na" : "", mark = c.on ? "●" : c.on === null ? "?" : "○";
      return `<div class="cond ${cls}"><span>${mark}</span><span>${c.label.replace("추적: ", "")}</span><span class="d">${c.detail}</span></div>`;
    }).join("");
    return `<div class="wcard ${w.on.length ? "alert" : ""}">
      <div class="wtop"><span class="ws" data-s="${w.symbol}">${base(w.symbol)}</span>
        <span class="wp">${fmtPrice(w.price)}</span><span>${pct(w.pnl_pct)}%</span>
        <span class="dim">최고가 대비 ${pct(w.from_peak_pct)}%</span>
        <button data-del="${w.symbol}">추적 해제</button></div>
      <div class="wmeta">매수가 ${fmtPrice(w.entry_price)} (${kstShort(w.entry_ms)}) · 진입 후 최고 ${fmtPrice(w.peak)} (${kstShort(w.peak_ms)})
        · 1시간 RSI ${w.indicators.rsi ?? "-"} · 켜진 조건 ${w.on.length}/${w.conditions.length}${w.stale ? " · 데이터 지연" : ""}</div>
      ${conds}</div>`;
  }).join("") : '<div class="empty">추적 중인 종목이 없습니다. 위에 종목과 매수가를 넣거나, 코인 화면에서 [추적 시작]을 누르세요.</div>';
  $("holdStrip").innerHTML = S.watch.map((w) => `<span class="hold ${w.on.length ? "alert" : ""}" data-s="${w.symbol}"
    title="켜진 점검 조건 ${w.on.length}개">${base(w.symbol)} ${pct(w.pnl_pct)}%${w.on.length ? ` ●${w.on.length}` : ""}</span>`).join("");
}

export function init() {
  $("wcards").addEventListener("click", async (e) => {
    const del = e.target.closest("[data-del]")?.dataset.del;
    if (del) { if (confirm(`${del} 추적을 해제할까요?`)) await api(`/api/watch/${del}`, { method: "DELETE" }).catch((err) => alert(err.message)); return; }
    const s = e.target.closest("[data-s]")?.dataset.s; if (s) openSymbol(s);
  });
  $("holdStrip").addEventListener("click", (e) => { const s = e.target.closest("[data-s]")?.dataset.s; if (s) openSymbol(s); });
  $("wAdd").addEventListener("click", async () => {
    let sym = $("wSym").value.trim().toUpperCase(); const px = parseFloat($("wPx").value);
    if (!sym || !(px > 0)) return alert("종목과 매수가를 입력하세요");
    if (!sym.endsWith("USDT")) sym += "USDT";
    try { await postJSON("/api/watch", { symbol: sym, entry_price: px }); $("wSym").value = ""; $("wPx").value = ""; }
    catch (err) { alert(err.message); }
  });
  on("watch", render);
}
export function show() { render(); }
