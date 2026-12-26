// 복기노트: 투자원칙을 적고, 매매 때의 느낌을 남기고, 끝난 뒤 원칙을 지켰는지 돌아본다. 본인에게만 보인다.
// 숫자는 본인이 적은 매매에서 센 것이고 건수를 늘 같이 보인다. 가격을 비운 매매는 등락에서 빠진다.
import { $, api, base, esc, fmtPrice, kstShort, pct, postJSON } from "./util.js";
import { S } from "./state.js";
import { attach } from "./picker.js";

const SIDE = { long: "롱", short: "숏" }, STAGE = { in: "들어갈 때", hold: "들고 있는 동안", out: "나올 때" }, EVERY_SEC = 15;
let D = null;
const say = (t) => { $("dyMsg").textContent = t || ""; if (t) $("dyMsg").scrollIntoView({ block: "nearest" }); };
const lines = (t) => esc(t).replace(/\n/g, "<br>");
const num = (v) => (v.trim() ? Number(v) : null);
const when = (v) => (v ? new Date(v).getTime() : null);
const area = (name, label, value = "") => `<label class="dyL">${label}<textarea name="${name}" rows="2" maxlength="${D.limits.text_chars}">${esc(value)}</textarea></label>`;
const moods = () => Object.entries(D.mood_names).map(([k, n]) => `<label><input type="radio" name="mood" value="${k}">${n}</label>`).join("");
const cell = (s) => !s.n ? '<span class="dim">없음</span>' : `${s.n}건${s.priced ? `, 이익 ${s.win}건, 평균 ${pct(s.avg_pct)}%` : ", 가격 없음"}${s.n < D.limits.few ? ' <span class="dim">(아직 적음)</span>' : ""}`;
const feels = (r) => r.feels.map((f) => `<p><span class="dim">${STAGE[f.stage]}${f.stage === "hold" ? " " + kstShort(f.ms) : ""}</span> ${f.mood ? `<b>${D.mood_names[f.mood]}</b> ` : ""}${lines(f.text)}</p>`).join("");
const head = (r) => `<div class="dyHead"><b>${esc(base(r.symbol))} ${SIDE[r.side]}</b><b>${r.pct == null ? '<span class="dim">등락 없음</span>' : pct(r.pct) + "%"}</b>
  <span class="dim">${kstShort(r.entry_ms)}${r.entry ? " " + fmtPrice(r.entry) : ""}${r.exit_ms ? ` 에서 ${kstShort(r.exit_ms)}${r.exit ? " " + fmtPrice(r.exit) : ""}` : r.price ? `, 지금 ${fmtPrice(r.price)}` : ""}</span></div>${r.why ? `<p><span class="dim">이유</span> ${lines(r.why)}</p>` : ""}`;

function openItem(r) {
  return `<div class="dyItem" data-id="${r.id}">${head(r)}${feels(r)}
    <details><summary>지금 느낌 덧붙이기</summary><form class="dyForm" data-do="feels"><div class="dyMoods">${moods()}</div>${area("text", "느낌")}<div><button type="submit">덧붙이기</button></div></form></details>
    <details><summary>매매 끝내기</summary><form class="dyForm" data-do="finish"><div class="cbForm"><label>나온 가격 <input name="exit" type="number" step="any" min="0" inputmode="decimal" value="${r.price ?? ""}"></label><label>시각 <input name="at" type="datetime-local"></label></div>
      <div class="dyMoods">${moods()}</div>${area("feel", "나올 때 느낌")}<div><button type="submit" class="primary">끝내기</button></div></form></details>
    <div class="dyBtns"><button data-act="delete">지우기</button></div></div>`;
}
function reviewForm(r) {
  const rules = D.rules.filter((x) => !x.ended_ms || x.id in r.checks);
  const opt = (x, v, t) => `<label><input type="radio" name="c${x.id}" value="${v}" ${(x.id in r.checks ? (r.checks[x.id] ? "1" : "0") : "") === v ? "checked" : ""}> ${t}</label>`;
  return `<form class="dyForm" data-do="review">${rules.map((x) => `<div class="dyCheck"><span>${esc(x.text)}</span><span>${opt(x, "1", "지킴")}${opt(x, "0", "어김")}${opt(x, "", "해당 없음")}</span></div>`).join("")}
    ${area("good", "잘한 점", r.good)}${area("bad", "아쉬운 점", r.bad)}${area("next", "다음에는", r.next)}<div><button type="submit" class="primary">복기 저장</button></div></form>`;
}
function doneItem(r) {
  const names = Object.fromEntries(D.rules.map((x) => [x.id, x.text])), ck = Object.entries(r.checks);
  const said = [["잘한 점", r.good], ["아쉬운 점", r.bad], ["다음에는", r.next]].filter((x) => x[1]).map(([k, t]) => `<p><span class="dim">${k}</span> ${lines(t)}</p>`).join("");
  const list = (v) => ck.filter((x) => x[1] === v).map((x) => esc(names[x[0]])).join(", ");
  const kept = list(true), broken = list(false);
  return `<div class="dyItem" data-id="${r.id}">${head(r)}${feels(r)}${kept ? `<p><span class="dim">지킨 원칙</span> ${kept}</p>` : ""}${broken ? `<p><span class="dim">어긴 원칙</span> ${broken}</p>` : ""}${said}
    <details><summary>${r.reviewed_ms ? "복기 고치기" : "복기하기"}</summary>${reviewForm(r)}</details>
    <div class="dyBtns">${r.next && r.next.length <= D.limits.rule_chars && !D.rules.some((x) => !x.ended_ms && x.text === r.next) ? '<button data-act="promote">"다음에는"을 내 원칙으로</button>' : ""}<button data-act="reopen">나온 가격과 시각 다시 적기</button><button data-act="delete">지우기</button></div></div>`;
}
function renderOpen() { $("dyOpenCard").hidden = !D.open.length; $("dyOpen").innerHTML = D.open.map(openItem).join(""); }
function render(d) {
  D = d; const L = d.limits, now = d.rules.filter((r) => !r.ended_ms);
  const form = $("dyStart"), box = form.querySelector("[data-moods]");
  if (!box.children.length) box.innerHTML = moods();
  form.why.maxLength = form.feel.maxLength = L.text_chars; $("dyRule").text.maxLength = L.rule_chars; $("dyRule").hidden = now.length >= L.max_rules;
  $("dyRules").innerHTML = now.map((r) => `<li><div><span>${esc(r.text)}</span><button data-rule="${r.id}">내리기</button></div></li>`).join("");
  renderOpen();
  $("dyWait").textContent = d.waiting ? `복기를 기다리는 매매 ${d.waiting}건` : "";
  $("dyDone").innerHTML = d.done.map(doneItem).join("") || '<div class="empty">끝난 매매가 아직 없습니다. 지난 매매도 시각을 바꿔 적을 수 있습니다.</div>';
  const marked = d.rules.filter((r) => r.kept.n || r.broken.n);
  $("dyStat").innerHTML = !d.total.n ? '<div class="empty">매매를 끝내고 복기하면, 원칙을 지킨 매매와 어긴 매매의 결과를 나란히 보여 줍니다.</div>'
    : `<p>끝난 매매 ${cell(d.total)}</p>
      ${marked.length ? `<table class="dyTable"><thead><tr><th>원칙</th><th>지킨 매매</th><th>어긴 매매</th></tr></thead><tbody>${marked.map((r) => `<tr><td>${esc(r.text)}${r.ended_ms ? ' <span class="dim">(내린 원칙)</span>' : ""}</td><td>${cell(r.kept)}</td><td>${cell(r.broken)}</td></tr>`).join("")}</tbody></table>` : ""}
      ${d.moods.length ? `<table class="dyTable"><thead><tr><th>들어갈 때 기분</th><th>결과</th></tr></thead><tbody>${d.moods.map((m) => `<tr><td>${D.mood_names[m.mood]}</td><td>${cell(m)}</td></tr>`).join("")}</tbody></table>` : ""}
      <p class="dim">직접 적은 매매에서 센 지난 결과이며 앞으로를 예측하지 않습니다. 배율과 수수료를 넣지 않은 가격 움직임이고, 가격을 비운 매매는 이익 건수와 평균에서 빠집니다.</p>`;
}

async function load() { try { render(await api("/api/diary")); } catch (e) { say(e.message); } }
async function run(btn, fn) {
  btn.disabled = true; say("");
  try { render(await fn()); return true; } catch (e) { say(e.message); return false; } finally { btn.disabled = false; }
}
const send = (path, method, data) => api(path, { method, headers: { "Content-Type": "application/json" }, body: data && JSON.stringify(data) });
function body(f) {
  const v = (n) => f.elements[n]?.value ?? "";
  if (f.dataset.do === "feels") return { mood: v("mood"), text: v("text") };
  if (f.dataset.do === "finish") return { exit: num(v("exit")), exit_ms: when(v("at")), mood: v("mood"), feel: v("feel") };
  const checks = {};
  for (const x of D.rules) { const c = v(`c${x.id}`); if (c) checks[x.id] = c === "1"; }
  return { good: v("good"), bad: v("bad"), next: v("next"), checks };
}

export function init() {
  attach($("dySym"), { onPick: (s) => { $("dySym").value = base(s); }, keep: true });
  $("dyNow").addEventListener("click", () => { const s = $("dySym").value.trim().toUpperCase(), r = S.rows.get(s) || S.rows.get(s + "USDT");
    if (r?.price) { $("dyStart").entry.value = r.price; say(""); } else say("시세를 찾을 수 없습니다. 코인을 먼저 고르거나 가격을 직접 적어 주세요"); });
  $("dyRule").addEventListener("submit", async (e) => { e.preventDefault(); const f = e.target;
    if (await run(f.querySelector("button"), () => postJSON("/api/diary/rules", { text: f.text.value }))) f.reset(); });
  $("dyStart").addEventListener("submit", async (e) => { e.preventDefault(); const f = e.target;
    if (await run(f.querySelector("[type=submit]"), () => postJSON("/api/diary/entries", { symbol: f.symbol.value, side: f.side.value, entry: num(f.entry.value), entry_ms: when(f.at.value),
      why: f.why.value, mood: f.elements.mood.value, feel: f.feel.value }))) f.reset(); });
  const view = $("view-diary");
  view.addEventListener("submit", (e) => { const f = e.target, item = f.closest("[data-id]"); if (!f.dataset.do || !item) return; e.preventDefault();
    run(f.querySelector("[type=submit]"), () => send(`/api/diary/entries/${item.dataset.id}/${f.dataset.do}`, f.dataset.do === "review" ? "PUT" : "POST", body(f))); });
  view.addEventListener("click", (e) => {
    const b = e.target.closest("[data-rule], [data-act]"); if (!b) return;
    if (b.dataset.rule) { if (confirm("이 원칙을 내릴까요? 지난 매매에 표시한 것은 남습니다.")) run(b, () => send(`/api/diary/rules/${b.dataset.rule}`, "DELETE")); return; }
    const id = b.closest("[data-id]").dataset.id, r = [...D.open, ...D.done].find((x) => x.id === Number(id)), act = b.dataset.act;
    if (act === "promote") run(b, () => postJSON("/api/diary/rules", { text: r.next }));
    else if (act === "delete") { if (confirm("이 매매와 느낌, 복기를 모두 지울까요? 되돌릴 수 없습니다.")) run(b, () => send(`/api/diary/entries/${id}`, "DELETE")); }
    else if (confirm("나온 가격, 시각, 나올 때 느낌을 지우고 다시 적을까요?")) run(b, () => send(`/api/diary/entries/${id}/reopen`, "POST"));
  });
  setInterval(async () => {                                              // 들고 있는 매매의 지금 시세만 새로 그린다. 무엇을 적는 중이면 건드리지 않는다
    if (!view.classList.contains("on") || document.hidden || !D?.open.length || $("dyOpen").querySelector("details[open]")) return;
    try { const d = await api("/api/diary"); if (!$("dyOpen").querySelector("details[open]")) { D.open = d.open; renderOpen(); } } catch { /* 다음 번에 다시 */ }
  }, EVERY_SEC * 1000);
}
export function show() { load(); }
