// 캔들 차트 (TradingView Lightweight Charts v5, vendor/ 에 포함. Apache-2.0 — attributionLogo 로 출처 표시).
// 서버(/api/klines)가 준 확정봉·진행 중 봉·지표를 그리기만 한다. 값이 없는 구간은 비워 둔다.
import { fmtPrice, fmtUsd, sign } from "./util.js";

const LC = window.LightweightCharts;
const C = { up: "#2fbf71", down: "#ef5b5b", grid: "#1a2029", text: "#8693a3", line: "#26303c",
  ma_f: "#e6b450", ma_s: "#5aa9ff", ma_l: "#c77dff", bb: "#6b7a8c", rsi: "#c77dff", macd: "#5aa9ff", sig: "#ff8a3d",
  oi: "#e6b450", hot: "#ff8a3d", entry: "#5aa9ff" };
const KST = (opts) => new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", hour12: false, ...opts });
const F_DATE = KST({ month: "2-digit", day: "2-digit" }), F_TIME = KST({ hour: "2-digit", minute: "2-digit" });
const F_FULL = KST({ month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }), F_YEAR = KST({ year: "numeric" });
const sec = (ms) => Math.floor(ms / 1000);
const MAIN_STRETCH = 5;      // 캔들 창 높이 = 보조 창 하나의 5배

export const OVERLAYS = [["ma_f", "이평"], ["ma_s", "이평"], ["ma_l", "이평"], ["bb", "볼린저"]];
const VOL_STRETCH = 1.6;
const NARROW = window.matchMedia("(max-width: 900px)");
export const PANES = [["vol", "거래대금"], ["rsi", "RSI"], ["macd", "MACD"], ["oi", "미결제약정"], ["funding", "펀딩비"]];

export class SymbolChart {
  constructor(el, legendEl) { this.el = el; this.legendEl = legendEl; this.chart = null; }

  destroy() { if (this.chart) { this.chart.remove(); this.chart = null; } this.series = {}; }

  /** d = /api/klines 응답, show = {ma_f:true, bb:true, vol:true, ...} */
  render(d, show) {
    this.destroy();
    this.d = d; this.show = show; this.iv = d.interval_ms;
    const daily = d.interval_ms >= 86_400_000;
    const chart = this.chart = LC.createChart(this.el, {
      autoSize: true,
      // 휴대폰: 차트 위에서 위아래로 밀면 페이지가 움직인다(아래쪽 거래대금·지표 패널과 옆 정보까지 내려 볼 수 있게). 좌우로 밀면 차트가 움직인다.
      handleScroll: { vertTouchDrag: !NARROW.matches },
      layout: { background: { color: "#0e1116" }, textColor: C.text, attributionLogo: true,
        panes: { separatorColor: C.line, separatorHoverColor: "#33404f", enableResize: true } },
      grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
      crosshair: { mode: LC.CrosshairMode.Normal },
      rightPriceScale: { borderColor: C.line },
      timeScale: { borderColor: C.line, timeVisible: !daily, secondsVisible: false, rightOffset: 6,
        tickMarkFormatter: (t, type) => { const dt = new Date(t * 1000);
          return type === 0 ? F_YEAR.format(dt) : type <= 2 ? F_DATE.format(dt) : F_TIME.format(dt); } },
      localization: { timeFormatter: (t) => (daily ? F_DATE : F_FULL).format(new Date(t * 1000)) },
    });
    const rows = d.bars.concat(d.live ? [d.live] : []);
    this.times = rows.map((r) => r[0]);
    this.byTime = new Map(rows.map((r, i) => [sec(r[0]), i]));
    this.last = rows.length ? rows[rows.length - 1].slice() : null;
    this.liveTime = d.live ? d.live[0] : null;
    const s = this.series = {};
    s.candle = chart.addSeries(LC.CandlestickSeries, { upColor: C.up, downColor: C.down, borderVisible: false,
      wickUpColor: C.up, wickDownColor: C.down, priceFormat: { type: "custom", formatter: fmtPrice, minMove: 1e-9 } });
    s.candle.setData(rows.map(candle));
    const line = (key, color, pane = 0, extra = {}) => {
      const x = chart.addSeries(LC.LineSeries, { color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false, ...extra }, pane);
      x.setData(this.times.map((t, i) => point(t, d.ind[key]?.[i])));
      s[key] = x; return x;
    };
    for (const k of ["ma_f", "ma_s", "ma_l"]) if (show[k]) line(k, C[k]);
    if (show.bb) { line("bb_up", C.bb); line("bb_mid", C.bb, 0, { lineStyle: LC.LineStyle.Dotted }); line("bb_lo", C.bb); }

    let pane = 0;
    this.paneOf = {};
    if (show.vol) { pane++; this.paneOf.vol = pane;
      s.vol = chart.addSeries(LC.HistogramSeries, { priceFormat: { type: "custom", formatter: fmtUsd, minMove: 1e-9 },
        priceLineVisible: false, lastValueVisible: false }, pane);
      s.vol.setData(rows.map(volume)); }
    if (show.rsi) { pane++; this.paneOf.rsi = pane;
      const x = line("rsi", C.rsi, pane, { lastValueVisible: true, priceFormat: { type: "price", precision: 1, minMove: 0.1 } });
      for (const lv of [d.ind_params.rsi_high, d.ind_params.rsi_low])
        x.createPriceLine({ price: lv, color: C.bb, lineWidth: 1, lineStyle: LC.LineStyle.Dashed, axisLabelVisible: false }); }
    if (show.macd) { pane++; this.paneOf.macd = pane;
      const pf = { priceFormat: { type: "custom", formatter: fmtPrice, minMove: 1e-9 } };
      s.macd_hist = chart.addSeries(LC.HistogramSeries, { priceLineVisible: false, lastValueVisible: false, ...pf }, pane);
      s.macd_hist.setData(this.times.map((t, i) => hist(t, d.ind.macd_hist?.[i])));
      line("macd", C.macd, pane, pf); line("macd_sig", C.sig, pane, pf); }
    if (show.oi) { pane++; this.paneOf.oi = pane;
      s.oi = chart.addSeries(LC.LineSeries, { color: C.oi, lineWidth: 1, priceLineVisible: false,
        priceFormat: { type: "custom", formatter: fmtUsd, minMove: 1e-9 } }, pane);
      s.oi.setData(d.oi.map(([t, v]) => ({ time: sec(t), value: v }))); }
    if (show.funding) { pane++; this.paneOf.funding = pane;
      s.funding = chart.addSeries(LC.HistogramSeries, { priceLineVisible: false, lastValueVisible: false,
        priceFormat: { type: "custom", formatter: (v) => v.toFixed(4) + "%", minMove: 1e-9 } }, pane);
      s.funding.setData(d.funding.map(([t, v]) => ({ time: sec(t), value: v * 100, color: v >= 0 ? C.up : C.down }))); }
    const panes = chart.panes();
    panes[0].setStretchFactor(MAIN_STRETCH);
    for (let i = 1; i < panes.length; i++) panes[i].setStretchFactor(i === this.paneOf.vol ? VOL_STRETCH : 1);     // 거래대금 패널은 다른 아래 패널보다 크게
    this.el.parentElement.style.setProperty("--panes", panes.length - 1);     // 휴대폰에서는 패널 수만큼 차트를 길게 잡는다(style.css)
    this.markers = LC.createSeriesMarkers(s.candle, []);
    this.entryLine = null;
    chart.subscribeCrosshairMove((p) => this.legend(p.time != null ? this.byTime.get(p.time) : null));
    this.legend(null);
  }

  /** 최신 봉 갱신: 같은 시각이면 덮어쓰고, 새 봉이면 덧붙인다. tail = 끝부분만 담은 /api/klines 응답 */
  applyTail(tail) {
    if (!this.chart || !this.last) return;
    const rows = tail.bars.concat(tail.live ? [tail.live] : []);
    const off = rows.length - (tail.ind.rsi?.length ?? rows.length);
    rows.forEach((r, j) => {
      if (r[0] < this.last[0]) return;
      const i = j - off, s = this.series, t = r[0];
      if (!this.byTime.has(sec(t))) { this.byTime.set(sec(t), this.times.length); this.times.push(t); this.rowsPush(r); }
      else this.rowsSet(this.byTime.get(sec(t)), r);
      s.candle.update(candle(r));
      if (s.vol) s.vol.update(volume(r));
      for (const k of ["ma_f", "ma_s", "ma_l", "bb_up", "bb_mid", "bb_lo", "rsi", "macd", "macd_sig"])
        if (s[k]) s[k].update(point(t, tail.ind[k]?.[i]));
      if (s.macd_hist) s.macd_hist.update(hist(t, tail.ind.macd_hist?.[i]));
      this.setInd(this.byTime.get(sec(t)), tail.ind, i);
      this.last = r.slice();
    });
    this.liveTime = tail.live ? tail.live[0] : null;
    this.legend(this.hover ?? null);
  }

  rowsPush(r) { (this.d.live ? (this.d.bars.push(this.d.live), this.d.live = r) : this.d.bars.push(r)); }
  rowsSet(i, r) { if (i < this.d.bars.length) this.d.bars[i] = r; else this.d.live = r; }
  setInd(i, ind, j) { for (const k in ind) { (this.d.ind[k] ||= [])[i] = ind[k][j]; } }
  row(i) { return i < this.d.bars.length ? this.d.bars[i] : this.d.live; }

  /** 초 단위 실시간 가격으로 진행 중 봉의 종가·고가·저가만 움직인다(지표·거래대금은 다음 갱신 때 서버 값으로). */
  setPrice(px) {
    if (!this.chart || this.liveTime == null || !this.last || this.last[0] !== this.liveTime || px == null) return;
    const r = this.last; r[4] = px; r[2] = Math.max(r[2], px); r[3] = Math.min(r[3], px);
    this.series.candle.update(candle(r));
    if (this.hover == null) this.legend(null);
  }

  /** 신호가 난 봉에 표시. 봉 하나에 여러 건이면 건수만 적는다. */
  setEvents(events) {
    if (!this.chart) return;
    const per = new Map();
    for (const e of events) { const t = sec(Math.floor(e.ts / this.iv) * this.iv); if (this.byTime.has(t)) per.set(t, (per.get(t) || 0) + 1); }
    this.markers.setMarkers([...per.entries()].sort((a, b) => a[0] - b[0]).map(([time, n]) =>
      ({ time, position: "aboveBar", color: C.hot, shape: "circle", text: n > 1 ? `신호 ${n}` : "신호" })));
  }

  setEntry(price) {
    if (!this.chart) return;
    if (this.entryLine) { this.series.candle.removePriceLine(this.entryLine); this.entryLine = null; }
    if (price != null) this.entryLine = this.series.candle.createPriceLine(
      { price, color: C.entry, lineWidth: 1, lineStyle: LC.LineStyle.Dashed, axisLabelVisible: true, title: "매수가" });
  }

  legend(i) {
    this.hover = i;
    const n = this.times.length; if (!n) { this.legendEl.textContent = ""; return; }
    const k = i ?? n - 1, r = this.row(k); if (!r) return;
    const prev = k > 0 ? this.row(k - 1) : null;
    const chg = prev ? (r[4] / prev[4] - 1) * 100 : null, cls = r[4] >= r[1] ? "up" : "down";
    const v = (key) => this.d.ind[key]?.[k], p = this.d.ind_params, sh = this.show;
    let h = `<span class="${cls}">시 <b>${fmtPrice(r[1])}</b> 고 <b>${fmtPrice(r[2])}</b> 저 <b>${fmtPrice(r[3])}</b> 종 <b>${fmtPrice(r[4])}</b>` +
      (chg != null ? ` (${sign(chg)}%)` : "") + `</span> 거래대금 <b>$${fmtUsd(r[5])}</b>` +
      (k === n - 1 && this.liveTime === r[0] ? " · 진행 중" : "") + "<br>";
    const ma = [["ma_f", p.ma_f], ["ma_s", p.ma_s], ["ma_l", p.ma_l]].filter(([key]) => sh[key])
      .map(([key, len]) => `<span style="color:${C[key]}">이평${len} ${v(key) != null ? fmtPrice(v(key)) : "없음"}</span>`);
    if (sh.bb) ma.push(`볼린저(${p.bb_len}, ${p.bb_k}) ${v("bb_up") != null ? fmtPrice(v("bb_lo")) + " ~ " + fmtPrice(v("bb_up")) : "없음"}`);
    if (sh.rsi) ma.push(`<span style="color:${C.rsi}">RSI${p.rsi_len} ${v("rsi") != null ? v("rsi").toFixed(1) : "없음"}</span>`);
    this.legendEl.innerHTML = h + ma.join(" · ");
  }
}

function candle(r) { return { time: sec(r[0]), open: r[1], high: r[2], low: r[3], close: r[4] }; }
function volume(r) { return { time: sec(r[0]), value: r[5], color: r[4] >= r[1] ? "#2fbf7188" : "#ef5b5b88" }; }
function point(t, v) { return v == null ? { time: sec(t) } : { time: sec(t), value: v }; }
function hist(t, v) { return v == null ? { time: sec(t) } : { time: sec(t), value: v, color: v >= 0 ? "#2fbf7199" : "#ef5b5b99" }; }
