// 화면 전체가 함께 쓰는 실시간 상태와 간단한 이벤트 버스.
export const S = { rows: new Map(), events: [], labels: {}, status: null, watch: [], chart: null, notify: false,
  conditions: [], watchGroups: [], pushOn: false };
const subs = {};
export function on(topic, fn) { (subs[topic] ||= []).push(fn); }
export function emit(topic, data) { for (const fn of subs[topic] || []) fn(data); }
export function openSymbol(sym) { location.hash = `#/s/${sym}`; }
export function evHtml(ev, isNew, withSym = true) {
  const t = new Date(ev.ts).toLocaleTimeString("ko-KR", { hour12: false, timeZone: "Asia/Seoul" });
  return `<div class="ev ${isNew ? "new" : ""}" data-s="${ev.symbol}"><span class="t">${t}</span>` +
    (withSym ? `<span class="s">${ev.symbol.replace(/USDT$/, "")}</span>` : " ") +
    `<span class="l">${S.labels[ev.rule] || ev.rule}</span><div class="m">${ev.message}</div></div>`;
}
