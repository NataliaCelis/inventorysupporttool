"use strict";
const Charts = (() => {
  const ns = "http://www.w3.org/2000/svg";
  // Design tokens: ink for inventory, deep teal for demand, red dashed for the stockout threshold.
  const graphite = "#0F766E",
    teal = "#64748B",
    black = "#0F172A";
  // Stockout risk in orange (area and threshold line): distinct from teal for colour-blind viewers.
  const RISK = "#C2410C";
  const num = (v, digits = 2) => v.toLocaleString("en-US", { maximumFractionDigits: digits });
  // Percentages below 0.1% read "<0.1%" instead of rounding to 0%.
  const pct = (v, digits = 1) => (v >= 0 && v < 0.1 ? "<0.1%" : num(v, digits) + "%");
  const dateText = (s, year = true) =>
    new Date(s + "T12:00:00Z").toLocaleDateString("en-US", {
      month: "short",
      day: "numeric",
      ...(year ? { year: "numeric" } : {}),
      timeZone: "UTC",
    });
  function svgNode(parent, tag, attrs = {}, content) {
    const el = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    if (content !== undefined) el.textContent = content;
    parent.append(el);
    return el;
  }
  // Called with the weeks dragged across on the history chart ({ start, end }), or null to
  // go back to all dates; the page turns them into the Start and End Date.
  let onRange = null;
  // History series hidden by clicking their legend entries.
  const hidden = new Set();
  // The history line highlighted by clicking the line itself (null = none).
  let focused = null;
  let redrawHistory = null;
  function focusLine(key) {
    focused = focused === key ? null : key;
    if (redrawHistory) redrawHistory();
  }
  function toggleSeries(key) {
    if (!hidden.delete(key)) hidden.add(key);
    redrawHistory?.();
    // Redrawing rebuilds the legend, so put keyboard focus back on the same entry.
    document.querySelector('#history-legend [data-series="' + key + '"]')?.focus();
  }
  function legend(id, items, onPick) {
    const parent = document.getElementById(id);
    parent.replaceChildren();
    for (const [label, color, kind = "", key] of items) {
      const entry = document.createElement(onPick ? "button" : "span");
      entry.className = "leg";
      if (onPick) {
        entry.type = "button";
        entry.classList.add("leg-pick");
        entry.dataset.series = key;
        entry.setAttribute("aria-pressed", String(!hidden.has(key)));
        entry.title = hidden.has(key) ? "Click to show this series" : "Click to hide this series";
        entry.onclick = () => onPick(key);
      }
      const marker = document.createElement("i");
      marker.className = "swatch " + kind;
      marker.style.color = color;
      if (onPick && hidden.has(key)) marker.classList.add("hollow");
      else if (kind !== "dashed") marker.style.backgroundColor = color;
      entry.append(marker, label);
      parent.append(entry);
    }
  }
  function empty(host, message) {
    const box = document.createElement("div");
    box.className = "empty";
    box.textContent = message;
    host.replaceChildren(box);
  }
  function frame(host, xmax, ymax, label, axisName) {
    host.replaceChildren();
    const w = Math.max(220, host.clientWidth),
      h = document.documentElement.classList.contains("compact") ? 320 : w < 430 ? 220 : 230;
    const left = 90,
      right = 13,
      top = 16,
      bottom = h - 45;
    const svg = svgNode(host, "svg", {
      viewBox: [0, 0, w, h].join(" "),
      role: "img",
      tabindex: "0",
      "aria-label": label,
    });
    const tip = document.createElement("div");
    tip.className = "chart-tip";
    tip.hidden = true;
    host.append(tip);
    const base = 10 ** Math.floor(Math.log10((ymax || 1) / 3));
    let step = ([1, 2, 2.5, 5, 10].find((v) => v * base >= (ymax || 1) / 3) || 10) * base;
    // Both charts label whole numbers (tons or periods), so the axis never steps by less than one.
    step = Math.max(1, Math.round(step));
    const max = step * Math.ceil((ymax || 1) / step);
    const X = (v) => left + ((w - left - right) * v) / (xmax || 1),
      Y = (v) => bottom - ((bottom - top) * v) / max;
    for (let i = 0; i <= Math.round(max / step); i++) {
      const v = i * step,
        y = Y(v);
      svgNode(svg, "line", { x1: left, y1: y, x2: w - right, y2: y, class: "grid" });
      const t = v.toLocaleString("en-US", { maximumFractionDigits: 0 });
      svgNode(svg, "text", { x: left - 7, y: y + 3, "text-anchor": "end" }, t);
    }
    const axisMidpoint = (top + bottom) / 2;
    svgNode(svg, "text", {
      x: 16, y: axisMidpoint, class: "axis", "text-anchor": "middle",
      transform: "rotate(-90 16 " + axisMidpoint + ")"
    }, axisName);
    return { svg, tip, w, h, left, right, top, bottom, X, Y };
  }
  // Follows the pointer with a dashed line, or, given `bars` ({ rects, span }), highlights the bar
  // under it; span(item) is the bar's [left, right].
  const BAR = "#99CFC8",
    BAR_HOVER = "#d9edf9";
  function hover(f, items, place, contents, bars) {
    if (!items.length) return;
    const line = svgNode(f.svg, "line", {
      x1: 0,
      x2: 0,
      y1: f.top,
      y2: f.bottom,
      stroke: "#5e7381",
      "stroke-dasharray": "3 3",
      visibility: "hidden",
    });
    let cursor = 0;
    const highlight = (i) =>
      bars.rects.forEach((r, j) => r.setAttribute("fill", j === i ? BAR_HOVER : BAR));
    function show(i) {
      cursor = i;
      const x = place(items[i]);
      const [left, right] = bars ? bars.span(items[i]) : [x, x];
      if (bars) highlight(i);
      else {
        line.setAttribute("x1", x);
        line.setAttribute("x2", x);
        line.setAttribute("visibility", "visible");
      }
      const [title, ...lines] = contents(items[i], i);
      f.tip.replaceChildren();
      for (const [j, s] of [title, ...lines].entries()) {
        const el = document.createElement(j ? "span" : "strong");
        // A line is plain text, or { text, color, swatch } when it is color coded.
        if (s.swatch) {
          const marker = document.createElement("i");
          marker.className = "swatch square";
          marker.style.backgroundColor = s.swatch;
          el.append(marker);
        }
        if (s.color) el.style.color = s.color;
        el.append(s.text ?? s);
        f.tip.append(el);
      }
      f.tip.hidden = false;
      f.tip.style.top = "14px";
      f.tip.style.left =
        Math.max(
          0,
          Math.min(f.w - f.tip.offsetWidth, x < f.w / 2 ? right + 10 : left - f.tip.offsetWidth - 8),
        ) + "px";
    }
    function hide() {
      if (bars) highlight(-1);
      line.setAttribute("visibility", "hidden");
      f.tip.hidden = true;
    }
    f.svg.addEventListener("pointermove", (e) => {
      const box = f.svg.getBoundingClientRect(),
        x = ((e.clientX - box.left) / box.width) * f.w;
      if (bars) {
        const i = items.findIndex((item) => x >= bars.span(item)[0] && x <= bars.span(item)[1]);
        return i < 0 ? hide() : show(i);
      }
      let nearest = 0;
      for (let i = 1; i < items.length; i++) {
        if (Math.abs(place(items[i]) - x) < Math.abs(place(items[nearest]) - x)) nearest = i;
      }
      show(nearest);
    });
    f.svg.addEventListener("pointerleave", hide);
    f.svg.addEventListener("blur", hide);
    f.svg.addEventListener("focus", () => show(cursor));
    f.svg.addEventListener("keydown", (e) => {
      if (e.key === "Escape") hide();
      if (["ArrowLeft", "ArrowRight"].includes(e.key)) {
        e.preventDefault();
        show(Math.max(0, Math.min(items.length - 1, cursor + (e.key === "ArrowRight" ? 1 : -1))));
      }
    });
  }
  // One color per measure in both families, so customer orders and inventory always match.
  // Inventory is ink, customer orders blue, and replenishment orange.
  const MEASURE_COLORS = {
    shipped: "#2563EB",
    release: "#2563EB",
    ordered: "#0F766E",
    replenishment: "#EA580C",
    inventory: black,
  };
  const MEASURE_WIDTH = { inventory: 2.5, release: 2.25, shipped: 2.25, replenishment: 2, ordered: 2 };
  // Hover box lines in display order. Text colors match the series; the orange is darkened so
  // it stays readable on light gray.
  const TIP_LINES = [
    ["inventory", "Inventory Level", black],
    ["release", "Tons Released", "#1D4ED8"],
    ["replenishment", "Tons Replenished", "#C2410C"],
  ];
  function history(data, labels, message) {
    redrawHistory = () => history(data, labels, message);
    const host = document.getElementById("history-chart");
    const day = (s) => Date.parse(s + "T00:00:00Z") / 86400000;
    const rows = data?.history || [];
    const available = Object.keys(labels).filter((k) => rows.some((r) => r[k] != null));
    // Only visible series are drawn and set the vertical scale.
    const keys = available.filter((k) => !hidden.has(k));
    if (focused && !keys.includes(focused)) focused = null;
    legend(
      "history-legend",
      available.map((k) => [labels[k], MEASURE_COLORS[k], "square", k]),
      toggleSeries,
    );
    if (!rows.length) {
      empty(host, message || "No activity or inventory observations in this date range.");
      return;
    }
    if (!keys.length) {
      empty(host, "All series are hidden. Click a legend entry to show one.");
      return;
    }
    const start = day(rows[0].week),
      end = day(rows[rows.length - 1].week);
    const f = frame(
      host,
      Math.max(7, end - start),
      Math.max(...keys.map((k) => Math.max(...rows.map((r) => r[k] || 0)))),
      "Weekly historical activity and inventory. Use the left and right arrows for exact values.",
      "Tons",
    );
    const x = (r) => (end === start ? (f.left + f.w - f.right) / 2 : f.X(day(r.week) - start));
    // Month boundaries: a vertical line where each month begins (and at both plot edges),
    // with the month over the year centered in the space between each pair of lines.
    const last = start + Math.max(7, end - start),
      edges = [start],
      first = new Date(start * 86400000);
    for (
      let m = new Date(Date.UTC(first.getUTCFullYear(), first.getUTCMonth() + 1, 1));
      m / 86400000 < last;
      m.setUTCMonth(m.getUTCMonth() + 1)
    )
      edges.push(m / 86400000);
    edges.push(last);
    for (const [i, d] of edges.entries()) {
      const px = f.X(d - start);
      // A darker bar marks where a new year begins inside the range.
      const newYear = i > 0 && i < edges.length - 1 && new Date(d * 86400000).getUTCMonth() === 0;
      svgNode(f.svg, "line", {
        x1: px,
        x2: px,
        y1: f.top,
        y2: f.bottom + (newYear ? 5 : 0),
        class: newYear ? "month-line year-line" : "month-line",
      });
    }
    // A label needs about 38px; when months are narrower, label every few months instead. Every
    // stride divides 12, so the labeled months are the same each year, starting with January.
    const labelWidth = 38,
      monthWidth = f.X(30.44) - f.X(0),
      stride = [1, 2, 3, 4, 6].find((n) => n * monthWidth >= labelWidth) || 12,
      needed = stride === 1 ? 33 : monthWidth * 0.6;
    for (let i = 0; i < edges.length - 1; i++) {
      const a = f.X(edges[i] - start),
        b = f.X(edges[i + 1] - start),
        month = new Date(edges[i] * 86400000);
      if (b - a < needed || (month.getUTCFullYear() * 12 + month.getUTCMonth()) % stride) continue;
      for (const [line, part] of [{ month: "short" }, { year: "numeric" }].entries())
        svgNode(
          f.svg,
          "text",
          { x: (a + b) / 2, y: f.bottom + 19 + line * 16, "text-anchor": "middle" },
          month.toLocaleDateString("en-US", { ...part, timeZone: "UTC" }),
        );
    }
    // Draw the highlighted line last so it sits on top; the others fade back.
    for (const k of [...keys.filter((k) => k !== focused), ...keys.filter((k) => k === focused)]) {
      const color = MEASURE_COLORS[k];
      const faded = focused && focused !== k;
      let path = "",
        last = null;
      for (const r of rows) {
        if (r[k] == null) continue;
        const d = day(r.week),
          p = x(r) + "," + f.Y(r[k]);
        path += (last === null || (d - last > 7 && k !== "inventory") ? "M" : "L") + p + " ";
        last = d;
      }
      const line = svgNode(f.svg, "path", {
        d: path,
        fill: "none",
        stroke: color,
        "stroke-width": focused === k ? 3.6 : MEASURE_WIDTH[k] || 2,
        "stroke-linejoin": "round",
        opacity: faded ? 0.18 : 1,
      });
      // Dots only when there is room for them (narrow phone charts would be a blur of dots).
      const roomy = (f.w - 103) / Math.max(1, rows.length) >= 7;
      for (const r of rows)
        if (roomy && r[k] != null)
          svgNode(f.svg, "circle", {
            cx: x(r),
            cy: f.Y(r[k]),
            r: focused === k ? 3.2 : k === "inventory" ? 2.8 : 2.3,
            fill: color,
            opacity: faded ? 0.18 : 1,
          });
      // A wide invisible stroke on top makes the thin line easy to click.
      const hit = svgNode(f.svg, "path", {
        d: path,
        fill: "none",
        stroke: "transparent",
        "stroke-width": 12,
        class: "line-hit",
      });
      hit.addEventListener("click", () => focusLine(k));
      line.style.pointerEvents = "none";
    }
    // Drag across the plot to choose those weeks; double-click for all dates.
    const plotX = (e) => {
      const box = f.svg.getBoundingClientRect();
      return Math.max(f.left, Math.min(f.w - f.right, ((e.clientX - box.left) / box.width) * f.w));
    };
    const dayAt = (px) => start + ((px - f.left) / (f.w - f.left - f.right)) * Math.max(7, end - start);
    let dragFrom = null,
      band = null;
    f.svg.classList.add("zoomable");
    f.svg.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      dragFrom = plotX(e);
      band = svgNode(f.svg, "rect", { x: dragFrom, y: f.top, width: 0, height: f.bottom - f.top, class: "zoom-band" });
    });
    f.svg.addEventListener("pointermove", (e) => {
      if (dragFrom == null) return;
      const to = plotX(e);
      band.setAttribute("x", Math.min(dragFrom, to));
      band.setAttribute("width", Math.abs(to - dragFrom));
    });
    const finish = (e) => {
      if (dragFrom == null) return;
      const to = plotX(e),
        from = dragFrom;
      dragFrom = null;
      band?.remove();
      if (Math.abs(to - from) < 10) return; // a click, not a drag
      const [lo, hi] = [dayAt(Math.min(from, to)), dayAt(Math.max(from, to))];
      const weeks = rows.filter((r) => day(r.week) >= lo - 0.5 && day(r.week) <= hi + 0.5);
      if (weeks.length < 2) return;
      // Whole weeks, Monday to Sunday.
      onRange?.({ start: weeks[0].week, end: iso(day(weeks[weeks.length - 1].week) + 6) });
    };
    f.svg.addEventListener("pointerup", finish);
    f.svg.addEventListener("pointerleave", (e) => dragFrom != null && finish(e));
    f.svg.addEventListener("dblclick", () => onRange?.(null));
    f.tip.classList.add("light");
    hover(f, rows, x, (r) => [
      "Week of " + dateText(r.week),
      ...TIP_LINES.filter(([k]) => !hidden.has(k)).map(([k, name, color]) => ({
        text: name + ": " + (r[k] == null ? "N/A" : Math.round(r[k]).toLocaleString("en-US") + " tons"),
        color,
        swatch: MEASURE_COLORS[k],
      })),
    ]);
  }
  const tonsText = (v) => Math.round(v).toLocaleString("en-US") + " tons";
  function distribution(data, message, options = {}) {
    const { showCurve = true } = options;
    const host = document.getElementById("demand-chart");
    const unit = (data?.horizon || 1) + "-week periods";
    legend(
      "demand-legend",
      data?.chart
        ? [
            ["Observed " + unit, BAR, "box"],
            ...(showCurve ? [["Estimated distribution", graphite]] : []),
            ["Stockout risk", "#FB923C", "box"],
            ...(data.inventory != null ? [["Current Inventory", black]] : []),
          ]
        : [],
    );
    if (!data?.chart) {
      empty(host, message || data?.reason || "Choose a customer and SKU to view demand.");
      return;
    }
    const { bins } = data.chart;
    // The bars show counts; scale the density curve to the counts it predicts for bars this wide.
    const perDensity = bins.reduce((n, b) => n + b[2], 0) * (bins[0][1] - bins[0][0]);
    const curve = data.chart.curve.map(([x, y]) => [x, y * perDensity]);
    // Widen the axis when current inventory lies beyond the observed demand.
    const observedMax = Math.max(
      bins[bins.length - 1][1],
      curve[curve.length - 1][0],
      data.inventory ?? 0,
    );
    // Space ticks by the width of their widest label (about 7px per character plus a gap),
    // so numbers like "12,500" never run into each other.
    const labelPx = Math.round(observedMax).toLocaleString("en-US").length * 7 + 26;
    const tickCount = Math.max(2, Math.floor((host.clientWidth - 95) / labelPx));
    const minimumStep = observedMax / tickCount;
    const scale = 10 ** Math.max(0, Math.floor(Math.log10(minimumStep)) - 1);
    const step = [5, 10, 20, 50, 100].map(value => value * scale).find(value => value >= minimumStep);
    const maxX = Math.ceil(observedMax / step) * step;
    const f = frame(
      host,
      maxX,
      Math.max(...bins.map((b) => b[2])),
      "Observed periods by tons ordered, estimated distribution and stockout tail. Use the arrow keys to inspect observation counts.",
      "Number of Periods",
    );
    // The observed bars set the scale; a curve peak above them is cut off at the top of the plot.
    svgNode(svgNode(f.svg, "clipPath", { id: "demand-clip" }), "rect", {
      x: f.left,
      y: f.top - 2,
      width: f.w - f.left - f.right,
      height: f.bottom - f.top + 4,
    });
    const clipped = { "clip-path": "url(#demand-clip)" };
    const rects = bins.map(([lo, hi, v]) =>
      svgNode(f.svg, "rect", {
        x: f.X(lo) + 0.5,
        y: f.Y(v),
        width: Math.max(0.3, f.X(hi) - f.X(lo) - 1),
        height: Math.max(0, f.bottom - f.Y(v)),
        fill: BAR,
      }),
    );
    const path = (pts) => pts.map(([x, y], i) => (i ? "L" : "M") + f.X(x) + "," + f.Y(y)).join(" ");
    const tail = curve.filter((p) => p[0] >= data.recommended);
    if (tail.length)
      svgNode(f.svg, "path", {
        d:
          path(tail) +
          " L" +
          f.X(tail.at(-1)[0]) +
          "," +
          f.bottom +
          " L" +
          f.X(tail[0][0]) +
          "," +
          f.bottom +
          " Z",
        ...clipped,
        fill: "#FB923C",
        "fill-opacity": 0.85,
      });
    if (showCurve) svgNode(f.svg, "path", { ...clipped, d: path(curve), stroke: graphite, "stroke-width": 2, fill: "none" });
    const target = f.X(data.recommended);
    svgNode(f.svg, "line", {
      x1: target,
      x2: target,
      y1: f.top,
      y2: f.bottom,
      stroke: RISK,
      "stroke-dasharray": "5 4",
      "stroke-width": 2,
    });
    if (data.inventory != null) {
      const current = f.X(data.inventory);
      svgNode(f.svg, "line", {
        x1: current,
        x2: current,
        y1: f.top,
        y2: f.bottom,
        stroke: black,
        "stroke-width": 2,
      });
    }
    // Two lines each, with "Current" always below "Recommended" so the labels never overlap.
    const lineLabel = (value, name, y, color) => {
      const x = f.X(value),
        // Flip to the left of the line when the label would run past the right edge (narrow phones).
        flip = x > f.w * 0.72 || x + 6 + name.length * 6.5 > f.w,
        attrs = { x: x + (flip ? -6 : 6), "text-anchor": flip ? "end" : "start", class: "line-label", style: "fill:" + color };
      svgNode(f.svg, "text", { ...attrs, y }, name);
      svgNode(f.svg, "text", { ...attrs, y: y + 16, style: attrs.style + ";font-weight:700" }, tonsText(value));
    };
    lineLabel(data.recommended, "Recommended · " + pct(data.risk) + " risk", f.top + 8, RISK);
    if (data.inventory != null) lineLabel(data.inventory, "Current", f.top + 46, black);
    for (let value = 0; value <= maxX; value += step) {
      svgNode(f.svg, "text", {
        x: f.X(value),
        y: f.bottom + 17,
        "text-anchor": value === maxX ? "end" : value === 0 ? "start" : "middle",
      }, value.toLocaleString("en-US", {maximumFractionDigits: 0}));
    }
    svgNode(
      f.svg,
      "text",
      { x: (f.left + f.w - f.right) / 2, y: f.h - 3, "text-anchor": "middle", class: "axis" },
      (data.horizon > 1 ? data.horizon + "-Week " : "Weekly ") +
        (data.family === "Paperboard" ? "Customer Orders (Y47 Release Tons)" : "Customer Orders (Shipped Tons)"),
    );
    f.tip.classList.add("light");
    hover(
      f,
      bins,
      (b) => f.X((b[0] + b[1]) / 2),
      (b) => {
        // Very narrow bars need decimals to show a range.
        const tons = (v) => v.toLocaleString("en-US", { maximumFractionDigits: b[1] - b[0] < 2 ? 2 : 0 });
        return [
          tons(b[0]) + " – " + tons(b[1]) + " tons",
          {
            text: b[2].toLocaleString("en-US") + " " + (b[2] === 1 ? unit.slice(0, -1) : unit) + " observed",
            color: graphite,
            swatch: BAR,
          },
        ];
      },
      { rects, span: (b) => [f.X(b[0]), f.X(b[1])] },
    );
  }
  const iso = (d) => new Date(d * 86400000).toISOString().slice(0, 10);
  function setRangeListener(fn) {
    onRange = fn;
  }
  return { history, distribution, dateText, num, setRangeListener };
})();
