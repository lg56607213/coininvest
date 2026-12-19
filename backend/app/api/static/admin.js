// 관리자 페이지: 대시보드(가입·결제·이용 상태) · 회원과 이용권 관리 · 결제 내역 · 접속 기록 · 환불/비밀번호 요청 처리.
// 값은 모두 /api/admin/users 한 번으로 받아 탭마다 나눠 그린다. 처리(정지·조정·환불 등)의 답도 같은 모양이라 그대로 다시 그린다.
import { $, api, esc, kstFull, kstShort } from "./util.js";

const DAY = 86400000, KST = 9 * 3600000;
const TABS = ["dash", "users", "pay", "access", "req"];
const ACTS = { pending: [["approve", "승인"], ["reject", "거절"]], active: [["suspend", "정지"]],
  suspended: [["restore", "정지 풀기"]], rejected: [["approve", "다시 승인"]] };
const VIA = { google: "구글", kakao: "카카오" };
const PLAN = { pass: "이용권", trial: "무료 체험", expired: "만료", new: "가입만 함" };
const CONFIRM = { reject: "이 가입 신청을 거절할까요?", suspend: "이 회원을 정지할까요? 바로 로그아웃됩니다." };
const RSTATE = { REQUESTED: "처리 대기", DONE: "환불 완료", REJECTED: "거절(충전금 되돌림)" };
const OSTATE = { READY: "미완료", PAID: "결제 완료", FAILED: "실패" };
const LKIND = { trial: "무료 기간", buy: "결제", use: "AI 이용", back: "환급", admin: "관리자 조정", refund: "환불 요청" };

let D = null, tab = TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "dash";
const won = (n) => `${Math.round(n || 0).toLocaleString("ko-KR")}원`;
const num = (n) => (n || 0).toLocaleString("ko-KR");
const dayNo = (ms) => Math.floor((ms + KST) / DAY);
const md = (ms) => new Date(ms).toLocaleDateString("ko-KR", { month: "numeric", day: "numeric", timeZone: "Asia/Seoul" });
const members = () => D.users.filter((u) => u.role !== "admin");
const seenOf = (u) => u.last_seen_ms || u.last_login_ms || 0;
const who = (r) => `<b>${esc(r.name)}</b> <span class="sub">${esc(r.username)}</span>`;
const soon = (u) => u.status === "active" && u.billing?.active && u.billing.days_left <= D.expiring_days;
function say(text, ok = false) { $("admMsg").textContent = text || ""; $("admMsg").className = ok ? "ok" : ""; }
function ago(ms) {
  if (!ms) return "기록 없음";
  const m = Math.floor((D.now - ms) / 60000);
  return m < 1 ? "방금" : m < 60 ? `${m}분 전` : m < 1440 ? `${Math.floor(m / 60)}시간 전` : `${Math.floor(m / 1440)}일 전`;
}
const table = (head, rows, empty) => `<thead><tr>${head.map((h) => `<th${h.endsWith("›") ? ' class="r"' : ""}>${h.replace("›", "")}</th>`).join("")}</tr></thead>
  <tbody>${rows.join("") || `<tr><td colspan="${head.length}" class="empty">${empty}</td></tr>`}</tbody>`;
const kpi = (t, v, s) => `<div class="kpi"><div class="t">${t}</div><div class="v">${v}</div><div class="s">${s}</div></div>`;

function period(u) {                                    // 이용 상태와 남은 일수
  if (u.role === "admin") return '<span class="tag">관리자</span>';
  if (u.status !== "active") return `<span class="tag ${esc(u.status)}">${esc(u.status_name)}</span>`;
  const b = u.billing;
  if (!b) return `<span class="tag">${PLAN.new}</span> <span class="sub">첫 접속 때 무료 기간 시작</span>`;
  if (!b.active) return `<span class="tag expired">만료</span> <span class="sub">${kstShort(b.until_ms)} 끝남</span>`;
  return `<span class="tag ${u.plan}">${PLAN[u.plan] || ""}</span> <span class="${soon(u) ? "warn" : ""}">${b.days_left}일 남음</span> <span class="sub">${kstShort(b.until_ms)}까지</span>`;
}

function bars(el, axis, series, label) {
  const max = Math.max(1, ...series.map((s) => s.v));
  $(el).innerHTML = series.map((s, i) => `<i class="${s.v ? "has" : ""}${i === series.length - 1 ? " today" : ""}" style="height:${Math.max(2, Math.round(s.v / max * 100))}%" title="${md(s.day)} · ${label(s)}"></i>`).join("");
  $(axis).innerHTML = `<span>${md(series[0].day)}</span><span>${md(series[Math.floor(series.length / 2)].day)}</span><span>오늘</span>`;
}

const paidRow = (p) => `<tr><td>${kstShort(p.paid_ms)}</td><td>${who(p)}</td><td>${esc(p.product)}</td><td class="r">${won(p.amount)}</td></tr>`;

function renderDash() {
  const m = members(), today = dayNo(D.now);
  const joined = (n) => m.filter((u) => today - dayNo(u.created_ms) <= n).length;
  const by = (p) => m.filter((u) => u.status === "active" && u.plan === p).length;
  const off = m.filter((u) => u.status !== "active").length;
  const s = D.sums, pend = D.refunds.filter((r) => r.status === "REQUESTED");
  const seen = (h) => m.filter((u) => seenOf(u) > D.now - h * 3600000).length;
  $("dashCards").innerHTML = [
    kpi("회원", `${num(m.length)}<small>명</small>`, `오늘 가입 <b>${joined(0)}</b> · 최근 7일 <b>${joined(6)}</b>${off ? ` · 정지 등 <b>${off}</b>` : ""}`),
    D.billing ? kpi("이용 상태", `${num(by("pass"))}<small>명 이용권</small>`, `무료 체험 <b>${by("trial")}</b> · 만료 <b>${by("expired")}</b> · 가입만 함 <b>${by("new")}</b>`) : "",
    D.billing ? kpi("결제 금액 (최근 7일)", won(s.d7.won), `오늘 <b>${won(s.today.won)}</b> · 30일 <b>${won(s.d30.won)}</b> · 누적 <b>${won(s.all.won)}</b> (${num(s.all.n)}건)`) : "",
    D.billing ? kpi("이용권 결제 (누적)", won(s.all.pass_won), `최근 7일 <b>${won(s.d7.pass_won)}</b> · AI 충전 누적 <b>${won(s.all.credit_won)}</b>`) : "",
    D.billing ? kpi("회원 충전금 잔액", won(D.credit_total), `회원들이 아직 쓰지 않은 AI 충전금 합계${pend.length ? ` · 환불 대기 <b>${won(D.refund_pending.won)}</b>` : ""}`) : "",
    D.billing ? kpi("회원 AI 이용 (최근 7일)", `${num(D.ai.d7_n)}<small>회</small>`, `차감 <b>${won(D.ai.d7_won)}</b> · 누적 <b>${num(D.ai.all_n)}회</b> ${won(D.ai.all_won)}`) : "",
    kpi("접속", `${num(seen(24))}<small>명 · 24시간</small>`, `최근 7일 <b>${seen(168)}</b>명 · 전체 ${num(m.length)}명 중`),
  ].join("");

  const sign = Array.from({ length: 14 }, (_, i) => ({ day: (today - 13 + i) * DAY - KST, v: 0 }));
  for (const u of m) { const i = 13 - (today - dayNo(u.created_ms)); if (i >= 0 && i < 14) sign[i].v += 1; }
  bars("chSign", "axSign", sign, (x) => `${x.v}명`);
  $("chSignN").textContent = `합계 ${sign.reduce((a, x) => a + x.v, 0)}명`;
  const pay = (D.pay_series || sign.map((x) => ({ day: x.day, won: 0, n: 0 }))).map((x) => ({ day: x.day, v: x.won, n: x.n }));
  bars("chPay", "axPay", pay, (x) => `${won(x.v)} (${x.n}건)`);
  $("chPayN").textContent = `합계 ${won(pay.reduce((a, x) => a + x.v, 0))}`;

  const todo = [["충전금 환불 요청", pend.length, "req"], ["비밀번호 재설정 요청", D.resets.length, "req"],
    ["끝나지 않은 주문 (결제 확인이 필요할 수 있음)", D.stuck.length, "pay"]];
  $("dashTodo").innerHTML = todo.map(([t, n, to]) => `<li><span class="${n ? "" : "z"}">${t}</span><span>${n ? `<b class="warn">${n}건</b> <button data-go="${to}">보기</button>` : '<span class="z">없음</span>'}</span></li>`).join("");
  const ending = m.filter(soon).sort((a, b) => a.billing.until_ms - b.billing.until_ms);
  $("dashSoonN").textContent = `${D.expiring_days}일 안 · ${ending.length}명`;
  $("dashSoon").innerHTML = ending.slice(0, 8).map((u) => `<li><span>${who(u)} <span class="tag ${u.plan}">${PLAN[u.plan]}</span></span><span class="warn">${u.billing.days_left}일 남음</span></li>`).join("")
    || '<li><span class="z">곧 끝나는 회원이 없습니다</span></li>';
  $("dashPaid").innerHTML = table(["결제 시각", "회원", "상품", "금액›"], D.paid.slice(0, 5).map(paidRow), "아직 결제가 없습니다");
  $("dashSeen").innerHTML = table(["회원", "마지막 접속", "이용 상태"], [...m].sort((a, b) => seenOf(b) - seenOf(a)).slice(0, 5)
    .map((u) => `<tr><td>${who(u)}</td><td>${ago(seenOf(u))} <span class="sub">${seenOf(u) ? kstShort(seenOf(u)) : ""}</span></td><td>${period(u)}</td></tr>`), "회원이 없습니다");
}

function renderUsers() {
  const q = $("uQ").value.trim().toLowerCase(), f = $("uF").value;
  const list = D.users.filter((u) => {
    if (q && !`${u.name} ${u.username}`.toLowerCase().includes(q)) return false;
    if (f === "all") return true;
    if (u.role === "admin") return false;
    if (f === "suspended") return u.status !== "active";
    if (f === "soon") return soon(u);
    return u.status === "active" && u.plan === f;
  }).sort((a, b) => b.created_ms - a.created_ms);
  $("uN").textContent = `${list.length}명`;
  $("uTable").innerHTML = table(["회원", "가입", "이용 상태 · 남은 기간", "충전금›", "누적 결제›", "AI 이용›", "마지막 접속", "관리"], list.map((u) => {
    const st = u.stats || {}, member = u.role !== "admin";
    const acts = member ? (ACTS[u.status] || []).map(([a, n]) => `<button data-uid="${u.id}" data-act="${a}">${n}</button>`).join("") : "";
    return `<tr><td>${who(u)}${u.phone_tail ? `<div class="sub">휴대폰 끝 ${esc(u.phone_tail)}</div>` : ""}</td>
      <td>${kstShort(u.created_ms)}<div class="sub">${u.via ? `${VIA[u.via] || esc(u.via)} 로그인` : "아이디 가입"}</div></td>
      <td>${period(u)}</td>
      <td class="r">${member && u.billing ? won(u.billing.credit_won) : "-"}</td>
      <td class="r">${member && D.billing ? `${won(st.paid_won)}<div class="sub">${num(st.paid_n)}건</div>` : "-"}</td>
      <td class="r">${member && D.billing ? `${num(st.ai_n)}회<div class="sub">${won(st.ai_won)}</div>` : "-"}</td>
      <td>${ago(seenOf(u))}</td>
      <td><div class="acts">${member && D.billing ? `<button data-bill="${u.id}">기간·충전금</button><button data-hist="${u.id}">내역</button>` : ""}${acts}</div></td></tr>`;
  }), "맞는 회원이 없습니다");
}

function renderPay() {
  if (!D.billing) { $("payCards").innerHTML = '<p class="note">이용권 기능이 꺼져 있습니다.</p>'; return; }
  const s = D.sums;
  const card = (t, x) => kpi(t, won(x.won), `<b>${num(x.n)}</b>건 · 이용권 <b>${won(x.pass_won)}</b> · AI 충전 <b>${won(x.credit_won)}</b>`);
  $("payCards").innerHTML = card("오늘", s.today) + card("최근 7일", s.d7) + card("최근 30일", s.d30) + card("누적", s.all);
  $("payN").textContent = `${D.paid.length}건${D.paid.length >= 200 ? " (최근 200건)" : ""}`;
  $("payTable").innerHTML = table(["결제 시각", "회원", "상품", "금액›", "주문번호"], D.paid.map((p) =>
    `<tr><td>${kstFull(p.paid_ms)}</td><td>${who(p)}</td><td>${esc(p.product)}</td><td class="r">${won(p.amount)}</td><td class="sub">${esc(p.order_no)}</td></tr>`), "아직 결제가 없습니다");
  $("stuckN").textContent = `${D.stuck.length}건`;
  $("stuckNote").textContent = `결제창을 연 뒤 ${D.stuck_min}분이 지나도 끝나지 않은 주문입니다(최근 2주). 대부분은 결제창만 열고 닫은 것입니다. `
    + "회원이 결제했다고 하는데 반영되지 않았으면 [결제 서버에 다시 확인]을 누르세요. 결제 서버에 승인으로 남아 있으면 그때 지급합니다. "
    + "'아직 미완료'로 나오는데 회원 쪽에서는 돈이 나갔다면 결제 서버가 승인 통보를 받지 못한 것이니 키움페이 거래 내역과 대조해 주세요.";
  $("stuckTable").innerHTML = table(["주문 시각", "회원", "상품", "금액›", "주문번호", ""], D.stuck.map((p) =>
    `<tr><td>${kstFull(p.created_ms)}</td><td>${who(p)}</td><td>${esc(p.product)}</td><td class="r">${won(p.amount)}</td><td class="sub">${esc(p.order_no)}</td>
      <td><div class="acts"><button data-check="${esc(p.order_no)}">결제 서버에 다시 확인</button></div></td></tr>`), "끝나지 않은 주문이 없습니다");
}

function renderAccess() {
  const m = members(), seen = (h) => m.filter((u) => seenOf(u) > D.now - h * 3600000).length;
  $("accCards").innerHTML = kpi("최근 24시간 접속", `${seen(24)}<small>명</small>`, `전체 회원 ${m.length}명 중`)
    + kpi("최근 7일 접속", `${seen(168)}<small>명</small>`, `7일 넘게 안 들어온 회원 <b>${m.length - seen(168)}</b>명`)
    + kpi("최근 24시간 로그인", `${D.logins.filter((l) => l.ts > D.now - DAY).length}<small>회</small>`, "아이디·간편 로그인과 가입을 합친 횟수");
  $("accTable").innerHTML = table(["회원", "마지막 접속", "마지막 로그인", "가입", "이용 상태"], [...D.users].sort((a, b) => seenOf(b) - seenOf(a)).map((u) =>
    `<tr><td>${who(u)}</td><td>${u.last_seen_ms ? `${ago(u.last_seen_ms)} <span class="sub">${kstFull(u.last_seen_ms)}</span>` : '<span class="sub">기록 없음</span>'}</td>
      <td>${u.last_login_ms ? kstFull(u.last_login_ms) : '<span class="sub">없음</span>'}</td><td>${kstShort(u.created_ms)}</td><td>${period(u)}</td></tr>`), "회원이 없습니다");
  $("logN").textContent = `최근 ${D.logins.length}건`;
  $("logTable").innerHTML = table(["시각", "회원", "방법"], D.logins.map((l) =>
    `<tr><td>${kstFull(l.ts)}</td><td>${who(l)}</td><td>${esc(l.kind_name)}</td></tr>`), "아직 기록이 없습니다(2026-12-20부터 남깁니다)");
}

function renderReq() {
  const rf = D.refunds;
  $("admRefundN").textContent = `${rf.filter((r) => r.status === "REQUESTED").length}건 대기`;
  $("admRefunds").innerHTML = rf.map((r) => `<div class="urow"><div class="who">${who(r)}
      <b style="margin-left:8px">${won(r.amount)}</b> <span class="dim">(수수료 ${won(r.fee ?? 0)} 제외 → 환불 ${won(Math.max(0, r.amount - (r.fee ?? 0)))})</span>
      <div class="meta">요청 ${kstFull(r.created_ms)} · ${esc(r.req_no)}${r.done_ms ? ` · 처리 ${kstFull(r.done_ms)}` : ""}</div>
      <div class="meta" style="white-space:pre-wrap">${esc(r.detail)}</div></div>
    <span class="tag ${r.status === "REQUESTED" ? "pending" : r.status === "DONE" ? "active" : "rejected"}">${RSTATE[r.status] || esc(r.status)}</span>
    <div class="acts">${r.status === "REQUESTED" ? `<button data-refund="${esc(r.req_no)}" data-act="done">환불 완료</button><button data-refund="${esc(r.req_no)}" data-act="reject">거절</button>` : ""}</div></div>`).join("")
    || '<div class="empty">환불 요청이 없습니다</div>';
  $("admResetN").textContent = `${D.resets.length}건`;
  $("admResets").innerHTML = D.resets.map((r) => `<div class="urow"><div class="who">${who(r)}
      <div class="meta">요청 ${kstFull(r.created_ms)} · 승인하면 그 사람이 적어 낸 새 비밀번호로 바뀝니다(본인이 맞는지 직접 확인하세요)</div></div>
    <div class="acts"><button data-rid="${r.id}" data-act="approve">승인</button><button data-rid="${r.id}" data-act="reject">거절</button></div></div>`).join("")
    || '<div class="empty">기다리는 요청이 없습니다</div>';
}

const RENDER = { dash: renderDash, users: renderUsers, pay: renderPay, access: renderAccess, req: renderReq };
function render(d) {
  if (d) D = d;
  if (!D) return;
  D.paid ||= []; D.stuck ||= []; D.logins ||= []; D.refunds ||= []; D.expiring_days ||= 3;
  $("admNow").textContent = `${kstFull(D.now)} 기준`;
  if (D.app_url) $("admApp").href = `${D.app_url}/`;
  const wait = D.refunds.filter((r) => r.status === "REQUESTED").length + D.resets.length;
  for (const b of $("admTabs").children) {
    b.classList.toggle("on", b.dataset.tab === tab);
    if (b.dataset.tab === "req") b.innerHTML = `요청 처리${wait ? `<span class="n">${wait}</span>` : ""}`;
  }
  for (const t of TABS) $(`tab-${t}`).hidden = t !== tab;
  RENDER[tab]();
}
function go(t) { tab = t; history.replaceState(null, "", `#${t}`); render(); window.scrollTo(0, 0); }

async function load() {
  try { render(await api("/api/admin/users")); say(""); }
  catch (err) { say(err.message); }
}
async function act(path, body, done) {
  try {
    const d = await api(path, body === undefined ? { method: "POST" } : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    render(d); say(done ? done(d) : "", true);
  } catch (err) { say(err.message); }
}

let billUid = null;
function openBill(uid) {
  const u = D.users.find((x) => x.id === uid); if (!u) return;
  billUid = uid;
  $("billName").textContent = `${u.name} (${u.username}) · 기간·충전금 조정`;
  $("billNow").textContent = u.billing ? `지금: ${u.billing.active ? `${u.billing.days_left}일 남음 (${kstFull(u.billing.until_ms)}까지)` : `만료 (${kstFull(u.billing.until_ms)})`} · 충전금 ${won(u.billing.credit_won)}`
    : "아직 한 번도 들어오지 않은 회원입니다. 조정하면 무료 기간이 지금부터 시작된 뒤 더해집니다.";
  $("billDays").value = 0; $("billWon").value = 0;
  $("dlgBill").showModal();
}
async function openHist(uid) {
  const u = D.users.find((x) => x.id === uid); if (!u) return;
  $("histName").textContent = `${u.name} (${u.username}) · 결제·차감 내역`;
  $("histBody").innerHTML = '<p class="note">불러오는 중…</p>';
  $("dlgHist").showModal();
  try {
    const h = await api(`/api/admin/users/${uid}/history`);
    $("histBody").innerHTML = `<h2 style="font-size:13.5px;margin:14px 0 6px">주문</h2><div class="scroll"><table class="t">${table(["시각", "상품", "금액›", "상태"], h.orders.map((o) =>
      `<tr><td>${kstShort(o.paid_ms || o.created_ms)}</td><td>${esc(o.product)}<div class="sub">${esc(o.order_no)}</div></td><td class="r">${won(o.amount)}</td>
        <td><span class="tag ${o.status === "PAID" ? "active" : ""}">${OSTATE[o.status] || esc(o.status)}</span></td></tr>`), "주문이 없습니다")}</table></div>
      <h2 style="font-size:13.5px;margin:16px 0 6px">장부 (기간·충전금 변화)</h2><div class="scroll"><table class="t">${table(["시각", "구분", "충전금›", "기간›", "내용"], h.ledger.map((l) =>
      `<tr><td>${kstShort(l.ts)}</td><td>${LKIND[l.kind] || esc(l.kind)}</td><td class="r ${l.won > 0 ? "up" : l.won < 0 ? "down" : ""}">${l.won ? `${l.won > 0 ? "+" : ""}${num(l.won)}` : "-"}</td>
        <td class="r">${l.days ? `${l.days > 0 ? "+" : ""}${l.days}일` : "-"}</td><td class="wrap sub">${esc(l.ref)}</td></tr>`), "기록이 없습니다")}</table></div>`;
  } catch (err) { $("histBody").innerHTML = `<p class="note" style="color:var(--down)">${esc(err.message)}</p>`; }
}

$("billForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const days = +$("billDays").value, w = +$("billWon").value;
  if (!Number.isFinite(days) || !Number.isInteger(w)) { say("숫자로 적어 주세요"); return; }
  $("dlgBill").close();
  if (!days && !w) return;
  act(`/api/admin/users/${billUid}/billing`, { days, won: w }, () => "조정했습니다.");
});
$("billCancel").addEventListener("click", () => $("dlgBill").close());
$("histClose").addEventListener("click", () => $("dlgHist").close());
$("uQ").addEventListener("input", renderUsers);
$("uF").addEventListener("change", renderUsers);
$("admReload").addEventListener("click", load);

document.addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  const d = b.dataset;
  if (d.tab) return go(d.tab);
  if (d.go) return go(d.go);
  if (d.days) { $("billDays").value = +$("billDays").value + +d.days; return; }
  if (d.won) { $("billWon").value = +$("billWon").value + +d.won; return; }
  if (d.bill) return openBill(+d.bill);
  if (d.hist) return openHist(+d.hist);
  if (d.check) {
    return act(`/api/admin/orders/${encodeURIComponent(d.check)}/check`, undefined,
      (r) => r.state === "paid" ? "결제 서버에 승인으로 남아 있어 지금 지급했습니다." : "결제 서버에도 아직 미완료입니다. 지급하지 않았습니다.");
  }
  if (d.refund) {
    if (!confirm(d.act === "done" ? "결제 서버 관리자 화면에서 결제를 취소(환불)했나요? 완료로 표시합니다." : "환불하지 않고 묶어 둔 충전금을 회원에게 돌려줄까요?")) return;
    return act(`/api/admin/refunds/${encodeURIComponent(d.refund)}/${d.act}`);
  }
  if (d.act && (d.uid || d.rid)) {
    if (d.uid && CONFIRM[d.act] && !confirm(CONFIRM[d.act])) return;
    return act(d.uid ? `/api/admin/users/${d.uid}/${d.act}` : `/api/admin/resets/${d.rid}/${d.act}`);
  }
});
load();
