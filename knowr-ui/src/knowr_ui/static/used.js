// When a page or a claim was last used, in words, from the access log.

import { count, full, stacked } from "./dom.js";

const NEVER = { last: null, times: 0, starts: 0 };

/** The uses of one page or claim, from what the server says of its kind. */
export const usesOf = (uses, name) => uses[name] ?? NEVER;

/** When it was last used, and how often: by those who asked, and by sessions that got it as they started. */
export function usage({ last, times, starts }, { since, days }) {
  if (!since) return ["Not used yet"];
  const over = (Date.now() - new Date(since)) / 86400000 < days ? `since ${full(since)}` : `in the last ${days} days`;
  const often = [times > 0 && count(times, "time"), starts > 0 && `at the start of ${count(starts, "session")}`].filter(Boolean);
  return [last ? `Last used ${full(last)}` : starts ? "Used only as sessions start" : `Not used since ${full(since)}, when the log starts`, often.length > 0 && `${often.join(", and ")}, ${over}`];
}

/** The same in a word or two. */
export const lately = ({ last, starts }) => (last ? stacked(last) : starts ? "Session starts" : "Not yet");

/** The least used first: by how often, then by how long ago. */
export const leastUsed = (a, b) => a.times + a.starts - (b.times + b.starts) || (a.last ?? "").localeCompare(b.last ?? "");
