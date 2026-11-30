// The Terminal's "Copy calls" panel: the C1 follower's fast-path calls from /api/meme/copycalls, newest first, live.
// Read-only. It has no swap: it never loads, opens or touches Jupiter's widget, and it never changes the Terminal's selected
// coin. Every string from the server is escaped; links are built only from a validated base58 mint, to three sites.
const COPYCALLS = (() => {
  const MINT = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;
  const esc = s => String(s ?? "").replace(/[&<>"'`]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;"}[c]));
  const validMint = s => typeof s === "string" && MINT.test(s);
  const num = x => typeof x === "number" && isFinite(x);
  const pct = x => !num(x) ? "–" : (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toFixed(1) + "%";
  const tone = x => !num(x) ? "" : x > 0 ? "pos" : x < 0 ? "neg" : "";
  const usd = n => { if (!num(n)) return "–"; if (n >= 1) return "$" + n.toFixed(4); if (n <= 0) return "$0";
    return "$" + n.toFixed(Math.min(20, Math.ceil(-Math.log10(n)) + 3)); };
  const since = (t, now) => { if (!num(t)) return "–"; const s = Math.max(0, Math.round(now - t));
    return s < 60 ? s + " s" : s < 3600 ? Math.floor(s / 60) + " min" : s < 172800 ? (s / 3600).toFixed(1) + " h" : (s / 86400).toFixed(1) + " d"; };
  const LINK = {dexscreener: "https://dexscreener.com/solana/", solscan: "https://solscan.io/token/", rugcheck: "https://rugcheck.xyz/tokens/"};
  const link = (kind, url, label) => typeof url === "string" && url.startsWith(LINK[kind]) && validMint(url.slice(LINK[kind].length))
    ? `<a class="tx-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}<span class="vh">, opens in a new window</span>&nbsp;↗</a>` : "";
  const EVERY = 5000;
  let D = null, TIMER = 0, CH = null, OPEN = null, BUSY = false;

  function paperCell(p) {
    p = p || {};
    if (p.status === "closed") return `<span class="${tone(p.net_pct)}">${pct(p.net_pct)}</span>`;
    if (p.status === "open") return "open";
    if (p.status === "skipped") return `skipped: ${esc(p.why)}`;
    if (p.status === "pending") return "waiting";
    return "–";
  }
  function resultCell(c) {
    if (c.dropped) return `<span class="neg">dropped (${esc(c.dropped)})</span>`;
    if (c.side === "sell") return `${usd(c.buy_px)} → ${usd(c.sell_px)}, <b class="${tone(c.move_pct)}">${pct(c.move_pct)}</b>`;
    if (c.open) return `now ${usd(c.now_px)}, <b class="${tone(c.since_call_pct)}">${pct(c.since_call_pct)}</b> since call`;
    return "sold";
  }
  function rowHtml(c, now) {
    const block = (c.cant_sell || []).length ? `<span class="tag bad" title="${esc(c.cant_sell.join("; "))}">can't sell</span>` : "";
    const l = c.links || {};
    return `<tr class="cc-row${OPEN === c.id ? " sel" : ""}" data-cid="${esc(c.id)}" tabindex="0" aria-label="${esc(c.tag + " " + c.side + " " + c.symbol)}, open chart">` +
      `<td class="num">${since(c.t_push, now)}</td><td>${esc(c.tag)}</td><td class="${c.side === "buy" ? "pos" : "neg"}">${c.side === "buy" ? "BUY" : "SELL"}</td>` +
      `<td><b>${esc(c.symbol)}</b> ${block}</td><td class="num">${usd(c.px_call)}</td><td class="num">${resultCell(c)}</td>` +
      `<td class="num">${paperCell(c.paper)}</td><td>${link("dexscreener", l.dexscreener, "Chart")} ${link("solscan", l.solscan, "Solscan")} ${link("rugcheck", l.rugcheck, "RugCheck")}</td></tr>`;
  }
  function latencyHtml(lat) {
    lat = lat || {};
    return num(lat.median_s) ? `Chain to push: median <b>${lat.median_s.toFixed(1)} s</b> over the last ${lat.n} calls` : "Chain to push: no calls yet";
  }
  function tableHtml(d) {
    if (!d || !(d.calls || []).length) return '<div class="empty"><b>No copy calls yet</b>The C1 follower writes a call here when a followed wallet buys or sells (fast path on).</div>';
    return `<table class="tx-table cc-table"><tr><th>Since call</th><th>Wallet</th><th>Side</th><th>Coin</th><th>Price at call</th><th>Since then</th><th>C1 paper</th><th>Links</th></tr>` +
      d.calls.map(c => rowHtml(c, d.now)).join("") + "</table>";
  }
  function render() {
    const box = document.getElementById("cc-list"); if (!box) return;
    if (D) D.now = Date.now() / 1000;
    box.innerHTML = tableHtml(D);
    document.getElementById("cc-lat").innerHTML = latencyHtml(D && D.latency);
  }
  const visible = () => typeof document !== "undefined" && document.visibilityState === "visible" &&
    !!document.getElementById("v-terminal") && document.getElementById("v-terminal").classList.contains("on");
  async function load() {
    clearTimeout(TIMER);
    if (visible() && !BUSY) {
      BUSY = true;
      try { D = await api("/api/meme/copycalls"); document.getElementById("cc-status").textContent = ""; render(); }
      catch (e) { document.getElementById("cc-status").textContent = e.message; }
      finally { BUSY = false; }
    }
    TIMER = setTimeout(load, EVERY);
  }
  // ---- the call's chart: its own Lightweight Charts instance, never the Terminal's
  function marks(bars, ms) {
    const snap = t => { let s = null; for (const b of bars) { if (b.time <= t) s = b.time; else break; } return s; };
    return (ms || []).map(m => ({m, time: snap(m.time)})).filter(x => x.time != null).map(({m, time}) =>
      m.side === "buy" ? {time, position: "belowBar", color: "#5B9CF6", shape: "arrowUp", text: "B " + usd(m.price)}
        : {time, position: "aboveBar", color: "#FFB340", shape: "arrowDown", text: "S " + usd(m.price)});
  }
  async function openChart(cid) {
    OPEN = cid; render();
    const box = document.getElementById("cc-chart"), msg = document.getElementById("cc-cmsg");
    box.parentElement.hidden = false; msg.hidden = false; msg.textContent = "Loading candles…";
    let d;
    try { d = await api(`/api/meme/copychart?id=${encodeURIComponent(cid)}&ivl=5m`); }
    catch (e) { msg.textContent = e.message; return; }
    if (OPEN !== cid) return;
    document.getElementById("cc-csym").textContent = (d.tag || "") + " " + (d.symbol || "");
    if (!window.LightweightCharts) { msg.textContent = "The chart library did not load."; return; }
    if (!CH) {
      const L = LightweightCharts, chart = L.createChart(box, {autoSize: true, layout: {background: {color: "transparent"}, textColor: "#A3A8B5", fontSize: 11},
        grid: {vertLines: {color: "rgba(255,255,255,.05)"}, horzLines: {color: "rgba(255,255,255,.05)"}}, timeScale: {timeVisible: true},
        handleScroll: {mouseWheel: false, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false}, handleScale: {mouseWheel: false, pinch: true}});
      CH = {chart, cs: chart.addCandlestickSeries({upColor: "#26A69A", downColor: "#EF5350", borderVisible: false, wickUpColor: "#26A69A", wickDownColor: "#EF5350"}), lines: []};
    }
    const bars = (d.bars || []).filter(b => [b.time, b.open, b.high, b.low, b.close].every(Number.isFinite)).sort((a, b) => a.time - b.time)
      .filter((b, i, a) => !i || b.time !== a[i - 1].time);
    const last = bars.length ? bars.at(-1).close : 1, p = last > 0 && last < 1 ? Math.min(12, Math.ceil(-Math.log10(last)) + 3) : 4;
    CH.cs.applyOptions({priceFormat: {type: "price", precision: p, minMove: Math.pow(10, -p)}});
    CH.cs.setData(bars.map(({volume, ...b}) => b));
    CH.cs.setMarkers(marks(bars, d.marks));
    CH.lines.forEach(l => CH.cs.removePriceLine(l));
    CH.lines = (d.marks || []).filter(m => num(m.price)).map(m => CH.cs.createPriceLine({price: m.price, title: (m.side === "buy" ? "Buy call " : "Sell call ") + usd(m.price),
      color: m.side === "buy" ? "#5B9CF6" : "#FFB340", lineWidth: 1, lineStyle: 2, axisLabelVisible: true}));
    msg.hidden = !!bars.length; if (!bars.length) msg.textContent = "No candles for this pool yet.";
    requestAnimationFrame(() => CH.chart.timeScale().fitContent());
  }
  function init() {
    const list = document.getElementById("cc-list"); if (!list) return;
    const pick = e => { const r = e.target.closest("tr[data-cid]"); if (!r || e.target.closest("a")) return; openChart(r.dataset.cid); };
    list.addEventListener("click", pick);
    list.addEventListener("keydown", e => { if (e.key === "Enter") pick(e); });
    document.getElementById("cc-close").addEventListener("click", () => { OPEN = null; document.getElementById("cc-chart").parentElement.hidden = true; render(); });
    document.addEventListener("visibilitychange", () => { if (visible()) load(); });
    load();
  }
  if (typeof document !== "undefined" && typeof window !== "undefined") document.addEventListener("DOMContentLoaded", init);
  return {rowHtml, tableHtml, latencyHtml, resultCell, paperCell, marks, esc, usd, pct, since, load};
})();
if (typeof module !== "undefined") module.exports = COPYCALLS;
