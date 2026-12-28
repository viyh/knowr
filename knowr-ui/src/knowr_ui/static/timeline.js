// The Activity page's periods, and its chart of how many of the log's records match over one.

import * as api from "./api.js";
import { count, fill, full, h } from "./dom.js";

const DAY = 86400000;
/** How long a bar covers, in days and hours, for a period of up to so many days. */
const BARS = [[2, 0, 1], [8, 0, 3], [100, 1, 0], [800, 7, 0], [Infinity, 30, 0]];

// Periods

/** Midnight here, so many days ago. */
const midnight = (ago) => {
  const now = new Date();
  return new Date(now.getFullYear(), now.getMonth(), now.getDate() - ago);
};
const newYear = (ago) => new Date(new Date().getFullYear() - ago, 0, 1);
const last = (days) => () => [midnight(days - 1), null];
const previous = (days) => () => [midnight(2 * days - 1), midnight(days - 1)];

/** Each period's name, and when it starts and ends: null is when the log starts, or now. */
export const PERIODS = {
  "Up to now": {
    "7d": ["Last 7 days", last(7)], "1d": ["Today", last(1)], "30d": ["Last 30 days", last(30)], "90d": ["Last 90 days", last(90)], "365d": ["Last 365 days", last(365)],
    year: ["This year", () => [newYear(0), null]], all: ["All time", () => [null, null]],
  },
  Earlier: {
    yesterday: ["Yesterday", previous(1)], "previous-7d": ["Previous 7 days", previous(7)], "previous-30d": ["Previous 30 days", previous(30)], "previous-90d": ["Previous 90 days", previous(90)],
    "previous-year": ["Previous year", () => [newYear(1), newYear(0)]],
  },
};

// The chart

/** The moments between the bars. They're counted back from the end, so only the first bar can be a short one. */
function edgesOf(start, end) {
  const [, days, hours] = BARS.find(([most]) => end - start <= most * DAY);
  const edges = [end];
  for (let step = 1; edges[0] > start; step++) {
    const edge = new Date(end.getFullYear(), end.getMonth(), end.getDate() - step * days, end.getHours() - step * hours);
    if (edge < edges[0]) edges.unshift(edge > start ? edge : start);
  }
  return [edges, days ? count(days, "day") : count(hours, "hour")];
}

/** A chart of a period's records, with how many there are. Pointing at a bar shows its number and when it was. */
export function timeline() {
  let turn = 0;
  let rest = [];
  let shown = [];
  const words = h("div", { class: "plot-text" });
  const bars = h("div", { class: "bars", role: "img" });
  const ends = h("div", { class: "ends" });
  const node = h("section", { class: "box timeline", "aria-label": "Records over time" }, words, bars, ends);
  const say = (number, note) => fill(words, h("span", null, h("strong", null, number.toLocaleString()), number === 1 ? " record" : " records"), h("span", { class: "faint" }, note));

  const draw = (edges, counts, length) => {
    const total = counts.reduce((sum, number) => sum + number, 0);
    const most = Math.max(...counts);
    const between = (index) => `${full(edges[index])} to ${full(edges[index + 1])}`;
    rest = [total, `${length} a bar, ${most.toLocaleString()} at most`];
    shown = counts.map((number, index) => [number, between(index)]);
    fill(bars, counts.map((number) => {
      const bar = number > 0 && h("i");
      if (bar) bar.style.height = `${(100 * number) / most}%`;
      return h("span", null, bar);
    }));
    bars.setAttribute("aria-label", `${count(total, "record")} from ${full(edges[0])} to ${full(edges.at(-1))}, ${rest[1]}`);
    fill(ends, h("span", null, full(edges[0])), h("span", null, full(edges.at(-1))));
    const pointed = [...bars.children].findIndex((bar) => bar.matches(":hover"));
    say(...(shown[pointed] ?? rest));
  };
  bars.addEventListener("pointerover", (event) => {
    const index = [...bars.children].indexOf(event.target.closest(".bars > span"));
    if (index >= 0) say(...shown[index]);
  });
  bars.addEventListener("pointerleave", () => say(...rest));

  /** Counts what matches the filters in a period of a log that starts on a day. A long log is counted in parts, newest
   * first, and the bars grow as they arrive. */
  const show = async (filters, [start, end], starts) => {
    const mine = ++turn;
    node.hidden = !starts;
    if (!starts) return;
    const first = new Date(starts);
    const [edges, length] = edgesOf(start ?? new Date(first.getFullYear(), first.getMonth(), first.getDate()), end ?? midnight(-1));
    const counts = Array(edges.length - 1).fill(0);
    node.setAttribute("aria-busy", "true");
    try {
      let next = null;
      do {
        const found = await api.logCounts([...filters, ...edges.map((edge) => ["edge", edge.toISOString()]), ...(next ? [["after", next]] : [])]);
        if (mine !== turn) return;
        found.counts.forEach((number, index) => { counts[index] += number; });
        draw(edges, counts, length);
        next = found.next;
      } while (next && node.isConnected);
    } catch (error) {
      if (mine !== turn) return;
      fill(words, h("span", { class: "problem" }, error.message));
    }
    node.removeAttribute("aria-busy");
  };
  return { node, show };
}
