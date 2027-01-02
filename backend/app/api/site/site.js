/* 홈페이지(소개 화면·기법 이야기)에서만 쓰는 스크립트.
   첫 화면 차트는 서버가 넣어 준 실제 일봉(#bars)을 그리고, 그 위의 선과 손글씨는 모두 그 봉에서 계산한다.
   계산할 수 없으면 아무것도 적지 않는다(지어내지 않는다). */
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var DAY = 864e5, O = 1, H = 2, L = 3, C = 4, V = 5;

  function comma(v) { return Math.round(v).toLocaleString("ko-KR"); }
  function day(ms) { var d = new Date(ms); return (d.getUTCMonth() + 1) + "월 " + d.getUTCDate() + "일"; }
  function pct(a, b) { var v = (b - a) / a * 100; return (v > 0 ? "+" : "") + v.toFixed(1) + "%"; }

  /* ---- 계산 ---- */
  function sma(x, n) { return x.map(function (_, i) { if (i < n - 1) return null; var s = 0; for (var k = i - n + 1; k <= i; k++) s += x[k]; return s / n; }); }
  function bands(x, n, k) {
    var m = sma(x, n);
    return x.map(function (_, i) {
      if (m[i] === null) return null;
      var s = 0; for (var j = i - n + 1; j <= i; j++) s += (x[j] - m[i]) * (x[j] - m[i]);
      var sd = Math.sqrt(s / n); return { m: m[i], u: m[i] + k * sd, l: m[i] - k * sd, w: 2 * k * sd / m[i] };
    });
  }
  function rsi(x, n) {
    var out = x.map(function () { return null; }), g = 0, l = 0;
    for (var i = 1; i < x.length; i++) {
      var d = x[i] - x[i - 1], up = Math.max(d, 0), dn = Math.max(-d, 0);
      if (i <= n) { g += up / n; l += dn / n; } else { g = (g * (n - 1) + up) / n; l = (l * (n - 1) + dn) / n; }
      if (i >= n) out[i] = l === 0 ? 100 : 100 - 100 / (1 + g / l);
    }
    return out;
  }
  function edge(b, n, col, max) {            // 그날을 빼고 앞 n일의 최고가(최저가)
    return b.map(function (_, i) { if (i < n) return null; var v = b[i - n][col]; for (var k = i - n; k < i; k++) v = max ? Math.max(v, b[k][col]) : Math.min(v, b[k][col]); return v; });
  }
  function swings(b, p) {                    // p% 넘게 되돌릴 때마다 전환점을 찍는다. at = 전환점이 확정된 날
    var piv = [], dir = 0, hi = 0, lo = 0, k = p / 100, i;
    for (i = 1; i < b.length; i++) {
      if (dir >= 0 && b[i][H] > b[hi][H]) hi = i;
      if (dir <= 0 && b[i][L] < b[lo][L]) lo = i;
      if (dir >= 0 && hi < i && b[i][L] <= b[hi][H] * (1 - k)) { piv.push({ i: hi, hi: true, p: b[hi][H], at: i }); dir = -1; lo = i; }
      else if (dir <= 0 && lo < i && b[i][H] >= b[lo][L] * (1 + k)) { piv.push({ i: lo, hi: false, p: b[lo][L], at: i }); dir = 1; hi = i; }
    }
    if (dir) piv.push(dir > 0 ? { i: hi, hi: true, p: b[hi][H], open: true } : { i: lo, hi: false, p: b[lo][L], open: true });
    return piv;
  }

  /* ---- 그리기 ---- */
  function board(el, bars, from, opt) {
    var W = el.clientWidth, Hh = el.clientHeight, n = bars.length - from, small = W < 620;
    var pr = opt.plain ? 8 : small ? 50 : 66, pb = 26, pt = opt.top || 26, volH = opt.vol ? Math.round(Hh * .13) : 0;
    var hi = -Infinity, lo = Infinity, vm = 0;
    for (var i = from; i < bars.length; i++) { hi = Math.max(hi, bars[i][H]); lo = Math.min(lo, bars[i][L]); vm = Math.max(vm, bars[i][V]); }
    var pad = (hi - lo) * .06; hi += pad; lo -= pad;
    var step = (W - pr) / n, bot = Hh - pb - volH;
    var g = { bars: bars, W: W, H: Hh, small: small, step: step, from: from, top: pt, bot: bot, right: W - pr, boxes: [], s: [],
      x: function (i) { return (i - from + .5) * step; }, y: function (p) { return pt + (hi - p) / (hi - lo) * (bot - pt); } };
    var s = g.s, raw = (hi - lo) / 5, mag = Math.pow(10, Math.floor(Math.log10(raw))), tick = [1, 2, 2.5, 5, 10].map(function (m) { return m * mag; }).filter(function (t) { return t >= raw; })[0];
    for (var p = Math.ceil(lo / tick) * tick; p < hi; p += tick) {
      var y = g.y(p); s.push('<path class="grid" d="M0 ' + y + 'H' + g.right + '"/>'); if (!opt.plain) s.push('<text class="ax" x="' + (g.right + 8) + '" y="' + (y + 4) + '">' + comma(p) + "</text>");
    }
    var seen = -1, lastX = -99;
    if (!opt.plain || opt.months) for (i = from; i < bars.length; i++) {
      var d = new Date(bars[i][0]), mo = d.getUTCMonth();
      if (mo !== seen) { var mx = g.x(i) - step / 2; if (seen !== -1 && mx - lastX > 44 && mx < g.right - 24) { s.push('<path class="grid" d="M' + mx + " " + pt + "V" + (Hh - pb) + '"/><text class="ax" x="' + (mx + 5) + '" y="' + (Hh - 8) + '">' + (mo ? (mo + 1) + "월" : d.getUTCFullYear() + "년") + "</text>"); lastX = mx; } seen = mo; }
    }
    if (opt.line) {
      s.push('<polyline class="px" points="' + bars.slice(from).map(function (b, k) { return g.x(k + from).toFixed(1) + "," + g.y(b[C]).toFixed(1); }).join(" ") + '"/>');
    } else {
      var w = Math.max(1.5, Math.min(11, step * .64));
      for (i = from; i < bars.length; i++) {
        var b = bars[i], X = g.x(i), up = b[C] >= b[O], a = g.y(Math.max(b[O], b[C])), z = g.y(Math.min(b[O], b[C]));
        s.push('<path class="wick" d="M' + X.toFixed(1) + " " + g.y(b[H]).toFixed(1) + "V" + a.toFixed(1) + "M" + X.toFixed(1) + " " + z.toFixed(1) + "V" + g.y(b[L]).toFixed(1) + '"/><rect class="' + (up ? "up" : "dn") + '" x="' + (X - w / 2).toFixed(1) + '" y="' + a.toFixed(1) + '" width="' + w.toFixed(1) + '" height="' + Math.max(1, z - a).toFixed(1) + '"/>');
        if (volH) { var vh = b[V] / vm * (volH - 10); s.push('<rect class="vol" x="' + (X - w / 2).toFixed(1) + '" y="' + (Hh - pb - vh).toFixed(1) + '" width="' + w.toFixed(1) + '" height="' + vh.toFixed(1) + '"/>'); }
      }
    }
    return g;
  }
  function line(g, vals, cls) {
    var d = "", on = false;
    for (var i = g.from; i < vals.length; i++) { if (vals[i] === null || vals[i] === undefined) { on = false; continue; } d += (on ? "L" : "M") + g.x(i).toFixed(1) + " " + Math.max(g.top - 20, Math.min(g.bot + 6, g.y(vals[i]))).toFixed(1); on = true; }
    return '<path class="' + cls + '" d="' + d + '"/>';
  }
  function clear(g, x, y, w, h) {             // 봉을 가리지 않는 자리인가
    for (var i = Math.max(g.from, g.from + Math.floor((x - 3) / g.step)); i < g.bars.length && g.x(i) < x + w + 3; i++) if (g.y(g.bars[i][H]) < y + h && g.y(g.bars[i][L]) > y) return false;
    return true;
  }
  function free(g, x, y, w, h) { return x >= 2 && x + w <= g.right - 2 && y >= 2 && y + h <= g.bot + 4 && !g.boxes.some(function (b) { return x < b[0] + b[2] && x + w > b[0] && y < b[1] + b[3] && y + h > b[1]; }); }
  function say(g, i, price, text, above, must) {    // 손글씨. 봉이나 다른 글씨와 겹치면 자리를 옮겨 보고, 그래도 겹치면 적지 않는다(must 는 꼭 적는다)
    var fs = g.small ? 19 : 25, w = text.length * fs * .56 + 6, h = fs, x0 = g.x(i), y0 = g.y(price), best = null;
    (must ? [true, false] : [true]).some(function (strict) { return [[0, 16], [-.5, 14], [.5, 14], [0, 36], [-.5, 34], [.5, 34], [-.5, 56], [.5, 56], [0, 62], [-.5, 82], [.5, 82], [0, 110], [-.5, 130]].some(function (o) {
      return [above, !above].some(function (up) {
        var x = Math.max(4, Math.min(g.right - w - 4, x0 - w / 2 + o[0] * w)), y = up ? y0 - o[1] - h : y0 + o[1];
        if (free(g, x, y, w, h) && (!strict || clear(g, x, y, w, h))) { best = [x, y, up]; return true; } return false;
      });
    }); });
    if (!best) { if (!must) return; best = [Math.max(4, Math.min(g.right - w - 4, x0 - w / 2)), Math.max(4, y0 - 40), true]; }
    g.boxes.push([best[0], best[1], w, h]);
    var tx = Math.max(best[0] + 6, Math.min(best[0] + w - 6, x0)), ty = best[2] ? best[1] + h + 1 : best[1] - 1, ey = best[2] ? y0 - 7 : y0 + 7;
    if (Math.abs(ey - ty) > 12) g.s.push('<path class="pen thin" d="M' + tx.toFixed(1) + " " + ty.toFixed(1) + "Q" + (tx + 5).toFixed(1) + " " + ((ty + ey) / 2).toFixed(1) + " " + x0.toFixed(1) + " " + ey.toFixed(1) + '"/>');
    g.s.push('<text class="hand" font-size="' + fs + '" x="' + (best[0] + 3).toFixed(1) + '" y="' + (best[1] + h - 5).toFixed(1) + '">' + text + "</text>");
  }
  function ring(g, i, price, r) {                    // 색연필로 친 동그라미. 끝이 살짝 어긋난다
    var x = g.x(i), y = g.y(price); r = r || 9; var a = r * 1.15, b = r * .95;
    g.boxes.push([x - a, y - b, a * 2, b * 2]);
    return '<path class="pen" d="M' + (x - a * .2) + " " + (y - b) + "C" + (x + a) + " " + (y - b * 1.1) + " " + (x + a * 1.2) + " " + (y + b * .9) + " " + x + " " + (y + b) + "C" + (x - a * 1.3) + " " + (y + b) + " " + (x - a * 1.15) + " " + (y - b * .9) + " " + (x + a * .35) + " " + (y - b * 1.12) + '"/>';
  }

  /* ---- 거장들의 방법. 돌려주는 문장은 옆 여백에 '지금 이 차트에서는'으로 적힌다 ---- */
  var DRAW = {
    livermore: function (g, b) {
      var piv = swings(b, 8), last = b[b.length - 1][C], hits = [], ref = null;
      piv.forEach(function (p) {
        if (!p.hi || p.open) return;
        for (var i = p.at; i < b.length; i++) if (b[i][C] > p.p) { hits.push({ p: p, i: i }); break; }
        ref = p;
      });
      hits = hits.filter(function (h) { return h.i >= g.from; });
      hits.forEach(function (h) { g.s.push('<path class="pen dash" d="M' + g.x(Math.max(h.p.i, g.from)) + " " + g.y(h.p.p) + "H" + g.x(h.i) + '"/>' + ring(g, h.i, b[h.i][C])); });
      if (ref && ref.i >= g.from && last < ref.p) { g.s.push('<path class="pen dash" d="M' + g.x(ref.i) + " " + g.y(ref.p) + "H" + g.right + '"/>'); say(g, ref.i + Math.round((b.length - ref.i) * .45), ref.p, "여기를 넘는지 본다", true, true); }
      hits.slice().reverse().forEach(function (h, k) { if (!k || hits[hits.length - k].i - h.i > 5) say(g, h.i, b[h.i][C], k ? "넘음" : "막힌 자리를 넘은 날", true); });
      if (!ref) return "";
      return last > ref.p ? "마지막으로 막혔던 " + comma(ref.p) + "달러를 이미 넘어 있습니다." : "마지막으로 막힌 자리는 " + comma(ref.p) + "달러, 지금 가격보다 " + ((ref.p - last) / last * 100).toFixed(1) + "% 위에 있습니다. 아직 그 아래입니다.";
    },
    turtle: function (g, b) {
      var up = edge(b, 20, H, true), dn = edge(b, 10, L, false), n = b.length - 1, inn = false, days = [];
      g.s.push(line(g, up, "pen"), line(g, dn, "pen blue"));
      for (var i = 20; i <= n; i++) { if (!inn && b[i][H] > up[i]) { inn = true; if (i >= g.from) days.push({ i: i, in: true }); } else if (inn && b[i][L] < dn[i]) { inn = false; if (i >= g.from) days.push({ i: i }); } }
      days.forEach(function (d) { g.s.push(ring(g, d.i, d.in ? up[d.i] : dn[d.i], 8)); });
      days.slice().reverse().forEach(function (d) { say(g, d.i, d.in ? up[d.i] : dn[d.i], d.in ? "20일 최고가 넘음" : "10일 최저가 깨짐", !!d.in); });
      return "20일 최고가는 " + comma(up[n]) + "달러, 10일 최저가는 " + comma(dn[n]) + "달러입니다. 터틀은 이 두 선만 보고 들어가고 나왔습니다.";
    },
    dow: function (g, b) {
      var piv = swings(b, 8), ph = null, pl = null, tail = [];
      piv.forEach(function (p) { var q = p.hi ? ph : pl; p.word = q === null ? "" : p.hi ? (p.p > q ? "높은 고점" : "낮은 고점") : (p.p > q ? "높은 저점" : "낮은 저점"); if (p.hi) ph = p.p; else pl = p.p; });
      var see = piv.filter(function (p) { return p.i >= g.from; });
      [true, false].forEach(function (hi) { var s = see.filter(function (p) { return p.hi === hi; }); if (s.length > 1) g.s.push('<polyline class="pen' + (hi ? "" : " blue") + '" points="' + s.map(function (p) { return g.x(p.i) + "," + g.y(p.p); }).join(" ") + '"/>'); });
      see.slice().reverse().forEach(function (p) { if (p.word && !p.open) say(g, p.i, p.p, p.word, p.hi); });
      tail = piv.filter(function (p) { return !p.open; }).slice(-2).map(function (p) { return p.word; }).filter(Boolean);
      if (tail.length < 2) return "";
      var down = tail.every(function (w) { return w.indexOf("낮은") === 0; }), rise = tail.every(function (w) { return w.indexOf("높은") === 0; });
      return "8% 넘게 되돌린 자리만 이었습니다. 마지막 두 자리는 " + tail.join(", ") + "입니다. " + (down ? "다우 이론으로는 아직 내림 추세입니다." : rise ? "다우 이론으로는 오름 추세입니다." : "고점과 저점이 엇갈려 추세를 말하기 이릅니다.");
    },
    elliott: function (g, b) {
      var piv = swings(b, 8), see = piv.filter(function (p) { return p.i >= g.from; });
      g.s.push('<polyline class="pen" points="' + see.map(function (p) { return g.x(p.i) + "," + g.y(p.p); }).join(" ") + '"/>');
      see.forEach(function (p) { g.s.push('<circle class="dot" cx="' + g.x(p.i) + '" cy="' + g.y(p.p) + '" r="3.4"/>'); g.boxes.push([g.x(p.i) - 6, g.y(p.p) - 6, 12, 12]); });
      for (var k = see.length - 1; k > 0; k--) say(g, see[k].i, see[k].p, pct(see[k - 1].p, see[k].p), see[k].hi);
      var leg = piv.slice(-3); if (leg.length < 3) return "";
      var back = Math.abs(leg[2].p - leg[1].p) / Math.abs(leg[1].p - leg[0].p) * 100;
      return "지금 걸음은 바로 앞 걸음의 " + back.toFixed(0) + "%만큼 왔습니다. 몇 번째 파동인지는 보는 사람마다 달라서 번호는 적지 않았습니다.";
    },
    bollinger: function (g, b) {
      var bb = bands(b.map(function (x) { return x[C]; }), 20, 2), n = b.length - 1, q = -1, lows = [], i;
      var u = bb.map(function (x) { return x && x.u; }), l = bb.map(function (x) { return x && x.l; });
      var area = ""; for (i = g.from; i <= n; i++) if (u[i]) area += (area ? "L" : "M") + g.x(i).toFixed(1) + " " + g.y(u[i]).toFixed(1); for (i = n; i >= g.from; i--) if (l[i]) area += "L" + g.x(i).toFixed(1) + " " + Math.min(g.bot + 6, g.y(l[i])).toFixed(1);
      g.s.unshift('<path class="wash" d="' + area + 'Z"/>');
      g.s.push(line(g, u, "pen"), line(g, l, "pen"), line(g, bb.map(function (x) { return x && x.m; }), "pen thin dash"));
      for (i = g.from; i <= n; i++) { if (q < 0 || bb[i].w < bb[q].w) q = i; if (b[i][C] < l[i]) lows.push(i); }
      lows.forEach(function (d) { g.s.push(ring(g, d, b[d][C], 8)); });
      say(g, q, u[q], "가장 조용했던 때", true, true);
      if (lows.length) say(g, lows[lows.length - 1], b[lows[lows.length - 1]][C], "아래 띠 밖에서 끝남", false);
      var pos = (b[n][C] - l[n]) / (u[n] - l[n]) * 100;
      return "띠 폭은 가격의 " + (bb[n].w * 100).toFixed(1) + "%입니다. 가장 조용했던 " + day(b[q][0]) + "에는 " + (bb[q].w * 100).toFixed(1) + "%였습니다. 지금 가격은 띠 바닥에서 " + pos.toFixed(0) + "% 높이에 있습니다.";
    }
  };

  function paint(el, g) { el.innerHTML = '<svg viewBox="0 0 ' + g.W + " " + g.H + '" width="' + g.W + '" height="' + g.H + '" aria-hidden="true">' + g.s.join("") + "</svg>"; }

  function hero(bars) {
    var el = $("#sheet"); if (!el) return;
    var cur = "livermore";
    function draw(id, fresh) {
      cur = id;
      var n = el.clientWidth < 620 ? 75 : 170, g = board(el, bars, Math.max(40, bars.length - n), { vol: true });
      var now = DRAW[id](g, bars);
      paint(el, g);
      el.classList.toggle("fresh", !!fresh);
      $$(".pick button").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.id === id)); });
      $$(".margin article").forEach(function (a) { a.hidden = a.dataset.id !== id; });
      var out = $('.margin article[data-id="' + id + '"] .now'); if (out) out.textContent = now;
    }
    $$(".pick button").forEach(function (b) { b.addEventListener("click", function () { draw(b.dataset.id, true); }); });
    draw(cur, true);
    return function () { draw(cur, false); };
  }

  function mine(bars) {
    var el = $("#year"), f = $("#rule"); if (!el || !f) return;
    var c = bars.map(function (b) { return b[C]; }), r = rsi(c, 14), bb = bands(c, 20, 2), vol = bars.map(function (b, i) { if (i < 14) return null; var s = 0; for (var k = i - 14; k < i; k++) s += bars[k][V]; return b[V] / (s / 14); });
    var from = Math.max(60, bars.length - 365), n = bars.length;
    function draw() {
      var a = +f.rsi.value, v = +f.vol.value, low = f.band.checked;
      $("#o-rsi").textContent = a; $("#o-vol").textContent = v.toFixed(1);
      var hit = [], done = 0, up = 0;
      for (var i = from; i < n; i++) if (r[i] <= a && vol[i] >= v && (!low || c[i] <= bb[i].l)) { hit.push(i); if (i + 7 < n) { done++; if (c[i + 7] > c[i]) up++; } }
      var g = board(el, bars, from, { line: true, top: 18 });
      hit.forEach(function (d) { g.s.push(ring(g, d, bars[d][C], g.small ? 6 : 8)); });
      paint(el, g);
      $("#found").innerHTML = hit.length ? "지난 " + (n - from) + "일 가운데 <b>" + hit.length + "일</b>이 걸렸습니다." : "지난 " + (n - from) + "일 동안 <b>한 번도 없었습니다.</b>";
      $("#after").textContent = done ? "그 가운데 일주일이 지난 " + done + "일을 세어 보니, 일주일 뒤 가격이 더 높았던 날은 " + up + "일, 그렇지 않은 날은 " + (done - up) + "일입니다." + (done < 30 ? " 몇 번 안 되는 기록이라 이것만 믿기는 어렵습니다." : "") : "기준을 조금 풀어 보세요.";
    }
    f.addEventListener("input", draw); f.addEventListener("submit", function (ev) { ev.preventDefault(); });
    draw(); return draw;
  }

  /* 기법 이야기: 책처럼 한 편씩 펼친다. 스크립트가 없으면 열두 편이 모두 보인다 */
  function book() {
    var all = $$(".leaf"); if (all.length < 2) return;       // 한 편만 담은 화면(/learn/이름)은 그대로 둔다
    document.documentElement.classList.add("paged");
    function open(jump) {
      var id = location.hash.slice(1), k = 0;
      all.forEach(function (a, i) { if (a.id === id) k = i; });
      all.forEach(function (a, i) { a.hidden = i !== k; });
      $$(".index a").forEach(function (a, i) { if (i === k) { a.setAttribute("aria-current", "page"); if (a.parentNode.scrollWidth > a.parentNode.clientWidth) a.parentNode.scrollLeft = a.offsetLeft - 20; } else a.removeAttribute("aria-current"); });
      if (jump) window.scrollTo(0, 0);
    }
    window.addEventListener("hashchange", function () { open(true); });
    open(false); if (location.hash) setTimeout(function () { window.scrollTo(0, 0); }, 0);
  }

  /* 댓글과 신고. 목록은 서버가 그린 것을 그대로 갈아 끼운다 */
  function talk() {
    function post(path, data) {
      return fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data || {}) }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (r.status === 401) throw new Error("로그인한 뒤에 할 수 있습니다.");
          if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "처리하지 못했습니다. 잠시 뒤에 다시 해 주세요."); return d; });
      });
    }
    $$(".talk form").forEach(function (f) {
      f.addEventListener("submit", function (ev) {
        ev.preventDefault(); var st = f.querySelector("[role=status]"), b = f.querySelector("button"); b.disabled = true; st.textContent = "";
        post("/api/club/comments", { story: f.dataset.story, text: f.elements.text.value, nick: f.elements.nick ? f.elements.nick.value : "" }).then(function (d) {
          f.parentNode.querySelector(".list").innerHTML = d.html; f.elements.text.value = "";
          $$(".talk input[name=nick]").forEach(function (n) { n.closest("label").remove(); });
        }).catch(function (e) { st.textContent = e.message; }).then(function () { b.disabled = false; });
      });
    });
    document.addEventListener("click", function (ev) {
      var b = ev.target.closest("button[data-del],button[data-report]"); if (!b) return;
      if (b.dataset.del) {
        if (b.dataset.sure !== "1") { b.dataset.sure = "1"; b.textContent = "정말 지울까요?"; return; }
        post("/api/club/comments/" + b.dataset.del + "/delete").then(function (d) { b.closest(".list").innerHTML = d.html; }).catch(function (e) { b.textContent = e.message; });
      } else if (b.dataset.sure !== "1") { b.dataset.sure = "1"; b.textContent = "신고할까요?"; }
      else { b.disabled = true; post("/api/club/report", { kind: b.dataset.kind || "comment", id: +b.dataset.report }).then(function () { b.textContent = "신고했습니다"; }).catch(function (e) { b.textContent = e.message; }); }
    });
  }

  /* 더 잘 이용하기: 예시 바꿔 보기와 내 질문 만들기. 스크립트가 없으면 예시가 모두 보이고 기본 질문이 그대로 남는다 */
  function guide() {
    var tabs = $$("[data-ask]"), f = $("#ask"); if (!f) return;
    function pick(id) { tabs.forEach(function (t) { var on = t.dataset.ask === id; t.setAttribute("aria-pressed", on); $("#ask-" + t.dataset.ask).hidden = !on; }); }
    tabs.forEach(function (t) { t.addEventListener("click", function () { pick(t.dataset.ask); }); });
    pick(tabs[0].dataset.ask);
    var out = $("#ask-out"), copy = $("#ask-copy"), msg = $("#ask-msg");
    function write() {
      var held = f.held.value === "1", side = f.side.value, why = f.why.value.trim();
      var see = $$("#ask input[name=see]").filter(function (x) { return x.checked; }).map(function (x) { return x.value; });
      var s = held ? "지금 " + side + "을 갖고 있어. " : "지금 " + side + "으로 들어갈지 고민 중이야. ";
      if (why) s += "내 생각은 이래. " + why + (/[.?!]$/.test(why) ? " " : ". ") + "이 생각이 맞는지 하나씩 확인해 줘. ";
      if (see.length) s += see.join(", ") + " 따져 보고, ";
      s += held ? "계속 들고 가는 것이 나은지 줄이는 것이 나은지 답해 줘. " : "지금 " + side + "으로 들어가는 것이 유리한지 답해 줘. ";
      out.textContent = s + "어느 가격이 " + (side === "롱" ? "깨지면" : "뚫리면") + " 이 생각이 틀린 것인지도 알려 줘."; msg.textContent = "";
    }
    f.addEventListener("input", write); f.addEventListener("change", write); f.addEventListener("submit", function (ev) { ev.preventDefault(); }); write();
    copy.hidden = false;
    copy.addEventListener("click", function () {
      function pickText() { var r = document.createRange(); r.selectNodeContents(out); var g = getSelection(); g.removeAllRanges(); g.addRange(r); msg.textContent = "글을 골라 두었습니다. 길게 눌러 복사해 주세요."; }
      if (!navigator.clipboard) return pickText();
      navigator.clipboard.writeText(out.textContent).then(function () { msg.textContent = "복사했습니다."; }, pickText);
    });
  }

  /* 차트 퀴즈(/quiz): 문제 날까지의 봉만 그리고, 답하면 뒤의 봉과 기법이 본 자리를 그린다. 점수는 이 기기에서 처음 푼 것만 센다 */
  DRAW.rsi = function (g, b) {
    var r = rsi(b.map(function (x) { return x[C]; }), 14), i = g.mark;
    g.s.push(ring(g, i, b[i][C])); say(g, i, b[i][C], "RSI " + r[i].toFixed(0), false, true);
  };
  function quiz() {
    var raw = $("#quiz"); if (!raw) return;
    var Q = JSON.parse(raw.textContent), el = $("#qsheet"), ask = $("#qask"), ans = $("#qans"), end = $("#qend"), n = Q.items.length, at = 0, got = [], told = false;
    var calm = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
    function draw(fresh) {
      var q = Q.items[at], last = q.bars.length - 1 - Q.horizon, bars = told ? q.bars : q.bars.slice(0, last + 1), from = el.clientWidth < 620 ? last - 44 : Q.warm;
      var g = board(el, bars, from, { vol: true, plain: true, months: told });
      g.mark = last;
      if (told) { var X = g.x(last) + g.step / 2; g.s.push('<path class="cut" d="M' + X + " " + (g.top - 18) + "V" + (g.H - 26) + '"/>'); DRAW[q.id](g, bars); }
      paint(el, g); el.classList.toggle("fresh", !!fresh);
      if (fresh && told && !calm) [".wick", ".up,.dn", ".vol"].forEach(function (s) { $$(s, el).slice(-Q.horizon).forEach(function (b, k) { b.style.animation = "ink .01s " + (k * .12) + "s both"; }); });
      el.setAttribute("aria-label", told ? q.coin + " 일봉과 " + Q.names[q.id] + "이 본 자리" : (at + 1) + "번 문제. 이름을 가린 코인의 일봉 차트");
    }
    function marks() { $("#qmarks").innerHTML = Q.items.map(function (_, i) { return '<li class="' + (i < got.length ? (got[i] ? "o" : "x") : i === at ? "now" : "") + '"><span>' + (i < got.length ? (got[i] ? "맞음" : "틀림") : i + 1) + "</span></li>"; }).join(""); }
    function show() { told = false; ask.hidden = false; ans.hidden = true; marks(); draw(true); }
    function answer(up) {
      if (told) return;
      var q = Q.items[at], right = (q.move > 0) === up, d = new Date(q.day), s = Q.stats[q.id];
      told = true; got.push(right); ask.hidden = true; ans.hidden = false; marks(); draw(true);
      $("#qv").textContent = right ? "맞았습니다" : "틀렸습니다"; ans.className = right ? "right" : "wrong";
      $("#qwhat").textContent = q.name + ", " + d.getUTCFullYear() + "년 " + day(q.day) + ". 일주일 뒤 " + Math.abs(q.move).toFixed(1) + "% " + (q.move > 0 ? "올랐습니다." : "내렸습니다.");
      $("#qname").textContent = Q.names[q.id]; $("#qrule").textContent = Q.rules[q.id];
      $("#qstat").textContent = "지난 3년 동안 코인 " + Q.coins + "개에서 같은 신호가 " + s.n + "번 나왔고, 일주일 뒤 오른 것은 " + s.up + "번(" + Math.round(s.up / s.n * 100) + "%)입니다.";
      var nx = $("#qnext"); nx.textContent = at + 1 < n ? "다음 문제" : "내 점수 보기"; nx.focus({ preventScroll: true });
    }
    function finish() {
      var score = got.filter(Boolean).length, seen = {}, miss = [];
      $("#qplay").hidden = true; end.hidden = false; window.scrollTo(0, 0);
      $("#qscore").textContent = score;
      Q.items.forEach(function (q, i) { if (!got[i] && !seen[q.id]) { seen[q.id] = 1; miss.push('<a href="/learn/' + q.id + '">' + Q.names[q.id] + "</a>"); } });
      $("#qmiss").innerHTML = miss.length ? "틀린 문제에 나온 방법: " + miss.join(", ") : "열 문제를 모두 맞혔습니다.";
      var first = true; try { first = !localStorage.getItem("ci.quiz"); localStorage.setItem("ci.quiz", String(score)); } catch (x) { first = false; }
      fetch("/api/quiz", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ score: score, count: first }) }).then(function (r) { return r.ok ? r.json() : {}; }).then(function (d) {
        if (d.below_pct !== undefined && d.below_pct !== null) { $("#qrank").textContent = "지금까지 푼 " + comma(d.n) + "번 가운데 " + d.below_pct + "%가 이보다 낮은 점수였습니다."; $("#qrank").hidden = false; }
      }).catch(function () {});
      $("#qshare").onclick = function () {
        var text = "코인 차트 퀴즈 10문제 가운데 " + score + "문제를 맞혔습니다. 일주일 뒤 올랐을까요, 내렸을까요?", url = Q.url, msg = $("#qmsg");
        if (navigator.share) { navigator.share({ title: "코인투자 차트 퀴즈", text: text, url: url }).catch(function () {}); return; }
        if (!navigator.clipboard) { msg.textContent = url; return; }
        navigator.clipboard.writeText(text + " " + url).then(function () { msg.textContent = "점수와 주소를 복사했습니다."; }, function () { msg.textContent = url; });
      };
    }
    $("#qup").addEventListener("click", function () { answer(true); }); $("#qdn").addEventListener("click", function () { answer(false); });
    $("#qnext").addEventListener("click", function () { at++; if (at < n) { show(); window.scrollTo(0, 0); } else finish(); });
    $("#qagain").addEventListener("click", function () { at = 0; got = []; end.hidden = true; $("#qplay").hidden = false; show(); window.scrollTo(0, 0); });
    $("#qplay").hidden = false; show();
    var w = el.clientWidth, h = el.clientHeight, t;
    if (window.ResizeObserver) new ResizeObserver(function () { if (!el.clientWidth || (el.clientWidth === w && Math.abs(el.clientHeight - h) < 2)) return; w = el.clientWidth; h = el.clientHeight; clearTimeout(t); t = setTimeout(function () { draw(false); }, 80); }).observe(el);
  }

  book(); talk(); guide(); quiz();
  var raw = $("#bars"); if (!raw) return;
  var bars = JSON.parse(raw.textContent), again = [["#sheet", hero(bars)], ["#year", mine(bars)]];
  if (window.ResizeObserver) again.forEach(function (a) {      // 글꼴이 늦게 오거나 창 크기가 바뀌면 자리에 맞춰 다시 그린다
    var el = $(a[0]), w = el && el.clientWidth, h = el && el.clientHeight, t; if (!el || !a[1]) return;
    new ResizeObserver(function () { if (el.clientWidth === w && Math.abs(el.clientHeight - h) < 2) return; w = el.clientWidth; h = el.clientHeight; clearTimeout(t); t = setTimeout(a[1], 80); }).observe(el);
  });
})();
