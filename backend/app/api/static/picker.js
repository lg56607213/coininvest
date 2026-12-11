// 돋보기 종목 선택기: 종목을 손으로 적는 대신 검색해서 목록의 이름을 눌러 고른다.
// attach(input, { onPick, keep }) — keep=true 면 고른 이름을 입력칸에 남기고 input.dataset.sym 에 종목 코드를 둔다.
import { base, esc, fmtPrice, pct } from "./util.js";
import { S } from "./state.js";

const KEY = "cr.recent";
export const recent = () => JSON.parse(localStorage.getItem(KEY) || "[]");
export function remember(sym) { localStorage.setItem(KEY, JSON.stringify([sym, ...recent().filter((s) => s !== sym)].slice(0, 8))); }

export function matches(q, limit = 12) {
  q = q.trim().toUpperCase().replace(/USDT$/, "");
  if (!q) return [];
  const rank = (r) => { const b = base(r.symbol); return b === q ? 0 : b.startsWith(q) ? 1 : r.symbol.includes(q) ? 2 : 9; };
  return [...S.rows.values()].filter((r) => rank(r) < 9)
    .sort((a, b) => rank(a) - rank(b) || (b.turnover_24h || 0) - (a.turnover_24h || 0)).slice(0, limit);
}
// 아무것도 안 적었을 때 보여 줄 목록: 추적 중 → 최근 본 코인 → 24시간 거래대금 상위
function suggestions(limit = 10) {
  const seen = new Set(), out = [];
  const add = (sym, tag) => { const r = S.rows.get(sym); if (r && !seen.has(sym) && out.length < limit) { seen.add(sym); out.push({ r, tag }); } };
  for (const w of S.watch) add(w.symbol, "추적 중");
  for (const s of recent()) add(s, "최근");
  for (const r of [...S.rows.values()].sort((a, b) => (b.turnover_24h || 0) - (a.turnover_24h || 0)).slice(0, limit)) add(r.symbol, "거래대금 상위");
  return out;
}

export function attach(input, { onPick, keep = false } = {}) {
  const wrap = document.createElement("span"); wrap.className = "pick";
  input.parentNode.insertBefore(wrap, input); wrap.appendChild(input);
  const list = document.createElement("div"); list.className = "pickList"; list.hidden = true; wrap.appendChild(list);
  input.setAttribute("role", "combobox"); input.setAttribute("aria-autocomplete", "list"); input.autocomplete = "off";
  let items = [], idx = 0;

  function draw() {
    const q = input.value.trim();
    const rows = q ? matches(q).map((r) => ({ r, tag: "" })) : suggestions();
    items = rows.map((x) => x.r.symbol); idx = Math.min(idx, Math.max(items.length - 1, 0));
    list.innerHTML = rows.map(({ r, tag }, i) => `<div class="pk ${i === idx ? "on" : ""}" data-pick="${r.symbol}" role="option">
        <b>${esc(base(r.symbol))}</b><span class="dim">${tag || "USDT 무기한"}</span>
        <span class="mono">${fmtPrice(r.price)}</span><span class="mono">${pct(r.chg_24h)}%</span></div>`).join("")
      || `<div class="empty">${S.rows.size ? `"${esc(q)}" — 감시 종목에 없습니다` : "종목 목록을 받는 중…"}</div>`;
    list.hidden = false;
  }
  function close() { list.hidden = true; }
  function pick(sym) {
    if (!sym || !S.rows.has(sym)) return;
    if (keep) { input.value = base(sym); input.dataset.sym = sym; } else { input.value = ""; delete input.dataset.sym; }
    close(); onPick?.(sym);
  }
  input.addEventListener("focus", () => { idx = 0; draw(); });
  input.addEventListener("input", () => { delete input.dataset.sym; idx = 0; draw(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); if (list.hidden) return draw();
      idx = (idx + (e.key === "ArrowDown" ? 1 : -1) + items.length) % Math.max(items.length, 1); draw();
      list.querySelector(".pk.on")?.scrollIntoView({ block: "nearest" }); }
    else if (e.key === "Enter") { e.preventDefault(); if (!list.hidden && items[idx]) pick(items[idx]); }
    else if (e.key === "Escape") { close(); e.stopPropagation(); }
  });
  // pointerdown: 입력칸이 포커스를 잃기 전에 고른다(휴대폰 터치 포함)
  list.addEventListener("pointerdown", (e) => { const el = e.target.closest("[data-pick]"); if (el) { e.preventDefault(); pick(el.dataset.pick); } });
  input.addEventListener("blur", () => setTimeout(close, 120));
  return { pick, close, clear() { input.value = ""; delete input.dataset.sym; } };
}
