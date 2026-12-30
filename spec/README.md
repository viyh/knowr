# knowr spec

Defines how knowr works. The only model in its image is the small one that searches by meaning ([10-ask.md](10-ask.md#searching-by-meaning)).

Each file stands on its own and links to the others, so read only the one you need.

| File | Covers |
|---|---|
| [01-scope.md](01-scope.md) | What knowr has and doesn't, goals, principles, and terms |
| [02-deploy.md](02-deploy.md) | Running knowr: one container, first start, connecting clients, the web UI, teams, and leaving |
| [03-security.md](03-security.md) | Data classes, authentication, tokens, transport, storage, sharing, and limits |
| [04-store.md](04-store.md) | Spaces, their layout and config, file formats, and pages |
| [05-claims.md](05-claims.md) | Claim syntax, IDs, footnotes, and valid time |
| [06-sources.md](06-sources.md) | Raw sources, envelopes, intake, and secret scanning |
| [07-tell-distill.md](07-tell-distill.md) | Pushing sources (`tell`), turning them into changes (`distill`), worksheets, and context selection |
| [08-operations.md](08-operations.md) | Operations, the distill prompt, validation, applying changes, and commits |
| [09-review.md](09-review.md) | Approval rules, claim strength, disputes, undo, and review |
| [10-ask.md](10-ask.md) | Retrieval |
| [11-vacuum.md](11-vacuum.md) | Pulling in existing memories and docs |
| [12-interfaces.md](12-interfaces.md) | Local socket, HTTP, MCP tools, CLI, web UI, hooks, and runtime |
| [13-index-lint.md](13-index-lint.md) | Maintenance checks, defrag, and the DuckDB index |
| [14-eval.md](14-eval.md) | Eval set format and grading |
| [15-copies.md](15-copies.md) | Copies of spaces that another knowr keeps |
| [16-sharing.md](16-sharing.md) | Shared spaces: the pages that devices share, and what both sides accept |

Machine-readable contracts are in [`../src/knowr/schemas/`](../src/knowr/schemas/), and the eval set is in [`../eval/`](../eval/).
