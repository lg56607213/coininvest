// 공용 표시 함수. 시간은 UTC epoch ms로 받고 KST는 표시할 때만 쓴다.
export const $ = (id) => document.getElementById(id);
const TZ = "Asia/Seoul";
export const kst = (ms) => ms ? new Date(ms).toLocaleTimeString("ko-KR", { hour12: false, timeZone: TZ }) : "-";
export const kstFull = (ms) => ms ? new Date(ms).toLocaleString("ko-KR", { hour12: false, timeZone: TZ }) : "-";
export const kstShort = (ms) => ms ? new Date(ms).toLocaleString("ko-KR",
  { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: TZ }) : "-";
export const base = (sym) => sym.replace(/USDT$/, "");
export function esc(s) { return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
export function fmtPrice(v) { if (v == null) return "-"; const a = Math.abs(v);
  return a >= 1000 ? v.toFixed(1) : a >= 1 ? v.toFixed(4) : a >= 0.01 ? v.toFixed(5) : v.toPrecision(4); }
export function fmtUsd(v) { if (v == null) return "-"; const a = Math.abs(v);
  if (a >= 1e9) return (v / 1e9).toFixed(2) + "B"; if (a >= 1e6) return (v / 1e6).toFixed(1) + "M";
  if (a >= 1e3) return (v / 1e3).toFixed(0) + "K"; return v.toFixed(0); }
export function sign(v, digits = 2) { return (v > 0 ? "+" : "") + v.toFixed(digits); }
export function pct(v) { return v == null ? '<span class="dim">…</span>'
  : `<span class="${v > 0 ? "up" : v < 0 ? "down" : ""}">${sign(v)}</span>`; }
export async function api(path, opts) {
  const r = await fetch(path, opts);
  if (r.status === 401) { location.href = "/login?next=" + encodeURIComponent(location.pathname); throw new Error("로그인이 필요합니다"); }
  if (r.status === 402) { location.href = "/subscribe"; throw new Error("이용 기간이 끝났습니다"); }
  const body = await r.json().catch(() => null);
  if (!r.ok) throw new Error(body?.detail || `요청 실패 (${r.status})`);
  return body;
}
export const postJSON = (path, data) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
