// 내 계정: 머리줄 오른쪽 버튼(아이디) → 관리자 페이지 · 비밀번호 바꾸기 · 로그아웃. 로그인 잠금이 꺼진 PC에서는 보이지 않는다.
import { $, api, esc, postJSON } from "./util.js";

async function noticeBar(b) {                            // 화면 위 띠: 이용 기간이 곧 끝남 + 관리자 공지([닫기]는 이 기기에서만 기억)
  const rows = [];
  const left = b && !b.admin ? b.until_ms - Date.now() : 0;
  if (left > 0 && left <= (b.soon_ms || 0)) {
    const h = Math.max(1, Math.floor(left / 36e5));
    rows.push(`<div class="nb soon"><b>이용 기간이 약 ${h >= 24 ? Math.floor(h / 24) + "일 " + (h % 24) + "시간" : h + "시간"} 남았습니다</b><span>끝나면 화면이 잠깁니다(자동결제 없음).</span><a href="/subscribe">이용권 결제</a></div>`);
  }
  try {
    for (const n of (await api("/api/notices")).notices) {
      if (localStorage.getItem(`notice_seen_${n.id}`)) continue;
      rows.push(`<div class="nb"><b>공지 · ${esc(n.title)}</b><span>${esc(n.body)}</span><button data-notice="${n.id}">닫기</button></div>`);
    }
  } catch { /* 공지를 못 받아도 화면은 그대로 쓴다 */ }
  $("noticeBar").innerHTML = rows.join("");
  $("noticeBar").hidden = !rows.length;
  $("noticeBar").onclick = (e) => {
    const id = e.target.dataset?.notice; if (!id) return;
    localStorage.setItem(`notice_seen_${id}`, "1"); e.target.closest(".nb").remove();
    $("noticeBar").hidden = !$("noticeBar").children.length;
  };
}

export async function init() {
  let me;
  try { me = await api("/api/me"); } catch { return; }
  $("tabOrder").hidden = !me.trade;                      // 주문 메뉴: 서버가 열어 준 사람에게만(관리자)
  $("tabJournal").hidden = !me.journal;                  // 투자일지 메뉴: 서버가 열어 준 사람에게만(지금은 관리자)
  $("tabPaper").hidden = !me.paper;                      // 모의투자 메뉴: 서버가 열어 준 사람에게만(지금은 관리자)
  $("tabDiary").hidden = !me.diary;                      // 복기노트: 회원 계정이 있는 서버에서만
  $("tabClub").hidden = !me.club;                        // 커뮤니티: 회원 계정이 있는 서버에서만
  if (!me.user) return;
  const u = me.user;
  $("acct").textContent = u.username;
  $("acct").hidden = false;
  $("acctWho").textContent = `${u.name} (${u.username})${u.role === "admin" ? " · 관리자" : ""}`;
  $("acctAdmin").hidden = u.role !== "admin";
  const b = me.billing;
  noticeBar(b);
  if (b && !b.admin) {                                   // 머리줄 오른쪽: 체험판/구독 중 · 남은 기간 · 충전금
    const left = b.until_ms - Date.now(), dd = Math.floor(left / 864e5), hh = Math.floor(left % 864e5 / 36e5);
    const rest = left <= 0 ? "" : dd > 0 ? ` ${dd}일 남음` : ` ${hh}시간 남음`;
    const [cls, name] = left <= 0 ? ["end", "이용 기간 끝남"] : b.plan === "pass" ? ["pass", "구독 중"] : ["trial", "체험판"];
    $("plan").innerHTML = `<b class="${cls}">${name}${rest}</b><span class="won">· 충전금 <b>${b.credit_won.toLocaleString("ko-KR")}원</b></span>`;
    $("plan").hidden = false;
  }
  if (b && !b.admin) {                                   // 이용 기한·AI 충전금
    $("acctBill").hidden = false;
    const left = b.until_ms - Date.now(), d = Math.floor(left / 864e5), h = Math.floor(left % 864e5 / 36e5);
    $("acctBillInfo").textContent = `이용 기간 ${d > 0 ? d + "일 " : ""}${h}시간 남음 · AI 충전금 ${b.credit_won.toLocaleString("ko-KR")}원`;
    $("acctBillInfo").hidden = false;
  }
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
