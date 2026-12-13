# knowr spec

Version 0.2, draft for M0, 2026-12-12. Covers the MVP (M0 to M3), which has no model inside knowr. `NOTES.md` in the project root holds the research and reasoning; where the two differ, this spec wins.

Each file stands on its own and links to the others, so read only the one you need.

| File | Covers |
|---|---|
| [01-scope.md](01-scope.md) | What the MVP includes, goals, principles, and terms |
| [02-deploy.md](02-deploy.md) | Running knowr: one container, first start, connecting clients, teams, and leaving |
| [03-security.md](03-security.md) | Data classes, authentication, tokens, transport, storage, sharing, and limits |
| [04-store.md](04-store.md) | Spaces, their layout and config, file formats, and pages |
| [05-claims.md](05-claims.md) | Claim syntax, IDs, footnotes, and valid time |
| [06-inputs.md](06-inputs.md) | Raw inputs, envelopes, intake, and secret scanning |
| [07-tell-digest.md](07-tell-digest.md) | Pushing inputs (`tell`), turning them into changes (`digest`), worksheets, and context selection |
| [08-operations.md](08-operations.md) | Operations, the interpretation guide, validation, applying changes, and commits |
| [09-policy-review.md](09-policy-review.md) | Policy rules, claim strength, and review |
| [10-ask.md](10-ask.md) | Retrieval |
| [11-vacuum.md](11-vacuum.md) | Pulling in existing memories and docs |
| [12-interfaces.md](12-interfaces.md) | Local socket, HTTP, MCP tools, CLI, and runtime |
| [13-index-lint.md](13-index-lint.md) | The DuckDB index and maintenance checks |
| [14-eval.md](14-eval.md) | Eval set format and grading |
| [15-open-questions.md](15-open-questions.md) | Undecided points |

Machine-readable contracts are in [`../src/knowr/schemas/`](../src/knowr/schemas/), and the eval set is in [`../eval/`](../eval/).
