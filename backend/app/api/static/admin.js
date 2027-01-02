// 관리자 페이지: 대시보드(가입·결제·이용 상태) · 회원과 이용권 관리(일괄 지급·메모) · 결제 내역(취소 기록) · 접속 기록 · 공지 · 환불/비밀번호 요청 처리.
// 값은 모두 /api/admin/users 한 번으로 받아 탭마다 나눠 그린다. 처리(정지·조정·환불 등)의 답도 같은 모양이라 그대로 다시 그린다.
import { $, api, esc, kstFull, kstShort } from "./util.js";

const DAY = 86400000, KST = 9 * 3600000;
const TABS = ["dash", "users", "pay", "access", "notice", "paper", "club", "req"];
const ACTS = { pending: [["approve", "승인"], ["reject", "거절"]], active: [["suspend", "정지"]],
  suspended: [["restore", "정지 풀기"]], rejected: [["approve", "다시 승인"]] };
const VIA = { google: "구글", kakao: "카카오" };
const PLAN = { pass: "이용권", trial: "무료 체험", expired: "만료", new: "가입만 함" };
const CONFIRM = { reject: "이 가입 신청을 거절할까요?", suspend: "이 회원을 정지할까요? 바로 로그아웃됩니다." };
const RSTATE = { REQUESTED: "처리 대기", DONE: "환불 완료", REJECTED: "거절(충전금 되돌림)" };
const OSTATE = { READY: "미완료", PAID: "결제 완료", FAILED: "실패" };
const net = (x) => (x.won || 0) - (x.refund_won || 0);              // 순매출 = 결제 − 취소·환불로 적은 금액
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

const paidRow = (p) => `<tr><td>${kstShort(p.paid_ms)}</td><td>${who(p)}</td><td>${esc(p.product)}</td><td class="r">${won(p.amount)}${p.refunded_won ? `<div class="sub down">취소 ${won(p.refunded_won)}</div>` : ""}</td></tr>`;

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
    D.billing ? kpi("순매출 (최근 7일)", won(net(s.d7)), `오늘 <b>${won(net(s.today))}</b> · 30일 <b>${won(net(s.d30))}</b> · 누적 <b>${won(net(s.all))}</b> (${num(s.all.n)}건)${s.all.refund_won ? ` · 취소·환불 <b>${won(s.all.refund_won)}</b> 제외` : ""}`) : "",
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
  $("dashSoon").innerHTML = ending.slice(0, 8).map((u) => `<li><span>${who(u)} <span class="tag ${u.plan}">${PLAN[u.plan]}</span>${u.billing.notified ? ' <span class="sub dim">알림 보냄</span>' : ""}</span><span class="warn">${u.billing.days_left}일 남음</span></li>`).join("")
    || '<li><span class="z">곧 끝나는 회원이 없습니다</span></li>';
  $("soonNotify").hidden = !ending.length || !D.billing;
  $("dashSoonNote").textContent = !D.billing ? "" : D.push_ready
    ? `${D.expiry_push ? `${D.expiry_push_days}일 남으면 휴대폰 알림이 한 번 저절로 가고, ` : ""}이용 화면 위에도 '곧 끝납니다' 띠가 보입니다. 휴대폰 알림은 알림을 켜 둔 회원에게만 갑니다.`
    : "휴대폰 알림 기능이 준비되지 않아 이용 화면 위 띠로만 알립니다.";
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
    return `<tr><td>${who(u)}${u.phone_tail ? `<div class="sub">휴대폰 끝 ${esc(u.phone_tail)}</div>` : ""}${u.memo ? `<div class="memo" title="${esc(u.memo.text)}">메모 ${u.memo.n}건 · ${esc(u.memo.text)}</div>` : ""}</td>
      <td>${kstShort(u.created_ms)}<div class="sub">${u.via ? `${VIA[u.via] || esc(u.via)} 로그인` : "아이디 가입"}${u.source ? ` · ${srcName(u.source, u.campaign)}` : ""}</div></td>
      <td>${period(u)}</td>
      <td class="r">${member && u.billing ? won(u.billing.credit_won) : "-"}</td>
      <td class="r">${member && D.billing ? `${won(st.paid_won)}<div class="sub">${num(st.paid_n)}건${st.refund_won ? ` · 취소 ${won(st.refund_won)}` : ""}</div>` : "-"}</td>
      <td class="r">${member && D.billing ? `${num(st.ai_n)}회<div class="sub">${won(st.ai_won)}</div>` : "-"}</td>
      <td>${ago(seenOf(u))}</td>
      <td><div class="acts">${member && D.billing ? `<button data-bill="${u.id}">기간·충전금</button>` : ""}${member ? `<button data-hist="${u.id}">내역·메모</button>` : ""}${acts}</div></td></tr>`;
  }), "맞는 회원이 없습니다");
}

function renderPay() {
  if (!D.billing) { $("payCards").innerHTML = '<p class="note">이용권 기능이 꺼져 있습니다.</p>'; return; }
  const s = D.sums;
  const card = (t, x) => kpi(`${t} 순매출`, won(net(x)), `결제 <b>${won(x.won)}</b> (${num(x.n)}건)${x.refund_won ? ` − 취소·환불 <b>${won(x.refund_won)}</b>` : ""}<br>이용권 <b>${won(x.pass_won)}</b> · AI 충전 <b>${won(x.credit_won)}</b>`);
  $("payCards").innerHTML = card("오늘", s.today) + card("최근 7일", s.d7) + card("최근 30일", s.d30) + card("누적", s.all);
  $("payN").textContent = `${D.paid_total ?? D.paid.length}건${(D.paid_total ?? 0) > D.paid.length ? ` (최근 ${D.paid.length}건만 표시, 전체는 엑셀)` : ""}`;
  $("payTable").innerHTML = table(["결제 시각", "회원", "상품", "금액›", "취소·환불›", "주문번호", ""], D.paid.map((p) =>
    `<tr><td>${kstFull(p.paid_ms)}</td><td>${who(p)}</td><td>${esc(p.product)}</td><td class="r">${won(p.amount)}</td>
      <td class="r ${p.refunded_won ? "down" : ""}">${p.refunded_won ? won(p.refunded_won) : "-"}</td><td class="sub">${esc(p.order_no)}</td>
      <td><div class="acts"><button data-mark="${esc(p.order_no)}" data-amount="${p.amount}" data-now="${p.refunded_won}">취소 기록</button></div></td></tr>`), "아직 결제가 없습니다");
  $("stuckN").textContent = `${D.stuck.length}건`;
  $("stuckNote").textContent = `결제창을 연 뒤 ${D.stuck_min}분이 지나도 끝나지 않은 주문입니다(최근 2주). 대부분은 결제창만 열고 닫은 것입니다. `
    + "회원이 결제했다고 하는데 반영되지 않았으면 [결제 서버에 다시 확인]을 누르세요. 결제 서버에 승인으로 남아 있으면 그때 지급합니다. "
    + "'아직 미완료'로 나오는데 회원 쪽에서는 돈이 나갔다면 결제 서버가 승인 통보를 받지 못한 것이니 키움페이 거래 내역과 대조해 주세요.";
  $("stuckTable").innerHTML = table(["주문 시각", "회원", "상품", "금액›", "주문번호", ""], D.stuck.map((p) =>
    `<tr><td>${kstFull(p.created_ms)}</td><td>${who(p)}</td><td>${esc(p.product)}</td><td class="r">${won(p.amount)}</td><td class="sub">${esc(p.order_no)}</td>
      <td><div class="acts"><button data-check="${esc(p.order_no)}">결제 서버에 다시 확인</button></div></td></tr>`), "끝나지 않은 주문이 없습니다");
}

const srcName = (s, c) => `${esc(D.sources?.names[s] || s)}${c ? ` · ${esc(c)}` : ""}`;
function renderSources() {                              // 경로별 방문 → 가입 → 결제(같은 기간에 가입한 회원)
  $("srcBox").hidden = !D.sources;
  if (!D.sources) return;
  const { days, visits, link } = D.sources, rows = new Map(), from = dayNo(D.now) - days + 1;
  const row = (s, c) => { const k = `${s}|${c || ""}`; if (!rows.has(k)) rows.set(k, { s, c, v: 0, j: 0, p: 0, w: 0 }); return rows.get(k); };
  for (const v of visits) row(v.source, v.campaign).v += v.n;
  let before = 0;
  for (const u of members()) {
    if (dayNo(u.created_ms) < from) continue;
    if (!u.source) { before += 1; continue; }
    const r = row(u.source, u.campaign), paid = net({ won: u.stats?.paid_won, refund_won: u.stats?.refund_won });
    r.j += 1; r.w += paid; if (paid > 0) r.p += 1;
  }
  $("srcN").textContent = `최근 ${days}일`;
  $("srcNote").textContent = `방문은 한 브라우저를 한 번만 셉니다. 결제는 이 기간에 가입한 회원의 누적 순매출입니다.${before ? ` 경로를 적기 전에 가입한 ${before}명은 빠져 있습니다.` : ""}`
    + (link ? ` 홍보 글과 프로필에는 ${link}instagram 처럼 뒤에 경로를 붙인 주소를 쓰세요. 편을 나눠 보려면 &utm_campaign=reel01 을 더 붙입니다.` : "");
  $("srcTable").innerHTML = table(["경로", "방문›", "가입›", "결제한 회원›", "순매출›"], [...rows.values()].sort((a, b) => b.v - a.v || b.j - a.j).map((r) =>
    `<tr><td>${srcName(r.s, r.c)}</td><td class="r">${num(r.v)}</td><td class="r">${num(r.j)}</td><td class="r">${num(r.p)}</td><td class="r">${won(r.w)}</td></tr>`), "아직 기록이 없습니다");
}

function renderAccess() {
  renderSources();
  const m = members(), seen = (h) => m.filter((u) => seenOf(u) > D.now - h * 3600000).length;
  $("accCards").innerHTML = kpi("최근 24시간 접속", `${seen(24)}<small>명</small>`, `전체 회원 ${m.length}명 중`)
    + kpi("최근 7일 접속", `${seen(168)}<small>명</small>`, `7일 넘게 안 들어온 회원 <b>${m.length - seen(168)}</b>명`)
    + kpi("최근 24시간 로그인", `${D.logins.filter((l) => l.ts > D.now - DAY).length}<small>회</small>`, "아이디·간편 로그인과 가입을 합친 횟수");
  $("accTable").innerHTML = table(["회원", "마지막 접속(화면을 쓴 때)", "마지막 로그인(비밀번호·간편 로그인을 한 때)", "가입", "이용 상태"], [...D.users].sort((a, b) => seenOf(b) - seenOf(a)).map((u) =>
    `<tr><td>${who(u)}</td><td>${u.last_seen_ms ? `${ago(u.last_seen_ms)} <span class="sub">${kstFull(u.last_seen_ms)}</span>` : '<span class="sub">기록 없음</span>'}</td>
      <td>${u.last_login_ms ? kstFull(u.last_login_ms) : '<span class="sub">없음</span>'}</td><td>${kstShort(u.created_ms)}</td><td>${period(u)}</td></tr>`), "회원이 없습니다");
  $("logN").textContent = `최근 ${D.logins.length}건`;
  $("logTable").innerHTML = table(["시각", "회원", "방법"], D.logins.map((l) =>
    `<tr><td>${kstFull(l.ts)}</td><td>${who(l)}</td><td>${esc(l.kind_name)}</td></tr>`), "아직 기록이 없습니다(2026-12-20부터 남깁니다)");
}

function renderNotice() {
  $("noticePushWrap").hidden = !D.push_ready;
  const ns = D.notices || [];
  $("noticeN").textContent = `보이는 중 ${ns.filter((n) => n.live).length}건`;
  $("noticeList").innerHTML = ns.map((n) => `<div class="urow"><div class="who"><b>${esc(n.title)}</b>
      <div class="meta" style="white-space:pre-wrap">${esc(n.body)}</div>
      <div class="meta">올린 시각 ${kstFull(n.created_ms)} · ${n.until_ms ? `${kstFull(n.until_ms)}까지` : "내릴 때까지"}</div></div>
    <span class="tag ${n.live ? "active" : ""}">${n.live ? "보이는 중" : "내려감"}</span>
    <div class="acts">${n.live ? `<button data-nend="${n.id}">내리기</button>` : ""}</div></div>`).join("") || '<div class="empty">올린 공지가 없습니다</div>';
}

// ---- 모의 투자: /api/admin/paper 를 따로 받는다(탭을 열어 둔 동안 PAPER_SEC 마다 다시) ----
const PAPER_SEC = 10, SIDE = { long: "롱", short: "숏" }, PSTATE = { pending: "진입 대기", open: "보유 중" };
let P = null, paperTimer = null, paperUid = null;
const usd = (n) => (n == null ? "-" : `${n < 0 ? "−" : ""}${Math.abs(n).toLocaleString("ko-KR", { maximumFractionDigits: 2 })}`);
const sign = (n) => (n == null ? "" : n > 0 ? "up" : n < 0 ? "down" : "");
const px = (n) => (n == null ? "-" : String(+Number(n).toPrecision(6)));
const statRow = (name, x) => `<tr><td>${name}</td><td class="r">${x.n}</td><td class="r">${x.win_rate ?? "-"}${x.n ? "%" : ""}</td>
  <td class="r">${x.tp1_rate ?? "-"}${x.n ? "%" : ""}</td><td class="r">${x.ai_prob_avg ?? "-"}${x.ai_prob_avg != null ? "%" : ""}</td>
  <td class="r ${sign(x.pnl_usdt)}">${usd(x.pnl_usdt)}</td><td class="r">${x.avg_r ?? "-"}</td></tr>`;
async function loadPaper() {
  try { P = await api(`/api/admin/paper${paperUid == null ? "" : `?uid=${paperUid}`}`); if (tab === "paper") renderPaper(); }
  catch (err) { if (tab === "paper") say(err.message); }
}
function renderPaper() {
  clearTimeout(paperTimer);
  paperTimer = setTimeout(() => { if (tab === "paper") loadPaper(); }, PAPER_SEC * 1000);
  if (!P) { loadPaper(); return; }
  const r = P.rules, t = P.total, gain = P.equity_usdt - P.start_equity_usdt, cur = (P.accounts || []).find((a) => a.uid === P.uid);
  $("paperAccts").innerHTML = table(["회원", "투자 기준", "회차›", "수익률›", "자산(USDT)›", "열린 건›", "끝난 건›", ""], (P.accounts || []).map((a) =>
    `<tr><td>${who(a)}</td><td class="wrap">${esc(a.rule || "조건 없음")}</td><td class="r">${a.epoch + 1}</td><td class="r ${sign(a.return_pct)}">${a.return_pct}%</td>
      <td class="r">${usd(a.equity_usdt)}</td><td class="r">${a.live}</td><td class="r">${a.closed}</td>
      <td>${a.uid === P.uid ? '<span class="tag active">보는 중</span>' : `<button data-puid="${a.uid}">보기</button>`}</td></tr>`), "아직 모의투자 장부가 없습니다");
  $("paperWho").innerHTML = `${cur ? `${esc(cur.name)} 님의 ` : ""}장부 <span class="dim">${P.round}회차 · 기준: ${esc(P.rule || "조건 없음")}</span>`;
  $("paperRules").textContent = `한 건 위험액 자산의 ${r.risk_pct}% · 1차 익절에서 ${r.tp1_frac * 100}% 정리${r.stop_to_entry ? " 뒤 손절가를 진입가로" : ""} · 수수료 ${r.fee_pct}% · 진입 대기 ${r.pending_ttl_min}분 · 보유 최대 ${r.max_hold_hours}시간 · 가격 확인 ${r.check_sec}초마다`;
  $("paperCards").innerHTML = [
    kpi("모의 자산", `${usd(P.equity_usdt)}<small>USDT</small>`, `처음 <b>${usd(P.start_equity_usdt)}</b> · 실현 손익 <b class="${sign(gain)}">${usd(gain)}</b> · 평가 손익 <b class="${sign(P.unrealized_usdt)}">${usd(P.unrealized_usdt)}</b> · 쓰는 증거금 <b>${usd(P.margin_used_usdt)}</b>`),
    kpi("끝난 건", `${t.n}<small>건</small>`, `이익 <b>${t.wins}</b> · 승률 <b>${t.win_rate ?? "-"}${t.n ? "%" : ""}</b> · 진입 안 됨 <b>${P.unfilled}</b>`),
    kpi("1차 익절가에 먼저 닿은 비율", `${t.tp1_rate ?? "-"}<small>${t.n ? "% 실측" : ""}</small>`, `AI 추정 평균 <b>${t.ai_prob_avg ?? "-"}${t.ai_prob_avg != null ? "%" : ""}</b> (추정과 실측을 견주는 값)`),
    kpi("건당 평균", `${t.avg_r ?? "-"}<small>R</small>`, `평균 이익 <b>${usd(t.avg_win)}</b> · 평균 손실 <b>${usd(t.avg_loss)}</b> · 1R = 처음 건 위험액`),
  ].join("");
  $("paperLiveN").textContent = `${P.live.length}건`;
  $("paperLive").innerHTML = table(["올린 시각", "종목", "상태", "점수›", "배율›", "증거금›", "진입가›", "지금›", "손절가›", "1차 익절›", "2차 익절›", "평가 손익›", ""], P.live.map((x) =>
    `<tr><td>${kstShort(x.created_ms)}</td><td><b>${esc(x.symbol)}</b> <span class="tag ${x.side === "long" ? "active" : "expired"}">${SIDE[x.side]}</span></td>
      <td>${PSTATE[x.status]}${x.tp1_ms ? " · 1차 익절 뒤" : ""}</td><td class="r">${x.score ?? "-"}</td><td class="r">${x.leverage ? `${x.leverage}배` : "-"}</td><td class="r">${usd(x.margin_usdt)}</td><td class="r">${px(x.fill_price ?? x.entry)}</td>
      <td class="r">${px(x.price)}</td><td class="r">${px(x.stop)}</td><td class="r">${px(x.tp1)}</td><td class="r">${px(x.tp2)}</td>
      <td class="r ${sign(x.unrealized_usdt)}">${usd(x.unrealized_usdt)}</td><td><button data-pclose="${x.id}">${x.status === "pending" ? "취소" : "지금 정리"}</button></td></tr>`), "열려 있는 건이 없습니다");
  $("paperRule").innerHTML = table(["조건", "열린 건›", "끝난 건›", "승률›", "1차 익절 먼저›", "손익(USDT)›", "평균 R›"], Object.entries(P.by_rule || {}).map(([k, x]) =>
    `<tr><td class="wrap">${esc(k)}</td><td class="r">${x.live}</td><td class="r">${x.n}</td><td class="r">${x.win_rate ?? "-"}${x.n ? "%" : ""}</td>
      <td class="r">${x.tp1_rate ?? "-"}${x.n ? "%" : ""}</td><td class="r ${sign(x.pnl_usdt)}">${usd(x.pnl_usdt)}</td><td class="r">${x.avg_r ?? "-"}</td></tr>`), "아직 올린 건이 없습니다");
  const head = ["구분", "건수›", "승률›", "1차 익절 먼저›", "AI 추정 평균›", "손익(USDT)›", "평균 R›"];
  $("paperScore").innerHTML = table(head, [...Object.entries(P.by_score).map(([k, v]) => statRow(k, v)), statRow("롱", P.by_side.long), statRow("숏", P.by_side.short)]
    .filter(() => t.n), "아직 끝난 건이 없습니다");
  $("paperDoneN").textContent = `${P.closed.length}건`;
  $("paperDone").innerHTML = table(["끝난 시각", "종목", "점수›", "배율›", "진입가›", "결과", "손익(USDT)›", "R›"], P.closed.map((x) =>
    `<tr><td>${kstShort(x.closed_ms)}</td><td><b>${esc(x.symbol)}</b> <span class="tag ${x.side === "long" ? "active" : "expired"}">${SIDE[x.side]}</span></td>
      <td class="r">${x.score ?? "-"}</td><td class="r">${x.leverage ? `${x.leverage}배` : "-"}</td><td class="r">${px(x.fill_price ?? x.entry)}</td>
      <td>${esc(x.reason_text)}${x.tp1_ms && x.exit_reason !== "tp1" ? ' <span class="sub">(1차 익절 뒤)</span>' : ""}</td>
      <td class="r ${sign(x.realized_usdt)}">${x.status === "closed" ? usd(x.realized_usdt) : "-"}</td>
      <td class="r">${x.status === "closed" && x.risk_usdt ? (x.realized_usdt / x.risk_usdt).toFixed(2) : "-"}</td></tr>`), "아직 끝난 건이 없습니다");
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

let CLUB = null;
async function loadClub(path) {                         // 커뮤니티는 이 탭을 열 때만 따로 받는다
  try { CLUB = await api(path || "/api/admin/club", path ? { method: "POST" } : undefined); drawClub(); say(path ? "처리했습니다." : "", true); }
  catch (err) { say(err.message); }
}
function drawClub() {
  $("clubRule").textContent = `신고가 ${CLUB.hide_at}건 쌓이면 저절로 가려집니다.`;
  const n = CLUB.items.filter((r) => r.reports).length;
  $("clubN").textContent = `${CLUB.items.length}건${n ? ` · 신고 대기 ${n}건` : ""}`;
  $("clubList").innerHTML = table(["때", "회원", "어디", "내용", "신고", "상태", ""], CLUB.items.map((r) => `<tr><td>${kstShort(r.ms)}</td>
    <td><b>${esc(r.nick)}</b> <span class="sub">${esc(r.name)} · ${esc(r.username)}</span></td>
    <td>${r.kind === "comment" ? `댓글 · ${esc(r.story_name)}` : `기록 · ${esc(r.symbol)} ${r.side === "long" ? "롱" : "숏"} ${r.pct > 0 ? "+" : ""}${r.pct.toFixed(2)}%`}</td>
    <td style="white-space:pre-wrap;min-width:220px">${esc(r.text)}</td><td>${r.reports ? `<b class="warn">${r.reports}건</b>` : "-"}</td><td>${r.state === "shown" ? "보임" : "가림"}</td>
    <td>${r.state === "shown" ? `<button data-club="${r.kind}/${r.id}/hide">가리기</button>` : `<button data-club="${r.kind}/${r.id}/show">다시 보이기</button>`}${r.reports && r.state === "shown" ? ` <button data-club="${r.kind}/${r.id}/show">문제 없음</button>` : ""}</td></tr>`), "아직 글이 없습니다");
}
function renderClub() { if (CLUB) drawClub(); loadClub(); }
document.addEventListener("click", (e) => { const p = e.target.dataset?.club; if (p) loadClub(`/api/admin/club/${p}`); });

const RENDER = { club: renderClub, dash: renderDash, users: renderUsers, pay: renderPay, access: renderAccess, notice: renderNotice, paper: renderPaper, req: renderReq };
function render(d) {
  if (d) D = d;
  if (!D) return;
  D.paid ||= []; D.stuck ||= []; D.logins ||= []; D.refunds ||= []; D.notices ||= []; D.expiring_days ||= 3;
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
let histUid = null;
function showHist(h) {
  $("histNotes").innerHTML = `<ul class="notes">${h.notes.map((n) => `<li><span>${kstShort(n.ts)}</span>${esc(n.text)}</li>`).join("") || '<li class="dim">남긴 메모가 없습니다</li>'}</ul>`;
  $("histBody").innerHTML = !D.billing ? "" : `<h2 style="font-size:13.5px;margin:14px 0 6px">주문</h2><div class="scroll"><table class="t">${table(["시각", "상품", "금액›", "상태"], h.orders.map((o) =>
      `<tr><td>${kstShort(o.paid_ms || o.created_ms)}</td><td>${esc(o.product)}<div class="sub">${esc(o.order_no)}</div></td><td class="r">${won(o.amount)}${o.refunded_won ? `<div class="sub down">취소 ${won(o.refunded_won)}</div>` : ""}</td>
        <td><span class="tag ${o.status === "PAID" ? "active" : ""}">${OSTATE[o.status] || esc(o.status)}</span></td></tr>`), "주문이 없습니다")}</table></div>
      <h2 style="font-size:13.5px;margin:16px 0 6px">장부 (기간·충전금 변화)</h2><div class="scroll"><table class="t">${table(["시각", "구분", "충전금›", "기간›", "내용"], h.ledger.map((l) =>
      `<tr><td>${kstShort(l.ts)}</td><td>${LKIND[l.kind] || esc(l.kind)}</td><td class="r ${l.won > 0 ? "up" : l.won < 0 ? "down" : ""}">${l.won ? `${l.won > 0 ? "+" : ""}${num(l.won)}` : "-"}</td>
        <td class="r">${l.days ? `${l.days > 0 ? "+" : ""}${l.days}일` : "-"}</td><td class="wrap sub">${esc(l.ref)}</td></tr>`), "기록이 없습니다")}</table></div>`;
}
async function openHist(uid) {
  const u = D.users.find((x) => x.id === uid); if (!u) return;
  histUid = uid;
  $("histName").textContent = `${u.name} (${u.username}) · 메모와 결제·차감 내역`;
  $("histNotes").innerHTML = ""; $("noteText").value = "";
  $("histBody").innerHTML = '<p class="note">불러오는 중…</p>';
  $("dlgHist").showModal();
  try { showHist(await api(`/api/admin/users/${uid}/history`)); }
  catch (err) { $("histBody").innerHTML = `<p class="note" style="color:var(--down)">${esc(err.message)}</p>`; }
}
function bulkCount() {                                   // 일괄 지급 대상 수(서버와 같은 기준: 정지·미접속 회원 제외)
  const t = $("bulkTarget").value;
  const n = members().filter((u) => u.status === "active" && u.billing && (t === "all" || (t === "soon" ? soon(u) : u.plan === t))).length;
  $("bulkCount").textContent = `지금 기준 대상 ${n}명`;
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
$("noteForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    showHist(await api(`/api/admin/users/${histUid}/notes`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: $("noteText").value }) }));
    $("noteText").value = ""; load();
  } catch (err) { alert(err.message); }
});
$("bulkOpen").addEventListener("click", () => { $("bulkDays").value = 0; $("bulkWon").value = 0; $("bulkReason").value = ""; bulkCount(); $("dlgBulk").showModal(); });
$("bulkTarget").addEventListener("change", bulkCount);
$("bulkCancel").addEventListener("click", () => $("dlgBulk").close());
$("bulkForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const days = +$("bulkDays").value, w = +$("bulkWon").value;
  if (!(days > 0) && !(w > 0)) { alert("이용 기간이나 충전금 중 하나는 0보다 커야 합니다"); return; }
  if (!confirm(`${$("bulkCount").textContent}에게 ${days > 0 ? `이용 기간 ${days}일` : ""}${days > 0 && w > 0 ? " + " : ""}${w > 0 ? `충전금 ${won(w)}` : ""}을(를) 지급할까요?`)) return;
  $("dlgBulk").close();
  act("/api/admin/billing/bulk", { target: $("bulkTarget").value, days, won: w, reason: $("bulkReason").value }, (r) => `${r.bulk.done}명에게 지급했습니다.`);
});
$("noticeForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const push = $("noticePush").checked;
  if (!confirm(`이 공지를 모든 회원의 이용 화면에 올릴까요?${push ? " 휴대폰 알림도 보냅니다." : ""}`)) return;
  act("/api/admin/notices", { title: $("noticeTitle").value, body: $("noticeBody").value, days: +$("noticeDays").value, push },
    (r) => { e.target.reset(); return r.pushed ? `공지를 올렸습니다. 휴대폰 알림 ${r.pushed.sent}대 전송.` : "공지를 올렸습니다."; });
});
$("soonNotify").addEventListener("click", () => {
  if (!confirm("이용 기간이 곧 끝나는 회원들의 휴대폰으로 알림을 보낼까요? (알림을 켜 둔 회원에게만 갑니다)")) return;
  act("/api/admin/billing/expiry-notify", undefined, (r) => `대상 ${r.notified.targets}명 · 휴대폰 알림 ${r.notified.sent}대 전송${r.notified.sent ? "" : " (알림을 켜 둔 기기가 없습니다. 이용 화면 위 띠로는 보입니다)"}.`);
});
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
  if (d.puid) { paperUid = +d.puid; loadPaper(); return; }
  if (d.pclose) {
    if (!confirm("이 모의 포지션을 닫을까요? 진입 대기는 취소되고, 보유 중이면 지금 가격으로 정리됩니다.")) return;
    api(`/api/admin/paper/${d.pclose}/close`, { method: "POST" }).then((p) => { P = p; renderPaper(); say("닫았습니다.", true); }).catch((err) => say(err.message));
    return;
  }
  if (d.nend) { if (confirm("이 공지를 내릴까요?")) act(`/api/admin/notices/${d.nend}/end`, undefined, () => "공지를 내렸습니다."); return; }
  if (d.mark) {
    const v = prompt(`결제 서버에서 취소(환불)한 금액을 적어 주세요.\n결제 금액 ${won(+d.amount)} · 0을 적으면 기록을 지웁니다.`, +d.now || d.amount);
    if (v === null) return;
    const w = Number(String(v).replace(/[,원\s]/g, ""));
    if (!Number.isInteger(w) || w < 0) { say("금액을 숫자로 적어 주세요"); return; }
    return act(`/api/admin/orders/${encodeURIComponent(d.mark)}/refund`, { won: w }, () => w ? `취소 ${won(w)}을 기록했습니다. 매출에서 빠집니다.` : "취소 기록을 지웠습니다.");
  }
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
