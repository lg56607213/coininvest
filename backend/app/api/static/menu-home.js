// 첫 화면: 코인 검색. 고르면 코인 상세(차트 + 소개 + 주요 일정)로 간다.
import { $, base, fmtPrice, pct } from "./util.js";
import { S, on, openSymbol } from "./state.js";

const KEY = "cr.recent";
const recent = () => JSON.parse(localStorage.getItem(KEY) || "[]");
export function remember(sym) { localStorage.setItem(KEY, JSON.stringify([sym, ...recent().filter((s) => s !== sym)].slice(0, 8))); }

function chip(sym) { const r = S.rows.get(sym);
  return `<button class="coin" data-s="${sym}"><b>${base(sym)}</b> ${r ? `<span class="mono">${fmtPrice(r.price)} ${pct(r.chg_24h)}%</span>` : ""}</button>`; }

function matches(q) {
  const all = [...S.rows.values()];
  const rank = (r) => { const b = base(r.symbol); return b === q ? 0 : b.startsWith(q) ? 1 : r.symbol.includes(q) ? 2 : 9; };
  return all.filter((r) => rank(r) < 9).sort((a, b) => rank(a) - rank(b) || (b.turnover_24h || 0) - (a.turnover_24h || 0)).slice(0, 12);
}

function render() {
  if (!$("view-home").classList.contains("on")) return;
  const q = $("hq").value.trim().toUpperCase().replace(/USDT$/, "");
  $("hSuggest").innerHTML = !q ? "" : (matches(q).map((r) => `<div class="sg" data-s="${r.symbol}"><b>${base(r.symbol)}</b>
      <span class="dim">${r.symbol} 무기한</span><span class="mono">${fmtPrice(r.price)}</span><span class="mono">${pct(r.chg_24h)}%</span></div>`).join("")
    || `<div class="empty">${S.rows.size ? `"${q}" — Bybit USDT 무기한 감시 종목에 없습니다` : "종목 목록을 받는 중…"}</div>`);
  const rec = recent().filter((s) => S.rows.has(s));
  $("hRecent").innerHTML = rec.length ? `<h4>최근 본 코인</h4><div class="coins">${rec.map(chip).join("")}</div>` : "";
  $("hHold").innerHTML = S.watch.length ? `<h4>추적 중</h4><div class="coins">${S.watch.map((w) => chip(w.symbol)).join("")}</div>` : "";
}

export function init() {
  $("hq").addEventListener("input", render);
  $("hq").addEventListener("keydown", (e) => { if (e.key !== "Enter") return;
    const first = $("hSuggest").querySelector("[data-s]"); if (first) openSymbol(first.dataset.s); });
  $("view-home").addEventListener("click", (e) => { const s = e.target.closest("[data-s]")?.dataset.s; if (s) openSymbol(s); });
  on("snapshot", render); on("watch", render);
  setInterval(render, 3000);
}
export function show() { render(); $("hq").focus(); }
