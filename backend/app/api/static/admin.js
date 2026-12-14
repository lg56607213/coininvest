// 관리자 페이지: 가입 신청 승인·거절, 회원 정지·복구, 비밀번호 재설정 요청 승인·거절.
import { $, api, esc, kstFull } from "./util.js";

const ACTS = { pending: [["approve", "승인"], ["reject", "거절"]], active: [["suspend", "정지"]],
  suspended: [["restore", "정지 풀기"]], rejected: [["approve", "다시 승인"]] };
const CONFIRM = { reject: "이 가입 신청을 거절할까요?", suspend: "이 회원을 정지할까요? 바로 로그아웃됩니다." };

function userRow(u) {
  const acts = u.role === "admin" ? "" : (ACTS[u.status] || []).map(([a, n]) =>
    `<button data-uid="${u.id}" data-act="${a}">${n}</button>`).join("");
  return `<div class="urow"><div class="who"><b>${esc(u.name)}</b> <span class="dim">${esc(u.username)}</span>
      <div class="meta">${u.role === "admin" ? "관리자 · " : ""}신청 ${kstFull(u.created_ms)}${u.phone_tail ? ` · 휴대폰 끝 ${esc(u.phone_tail)}` : ""}
        · 마지막 로그인 ${u.last_login_ms ? kstFull(u.last_login_ms) : "없음"} · AI 키 ${u.has_key ? "등록함" : "없음"}</div></div>
    <span class="tag ${esc(u.status)}">${esc(u.status_name)}</span><div class="acts">${acts}</div></div>`;
}

function render(d) {
  const pend = d.users.filter((u) => u.status === "pending"), rest = d.users.filter((u) => u.status !== "pending");
  $("admPendN").textContent = `${pend.length}건`;
  $("admPending").innerHTML = pend.map(userRow).join("") || '<div class="empty">기다리는 신청이 없습니다</div>';
  $("admUserN").textContent = `${rest.length}명`;
  $("admUsers").innerHTML = rest.map(userRow).join("");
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
