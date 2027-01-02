"""로그인 화면과 같은 모양의 서버 화면: 이용약관 · 개인정보처리방침 · 환불정책 · 이용권/충전(결제).

사업자 정보는 설정(`live.server.company`)에서, 가격·기간은 `live.server.billing` 에서 읽는다(글에 숫자를 따로 적지 않는다).
"""
from __future__ import annotations

from html import escape as e

from app.api import auth
from app.common.config import BillingCfg, CompanyCfg


def footer(c: CompanyCfg) -> str:
    """모든 서버 화면 아래에 붙는 사업자 정보(전자상거래법 표시)와 약관 링크."""
    reg = f" | 통신판매업 신고 {e(c.mail_order_no)}" if c.mail_order_no else ""
    return (f'<footer><p class="links"><a href="/terms">이용약관</a><a href="/privacy"><b>개인정보처리방침</b></a><a href="/refund">환불정책</a></p>'
            f"<p>{e(c.name)} | 대표 {e(c.ceo)} | 사업자등록번호 {e(c.biz_no)}{reg}</p>"
            f"<p>{e(c.addr)} | {e(c.tel)} | {e(c.email)}</p>"
            "<p>이 서비스는 관측 정보와 AI 참고 의견을 제공하며 투자 자문·매매 권유가 아닙니다. 투자 판단과 결과의 책임은 이용자에게 있습니다.</p></footer>")


def _doc(title: str, c: CompanyCfg, sections: list[tuple[str, str]], url: str = "") -> str:
    body = "".join(f"<h2>{e(h)}</h2>{t}" for h, t in sections)
    return auth._page(title, f'<article class="doc"><h1>{e(c.service)} {e(title)}</h1><p class="dim">시행일 {e(c.effective)}</p>{body}'
                             f'<p class="links"><a href="/login">처음 화면으로</a></p></article>', wide=True, canonical=url)


def _won(n: int) -> str:
    return f"{n:,}원"


def terms_page(c: CompanyCfg, b: BillingCfg, home: str = "") -> str:
    return _doc("이용약관", c, [
        ("제1조 (목적)", f"<p>이 약관은 {e(c.name)}(이하 '회사')가 제공하는 {e(c.service)}(이하 '서비스')의 이용 조건과 회사·회원의 권리와 의무를 정합니다.</p>"),
        ("제2조 (서비스의 내용)", "<ul><li>가상자산 선물 시장의 공개 시세·거래량·미결제약정·펀딩비 등 <b>관측 정보</b>와 조건 검색, 알림</li>"
                                  "<li>회원이 등록한 종목에 대해 AI가 만든 <b>참고 의견</b>(AI투자조언, 논의 창)</li></ul>"
                                  "<p>서비스는 주문·출금 등 거래를 대신하지 않으며, 회원의 거래소 계정이나 자산에 접근하지 않습니다.</p>"),
        ("제3조 (투자 위험과 책임)", "<p>서비스가 보여 주는 정보와 AI 의견은 <b>투자 자문·투자 권유가 아니며</b>, 정확성·완전성·수익을 보장하지 않습니다. "
                                    "AI 의견의 점수·확률·가격은 추정값으로 틀릴 수 있습니다. 가상자산 거래는 원금 전부를 잃을 수 있고, "
                                    "투자 판단과 그 결과에 대한 책임은 회원 본인에게 있습니다. 회사는 회원의 투자 손실에 대해 책임지지 않습니다(회사의 고의 또는 중대한 과실로 인한 손해는 제외).</p>"),
        ("제4조 (회원가입과 계정)", "<p>회원은 아이디·비밀번호 가입 또는 구글·카카오 간편 로그인으로 가입합니다. 계정은 본인만 써야 하며, 다른 사람에게 빌려주거나 팔 수 없습니다. "
                                   "회원은 언제든지 아래 연락처로 탈퇴를 요청할 수 있습니다.</p>"),
        ("제5조 (이용 기간과 요금)", f"<ul><li>가입하면 <b>{b.trial_days:g}일</b> 동안 무료로 이용할 수 있습니다.</li>"
                                    f"<li>그 뒤에는 <b>{b.pass_days}일 이용권 {_won(b.pass_won)}</b>(부가세 포함)을 결제해야 이용할 수 있습니다. 자동으로 결제되지 않으며, 기간이 끝나면 이용이 멈추고 다시 결제하면 이어집니다. "
                                    "남은 기간이 있을 때 결제하면 그 뒤에 이어 붙습니다.</li>"
                                    f"<li>AI 기능은 미리 충전한 <b>AI 충전금</b>에서 이용할 때마다 차감됩니다: AI투자조언 분석 1회 {_won(b.ai_price_won['advice'])}, "
                                    f"논의 창 질문·의견 받기 1회 {_won(b.ai_price_won['ask'])}. 답을 받지 못한 호출은 차감하지 않습니다(돌려 드립니다). "
                                    "자신의 Anthropic API 키를 등록한 회원은 그 키로 이용하며 충전금이 차감되지 않습니다.</li>"
                                    "<li>가격을 바꿀 때는 시행 7일 전에 화면에 알립니다. 이미 결제한 이용권·충전금에는 영향이 없습니다.</li></ul>"),
        ("제6조 (청약철회와 환불)", f'<p>결제해서 충전한 AI 충전금 중 쓰지 않은 금액에서 거래수수료 {_won(b.refund_fee_won)}을 뺀 금액을 환불하며, 이용권은 결제 뒤 환불되지 않습니다. 환불은 요청 후 {b.refund_business_days}영업일 소요됩니다. 자세한 내용은 <a href="/refund">환불정책</a>에 따릅니다.</p>'),
        ("제7조 (이용 제한)", "<p>다음의 경우 회사는 계정을 정지할 수 있습니다: 다른 사람의 정보 도용, 서비스나 다른 회원의 이용을 방해하는 행위, "
                              "자동화 수단으로 과도하게 요청하는 행위, 서비스 내용을 무단으로 복제·재판매하는 행위, 법령 위반.</p>"),
        ("제7조의2 (댓글과 기록)", "<p>회원이 남긴 댓글과 기록은 별명과 함께 누구에게나 보입니다. 끝난 기록은 이익과 손실을 가리지 않고 공개되며 회원이 고치거나 지울 수 없습니다. "
                               "기록은 회원이 단추를 누른 순간의 시세이고, 실제 거래를 증명하지 않습니다. 글의 권리는 쓴 회원에게 있고, 회사는 서비스 안에서 보여 주는 데에만 씁니다.</p>"
                               "<p>다른 사람의 권리를 해치는 글, 욕설, 거짓 수익 주장, 특정 종목의 매매를 부추기는 글, 투자 모임이나 거래소 추천인 홍보, 개인정보가 담긴 글은 가릴 수 있습니다. "
                               "신고가 쌓인 글은 확인할 때까지 먼저 가립니다. 이의가 있으면 아래 연락처로 알려 주시면 다시 확인합니다.</p>"),
        ("제8조 (서비스의 변경·중단)", "<p>거래소 공개 자료·AI 제공사의 사정, 점검, 장애로 서비스의 전부 또는 일부가 바뀌거나 멈출 수 있습니다. "
                                      "회사의 사정으로 유료 서비스를 끝낼 때는 30일 전에 알리고, 남은 이용 기간과 충전금을 환불합니다.</p>"),
        ("제9조 (분쟁의 해결)", "<p>이 약관은 대한민국 법에 따릅니다. 분쟁이 생기면 먼저 아래 연락처로 협의하고, 소송은 민사소송법이 정한 관할 법원에 제기합니다.</p>"),
        ("문의", f"<p>{e(c.name)} · {e(c.tel)} · {e(c.email)}</p>"),
    ], url=home and home + "/terms")


def privacy_page(c: CompanyCfg, home: str = "") -> str:
    return _doc("개인정보처리방침", c, [
        ("1. 수집하는 항목과 목적", "<table><tr><th>구분</th><th>항목</th><th>목적</th></tr>"
                                    "<tr><td>아이디 가입</td><td>아이디, 이름, 비밀번호(복원할 수 없게 변환한 값), 휴대폰 번호(대조용 변환값과 끝 4자리만 — 번호 전체는 저장하지 않음)</td><td>로그인, 아이디·비밀번호 찾기 때 본인 확인</td></tr>"
                                    "<tr><td>간편 로그인</td><td>구글·카카오가 주는 회원 고유 번호, 이름(별명). 메일 주소·전화번호·친구 목록은 받지 않음</td><td>로그인</td></tr>"
                                    "<tr><td>결제</td><td>주문번호, 상품, 금액, 결제수단 종류, 승인 여부. 카드 번호 등 결제 정보는 결제대행사가 처리하며 회사는 저장하지 않음</td><td>이용권·충전금 지급, 환불, 법정 보관</td></tr>"
                                    "<tr><td>이용 중 생기는 정보</td><td>추적 종목·메모·조건, 직접 넣은 코인 일정(본인에게만 보임), 별명·댓글·매매 기록·신고 내용(별명, 댓글, 끝난 기록은 모두에게 공개), 복기노트에 적은 투자원칙·매매·느낌·복기(본인에게만 보임), AI에 보낸 질문과 받은 답, 알림을 받는 기기 정보(브라우저 푸시 주소), 접속 IP(로그인 시도 제한용, 저장하지 않고 메모리에서만 사용), 가입 경로(처음 들어온 사이트와 홍보 이름)</td><td>서비스 제공, 부정 이용 방지, 어느 홍보를 보고 가입했는지 집계</td></tr></table>"),
        ("2. 보유 기간", "<p>회원 정보와 이용 기록은 탈퇴할 때까지 보유하고, 탈퇴하면 지체 없이 지웁니다. 다만 전자상거래법에 따라 "
                         "계약·청약철회·대금 결제 기록은 5년, 소비자 불만·분쟁 처리 기록은 3년 동안 보관합니다.</p>"),
        ("3. 처리 위탁과 국외 이전", "<table><tr><th>받는 곳</th><th>맡기는 일</th><th>위치</th></tr>"
                                     "<tr><td>키움페이(다우데이타)</td><td>결제 처리</td><td>대한민국</td></tr>"
                                     "<tr><td>Anthropic, PBC</td><td>AI 의견 생성 — 회원이 AI 기능을 쓸 때 그 종목의 관측 수치와 회원이 적은 메모·질문이 전송됩니다(이름·아이디·연락처는 보내지 않음)</td><td>미국(전송 시점마다 암호화 통신으로 이전)</td></tr>"
                                     "<tr><td>Amazon Web Services</td><td>서버 운영(자료 보관)</td><td>대한민국(서울)</td></tr>"
                                     "<tr><td>Cloudflare</td><td>접속 중계·보안</td><td>전 세계 중계 지점</td></tr>"
                                     "<tr><td>Google, Kakao</td><td>간편 로그인 본인 확인(회원이 선택한 경우)</td><td>각 사 정책에 따름</td></tr></table>"
                                     "<p>AI 기능으로의 전송을 원하지 않으면 AI 기능을 쓰지 않으면 됩니다(다른 기능은 그대로 이용할 수 있습니다). 위 외에는 법령에 근거가 있는 경우를 빼고 개인정보를 제3자에게 제공하지 않습니다.</p>"),
        ("4. 이용자의 권리", f"<p>회원은 자신의 정보를 보여 달라거나 고치거나 지워 달라고(탈퇴 포함) 요청할 수 있습니다. {e(c.email)} 로 요청하면 본인 확인 뒤 10일 안에 처리합니다. "
                             "만 14세 미만은 가입할 수 없습니다.</p>"),
        ("5. 안전 조치", "<p>비밀번호는 복원할 수 없게 변환해 저장하고, 통신은 암호화(HTTPS)하며, 서버 접근은 관리자로 제한합니다. 로그인을 여러 번 틀리면 잠시 차단합니다.</p>"),
        ("6. 쿠키", "<p>로그인 상태를 유지하는 쿠키 1개와 간편 로그인 진행 중에만 쓰는 임시 쿠키, 처음 들어온 사이트와 홍보 이름을 30일 동안 기억하는 쿠키 1개를 씁니다. 가입 경로 쿠키에는 사람을 알아볼 수 있는 값을 넣지 않고 다른 회사에 보내지 않습니다. 다른 회사의 광고·추적용 쿠키는 쓰지 않습니다.</p>"),
        ("7. 개인정보 보호책임자", f"<p>{e(c.ceo)} ({e(c.name)} 대표) · {e(c.tel)} · {e(c.email)}</p>"
                                   "<p>침해 신고·상담: 개인정보침해신고센터(privacy.kisa.or.kr, 118), 개인정보분쟁조정위원회(kopico.go.kr, 1833-6972)</p>"),
    ], url=home and home + "/privacy")


def refund_page(c: CompanyCfg, b: BillingCfg, home: str = "") -> str:
    return _doc("환불정책", c, [
        ("1. 환불 대상", "<ul><li><b>결제해서 충전한 AI 충전금(예치금) 중 쓰지 않은 금액</b>만 환불합니다.</li>"
                        "<li>AI 이용으로 이미 차감된 금액은 환불하지 않습니다. 답을 받지 못한 호출은 자동으로 충전금에 되돌려집니다.</li>"
                        f"<li>환불할 때 <b>거래수수료 {_won(b.refund_fee_won)}을 뺀 금액</b>을 돌려 드립니다. 예: 쓰지 않은 충전금 10,000원 → {_won(10000 - b.refund_fee_won)} 환불. "
                        f"쓰지 않은 금액이 {_won(b.refund_fee_won)} 이하이면 환불할 금액이 없습니다.</li>"
                        "<li>회사의 잘못으로 결제가 중복되었거나 서비스를 제공하지 못한 경우에는 수수료 없이 전액 환불합니다.</li>"
                        "<li>무료 기간, 회사가 보상으로 드린 기간·충전금은 환불 대상이 아닙니다.</li></ul>"),
        (f"2. {b.pass_days}일 이용권 ({_won(b.pass_won)})", "<ul><li>이용권은 결제 즉시 이용이 시작되는 디지털 서비스로, 가입 때 "
                                                           f"{b.trial_days:g}일 무료 기간으로 미리 써 볼 수 있으므로 결제 뒤에는 환불되지 않습니다(전자상거래법 제17조 제2항).</li>"
                                                           "<li>다만 회사의 잘못으로 결제가 중복되었거나 서비스를 제공하지 못한 경우에는 전액 환불합니다.</li></ul>"),
        ("3. 환불 요청 방법", f"<ul><li>로그인 뒤 [이용권·충전] 화면에서 <b>[충전금 환불 요청]</b>을 누르면 환불할 수 있는 금액 전부가 요청되고, 거래수수료를 뺀 금액이 환불됩니다. "
                             f"요청은 담당자({e(b.refund_mail)})에게 바로 전달되고, 요청한 금액은 그때부터 충전금에서 빠집니다.</li>"
                             f"<li>환불은 요청 후 <b>{b.refund_business_days}영업일</b> 소요됩니다. 결제한 수단으로 취소해 드리며, 카드사 사정에 따라 취소가 반영되기까지 며칠 더 걸릴 수 있습니다.</li>"
                             f"<li>화면에서 요청할 수 없으면 {e(b.refund_mail)} 또는 {e(c.tel)} 로 아이디와 결제한 날짜를 알려 주세요.</li></ul>"),
        ("4. 그 밖의 경우", "<p>약관을 어겨 정지된 계정도 남은 유료 충전금은 환불합니다. 회사가 유료 서비스를 끝낼 때는 남은 충전금을 모두 환불합니다.</p>"),
    ], url=home and home + "/refund")


def subscribe_page() -> str:
    """이용권·충전 화면. 값은 /api/billing 에서 읽어 그린다(로그인한 회원만 열린다)."""
    return auth._page("이용권·충전", """<h1>이용권 · AI 충전</h1>
<p id="msg" class="ok" hidden></p><p id="err" class="err" hidden></p>
<section class="card" id="methodBox"><h2>① 결제수단 · 동의</h2><div id="methods" class="grid3"></div>
<p class="dim">자동으로 결제되지 않습니다. 결제는 키움페이 결제창에서 진행됩니다.</p>
<label class="agree"><input type="checkbox" id="payAgree"> <span>(필수) 상품 내용과 가격을 확인했고, <a href="/terms" target="_blank">이용약관</a>·<a href="/refund" target="_blank">환불정책</a>에 동의합니다.
이용권은 결제 즉시 이용이 시작되어 환불되지 않으며, 충전금은 쓰지 않은 금액에서 거래수수료 1,000원을 뺀 금액이 환불됩니다(요청 후 1영업일).</span></label></section>
<section class="card"><h2>② 이용 기간</h2><p id="until" class="big">…</p><p class="dim" id="untilNote"></p>
<div id="passBtns"></div></section>
<section class="card"><h2>AI 충전금</h2><p id="credit" class="big">…</p><p class="dim" id="creditNote"></p>
<div id="creditBtns" class="grid3"></div></section>

<section class="card" id="refundBox" hidden><h2>충전금 환불</h2><p id="refundAmt" class="big">…</p>
<p class="dim" id="refundNote"></p><button id="refundBtn">충전금 환불 요청</button></section>
<section class="card"><h2>최근 내역</h2><div id="ledger" class="dim">…</div></section>
<p class="links"><a href="/" id="home">화면으로</a><a href="/intro">홈페이지</a><a href="/logout">로그아웃</a></p>
<form id="pay" method="post" hidden></form>
<script>
const $ = (id) => document.getElementById(id), won = (n) => n.toLocaleString("ko-KR") + "원";
const METHODS = { CARD: "카드", KAKAOPAY: "카카오페이", NAVERPAY: "네이버페이", BANK: "계좌이체", SAMSUNGPAY: "삼성페이", APPLEPAY: "애플페이" };
const KIND = { trial: "무료 기간", buy: "결제", use: "AI 이용", back: "환급", admin: "관리자 조정", refund: "환불 요청" };
const kst = (ms) => new Date(ms).toLocaleString("ko-KR", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Seoul" });
let method = "";       // 비어 있으면 설정의 첫 번째 수단이 기본 선택
function show(id, text) { $("msg").hidden = $("err").hidden = true; if (text) { $(id).textContent = text; $(id).hidden = false; } }
async function api(path, body) {
  const r = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : undefined);
  if (r.status === 401) { location.href = "/login"; throw new Error("로그인이 필요합니다"); }
  const d = await r.json().catch(() => null);
  if (!r.ok) throw new Error((d && d.detail) || `요청 실패 (${r.status})`);
  return d;
}
async function load() {
  const d = await api("/api/billing"), b = d.billing;
  if (b.admin) { $("until").textContent = "관리자 계정 — 기한 없음"; $("methodBox").hidden = true; $("credit").textContent = "차감 없음"; $("ledger").textContent = ""; return b; }
  const left = b.until_ms - Date.now();
  $("until").textContent = b.active ? `${kst(b.until_ms)} 까지` : "이용 기간이 끝났습니다";
  $("until").className = "big " + (b.active ? "" : "err");
  $("untilNote").textContent = b.active ? `남은 시간 약 ${left > 864e5 ? Math.floor(left / 864e5) + "일 " : ""}${Math.floor(left % 864e5 / 36e5)}시간. 지금 결제하면 이 뒤에 이어 붙습니다.`
    : "이용권을 결제하면 바로 다시 쓸 수 있습니다.";
  $("home").hidden = !b.active;
  $("credit").textContent = won(b.credit_won);
  $("creditNote").textContent = `AI투자조언 분석 1회 ${won(b.prices.advice)}, 논의·의견 1회 ${won(b.prices.ask)} 차감. 답을 받지 못하면 돌려 드립니다.`;
  $("refundBox").hidden = false;
  const open = b.refund_open;
  const net = Math.max(0, b.refundable_won - b.refund_fee);
  $("refundAmt").textContent = open ? `환불 처리 중 ${won(Math.max(0, open.amount - b.refund_fee))}` : `환불 예정 ${won(net)}`;
  $("refundNote").textContent = (open ? `${kst(open.created_ms)}에 요청했습니다. ` : "")
    + `쓰지 않은 충전금 ${won(open ? open.amount : b.refundable_won)}에서 거래수수료 ${won(b.refund_fee)}을 뺀 금액이 환불됩니다. 결제해서 충전한 예치금만 대상이며 이용권은 환불되지 않습니다. 요청하면 담당자(${b.refund_mail})에게 바로 전달되며, 환불은 요청 후 ${b.refund_days}영업일 소요됩니다.`;
  $("refundBtn").hidden = !!open;
  $("refundBtn").disabled = net <= 0;
  window._refund = b;
  const btn = (p) => `<button data-buy="${p.code}">${p.label}<br><b>${won(p.won)}</b></button>`;
  $("passBtns").innerHTML = b.products.filter((p) => p.kind === "pass").map(btn).join("");
  $("creditBtns").innerHTML = b.products.filter((p) => p.kind === "credit").map(btn).join("");
  if (!b.methods.includes(method)) method = b.methods[0];
  $("methods").innerHTML = b.methods.map((m) => `<button data-method="${m}" class="${m === method ? "" : "ghost"}">${METHODS[m] || m}</button>`).join("");
  $("ledger").innerHTML = d.ledger.map((x) => `<div class="row"><span>${kst(x.ts)} · ${KIND[x.kind] || x.kind}${x.ref ? " · " + x.ref.replace(/[<>&]/g, "") : ""}</span>
    <span>${x.won ? (x.won > 0 ? "+" : "") + won(x.won) : ""}${x.days ? (x.days > 0 ? " +" : " ") + x.days + "일" : ""}</span></div>`).join("") || "아직 내역이 없습니다";
  return b;
}
async function buy(code) {
  if (!$("payAgree").checked) {
    alert("결제 전에 맨 위 [① 결제수단 · 동의]의 동의 칸에 체크해 주세요.");
    $("payAgree").scrollIntoView({ block: "center" }); $("payAgree").focus(); return;
  }
  const mobile = /Android|iPhone|iPad|Mobile/i.test(navigator.userAgent);
  // PC 는 누르자마자 빈 결제창부터 연다. 서버 응답을 기다린 뒤에 열면 브라우저가 팝업으로 보고 막는다
  const w = mobile ? null : window.open("", "KIWOOMPAY", "width=580,height=640,scrollbars=yes,resizable=yes");
  if (!mobile && !w) { alert("결제창이 막혔습니다. 주소창 오른쪽의 팝업 차단 표시를 눌러 이 사이트를 허용한 뒤 다시 눌러 주세요."); return; }
  show();
  try {
    const d = await api("/api/billing/order", { product: code, method, mobile });
    const f = $("pay"); f.action = d.action; f.innerHTML = "";
    f.acceptCharset = "EUC-KR";      // 키움페이 결제창은 EUC-KR 로 읽는다(UTF-8 로 보내면 카드 결제창 상품명이 깨짐, 2026-12-17 실제 확인)
    for (const [k, v] of Object.entries(d.fields)) { const i = document.createElement("input"); i.type = "hidden"; i.name = k; i.value = v; f.appendChild(i); }
    if (mobile) { f.target = "_self"; f.submit(); return; }
    try { w.resizeTo(d.popup.w + 20, d.popup.h + 60); } catch { /* 막혀도 그대로 */ }
    f.target = "KIWOOMPAY"; f.submit();
    show("msg", "결제창에서 결제를 마치면 이 화면에 바로 반영됩니다.");
    watch(d.orderNo);
  } catch (err) {
    if (w) w.close();
    show("err", err.message); alert(err.message);
  }
}
async function watch(orderNo, tries = 90) {     // 결제창을 닫은 뒤에도 승인되면 반영되게 잠깐 지켜본다
  for (let i = 0; i < tries; i++) {
    await new Promise((r) => setTimeout(r, 3000));
    try { if ((await api("/api/billing/check", { orderNo })).state === "paid") { await load(); show("msg", "결제가 확인되어 반영했습니다."); return true; } } catch { /* 다음에 다시 */ }
  }
  return false;
}
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest("button"); if (!b) return;
  if (b.id === "refundBtn") {
    const r = window._refund;
    if (!confirm(`쓰지 않은 충전금 ${won(r.refundable_won)}을 환불 요청할까요?\n거래수수료 ${won(r.refund_fee)}을 뺀 ${won(Math.max(0, r.refundable_won - r.refund_fee))}이 환불됩니다.\n요청한 금액은 바로 충전금에서 빠지고, 환불은 ${r.refund_days}영업일 소요됩니다.`)) return;
    b.disabled = true;
    try { const d = await api("/api/billing/refund", {}); await load(); show("msg", `${won(d.amount)} 환불 요청을 접수했습니다(거래수수료 ${won(d.fee)} 제외, 환불 ${won(d.net)}). 담당자에게 전달되었고, 환불은 ${r.refund_days}영업일 소요됩니다.`); }
    catch (err) { show("err", err.message); b.disabled = false; }
    return;
  }
  if (b.dataset.method) { method = b.dataset.method; load(); }
  if (b.dataset.buy) buy(b.dataset.buy);
});
(async () => {
  const q = new URLSearchParams(location.search), pay = q.get("pay"), order = q.get("order");
  if (pay && window.opener && !window.opener.closed) {       // PC 결제창(팝업)이 돌아온 화면: 원래 창이 지켜보고 있으니 닫는다
    try { window.opener.postMessage({ pay, order }, location.origin); } catch { /* 닫기만 */ }
    window.close(); return;
  }
  try { await load(); } catch (err) { show("err", err.message); return; }
  if (pay === "done" && order) { show("msg", "결제를 확인하는 중입니다…"); if (!(await watch(order, 20))) show("err", "아직 결제 확인이 오지 않았습니다. 잠시 뒤 새로 고쳐 주세요. 결제됐는데 반영되지 않으면 문의해 주세요."); }
  else if (pay === "fail") show("err", "결제가 완료되지 않았습니다.");
  else if (pay === "cancel") show("err", "결제를 취소했습니다.");
  if (pay) history.replaceState(null, "", "/subscribe");
})();
</script>""")
