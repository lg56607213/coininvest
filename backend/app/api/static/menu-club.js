// 커뮤니티 1단계: 기록 인증(들어갈 때와 나올 때 서버가 시세와 시각을 적는다) · 회원 기록 · 기법 이야기 댓글 모아 보기.
// 이름과 아이디는 보이지 않고 별명만 보인다. 기록은 고치거나 지울 수 없다(손실도 남는다). 진행 중인 기록은 본인에게만 보인다.
import { $, api, base, esc, fmtPrice, kstShort, pct, postJSON } from "./util.js";
import { attach } from "./picker.js";

const SIDE = { long: "롱", short: "숏" }, EVERY_SEC = 10;
let D = null;
const say = (t) => { $("cbMsg").textContent = t || ""; };
const lines = (t) => esc(t).replace(/\n/g, "<br>");
const rate = (t) => `끝난 ${t.done}건 가운데 이익 ${t.win}건${t.avg_pct == null ? "" : `, 1건 평균 ${pct(t.avg_pct)}%`}${t.open ? `, 진행 중 ${t.open}건` : ""}`;

function render(d) {
  D = d; const m = d.me, L = d.limits;
  $("cbNick").hidden = !!m.nick; $("cbStart").hidden = !m.nick;
  $("cbNick").nick.maxLength = L.nick_max; $("cbStart").why.maxLength = L.note_chars;
  $("cbTally").innerHTML = m.nick ? `<b>${esc(m.nick)}</b> <span class="dim">${m.tally.done || m.tally.open ? rate(m.tally) : "아직 남긴 기록이 없습니다."}</span>` : "별명을 정하면 기록과 댓글을 남길 수 있습니다. 이름과 아이디는 보이지 않습니다.";
  if (!$("cbOpen").contains(document.activeElement))                    // 돌아보는 말을 적는 동안에는 다시 그리지 않는다
    $("cbOpen").innerHTML = m.open.map((r) => `<form class="cbForm cbRow" data-rid="${r.id}"><span><b>${esc(base(r.symbol))}</b> ${SIDE[r.side]} · ${kstShort(r.entry_ms)}에 ${fmtPrice(r.entry)} · 지금 ${fmtPrice(r.price)} (${r.pct == null ? "시세 없음" : pct(r.pct) + "%"})</span>
      <input name="after" class="cbWide" maxlength="${L.note_chars}" placeholder="돌아보는 말 (안 적어도 됩니다)" autocomplete="off" aria-label="돌아보는 말"><button type="submit">지금 시세로 끝내기</button></form>`).join("");
  $("cbRule").textContent = `단추를 누른 순간의 시세와 시각을 서버가 적습니다. 끝나면 손실도 그대로 공개되고, 고치거나 지울 수 없습니다. ${L.record_max_days}일 안에 끝내지 않으면 그때 시세로 닫힙니다. 실제 주문은 하지 않으며, 배율과 수수료는 넣지 않은 가격 움직임입니다.`;
  $("cbList").innerHTML = d.records.map((r) => `<div class="cbItem"><b class="cbPct">${pct(r.pct)}%</b><div><b>${esc(base(r.symbol))}</b> ${SIDE[r.side]} <span class="dim">${esc(r.nick)}${r.staff ? " (운영자)" : ""} · ${rate(r.tally)}</span>
      <div class="dim">${kstShort(r.entry_ms)}에 ${fmtPrice(r.entry)}, ${kstShort(r.exit_ms)}에 ${fmtPrice(r.exit)}${r.by_time ? " (기한이 지나 닫힘)" : ""}</div>${[r.why, r.after].filter(Boolean).map((t) => `<p>${lines(t)}</p>`).join("")}</div>
      ${r.mine ? "" : `<button data-cbrep="record:${r.id}">신고</button>`}</div>`).join("") || '<div class="empty">아직 끝난 기록이 없습니다.</div>';
  $("cbTalk").innerHTML = d.comments.map((c) => `<div class="cbItem"><div><a href="/learn#${esc(c.story)}" target="_blank" rel="noopener">${esc(c.story_name)}</a> <span class="dim">${esc(c.nick)}${c.staff ? " (운영자)" : ""} · ${kstShort(c.created_ms)}</span><p>${lines(c.text)}</p></div>
      ${c.mine ? "" : `<button data-cbrep="comment:${c.id}">신고</button>`}</div>`).join("") || '<div class="empty">아직 댓글이 없습니다. <a href="/learn" target="_blank" rel="noopener">기법 이야기</a>를 읽고 남겨 보세요.</div>';
}

async function load() {
  try { render(await api("/api/club/board")); } catch (e) { say(e.message); }
}
async function run(form, fn) {
  const b = form.querySelector("button[type=submit]"); b.disabled = true; say("");
  try { await fn(); } catch (e) { say(e.message); }
  b.disabled = false;
}

export function init() {
  attach($("cbSym"), { onPick: (s) => { $("cbSym").value = base(s); }, keep: true });
  $("cbNick").addEventListener("submit", (e) => { e.preventDefault(); run(e.target, async () => { await postJSON("/api/club/nick", { nick: e.target.nick.value }); await load(); }); });
  $("cbStart").addEventListener("submit", (e) => { e.preventDefault(); const f = e.target;
    run(f, async () => { const d = await postJSON("/api/club/records", { symbol: f.symbol.value, side: f.side.value, why: f.why.value }); f.symbol.value = f.why.value = ""; render(d); }); });
  $("cbOpen").addEventListener("submit", (e) => { e.preventDefault(); const f = e.target;
    if (!confirm("지금 시세로 끝낼까요? 끝난 기록은 별명과 함께 공개되고 지울 수 없습니다.")) return;
    run(f, async () => { const d = await postJSON(`/api/club/records/${f.dataset.rid}/finish`, { after: f.after.value }); document.activeElement?.blur(); render(d); }); });
  $("view-club").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-cbrep]"); if (!b || !confirm("이 글을 신고할까요?")) return;
    const [kind, id] = b.dataset.cbrep.split(":"); b.disabled = true;
    try { await postJSON("/api/club/report", { kind, id: Number(id) }); b.textContent = "신고함"; } catch (err) { b.textContent = err.message; }
  });
  setInterval(() => { if ($("view-club").classList.contains("on") && !document.hidden && D?.me.open.length) load(); }, EVERY_SEC * 1000);
}
export function show() { load(); }
