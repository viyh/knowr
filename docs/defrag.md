# Defrag

Notes about one subject arrive at different times, from different agents, so claims repeat each other and end up on several pages. A defrag puts them back together. It needs a [model that distills](distill.md), which decides what goes where.

## What it does

1. **Gather:** joins the pages about one subject into one main page, with its rules, steps, and status. If a better main page turns up later, the whole subject moves there, subpages too.
2. **Merge:** makes one claim of those that say the same. Claims that turn out to disagree become a dispute.
3. **Organize:** splits a page with more than 50 claims into a main page and subpages, such as `boat.md` and `boat/repairs.md`. The main page keeps the overview, rules, steps, and status, so an agent can read it and fetch only the subpage it needs. Policy pages stay whole, since every session starts with them. So does a page that's one topic all through, or one that's big because of its rules, steps, and status.

## What's kept

- **A moved claim** keeps its text, sources, and dates.
- **A merged claim** keeps every source, name, number, and date. If it would leave out other words, it waits a day for you to look at first, in **Review**.
- **Anything can be undone.** Each change is in **Recent**, one for each subject. Undoing it puts the claims back where they were.
- **Archived claims and pages** are left alone.
- **Pages you put back stay apart,** and so do pages whose joining you reject.

## When it runs

Once a day, when nothing else waits to be distilled. A first run can take a while, since it looks at every page. Later ones look only at what's new or has changed a lot.

- **To start one now,** choose **Defrag now** on the Health page, or run `knowr defrag`.
- **To see what there is to do,** without doing it, run `knowr defrag --dry-run`.
- **To stop one,** pause distilling on the Health page. It goes on from there when you resume.

A run uses the model that distills, and counts toward its `daily_limit`. The model is sent claims from any page, so with a hosted model, those leave your computer.

## Fragmentation

The Health page shows how scattered a space is: the share of claims whose five closest claims in meaning are mostly about one other subject. A main page and its subpages count as one subject.

Lower is better, but it isn't how much is left to do, and it rarely gets to 0%, since related subjects have pages of their own. What's left is under **To look at**.

## Settings

On the Configuration page, under **Defrag**, or under `defrag` in the [space's `config.yaml`](reference.md#a-spaces-settings):

| Setting | Default | What it does |
|---|---|---|
| `enabled` | `true` | Runs it on its own. When it's off, you can still start one. |
| `every` | `1d` | The least time between two runs |
| `limit` | `20` | The most changes each stage of a run can start |
| `similar` | `0.85` | How close in meaning claims must be to compare them, up to 1. Lower finds more, and takes longer. |
| `page_size` | `50` | A page with more claims than this is organized into subpages |
