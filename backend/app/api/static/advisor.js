// 투자 건 논의: 종목 하나를 놓고 에이전트와 주고받는 창. 수치는 서버의 감시 엔진이 계산해 문맥으로 붙이고,
// 모델은 설명·빠진 점·반대 근거·확인할 것을 말한다(매매 지시·확률·예측 아님). 답은 글자 그대로 보여 준다(HTML로 해석하지 않음).
import { api, base, esc, kstShort, postJSON } from "./util.js";
import { on } from "./state.js";

export const KIND = { alert: "알림 때 자동", add: "추적 등록 때 자동", review: "직접 요청", ta: "투자기법 분석 의견" };

const A = { sym: null, status: null, busy: false, el: null };
const q = (sel) => A.el.querySelector(sel);

function build() {
  const el = document.createElement("aside"); el.id = "adv"; el.hidden = true;
  el.innerHTML = `<div class="advHead"><b id="advTitle">논의</b><span class="sp"></span>
      <button id="advNew" title="이 종목의 대화를 접고 새로 시작합니다(기록은 지우지 않고 숨깁니다)">새 대화</button><button id="advClose" aria-label="닫기">닫기</button></div>
    <p class="dim advNote" id="advNote"></p>
    <form id="advKey" hidden><label for="advKeyIn">Anthropic API 키 등록</label>
      <div class="advRow"><input id="advKeyIn" type="password" placeholder="sk-ant-…" autocomplete="off"><button class="primary">등록</button></div>
      <p class="dim">키는 console.anthropic.com → API Keys 에서 만듭니다. 서버의 잠긴 파일에만 저장되고 화면에는 끝 4자리만 보입니다.</p></form>
    <p class="advNote" id="advPay" hidden>충전금이 있어야 진행됩니다. <a class="btnlink" href="/subscribe">충전하기</a></p>
    <div id="advMsgs" aria-live="polite"></div>
    <div id="advQuick"></div>
    <form id="advForm"><textarea id="advIn" rows="2" placeholder="이 종목에 대한 생각이나 질문을 적으세요 (Enter 전송, Shift+Enter 줄바꿈)"></textarea>
      <button class="primary" id="advSend">보내기</button></form>`;
  document.body.appendChild(el); A.el = el;
  q("#advClose").addEventListener("click", close);
  q("#advNew").addEventListener("click", async () => { if (A.busy || !A.sym) return;
    try { await postJSON(`/api/advisor/${A.sym}/reset`, {}); q("#advMsgs").innerHTML = ""; hint(); } catch (e) { alert(e.message); } });
  q("#advKey").addEventListener("submit", async (e) => { e.preventDefault(); const v = q("#advKeyIn").value.trim(); if (!v) return;
    try { A.status = await postJSON("/api/advisor/key", { key: v }); q("#advKeyIn").value = ""; header(); } catch (err) { alert(err.message); } });
  q("#advForm").addEventListener("submit", (e) => { e.preventDefault(); send(q("#advIn").value); });
  q("#advIn").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(q("#advIn").value); } });
  q("#advQuick").addEventListener("click", (e) => { const i = e.target.dataset?.q; if (i != null) send(A.status.quick[i].text); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !A.el.hidden) { close(); e.stopPropagation(); } }, true);
}

function header() {
  const s = A.status; if (!s) return;
  q("#advTitle").textContent = `${base(A.sym)} 논의`;
  q("#advNote").textContent = !s.enabled ? "논의 기능이 설정에서 꺼져 있습니다." : s.notice + (s.key_hint ? ` (키 ${s.key_hint} · ${s.model})` : "");
  q("#advKey").hidden = !s.enabled || s.ready || s.key_form === false;
  q("#advPay").hidden = !s.pay || s.ready;
  q("#advQuick").innerHTML = s.quick.map((x, i) => `<button data-q="${i}">${esc(x.label)}</button>`).join("");
  for (const b of A.el.querySelectorAll("#advQuick button, #advSend")) b.disabled = !s.ready || A.busy;
  q("#advIn").disabled = !s.ready;
}
function bubble(role, text, ts, note, kind) {
  const d = document.createElement("div"); d.className = `advMsg ${role}`;
  d.innerHTML = `<div class="t"></div>${note ? `<div class="n">${esc(note)}</div>` : ""}<div class="ts dim">${role === "user" ? (KIND[kind] ? "자동 질문" : "나") : "에이전트"}${KIND[kind] ? ` · ${KIND[kind]}` : ""} · ${kstShort(ts)}</div>`;
  d.querySelector(".t").textContent = text;
  q("#advMsgs").appendChild(d); d.scrollIntoView({ block: "end" });
  return d;
}
function hint() { if (!q("#advMsgs").children.length) q("#advMsgs").innerHTML =
  `<div class="empty">아래 빠른 질문을 누르거나 생각을 적어 보세요.<br>질문할 때마다 이 종목의 지금 수치·기법 상태·내 추적 설정이 함께 전달됩니다.</div>`; }

async function send(text) {
  text = (text || "").trim();
  if (!text || A.busy || !A.status?.ready) return;
  const sym = A.sym; A.busy = true; header();
  q("#advMsgs").querySelector(".empty")?.remove();
  q("#advIn").value = "";
  bubble("user", text, Date.now());
  const out = bubble("assistant", "", Date.now()), body = out.querySelector(".t");
  body.textContent = "자료를 모아 생각하는 중…"; out.classList.add("wait");
  let acc = "";
  const fail = (m) => { out.classList.remove("wait"); out.classList.add("err"); body.textContent = (acc ? acc + "\n\n" : "") + "⚠ " + m; };
  try {
    const r = await fetch(`/api/advisor/${sym}/ask`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question: text }) });
    if (r.status === 401) { location.href = "/login"; return; }
    if (r.status === 402) { location.href = "/subscribe"; return; }
    if (!r.ok) { const b = await r.json().catch(() => null); throw new Error(b?.detail?.[0]?.msg || b?.detail || `요청 실패 (${r.status})`); }
    const reader = r.body.getReader(), dec = new TextDecoder(); let buf = "", done = false;
    while (true) {
      const { value, done: end } = await reader.read(); if (end) break;
      buf += dec.decode(value, { stream: true });
      let i; while ((i = buf.indexOf("\n\n")) >= 0) {
        const block = buf.slice(0, i); buf = buf.slice(i + 2);
        const ev = block.match(/^event: (.*)$/m)?.[1], data = JSON.parse(block.match(/^data: (.*)$/m)?.[1] || "{}");
        if (A.sym !== sym) continue;                     // 그사이 다른 종목으로 바꿨으면 화면에는 그리지 않는다(기록은 서버에 남는다)
        if (ev === "delta") { acc += data.text; out.classList.remove("wait"); body.textContent = acc; out.scrollIntoView({ block: "end" }); }
        else if (ev === "error") fail(data.message);
        else if (ev === "done") { done = true; out.classList.remove("wait");
          if (!acc) body.textContent = "(답 없음)";
          if (data.note) { const n = document.createElement("div"); n.className = "n"; n.textContent = data.note; out.insertBefore(n, out.querySelector(".ts")); } }
      }
    }
    if (!done && !out.classList.contains("err")) fail("답이 끝나기 전에 연결이 끊겼습니다");
  } catch (e) { fail(e.message); }
  finally { A.busy = false; header(); }
}

export async function open(sym) {
  if (!A.el) build();
  A.sym = sym; A.el.hidden = false; document.body.classList.add("advOpen");
  q("#advMsgs").innerHTML = `<div class="empty">불러오는 중…</div>`;
  try {
    const [st, h] = await Promise.all([api("/api/advisor"), api(`/api/advisor/${sym}`)]);
    if (A.sym !== sym) return;
    A.status = st; header(); q("#advMsgs").innerHTML = "";
    for (const m of h.messages) bubble(m.role, m.text || "(답 없음)", m.ts, m.note, m.kind);
    hint();
    if (st.ready) q("#advIn").focus();
  } catch (e) { q("#advMsgs").innerHTML = `<div class="empty">불러오지 못했습니다: ${esc(e.message)}</div>`; }
}
// 자동 의견(알림·추적 등록·[의견 받기])이 도착했을 때 이 종목 창이 열려 있으면 대화를 다시 불러온다
on("advisor", (m) => { if (A.el && !A.el.hidden && A.sym === m.symbol && !A.busy) open(m.symbol); });
export function close() { if (A.el) A.el.hidden = true; document.body.classList.remove("advOpen"); }
