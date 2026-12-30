# Using knowr

Most of the time you don't use knowr directly: your agents ask it and tell it things as they work. This page covers what you can do yourself, in the web UI or with the [`knowr` command](getting-started.md#1-install-knowr).

## With your agents

Agents with knowr's tools look things up and save what they learn on their own. You can also ask in plain words:

- "Remember that the staging server is rebuilt every Sunday."
- "What does knowr say about backups?"
- "Distill what's waiting in knowr."

What an agent gets from knowr is marked with where it came from, such as `reviewed`, `agent`, or `imported`.

## The web UI

`knowr ui` prints its address. Sign in with the username and password you chose when you set knowr up. The browser stays signed in for 30 days, unless you set another time or sign out.

The user icon at the top right opens a menu that shows who is signed in, turns dark mode on or off, and signs you out. **Account**, in the same menu, is where you change your password, choose your default space, or sign out everywhere. **Devices** shows [the devices your agents are on](spaces.md#choose-what-a-device-can-do), and what each one can do in which space.

| View | What it's for |
|---|---|
| **Home** | What needs you, what's happening now, what agents got in the last 7 days, and what changed last |
| **Review** | Changes waiting for your approval |
| **Recent** | Changes that applied, and undoing them |
| **Disputes** | Claims that contradict each other |
| **Pages** | Every page, by kind, keyword, when it changed, or how little it's used |
| **Shared** | The [pages your devices share](spaces.md#share-pages), who gets them, and what other devices offer you |
| **Activity** | What agents asked and got, and everything else that was done |
| **Health** | Whether each part of knowr is working, and what it's doing right now |
| **Configuration** | Clients and what each may do, settings, models, and the folders the vacuum collects |

The (i) buttons explain each term in place, and the (?) at the top explains the rest.

## Search

Type in the box at the top, or press `/`. It looks in your space and in the shared ones, and marks what's from a shared one. From a terminal, use `knowr ask "python packages"`.

- **Exact** finds only text with exactly what you typed, and so do quotes.
- **Related** also finds claims that say the same in other words. It's on until you turn it off, or choose Exact.
- **Archived** also finds what you've [archived](#archive-what-you-dont-need).
- **Filters** keep only one space, claims or queued sources, one kind of page, or a period of time.

To see what was true on a date, use `knowr ask "python packages" --as-of 2026-11-01`.

## Add something

Choose **Add**, or press `n`, and write it the way you'd tell a colleague. From a terminal:

```bash
echo "Circuit 9 is the well pump." | knowr tell - --note "From the panel label"
```

Don't include passwords or keys. knowr refuses the ones it recognizes.

## Correct something

If it came from one of your own files, such as a CLAUDE.md, change that file: the [vacuum](vacuum.md#when-you-change-or-delete-something) picks it up. For anything else, tell knowr what's true now, in your own words. Either way, the old claim is replaced and kept as an earlier version. To edit a page yourself, change its Markdown in `~/knowr/spaces/me/pages` and commit it with git. An agent's note never replaces what you wrote there.

## Review what's waiting

Changes apply on their own unless your approval rules say otherwise. The ones that wait are in **Review**, with what they'd change and why they're waiting:

- **Approve** applies the change.
- **Reject** drops the change, so its source reaches no page or search. Your own files aren't touched.
- **Distill again** has the model redo it.

A change that nobody decides on applies after a day, except for rules from a [project's own files](vacuum.md#project-files). `knowr review` does the same in a terminal. To choose what waits, see [Approvals](reference.md#approvals).

## Undo a change

Open it in **Recent** and choose **Undo**. From a terminal:

```bash
knowr recent
knowr undo c7c2m9q4h --reason "That was the old server"
```

What the change added goes, and what it replaced or removed comes back. To also distill its source again, add `--redo`.

Undoing and rejecting don't take text out of [the space's git history](security.md#what-stays-in-git). To do that, [erase its source](#erase-a-source-for-good).

## Archive what you don't need

Archive a finished project, an old device, or a claim you no longer want agents to see. It stays on its page, with its sources and history, but searches, agents, the sidebar, and defrag leave it out.

- **A page:** choose **Archive** at the top of it. Its subpages go with it. An archived policy page stops being a rule.
- **A claim:** click it, then choose **Archive**.
- **To see it again:** turn on **Archived** in Pages or in a search. Archived claims are also folded at the end of their page.
- **To bring it back:** choose **Unarchive** in the same place.

From a terminal, name a page or a claim's ID:

```bash
knowr archive pages/reference/boat.md
knowr unarchive kq7m2xa
```

Only people can archive. If a new source says something you've archived, it's added as a new claim, and the archived one stays as it is.

Archiving keeps the text. To remove something that should never have gone in, such as a password, erase its source.

## Erase a source for good

Open the source from a claim or a change, choose **Erase**, check what goes, and type `erase`. From a terminal:

```bash
knowr erase raw/2026/12/2026-12-12-boat-notes-3f9a2c1d.md
```

- **What goes:** the source, every older version if it's a file, the claims that came from it, and every trace in the space's history. **This can't be undone.**
- **A file that's still there:** delete it, or take the text out and wait for the vacuum to collect the new version. Then erase the version that had the text.
- **What you [shared](spaces.md#share-pages)** goes from the shared space too, which keeps no history.
- **Claims with another source** go too, and that source is distilled again.
- **What it can't reach:** backups, copies of the space's folder, other spaces, and what a model's provider was sent. [Copies on your other devices](spaces.md#keep-copies-for-when-the-other-knowr-is-off) lose it within a minute, or when they next connect. If it was a password or key, change it as well.
- **The debug log,** if you've had it on, can quote it until its files are deleted. Erasing tells you which day that is.

Add `--dry-run` to only see what would go. Agents can't erase.

## Settle a dispute

When two claims contradict each other, knowr keeps both and marks them as disputed. In **Disputes**, choose which to keep. If you don't, the one with the newer source wins after a day. Something you wrote wins over an agent's note at once, with no dispute.

## Help agents find a page

A page's keywords are other words for what it covers, such as broader topics and other names. Change them at the top of the page.

## See a page's file

Choose **Raw** at the top of a page to see its Markdown as it's stored, with the footnotes that name each claim's sources, and a button to copy it. **Page** goes back.
