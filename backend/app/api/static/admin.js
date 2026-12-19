// 관리자 페이지: 회원 정지·복구(가입은 승인 없이 바로 된다), 비밀번호 재설정 요청 승인·거절.
import { $, api, esc, kstFull } from "./util.js";

const ACTS = { pending: [["approve", "승인"], ["reject", "거절"]], active: [["suspend", "정지"]],
  suspended: [["restore", "정지 풀기"]], rejected: [["approve", "다시 승인"]] };
const VIA = { google: "구글 로그인", kakao: "카카오 로그인" };
const CONFIRM = { reject: "이 가입 신청을 거절할까요?", suspend: "이 회원을 정지할까요? 바로 로그아웃됩니다." };

let billing = false;
function bill(u) {
  if (!billing || u.role === "admin") return "";
  const b = u.billing;
  if (!b) return " · 이용 기간 아직 시작 안 함(첫 접속 때 무료 기간 시작)";
  return ` · 이용 ${b.active ? kstFull(b.until_ms) + "까지" : "끝남(" + kstFull(b.until_ms) + ")"} · 충전금 ${b.credit_won.toLocaleString("ko-KR")}원`;
}

function userRow(u) {
  const acts = u.role === "admin" ? "" : (ACTS[u.status] || []).map(([a, n]) =>
    `<button data-uid="${u.id}" data-act="${a}">${n}</button>`).join("");
  return `<div class="urow"><div class="who"><b>${esc(u.name)}</b> <span class="dim">${esc(u.username)}</span>
      <div class="meta">${u.role === "admin" ? "관리자 · " : ""}가입 ${kstFull(u.created_ms)}${u.via ? ` · ${VIA[u.via] || esc(u.via)}` : ""}${u.phone_tail ? ` · 휴대폰 끝 ${esc(u.phone_tail)}` : ""}
        · 마지막 로그인 ${u.last_login_ms ? kstFull(u.last_login_ms) : "없음"} · AI 키 ${u.has_key ? "등록함" : "없음"}${bill(u)}</div></div>
    <span class="tag ${esc(u.status)}">${esc(u.status_name)}</span><div class="acts">${acts}${billing && u.role !== "admin" ? `<button data-bill="${u.id}" data-name="${esc(u.name)}">기간·충전금</button>` : ""}</div></div>`;
}

const RSTATE = { REQUESTED: "처리 대기", DONE: "환불 완료", REJECTED: "거절(충전금 되돌림)" };
function render(d) {
  billing = !!d.billing;
  const rf = d.refunds || [];
  $("admRefundBox").hidden = !billing;
  $("admRefundN").textContent = `${rf.filter((r) => r.status === "REQUESTED").length}건 대기`;
  $("admRefunds").innerHTML = rf.map((r) => `<div class="urow"><div class="who"><b>${esc(r.name)}</b> <span class="dim">${esc(r.username)}</span>
      <b style="margin-left:8px">${r.amount.toLocaleString("ko-KR")}원</b> <span class="dim">(수수료 ${(r.fee ?? 0).toLocaleString("ko-KR")}원 제외 → 환불 ${Math.max(0, r.amount - (r.fee ?? 0)).toLocaleString("ko-KR")}원)</span>
      <div class="meta">요청 ${kstFull(r.created_ms)} · ${esc(r.req_no)}${r.done_ms ? ` · 처리 ${kstFull(r.done_ms)}` : ""}</div>
      <div class="meta" style="white-space:pre-wrap">${esc(r.detail)}</div></div>
    <span class="tag ${r.status === "REQUESTED" ? "pending" : r.status === "DONE" ? "active" : "rejected"}">${RSTATE[r.status] || esc(r.status)}</span>
    <div class="acts">${r.status === "REQUESTED" ? `<button data-refund="${esc(r.req_no)}" data-act="done">환불 완료</button><button data-refund="${esc(r.req_no)}" data-act="reject">거절</button>` : ""}</div></div>`).join("")
    || '<div class="empty">환불 요청이 없습니다</div>';
  $("admUserN").textContent = `${d.users.length}명`;
  $("admUsers").innerHTML = d.users.map(userRow).join("");
  $("admResetN").textContent = `${d.resets.length}건`;
  $("admResets").innerHTML = d.resets.map((r) => `<div class="urow"><div class="who"><b>${esc(r.name)}</b> <span class="dim">${esc(r.username)}</span>
      <div class="meta">요청 ${kstFull(r.created_ms)} · 승인하면 그 사람이 적어 낸 새 비밀번호로 바뀝니다(본인이 맞는지 직접 확인하세요)</div></div>
    <div class="acts"><button data-rid="${r.id}" data-act="approve">승인</button><button data-rid="${r.id}" data-act="reject">거절</button></div></div>`).join("")
    || '<div class="empty">기다리는 요청이 없습니다</div>';
}

async function load() {
  try { render(await api("/api/admin/users")); $("admMsg").textContent = ""; }
  catch (err) { $("admMsg").textContent = err.message; }
}

document.addEventListener("click", async (e) => {
  const g = e.target.closest("button[data-bill]");
  if (g) {                                               // 이용 기간·충전금을 직접 더하거나 뺀다(보상, 환불 뒤 회수)
    const days = prompt(`${g.dataset.name}: 이용 기간을 며칠 더할까요? (빼려면 -3 처럼, 안 바꾸면 0)`, "0");
    if (days === null) return;
    const won = prompt(`${g.dataset.name}: AI 충전금을 얼마 더할까요? (원, 빼려면 -1000 처럼, 안 바꾸면 0)`, "0");
    if (won === null) return;
    if (!Number.isFinite(+days) || !Number.isInteger(+won)) { $("admMsg").textContent = "숫자로 적어 주세요"; return; }
    if (!+days && !+won) return;
    try { render(await api(`/api/admin/users/${g.dataset.bill}/billing`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ days: +days, won: +won }) })); $("admMsg").textContent = ""; }
    catch (err) { $("admMsg").textContent = err.message; }
    return;
  }
  const f = e.target.closest("button[data-refund]");
  if (f) {
    const msg = f.dataset.act === "done" ? "결제 서버 관리자 화면에서 결제를 취소(환불)했나요? 완료로 표시합니다." : "환불하지 않고 묶어 둔 충전금을 회원에게 돌려줄까요?";
    if (!confirm(msg)) return;
    try { render(await api(`/api/admin/refunds/${encodeURIComponent(f.dataset.refund)}/${f.dataset.act}`, { method: "POST" })); $("admMsg").textContent = ""; }
    catch (err) { $("admMsg").textContent = err.message; }
    return;
  }
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const act = b.dataset.act;
  if (b.dataset.uid && CONFIRM[act] && !confirm(CONFIRM[act])) return;
  const path = b.dataset.uid ? `/api/admin/users/${b.dataset.uid}/${act}` : `/api/admin/resets/${b.dataset.rid}/${act}`;
  try { render(await api(path, { method: "POST" })); $("admMsg").textContent = ""; }
  catch (err) { $("admMsg").textContent = err.message; }
});
$("admReload").addEventListener("click", load);
load();
