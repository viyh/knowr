// What knowr's words mean, the (i) buttons that explain them in place, and the page that explains them together.

import { CONTAINER, fill, h, icon } from "./dom.js";

export const TERMS = {
  source: ["Source", "Text knowr was given: something you added, something an agent told it, or a file it collected. It's kept as it arrived, so every claim can be traced back to it."],
  claim: ["Claim", "One statement knowr holds as true, such as \"The backup runs at 02:00.\" Each claim keeps its sources and its earlier versions. Click one to see them."],
  page: ["Page", "Everything about one subject, such as a project or a device, made of claims. Its own rules, steps, and status are sections of it."],
  policy: ["Policy", "Rules and preferences that apply everywhere, such as \"Never force-push.\" Agents get these at the start of every session."],
  procedure: ["Procedure", "Steps for getting something done, for no one subject."],
  status: ["Status", "What's true right now and expected to change, for no one subject."],
  reference: ["Reference", "A page for each subject. Agents find them by searching when they need them."],
  distill: ["Distill", "A model or an agent reads a source and turns it into claims on the right pages. Until then, the source can be found by searching, but it hasn't changed any page."],
  waiting: ["Waiting for you", "Changes that need your decision before they reach your pages. Approve makes them, Reject drops them, and Distill again has a model redo them from the same source."],
  held: ["Waits until you decide", "It has rules from a project's own files that would reach other projects, on a Policy page or another project's page. Configuration > Approvals has a setting for this."],
  automatic: ["Applies automatically", "If you don't decide by then, knowr makes these changes for you. You can still undo them in Recent."],
  recent: ["Recent", "Changes made to your pages. Most happen without asking you. Open one to see what changed or to undo it."],
  archive: ["Archive", "Sets a claim or a page aside without deleting it. Searches, agents, the sidebar, and defrag leave it out, unless the Archived filter is on. Archiving a page includes its subpages. If a new source says the same thing, it's added as a new claim. The text stays in your files and their history."],
  erase: ["Erase", "Takes a source out of knowr for good: its text, the claims that came from it with everything they said before, and every trace in the space's history. It's for something that should never have gone in. To set something aside, archive it instead."],
  dispute: ["Dispute", "Claims that contradict each other. Until it's settled, agents see all of them, marked as disputed. What you wrote yourself wins over what an agent noted. Otherwise, if you don't choose in time, knowr keeps the one with the newer source."],
  strength: ["Where a claim comes from", "Reviewed: a person approved it, and the name says who. Added by a user: someone added it in the web UI, or edited the page itself. Agent: an agent told knowr. Imported: knowr collected it from a file, such as an agent's memory."],
  skipped: ["Left out", "Parts of the source that didn't become claims, and why. They're still in the source."],
  distilling: ["Distill", "The model that turns sources into claims, one change at a time. The numbers count from when it last started. Pause makes it wait, after the change it's on, until you resume it. Restart also has it try failed changes again. Switching to another model does the same with that one, and a pause stays on."],
  searching: ["Search", "The model that finds claims by meaning, so a search finds the right claim even when it's worded differently. Without a model, searches match words only."],
  read: ["Claims read", "The model reads each claim once, and again when its text, heading, or page title changes. Switching models has the new one read them all. Until it's done, searches match words, and the claims it has read."],
  cutoff: ["Search cutoff", "How close a claim must be to a search to be found by its meaning, from 0 to 1. Each model has its own scale."],
  notes: ["Notes cutoff", "The same for the notes that hooks add to prompts. It's higher, so that prompts about something else get no notes."],
  vacuum: ["Vacuum", "Watches your agents' memory files and sends knowr each one that's new or changed, once it has stayed the same for a few minutes. Pause makes it wait until you resume it, and it sends what changed in the meantime then. With several folders, each can also be paused on its own."],
  projects: ["Whose project is it?", "A project's own files have rules that agents follow, so knowr reads only projects that are yours. It found these in a folder you named, but their repositories belong to someone else. knowr asks once about each, and reads none of it until you answer."],
  readonly: ["Read-only mode", "Keeps everything as it is: nothing can be added or changed, and the vacuum, distilling, and knowr's own upkeep wait. Questions, searches, and signing in still work. It's for copying the data folder while knowr runs. It stays on, through restarts too, until an administrator turns it off."],
  connections: ["Connections", "What other programs connect to, and the clients that can. The API is what hooks, the vacuum, and scripts use, and the MCP server is what gives agents their tools. A client's software and version are what it calls itself. Disconnect only ends a session, so its agent can connect again."],
  clients: ["Clients", "The programs that can use knowr. Each has its own token, permissions, and spaces, and most belong to a user. Regenerate token replaces the one it has, and Remove client ends its access."],
  defrag: ["Defrag", "Gathers the pages about one subject, merges claims that say the same, and organizes big pages into a main page and subpages. The model that distills decides what goes where. Sources, dates, and names are always kept, and each change can be undone in Recent. It runs on its own when nothing else waits to be distilled."],
  gather: ["Gather", "Joins the pages about one subject into one main page, with its rules, steps, and status, and moves over claims that ended up on another subject's page. A joined page becomes a section."],
  merge: ["Merge", "Makes one claim of the ones that say the same, with every source, name, number, and date they have. One that would lose other words can wait for you, and claims that disagree become a dispute."],
  organize: ["Organize", "Moves the topics of a big page to subpages. The main page keeps the overview, rules, steps, and status. The Defrag settings say how many claims make a page big."],
  remaining: ["Remaining", "What's left, at the average time of the last 20 changes. It's worked out again after each one. Defrag counts its later stages too, by what there is to look at now."],
  fragmentation: ["Fragmentation", "How scattered your claims are: the share whose five closest claims in meaning are mostly about one other subject. A main page and its subpages are one subject. Lower is better, but it isn't what's left to do: related subjects keep it above 0%."],
  resources: ["Resources", "What each part of knowr has used lately. For CPU, 100% is one full core. The model runs outside knowr, and Ollama doesn't report its GPU use, so GPU is how much of the time the model was working on knowr's requests. Its memory and disk show when Ollama runs it on this computer. On a Mac with Apple silicon, vRAM is part of the computer's memory."],
  activity: ["Activity", "What was done with knowr, from its access log: each question, each source, each decision, and what knowr did itself. It never has the text of a question or an answer; the debug log keeps that, while it's on. The log keeps a year unless the settings say otherwise. Each field has the name it has in the log. The trigger is what set it off: call is an agent or a person asking for it, prompt is a hook, for a prompt a person sent, session is an agent's session starting or ending, and auto is knowr itself."],
  searching_log: ["Searching the log", "Finds operations by any name in them: a claim's or a change's ID, part of a page's path, a client, a session, a user, or a setting. It also finds words in the questions and answers that the debug log has. Every word has to match."],
  used: ["Last used", "When an agent, a hook, or a person last got this by asking knowr. Opening it here doesn't count, and what every session gets as it starts is counted on its own, because it's given whether or not it's needed. This comes from the access log, so it goes back only as far as the log does."],
  queued: ["Queued", "Sources that haven't been turned into claims yet. You can already find them by searching."],
  data: ["Data", "The size of knowr's data folder: your pages, every source, and their history. Below it is the space left on that disk."],
  searches: ["Searches", "How many times agents, their hooks, and commands asked knowr something in the last hour. Searches you make in this web UI aren't counted."],
  week: ["Last 7 days", "What agents got from this space. Hooks ask knowr when a session starts and with each prompt. Searches are the ones agents make themselves, and one finds nothing close when its best matches wouldn't be good enough to add to a prompt. They're counted from the access log, which never has what was asked."],
  answering: ["Search time", "How long knowr took to answer those searches, on average."],
  speed: ["Distill speed", "How many tokens the model writes in a second, on average since it last started. A token is a short word or a piece of one."],
  pace: ["Time per change", "How long the model takes to finish one change, on average since it last started."],
  vacuumed: ["Vacuumed", "How many files the vacuum sent in the last hour because they were new or had changed."],
  tries: ["Why tries failed", "knowr checks each answer and sends it back with what to fix. These are the problems it found, counted at every failed try since distilling started. Too long is usually a claim over the longest allowed, set in Configuration under Distill. Missed is a passage the answer neither used nor skipped. In a defrag, lost words is a merged claim that left some out, misplaced is a claim or page put where it doesn't belong, and still too big is a page that could be split further."],
  failed: ["Failed every try", "Changes the model couldn't finish. Each stays queued until you choose Try again on it, under Needs you on Home, its source changes, or distilling restarts."],
  noted: ["Unread projects", "Your agents keep notes about these projects, but knowr doesn't read the projects' own files, such as AGENTS.md. To read them, add Project files on the Vacuum tab of the Configuration page and name the folder your projects are in."],
  unread: ["Skipped", `Files the vacuum found but couldn't use, such as one that's too large or isn't text. Its log names each one and says why: docker logs ${CONTAINER}-vacuum.`],
  shared: ["Shared", "A shared space is a set of pages that you pick from your devices. The pages stay where they are, and the space keeps up with them. Another device gets nothing, and sends nothing, until someone accepts the space there."],
  copies: ["Copies", "Copies of spaces that knowr on another device keeps. knowr asks it every minute what changed, and answers from the copies while it's off."],
  refused: ["Refused requests", "Requests over the network that knowr turned away, because they had no valid token or one that doesn't allow what was asked, in the last 7 days."],
  keywords: ["Keywords", "Extra words a page can be found by, such as broader topics and other names for it. On Pages, choosing several shows only the pages with all of them."],
  kinds: ["What pages are for", "Policy has rules to follow, Procedure has steps, Status has what's true right now, and Reference has facts and decisions."],
  history: ["Earlier versions", "What this claim used to say, and why it changed. Agents don't see these unless they ask about the past."],
  context: ["Context", "Anything that helps a model understand what you wrote: where it's from, what it's about, or when it became true. The model reads it, but it doesn't become a claim. For \"Circuit 9 is the well pump\", it could be \"From the panel label in the garage\"."],
};

/** What pages are for, in the order and with the names every view uses. */
export const KINDS = { policy: "Policy", procedure: "Procedure", status: "Status", reference: "Reference" };

/** A page's main page, for a subpage such as boat/repairs.md of boat.md. */
export function mainPage(path, pages) {
  const folders = path.split("/").slice(0, -1);
  return folders.map((_, index) => pages.find((page) => page.path === `${folders.slice(0, index + 1).join("/")}.md`)).find(Boolean);
}

/** Pages by what they're for, in order of title, with each main page's subpages after it, marked with their main page. */
export function grouped(pages) {
  const placed = pages.map((page) => ({ ...page, main: mainPage(page.path, pages) }));
  const order = (page) => [page.main?.title ?? page.title, page.main?.path ?? page.path, page.main ? page.title : ""];
  const compare = (a, b) => order(a).reduce((found, text, index) => found || text.localeCompare(order(b)[index]), 0);
  const found = Map.groupBy(placed.sort(compare), (page) => page.kind);
  return Object.entries(KINDS).filter(([kind]) => found.has(kind)).map(([kind, name]) => ({ kind, name, pages: found.get(kind) }));
}

const tip = h("div", { class: "tip", id: "tip", role: "tooltip", hidden: true });
document.body.append(tip);
let owner = null;
let pinned = false;

function show(button, text) {
  owner?.removeAttribute("aria-describedby");
  owner = button;
  button.setAttribute("aria-describedby", "tip");
  fill(tip, text);
  tip.hidden = false;
  const at = button.getBoundingClientRect();
  const { width, height } = tip.getBoundingClientRect();
  const below = at.bottom + 8 + height < innerHeight;
  tip.style.left = `${Math.max(12, Math.min(at.left + at.width / 2 - width / 2, innerWidth - width - 12))}px`;
  tip.style.top = `${below ? at.bottom + 8 : Math.max(12, at.top - height - 8)}px`;
}

function hide() {
  owner?.removeAttribute("aria-describedby");
  owner = null;
  pinned = false;
  tip.hidden = true;
}

/** What shows a hint while something is hovered or focused. */
export const hinted = (text) => ({
  onmouseenter: (event) => { if (!pinned) show(event.currentTarget, text); },
  onmouseleave: () => { if (!pinned) hide(); },
  onfocus: (event) => { if (!pinned && event.currentTarget.matches(":focus-visible")) show(event.currentTarget, text); },
  onblur: (event) => { if (owner === event.currentTarget) hide(); },
});

/** A small (i) button that explains a term on hover, focus, or click. */
export function info(term) {
  const [name, text] = TERMS[term];
  const button = h("button", {
    class: "info",
    type: "button",
    "aria-label": `About: ${name}`,
    ...hinted(text),
    onclick: (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (pinned && owner === button) return hide();
      show(button, text);
      pinned = true;
    },
  }, icon("info"));
  return button;
}

window.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || tip.hidden) return;
  event.stopImmediatePropagation();
  hide();
}, true);
window.addEventListener("scroll", hide, true);
window.addEventListener("hashchange", hide);
window.addEventListener("click", (event) => { if (!event.target.closest(".info")) hide(); });

const STEPS = [
  ["Something comes in", "You add something, an agent tells knowr what it learned, or knowr collects an agent's memory files. Each of these is a source."],
  ["It's distilled into claims", "A model or an agent reads it, splits it into single statements, and files each on the page where it belongs."],
  ["It's applied, or it waits for you", "Changes go straight to your pages. One that can't apply on its own, or that you've set to wait, shows up in Review."],
  ["Agents use it", "Every session starts with your policy pages, and agents search the rest as they work."],
];
const JOBS = [
  ["home", "Home", "See what needs you, what's happening now, and what changed last."],
  ["review", "Review", "Approve or reject what's waiting for you."],
  ["recent", "Recent", "See what changed without you, and undo a mistake."],
  ["disputes", "Disputes", "Choose between claims that contradict each other."],
  ["pages", "Pages", "Read everything knowr holds, by what it's for, by keyword, or by what changed last. Sort by least used to find what's out of date."],
  ["shared", "Shared", "Share pages with your other devices, see who gets them, and accept what another device offers."],
  ["activity", "Activity", "See what agents asked and got, who did what, and when."],
  ["health", "Health", "Check that every part of knowr is working, and what it's doing."],
  ["configuration", "Configuration", "Connect agents, and change clients, settings, models, and what the vacuum collects, or restart knowr."],
];
const KEYS = [["/", "Search"], ["n", "Add something"], ["j", "Next in Review"], ["k", "Previous in Review"], ["a", "Approve"], ["r", "Reject"], ["Esc", "Close a panel"]];

export const guide = (link, may) => h("div", { class: "column guide" },
  h("header", { class: "heading" }, h("div", null, h("h1", null, "How knowr works"), h("p", null, "knowr remembers what you and your agents learn, so every agent starts out knowing it."))),
  h("ol", { class: "steps" }, STEPS.map(([name, text], index) => h("li", null, h("span", { class: "sign" }, index + 1), h("div", null, h("strong", null, name), h("p", null, text))))),
  h("h2", null, "What you do here"),
  h("dl", null, JOBS.filter(([view]) => may(view)).map(([view, name, text]) => h("div", null, h("dt", null, h("a", { href: link(view) }, name)), h("dd", null, text)))),
  h("h2", null, "What the words mean"),
  h("dl", null, ["source", "distill", "claim", "page", "policy", "procedure", "status", "reference", "dispute", "strength"].map((term) => h("div", null, h("dt", null, TERMS[term][0]), h("dd", null, TERMS[term][1])))),
  h("h2", null, "Keys"),
  h("dl", { class: "keys" }, KEYS.map(([key, text]) => h("div", null, h("dt", null, h("kbd", null, key)), h("dd", null, text)))));
