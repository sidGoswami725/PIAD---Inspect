// Hand-written SVG charts (no library). Specs: columns <= 24 px with a 4 px rounded data end and a square baseline,
// 2 px surface gap between stacked segments, solid hairline gridlines, legend for every multi-series chart, hover and
// keyboard tooltips, and a table view (tooltips never gate a value). Colours: validated outcome tokens (CSS).
import { OUTCOME_LABEL, OUTCOMES, el } from "./ui.js";

const NS = "http://www.w3.org/2000/svg";
const svg = (tag, attrs) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v); return e; };

// Clean y-axis: a step of 1, 2 or 5 x 10^k giving at most 5 intervals; the axis ends on a whole step.
function niceAxis(v) {
  if (v <= 5) { const m = Math.max(1, Math.ceil(v)); return { max: m, step: 1 }; }
  const raw = v / 5, p = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 5, 10].map((m) => m * p).find((x) => x >= raw);
  return { max: Math.ceil(v / step) * step, step };
}

function topRounded(x, y, w, h, r) {
  r = Math.min(r, h, w / 2);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

export function legend(keys = OUTCOMES) {
  return el("div", { class: "legend" }, ...keys.map((k) => el("span", null, el("span", { class: `swatch ${k}` }), OUTCOME_LABEL[k])));
}

// buckets: [{ label, title, ACCEPT, REVIEW, REJECT, SYSTEM_FAILURE }]
export function stackedColumns(buckets, { height = 200, id } = {}) {
  const wrap = el("div", { class: "chart", id });
  const tip = el("div", { class: "tooltip hidden", role: "status" });
  wrap.appendChild(tip);
  const draw = () => {
    const W = Math.max(280, wrap.clientWidth || 600);
    const m = { l: 36, r: 8, t: 8, b: 26 }, pw = W - m.l - m.r, ph = height;
    const totals = buckets.map((b) => OUTCOMES.reduce((a, k) => a + (b[k] || 0), 0));
    const ax = niceAxis(Math.max(1, ...totals)), ymax = ax.max;
    const s = svg("svg", { viewBox: `0 0 ${W} ${ph + m.t + m.b}`, height: ph + m.t + m.b, role: "img",
      "aria-label": "Inspections per time bucket by outcome" });
    const y = (v) => m.t + ph - (v / ymax) * ph;
    for (let v = 0; v <= ymax + 1e-9; v += ax.step) {
      const yy = Math.round(y(v)) + 0.5;
      s.appendChild(svg("line", { x1: m.l, x2: W - m.r, y1: yy, y2: yy, class: v === 0 ? "axis" : "gridline" }));
      const t = svg("text", { x: m.l - 6, y: yy + 3.5, "text-anchor": "end" }); t.textContent = Math.round(v).toLocaleString("en-US"); s.appendChild(t);
    }
    const n = buckets.length, band = pw / Math.max(n, 1), bw = Math.max(2, Math.min(24, band * 0.72));
    const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(pw / 70))));
    buckets.forEach((b, i) => {
      const x = m.l + band * i + (band - bw) / 2;
      const segs = OUTCOMES.filter((k) => (b[k] || 0) > 0);
      let base = 0;
      segs.forEach((k, j) => {
        const y0 = y(base), y1 = y(base + b[k]);
        let h = y0 - y1;
        const top = j === segs.length - 1;
        if (!top) h = Math.max(1, h - 2);                       // 2 px surface gap above every non-top segment
        const yTop = y0 - h;
        s.appendChild(top ? svg("path", { d: topRounded(x, yTop, bw, h, 4), class: `seg-${k}` })
          : svg("rect", { x, y: yTop, width: bw, height: h, class: `seg-${k}` }));
        base += b[k];
      });
      if (i % every === 0) {
        const t = svg("text", { x: m.l + band * i + band / 2, y: m.t + ph + 17, "text-anchor": "middle" }); t.textContent = b.label; s.appendChild(t);
      }
      const hit = svg("rect", { x: m.l + band * i, y: m.t, width: band, height: ph, class: "hit", tabindex: "0",
        "aria-label": `${b.title}: ` + OUTCOMES.map((k) => `${OUTCOME_LABEL[k]} ${b[k] || 0}`).join(", ") });
      const show = () => {
        tip.replaceChildren(el("div", { class: "tt-h", text: b.title }),
          ...OUTCOMES.map((k) => el("div", { class: "tt-r" }, el("span", null, el("span", { class: `swatch ${k}` }), OUTCOME_LABEL[k]), el("b", { text: b[k] || 0 }))),
          el("div", { class: "tt-r" }, el("span", { text: "total" }), el("b", { text: totals[i] })));
        tip.classList.remove("hidden");
        const left = Math.min(W - 170, Math.max(0, m.l + band * i + band / 2 + 10));
        tip.style.left = `${left}px`; tip.style.top = "4px";
        hit.classList.add("on");
      };
      const hide = () => { tip.classList.add("hidden"); hit.classList.remove("on"); };
      hit.addEventListener("mouseenter", show); hit.addEventListener("focus", show);
      hit.addEventListener("mouseleave", hide); hit.addEventListener("blur", hide);
      s.appendChild(hit);
    });
    const old = wrap.querySelector("svg");
    if (old) old.replaceWith(s); else wrap.insertBefore(s, tip);
  };
  const ro = new ResizeObserver(() => draw());
  ro.observe(wrap);
  requestAnimationFrame(draw);
  wrap.dispose = () => ro.disconnect();
  return wrap;
}

export function tableView(buckets, caption) {
  return el("details", { class: "tableview" }, el("summary", { text: "Table view" }),
    el("div", { class: "table-wrap" }, el("table", { class: "tbl" },
      el("caption", { class: "hidden", text: caption }),
      el("thead", null, el("tr", null, el("th", { text: "Bucket (UTC)" }), ...OUTCOMES.map((k) => el("th", { class: "r", text: OUTCOME_LABEL[k] })), el("th", { class: "r", text: "Total" }))),
      el("tbody", null, ...buckets.filter((b) => OUTCOMES.some((k) => b[k])).map((b) => el("tr", null, el("td", { text: b.title }),
        ...OUTCOMES.map((k) => el("td", { class: "r", text: b[k] || 0 })), el("td", { class: "r", text: OUTCOMES.reduce((a, k) => a + (b[k] || 0), 0) })))))));
}

// Thin segmented bar: one whole split into outcome parts (labels live in the row text / legend).
export function segbar(counts) {
  const total = OUTCOMES.reduce((a, k) => a + (counts[k] || 0), 0);
  const bar = el("div", { class: "segbar", role: "img", "aria-label": OUTCOMES.map((k) => `${OUTCOME_LABEL[k]} ${counts[k] || 0}`).join(", ") });
  for (const k of OUTCOMES) {
    if (!counts[k]) continue;
    const s = el("span", { class: k, title: `${OUTCOME_LABEL[k]}: ${counts[k]} (${((100 * counts[k]) / total).toFixed(1)} %)` });
    s.style.width = `${(100 * counts[k]) / total}%`;
    bar.appendChild(s);
  }
  return bar;
}
