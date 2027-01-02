// 손실 지킴이([주문] 화면 안의 카드): 하루 손실 한도와 손절 없는 포지션·예약 주문을 서버가 지켜보고 휴대폰으로 알린다.
// 알리기만 한다. [손절 넣기]는 손절가를 채운 창을 띄울 뿐이고, 거기서 [확인]을 눌러야 나간다.
import { $, api, esc } from "./util.js";

const SIDE = { long: "롱", short: "숏" };
const px = (n) => (n == null ? "-" : String(+Number(n).toPrecision(6)));
const when = (ms) => (ms ? new Date(ms).toLocaleString("ko-KR", { timeZone: "Asia/Seoul", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "-");
const send = (path, method, data) => api(path, { method, headers: { "Content-Type": "application/json", "X-Requested-With": "coin-radar" }, body: JSON.stringify(data ?? {}) });
let G = null, openStops = null;

function status(v) {
  if (!v.on) return '<p class="dim">꺼져 있습니다. 켜면 이미 들고 있는 포지션과 걸려 있는 예약 주문부터 확인합니다.</p>';
  const L = v.last;
  if (L?.error) return `<p class="down">계좌를 읽지 못했습니다: ${esc(L.error)}</p>`;
  if (!L) return `<p class="dim">첫 확인을 기다리는 중입니다(${v.check_sec}초마다 확인).</p>`;
  const loss = L.loss_pct == null ? "자산을 읽지 못해 아직 셈하지 못했습니다" : `오늘 자산 <b class="${L.loss_pct > 0 ? "down" : "up"}">${L.loss_pct > 0 ? "−" : "+"}${Math.abs(L.loss_pct).toFixed(2)}%</b> / 한도 ${v.day_loss_pct}%`;
  const rows = L.issues.map((x) => `<li><b>${esc(x.symbol)}</b> ${SIDE[x.side]} ${x.kind === "order" ? `예약 ${px(x.price)}` : x.partial ? "일부만 손절 있음" : "손절 없음"}
      · ${v.stop_pct}% 자리 ${px(x.stop)}${x.passed ? ' <span class="down">이미 지남</span>' : ""}${x.loss_pct == null ? "" : ` · 거기까지 자산의 ${x.loss_pct}%`}
      ${x.kind === "position" && !x.passed && !x.partial ? `<button data-gstop="${esc(x.symbol)}|${x.side}|${px(x.stop)}">손절 넣기</button>` : ""}</li>`).join("");
  return `<p>${loss} <span class="dim">· 기준 ${when(v.base_ms)} · 확인 ${when(L.ts)}</span></p>
    ${rows ? `<ul class="jnList">${rows}</ul>` : '<p class="up">손절 없는 포지션과 예약 주문이 없습니다.</p>'}`;
}
function render() {
  const v = G, box = $("odGuard");
  box.hidden = !v; if (!v || box.querySelector("input:focus")) return;      // 값을 넣는 중에는 다시 그리지 않는다
  box.innerHTML = `<h4 style="margin:0 0 6px">손실 지킴이</h4>${status(v)}
    <div class="ppRow"><label>하루 손실 한도(%) <input type="number" id="gDay" step="0.5" min="0.1" max="${v.max_pct}" value="${v.day_loss_pct}" style="width:80px"></label>
      <label>손절 폭(%) <input type="number" id="gStop" step="0.5" min="0.1" max="${v.max_pct}" value="${v.stop_pct}" style="width:80px"></label>
      <button id="gSave" class="primary">${v.on ? "저장" : "켜기"}</button>${v.on ? '<button id="gOff">끄기</button><button id="gBase">오늘 기준 다시 잡기</button>' : ""}</div>
    <p id="gMsg" class="down" role="status" style="margin:6px 0 0"></p>
    <p class="dim" style="margin:6px 0 0">알림만 보냅니다. 손절을 걸거나 정리하는 주문은 직접 누를 때만 나갑니다. 하루는 한국 시간 0시부터이고, 입출금한 날은 기준을 다시 잡아 주세요.</p>`;
}
async function run(fn) { try { G = await fn(); document.activeElement?.blur(); render(); } catch (e) { $("gMsg").textContent = e.message; } }
const save = (on) => run(() => send("/api/guard", "PUT", { on, day_loss_pct: Number($("gDay").value), stop_pct: Number($("gStop").value) }));

export async function load() { try { G = await api("/api/guard"); } catch { G = null; } render(); }      // 서버에서 꺼 두면 칸을 보이지 않는다
export function init(onStops) {
  openStops = onStops;
  $("odGuard").addEventListener("click", (e) => {
    const t = e.target;
    if (t.id === "gSave") return save(true);
    if (t.id === "gOff") return save(false);
    if (t.id === "gBase") return run(() => send("/api/guard/rebase", "POST"));
    if (t.dataset.gstop) { const [symbol, side, sl] = t.dataset.gstop.split("|"); openStops(symbol, side, sl); }
  });
  setInterval(() => { if (G?.on && $("view-order").classList.contains("on") && !document.hidden) load(); }, 15000);
}
