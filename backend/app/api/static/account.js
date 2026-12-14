// 내 계정: 머리줄 오른쪽 버튼(아이디) → 관리자 페이지 · 비밀번호 바꾸기 · 로그아웃. 로그인 잠금이 꺼진 PC에서는 보이지 않는다.
import { $, api, postJSON } from "./util.js";

export async function init() {
  let me;
  try { me = await api("/api/me"); } catch { return; }
  if (!me.user) return;
  const u = me.user;
  $("acct").textContent = u.username;
  $("acct").hidden = false;
  $("acctWho").textContent = `${u.name} (${u.username})${u.role === "admin" ? " · 관리자" : ""}`;
  $("acctAdmin").hidden = u.role !== "admin";
  $("acct").addEventListener("click", () => { $("acctPop").hidden = !$("acctPop").hidden; });
  document.addEventListener("click", (e) => { if (!e.target.closest("#acct, #acctPop")) $("acctPop").hidden = true; });
  $("acctPwBtn").addEventListener("click", () => { $("acctPw").hidden = !$("acctPw").hidden; $("acctMsg").textContent = ""; });
  $("acctPw").addEventListener("submit", async (e) => {
    e.preventDefault();
    if ($("acctNew").value !== $("acctNew2").value) { $("acctMsg").textContent = "새 비밀번호 확인이 서로 다릅니다"; return; }
    try {
      await postJSON("/api/me/password", { old: $("acctOld").value, new: $("acctNew").value });
      e.target.reset(); $("acctPw").hidden = true;
      $("acctMsg").textContent = "비밀번호를 바꿨습니다. 다른 기기는 다시 로그인해야 합니다.";
    } catch (err) { $("acctMsg").textContent = err.message; }
  });
}
