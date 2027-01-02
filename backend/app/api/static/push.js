// 휴대폰·브라우저 푸시 알림과 홈 화면 아이콘 설치. 화면을 닫아 두어도 추적 알림이 온다.
import { $, api, esc, postJSON } from "./util.js";
import { S, emit } from "./state.js";

export const canPush = () => P.supported;      // 이 브라우저가 알림을 받을 수 있는가(아이폰은 홈 화면 아이콘으로 열었을 때만)
export const P = { supported: false, reg: null, sub: null, server: null, installEvt: null, msg: "" };
const ua = navigator.userAgent;
const isIOS = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const isMobile = isIOS || /Android/.test(ua);
const inApp = /KAKAOTALK|NAVER\(inapp|Instagram|FBAN|FBAV|Line\//i.test(ua);   // 메신저 · 포털 앱 안에서 열린 화면. 여기서는 아이콘을 만들 수 없다
const INSTALL_SEEN = "install_seen";
const standalone = () => window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

function keyBytes(b64) {
  const s = atob((b64 + "=".repeat((4 - (b64.length % 4)) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(s, (c) => c.charCodeAt(0));
}
const subBody = (sub, radar) => ({ ...sub.toJSON(), radar, label: (isIOS ? "iPhone" : /Android/.test(ua) ? "Android" : "PC") });

async function refresh() {
  try {
    P.sub = P.reg ? await P.reg.pushManager.getSubscription() : null;
    P.server = await api("/api/push" + (P.sub ? `?endpoint=${encodeURIComponent(P.sub.endpoint)}` : ""));
    // 브라우저는 구독 중인데 서버 기록이 없으면(서버 이전 등) 다시 등록한다
    if (P.sub && P.server.enabled && !P.server.subscribed) P.server = await postJSON("/api/push/subscribe", subBody(P.sub, false));
  } catch (e) { P.msg = e.message; }
  S.pushOn = Boolean(P.sub && P.server?.subscribed);
  render();
}

export async function enable() {
  P.msg = "";
  try {
    if (!P.supported) throw new Error(isIOS && !standalone() ? "아이폰은 먼저 홈 화면에 아이콘을 만든 뒤, 그 아이콘으로 열어야 알림을 켤 수 있습니다" : "이 브라우저는 푸시 알림을 지원하지 않습니다");
    if (!P.server?.enabled) throw new Error(P.server?.error || "서버 푸시가 꺼져 있습니다");
    const perm = await Notification.requestPermission();
    if (perm !== "granted") throw new Error("알림 권한이 거부되어 있습니다. 브라우저(또는 휴대폰 설정)에서 이 사이트의 알림을 허용해 주세요");
    P.sub = await P.reg.pushManager.getSubscription() ||
      await P.reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(P.server.public_key) });
    P.server = await postJSON("/api/push/subscribe", subBody(P.sub, false));
    const r = await postJSON("/api/push/test", {});
    P.msg = r.sent ? "켜졌습니다. 방금 시험 알림을 보냈습니다." : "구독은 됐지만 시험 알림 전송에 실패했습니다.";
  } catch (e) { P.msg = e.message; }
  await refresh();
}

export async function disable() {
  try {
    if (P.sub) { await postJSON("/api/push/unsubscribe", { endpoint: P.sub.endpoint }); await P.sub.unsubscribe(); }
    P.msg = "이 기기의 알림을 껐습니다.";
  } catch (e) { P.msg = e.message; }
  await refresh();
}

async function setRadar(on) {
  try { P.server = await postJSON("/api/push/subscribe", subBody(P.sub, on)); } catch (e) { P.msg = e.message; }
  render();
}

async function test() {
  try { const r = await postJSON("/api/push/test", {}); P.msg = `시험 알림: 보냄 ${r.sent} · 실패 ${r.failed} · 정리 ${r.removed}`; }
  catch (e) { P.msg = e.message; }
  render();
}

async function install() {
  if (!P.installEvt) return;
  P.installEvt.prompt(); await P.installEvt.userChoice.catch(() => {}); P.installEvt = null; render();
}

function installHtml() {
  if (standalone()) return "";
  if (P.installEvt) return `<div class="pushrow"><b>홈 화면 아이콘</b><span class="dim">주소를 치지 않고 아이콘으로 바로 엽니다.</span>
    <button data-push="install" class="primary">홈 화면에 아이콘 만들기</button></div>`;
  return `<div class="pushrow"><b>홈 화면 아이콘</b><span class="dim">${installHow()}</span></div>`;
}

export function installHow() {
  if (inApp) return `지금은 다른 앱 안에서 열려 있어 아이콘을 만들 수 없습니다. 화면 메뉴에서 <b>다른 브라우저로 열기</b>를 누른 뒤 ${isIOS ? "Safari" : "크롬"}에서 다시 해 주세요.`;
  const how = isIOS ? "Safari 아래쪽 <b>공유 버튼(네모에 화살표)</b> → <b>홈 화면에 추가</b>"
    : /Android/.test(ua) ? "브라우저 오른쪽 위 <b>⋮ 메뉴</b> → <b>홈 화면에 추가</b>(또는 앱 설치)"
    : "주소창 오른쪽의 <b>설치 아이콘</b>(또는 브라우저 메뉴 → 앱 설치)";
  return `${how}를 누르면 코인인베스트 아이콘이 생깁니다.${isIOS ? " 아이폰은 이렇게 만든 아이콘으로 열어야 알림도 켤 수 있습니다." : ""}`;
}

// 첫 화면 안내: 휴대폰 브라우저로 들어온 사람에게만. 아이콘으로 열었거나 [닫기]를 누른 기기에는 다시 보이지 않는다.
function renderHomeCard() {
  const box = $("homeInstall"); if (!box) return;
  box.hidden = !isMobile || standalone() || Boolean(localStorage.getItem(INSTALL_SEEN));
  if (box.hidden) return;
  box.innerHTML = `<div class="pushrow"><b>앱처럼 쓰기</b><span class="dim">${P.installEvt ? "홈 화면에 아이콘을 만들면 주소를 치지 않고 바로 열립니다." : installHow()}</span>
    ${P.installEvt ? `<button data-push="install" class="primary">홈 화면에 아이콘 만들기</button>` : ""}<button data-push="install-close">닫기</button></div>`;
}

function render() {
  renderHomeCard();
  const on = S.pushOn, sv = P.server;
  const btn = $("notifyBtn"); if (btn) { btn.textContent = on ? "이 기기 알림 켜짐 (끄기)" : "휴대폰·PC 알림 켜기"; btn.classList.toggle("on", on); }
  const ib = $("installBtn"); if (ib) ib.hidden = !P.installEvt;
  if ($("notifyMsg")) $("notifyMsg").textContent = P.msg;
  const card = $("pushCard"); if (!card) return;
  const state = on ? `<span class="up">● 이 기기로 알림을 보내는 중</span>`
    : !P.supported ? `<span class="dim">${isIOS && !standalone() ? "아이폰은 홈 화면 아이콘으로 열어야 켤 수 있습니다" : "이 브라우저는 푸시 알림을 지원하지 않습니다"}</span>`
    : sv && !sv.enabled ? `<span class="down">${esc(sv.error || "서버 푸시가 꺼져 있습니다")}</span>` : `<span class="dim">꺼져 있음</span>`;
  card.innerHTML = `<div class="pushrow"><b>휴대폰 알림</b>${state}
      <span class="dim">이 기기로 알림을 받을지 정합니다. 켜 두면 화면을 닫아 두어도 알림이 옵니다. 어떤 알림을 받을지는 아래에서 고릅니다.${sv ? ` 알림 받는 기기 ${sv.devices}대.` : ""}</span>
      ${on ? `<label class="chk"><input type="checkbox" data-push="radar" ${sv?.radar ? "checked" : ""}> 레이더 특이 신호(추적하지 않는 종목의 강한 신호)도 이 기기로 받기</label>
        <button data-push="test">시험 알림 보내기</button><button data-push="off">끄기</button>`
      : P.supported && sv?.enabled ? `<button data-push="on" class="primary">알림 켜기</button>` : ""}</div>
    ${installHtml()}${P.msg ? `<p class="dim" style="margin:8px 0 0">${esc(P.msg)}</p>` : ""}`;
  emit("push", P);
}

export async function init() {
  P.supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); P.installEvt = e; render(); });
  window.addEventListener("appinstalled", () => { P.installEvt = null; localStorage.setItem(INSTALL_SEEN, "1"); render(); });
  document.addEventListener("click", (e) => {
    const a = e.target.dataset?.push;
    if (a === "on") enable(); else if (a === "off") disable(); else if (a === "test") test(); else if (a === "install") install();
    else if (a === "install-close") { localStorage.setItem(INSTALL_SEEN, "1"); render(); }
  });
  document.addEventListener("change", (e) => { if (e.target.dataset?.push === "radar") setRadar(e.target.checked); });
  $("notifyBtn")?.addEventListener("click", () => (S.pushOn ? disable() : enable()));
  $("installBtn")?.addEventListener("click", install);
  if ("serviceWorker" in navigator) {
    try { P.reg = await navigator.serviceWorker.register("/sw.js"); await navigator.serviceWorker.ready; }
    catch (e) { P.msg = `알림 준비 실패: ${e.message}`; }
  }
  await refresh();
}
