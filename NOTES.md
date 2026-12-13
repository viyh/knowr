# Agent Context and Knowr

Research and planning notes, 2026-12-12. Claude Code and Claude API facts were checked against the official docs that day. Facts about other products come from research passes that read their docs and source code over the web; nothing was installed or run. "Inf." marks inference rather than a source's own statement. Star counts, versions, and dates are as of 2026-12-12.

## Summary

- **Problem.**
  - Personal: work spread across several agent platforms, memories scattered per session and per folder, and reluctance to start new sessions for fear of losing context.
  - Work: a team needs the same context; process docs (skills) and policy docs (context) must stay readable by people and shareable with other teams; enterprise API calls are expensive.
- **Two tracks.**
  1. A flat-file context standard for personal projects, now. Plain files are the cheapest and fastest context in Claude Code.
  2. knowr, a docs-first context service, later as its own project.
- **Main findings.**
  - Keep always-loaded context small: a map plus current status, everything else read on demand. For context, an always-loaded index beats a skill; skills are for procedures.
  - Human docs are the system of record; agent files are thin maps into them.
  - Nothing existing meets the knowr goal. About 430 projects followed Karpathy's "LLM Wiki" gist in 2026. The ones read in depth all overstate their READMEs, own their own wiki instead of adopting your docs, and leak approval (off by default, prompt-only, or agents can approve their own writes).
  - The structural fix: keep knowledge in git and have the service only propose changes, so the git host enforces who approves.
- **knowr design in one line:** git is the record and DuckDB the derived index; a model proposes structured operations, code validates and applies them, and only people approve.
- **MVP (decided 2026-12-12):** no model inside knowr, written in Python. `ask` is search, importing existing memories is deterministic, and the agent you're already using fills in operations for `tell`. Model backends come after the MVP.

## 1. How Claude Code loads context (verified in docs)

| Mechanism | Loads | Context cost | Writer | After compaction |
|---|---|---|---|---|
| `~/.claude/CLAUDE.md`, `~/.claude/rules/*.md` | Every session, at launch | Always | You | Not stated |
| CLAUDE.md in the start folder and above, with `@imports` | At launch | Always, imports included | You | Start folder's copy re-read from disk after `/compact` |
| CLAUDE.md in a subfolder | First time Claude touches a file there | Once loaded | You | Dropped until touched again |
| Auto memory | `MEMORY.md` (first 200 lines or 25 KB) at launch; topic files on demand | The index, always | Claude, on its own | n/a |
| Skill with `disable-model-invocation: true` | Only when typed | None until typed | You | First 5,000 tokens re-attached (25,000 combined) |
| MCP server (tool search on by default) | Tool names and server instructions (up to 4,096 chars) at launch; schemas on first use | Names and instructions, always | n/a | n/a |

Other facts:
- CLAUDE.md arrives as a user message after the system prompt. Docs say to keep each file under 200 lines. Imports don't reduce cost. Conflicting instructions may be resolved arbitrarily.
- Auto memory is keyed by git repo, or by the project root outside a repo, and is machine-local. `autoMemoryDirectory` can move it (any settings scope; absolute or `~/` path). Off: `autoMemoryEnabled: false` or `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`.
- AGENTS.md is read natively only when no CLAUDE.md or CLAUDE.local.md exists in the working folder or above; otherwise import it with `@AGENTS.md`.
- `--add-dir` folders' CLAUDE.md files load only with `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1`.
- `/doctor prompt-audit` flags stale or conflicting instructions.
- A session started in a parent folder (such as `~/Code/projects`) doesn't load a sub-project's CLAUDE.md until Claude touches that folder.
- Claude Code supports MCP elicitation (form and URL modes): a dialog in the session that only the person answers. In `claude -p` and Agent SDK runs, an unanswered elicitation is cancelled unless a hook accepts it.

## 2. What the guidance says

- **Claude 5 context engineering post (2026-07-24):** keep CLAUDE.md light; don't state what Claude can discover; remove conflicting or outdated rules; use progressive disclosure (a tree of files loaded when needed); rely on auto memory rather than hand-writing memories into CLAUDE.md.
- **Unhobbling agent harnesses (2026-12-08):** give the goal, reasons, and completion criteria; drop boosters, rituals, and fixed steps; remove outdated rules and say when kept ones apply. Its negative example is hand-off notes that nothing picked up.
- **Anthropic engineering:** aim for the smallest set of high-signal tokens; keep notes outside the context window for long work; start each session from a progress file and the git log. JSON progress files resisted model overwrites better than Markdown.
- **OpenAI harness engineering (2026-02-11):** a ~100-line AGENTS.md as a table of contents, `docs/` as the system of record, and a recurring doc-gardening agent that opens fix-up PRs.
- **AGENTS.md maintainers (AAIF, 2026-08-13):** link to docs instead of copying them; copies quietly disagree; a stale warning is worse than none.
- **Vercel eval (2026-01-27, vendor eval on one framework):** a docs index in AGENTS.md scored 100%; a skill scored 53-79% because it wasn't invoked in 56% of runs.
- **ETH Zurich study (arXiv 2602.11988):** context files raise cost by more than 20% and don't generally improve success. Overviews don't help; documenting non-standard practices does.
- **Memory:**
  - Codex calls memory a recall layer, not the source of rules.
  - GitHub Copilot memory checks facts against the current branch and expires them after 90 days.
  - OWASP ASI06 covers memory poisoning. A 2026 study found agents that write memory aggressively are easier to exploit.
  - Another 2026 study found LLM-consolidated memory can do worse than no memory; keeping raw episodes did about twice as well.

## 3. Landscape

### Managed context services

- **AWS Context** (GA 2026-12-01 in us-east-1, us-west-2, and eu-west-1):
  - Builds a context graph over business data in AWS (Glue, S3, Redshift, Aurora, and DynamoDB) and documents via Bedrock Knowledge Bases (SharePoint, Drive, and Confluence).
  - Queries sources live; re-ingests on change or schedule; flags stale and contradicting items; a curation policy applies changes or holds them for review.
  - Hosted MCP server; plug-ins for Claude Code and Cursor.
  - $0.04 per agent-unit plus $5/GB-month for document graphs; AWS's own example is about $1,806/month. Code context promised for early 2027.
  - Built for enterprise data in AWS.
- **Redis Iris** (launched 2026-05-18; six services since 2026-11-04):
  - Agent Memory (successor to Agent Memory Server), Context Gateway, Intent Router, and Agent Playbooks are GA; Lens and Agent Mesh are beta.
  - Proprietary: Redis Cloud, or self-managed via Helm on Kubernetes with a sales license (baseline 3 nodes of 12 vCPU and 24 GiB). No Docker or open-source path.
  - Agent Memory is push-only, dedups, summarizes, and expires by TTL; 11 MCP tools per store.
  - Context Gateway is an MCP gateway. Its search mode exposes only `search_tools` and `run_tool`; results over 32 KiB come back as handles with a 2 KiB preview; per-tool result cache.
- **Others:** Google Memory Bank, Microsoft Foundry Memory (preview), Anthropic Managed Agents memory stores (beta; versioned file folders shared across sessions), GitHub Copilot Memory, mem0 platform, Zep, Supermemory, and Letta Cloud.

### Self-hosted memory and docs servers

- **Cognee** (Apache-2.0): the closest generic option. Postgres or LanceDB; MCP, REST, and CLI; interval-synced connectors; conflict review; runs keyless or with Ollama.
- **Others:** Hindsight (MIT), Graphiti (Apache-2.0; time-stamped facts; reference servers lack auth), Basic Memory (AGPL; Markdown as truth; writes frontmatter into the files it indexes), and mcp-memory-service.
- **Docs search:** docs-mcp-server (MIT; telemetry on by default) and qmd (MIT; local models; no auth in HTTP mode).
- **Retired in 2026:** OpenMemory, Letta's V1 server, Redis Agent Memory Server, Airweave, and Zep Community Edition.
- **From an earlier gap check:** ctxpipe (about 10 services; builds a derived copy), OpenWiki (a CLI; claims traced to evidence; CI opens doc PRs; code repos only), and Knoverge (below).

### Standards

- **MCP** spec 2026-07-28: stateless core and change subscriptions; no memory primitive.
  - **Sampling** (a server asks the client to run a model call) is deprecated in that version (SEP-2577): "New implementations SHOULD NOT adopt it." Supported in VS Code with Copilot and in Copilot CLI; not in Gemini CLI or Cursor; not in Codex (inf., from its source); not mentioned in Antigravity's or Claude Code's docs.
- **AGENTS.md and Agent Skills:** static-file standards under the Linux Foundation's AAIF. Skills was donated 2026-10-22 and is adopted by 70+ platforms.
- **Open Responses:** an open spec based on OpenAI's Responses API, under the AAIF since 2026-10-22 (see Model APIs).
- **OKF (Open Knowledge Format):** Markdown frontmatter for provenance (sources, verified, stale_after). Proposed by Google in June 2026, now at v0.3; tools support versions 0.1 to 0.3.
- **Memory interchange:** only early drafts (a W3C community group and an individual IETF draft).
- **llms.txt:** widely published, rarely fetched on its own (Ahrefs: 97% of sites got zero requests in May 2026).

### Model APIs

- **"OpenAI-compatible"** is a convention, not a standard: no standards body; OpenAI alone defines it through its OpenAPI description.
  - OpenAI: "While Chat Completions remains supported, Responses is recommended for all new projects." Chat Completions isn't on the deprecations page, but it's falling behind: from GPT-5.4 it has no tool calling with a `reasoning_effort` other than `none`, and GPT-6 Astra and 6.1 Sol need the Responses API for tool calling. The Assistants API shut down 2026-08-26.
- **Open Responses:** launched 2026-01-15; current version 2026-04-24 (added WebSocket and `/compact`). Defines `text.format` as `json_schema` with `strict`.
  - Listed implementers: NVIDIA, Vercel, OpenRouter, Hugging Face, LM Studio, Databricks, Red Hat, AWS, Ollama, OpenAI, vLLM, and Llama Stack.
  - Not Anthropic or Google; they're reachable only through gateways. Acceptance tests exist, but no client-side tests (secondary source).
- **Claude:**
  - Anthropic's OpenAI SDK compatibility layer is "primarily intended to test and compare model capabilities, and is not considered a long-term or production-ready solution for most use cases." Through it: no prompt caching; tool `strict` ignored; `response_format` only `json_schema` with `strict: true`; thinking not returned; `reasoning_effort` ignored; system messages hoisted; no tracing spans.
  - Native structured outputs (`output_config.format`) are stable and use constrained decoding. The first request with a new schema is slower while it compiles; compiled schemas are cached for 24 hours. Not supported: recursive schemas, `oneOf`, and `not`. `minimum`, `maximum`, `minLength`, and `maxLength` aren't enforced.
  - Prompt caching: writes cost 1.25x base input for 5 minutes or 2x for 1 hour; reads cost 0.1x (0.05x on Opus 5.5 and Sonnet 5.5). Message Batches cost 50% less.
  - Prices per million tokens (input/output, price list dated 2026-11-03): Haiku 5.5 $0.10/$0.50; Sonnet 5.5 $2/$10; Opus 5.5 $4/$20.
- **Gemini:** its OpenAI compatibility is "still in beta" and silently ignores unsupported parameters. Structured output works, with a subset of JSON Schema: `minLength`, `maxLength`, `uniqueItems`, `contains`, and min/max properties are stripped; very large or deeply nested schemas get a 400. `anyOf`, `$ref`, `additionalProperties`, and null types are supported since Nov 2025. A forum report (unverified) says the Batch API rejects `json_schema` in compatibility mode.
- **Ollama:**
  - `/v1/responses` since v0.13.3; "Only the non-stateful flavor is supported." Whether it enforces `text.format` there is untested.
  - Its OpenAI-compatible API supports structured output through `response_format`; `tool_choice` is unsupported.
  - Anthropic Messages compatible since v0.14.0 (2026-01-16, for Claude Code); no structured outputs, prompt caching, or `tool_choice` listed there.
  - Native `format` takes `"json"` or a JSON Schema. The docs advise also putting the schema in the prompt and using temperature 0. Ollama's cloud doesn't support structured outputs.
- **LM Studio** is Open Responses-compatible since 0.3.39. **llama.cpp** server lists responses routes but makes no compliance claim.
- **Multi-provider libraries:**
  - **LiteLLM** (MIT; 25 required packages; the proxy is optional) was compromised twice in 2026: 1.82.7 and 1.82.8 on 2026-03-24, and 1.107.0 on PyPI and Docker, `latest` tags included, on 2026-10-21 (a credential stealer and a remote-access trojan).
  - **any-llm** (Mozilla.ai, Apache-2.0): no proxy; built on the official SDKs; a Go version needs Go 1.26+. How each provider handles `response_format` isn't documented.
  - **Pydantic AI** and **Genkit Go** are frameworks, not thin clients.

### The LLM Wiki pattern

Karpathy's gist (April 2026):
- Immutable raw sources, compiled by an LLM into a linked Markdown wiki.
- A schema file (CLAUDE.md or AGENTS.md) sets the conventions.
- Ingest, query, and lint passes.
- An `index.md` catalog and an append-only `log.md`.

Its comments link about 430 projects through 2026-12-11, mostly solo, weeks old, and largely AI-written. A maintained index: github.com/gavischneider/awesome-llm-wiki.

### Projects read in depth (source read over the web; nothing run)

| Project | What it is | Health | Verdict |
|---|---|---|---|
| Knoverge | Markdown in git inside a Docker volume, plus Postgres; review queue; 29 MCP tools | Solo; 5 weeks of work, then dormant 7 weeks; 2 stars | Fixed own store, push-only, cleanup catches duplicates only. Skip. |
| memexos | Raw layer; staging worktree per batch; program checks, then per-claim LLM review with code deciding; contradiction inbox; lean CLI | Solo; 3 weeks of work; dormant since 2026-11-22; CI uses stand-in models; risky installer | Best pipeline design. Borrow. |
| iwe | Rust Markdown knowledge-graph engine; no LLM; works on any folder; file watcher; single arm64 binaries; 14 MCP tools | 1.9k stars; frequent releases; one main author | Candidate store and graph layer. |
| exia-seed | Conversation memory; deterministic check of claims against cited source lines | Solo; 1 month; no CI | Borrow the check. |
| soou | Notes with supersede chains, conflict flags, and provenance kept separate from verification | Solo; 1 month; half of it an agent harness | Borrow the schema. |
| llm-repo-wiki | Wiki built from a GitHub repo; study project | 3 stars | Pass. |
| Link | Single-user Markdown memory; 6-tool slim MCP; compiles reviewed items into agent instruction files and SKILL.md | Solo; very active; 231 stars | Agents can approve their own writes; no interpretation; fixed layout; global installers. Borrow the compile-to-agent-files idea. |
| llm-wiki-compiler | Compiles sources into a generated wiki with line-range citations and a review policy | One main author (240 of 299 commits); 2.3k stars | Review off by default; agents can approve via the CLI; hand edits not protected; unguarded URL fetch. Borrow the review mechanics. |
| Synthadoc | Ingest engine; arm64 image; Ollama; model per role; citations plus a faithfulness check; lifecycle states | 3 active developers; company-backed; AGPL plus a CLA (open core likely) | "Confirm before every write" is false; agents can approve; can't adopt existing docs; part of the record in a non-rebuildable database; auth unreleased. Watch, don't build on. |

**Across all of them:** READMEs overstate the code; the tool owns the wiki instead of adopting your docs; approval leaks; there's no team governance (ownership, who approved). These follow from the architecture, so extending one would mean fighting its base.

## 4. knowr

**Goal:** one source of truth that serves people first and agents second, for individuals and teams, on any platform, at low cost.

**Spec:** [spec/README.md](spec/README.md) (draft v0.2, 2026-12-12) indexes the detailed MVP design, one file per area; where it differs from these notes, the spec wins. It changes these things from below:
- Spaces: an instance serves one or more spaces (git repos), the unit of access control; the MVP has one, `me`. Group spaces and sharing are M5.
- Security by default: local clients go through `docker exec` and a Unix socket with no secret; network access always needs a per-client token; there's no admin password.
- `tell` only pushes and indexes; turning inputs into claims is a separate `digest` step.
- The vacuum (formerly import) is an optional one-off container and a client of the API; its inputs land as unreviewed inputs, searchable through `ask`, not as pages.
- Non-destructive by design: knowr writes only under `/data` and mounts sources read-only.
- YAML for knowr's own files, never TOML.
- `ask` can return a topic map of a space (pages and sections with automatic keywords), on by default and optional per space.
- Direct edits are read from git history instead of copied into `raw/`.

### Requirements (as of 2026-12-12)

1. **Docs first:** the store of record is plain Markdown in git that people read as the documentation. It adopts an existing docs tree as-is, without restructuring.
2. **Intake:** `tell` accepts text and documents and interprets them against existing knowledge as structured operations. Who produces the operations is pluggable: the calling agent, a local model, or an API.
3. **Resolution:** detects duplicates and conflicts; applies precedence (source trust, ownership, scope, and validity time); policy decides auto-apply or review; history kept.
4. **Correction pathway** (not a special input type): a correction arrives as a normal `tell` or a direct edit, targets existing claims, supersedes them with a recorded reason, and re-checks the claims that depend on them.
5. **Approval enforced outside the app:** changes are branches or PRs, and the git host decides who can merge (branch protection, required reviews, CODEOWNERS). Agents never get an approve tool.
6. **Provenance:** raw inputs kept unchanged; claim-level citations; verification status.
7. **Lean interface:** `ask` (with a token budget) and `tell`, the same over HTTP, MCP, and CLI.
8. **Platform neutral:** open formats (Markdown, AGENTS.md, Agent Skills, MCP, Open Responses, and OKF); any model, local ones included.
9. **Portable:** everything exportable in custom formats through a pluggable exporter interface, so a future platform can replace knowr cheaply.
10. **Outputs beyond the store and API** (Confluence, sites, other sinks) are separate consumers that read the store. Not part of knowr; the exporter contract makes them easy to write.
11. **Deployment:** Docker only; local via docker compose or on Kubernetes; slim and simple enough for personal use.
12. **Simplicity:** one service, few dependencies (git, DuckDB, and optionally a model backend), near-zero configuration, conventions in one config file. No microservices.
13. **Drop-in:** works with existing repos, tools, and workflows without adopting a new process.
14. **Cost:** program checks first; no model needed for reading; a cheap model for routine interpretation and a strong one only for real conflicts; results cached by content hash, model, and prompt.
15. **Security:** inputs treated as data, never instructions; secrets detected before storing; localhost-only by default; authentication for remote access.
16. **Import:** picks up the context agents have already gathered on a machine (memories and instruction files about the person and their projects), excluding skills, plugins, and extensions that were downloaded or installed.
17. **Accounts:** works with usage-billed APIs (work) and with personal subscriptions through the vendors' own CLIs (such as Claude Code and agy). Personal and work stores stay separate, and one person's login never serves another person's requests.

### Design

**Store:** one git repo per store.
- **Pages:** any Markdown file is a page, so an existing docs tree works as-is. New pages go in a configured folder. Frontmatter is optional; the main field is `kind`: knowledge, status, process, or policy.
- **Claims:** statements in a page with footnote citations to raw inputs. The footnote label is the claim ID, and footnotes read fine to people.
- **`raw/`:** every input, stored unchanged, with an envelope. This is the evidence log.
- **`.knowr/`:** config and rules.
- **Index:** DuckDB tables and full-text search, rebuilt from the repo at any time. No embeddings in the first version.

**Write path (`tell`):** text in, a proposed change out.
1. Save the input to `raw/`.
2. Get structured operations: `add`, `supersede` (with a reason), `create_page`, or `flag_conflict`, each naming a page, a section, and a source. Without a model in knowr, `tell` returns a worksheet (the input, related existing claims within a token budget, and the operations schema); the calling agent fills it in and calls `tell` again with the operations.
3. Apply the operations in code. The model never rewrites a page, so diffs stay minimal, prose doesn't drift, and checks are deterministic.
4. Program checks: the cited source exists, quoted spans appear in it, no secrets, the diff stays in scope, nothing is removed without a supersede.
5. Commit to a branch. Policy merges it or holds it for review.

Corrections follow the same path: `supersede` is an ordinary operation. Because operations are the contract, it doesn't matter which model or agent produced them.

**Read path (`ask`):** no model at all. Full-text search plus page summaries, returned as a briefing with citations that fits the caller's token budget. The calling agent does the reasoning, so reading costs only the tokens returned.

**Maintenance (`lint`):** on a schedule or on demand. Finds duplicates, possible contradictions, stale claims (source changed or expired), and orphans. Findings come out as proposals, exactly like a `tell`, so there's one write path to trust.

**Policy:** one rules file, keyed by page kind and path, like CODEOWNERS.
- **Status pages:** apply automatically, current state only.
- **Knowledge pages:** apply automatically when the change adds something without conflict; hold for review otherwise.
- **Policy and process pages:** always reviewed by their owners.
- **Precedence (proposed):** a page owner's direct statement beats what's observed on a live system, which beats a reviewed doc, which beats anything imported or written by an agent.

**Review:** people only, never offered as an agent tool.
- Personal: `knowr review` shows each diff with its evidence and accepts or rejects it. MCP elicitation could show the same review inside a Claude Code session; hooks can auto-answer elicitation in headless runs, so the git host stays the gate for team policy pages.
- Team: knowr pushes the branch, and the git host decides who can merge.

**Interfaces:**
- A CLI, which costs agents nothing until they run it. The same CLI is the MCP server (`knowr mcp`).
- Two MCP tools, `ask` and `tell`, plus the same two over HTTP.
- Integration for any platform is a five-line snippet in AGENTS.md or CLAUDE.md: "`knowr ask` before starting; `knowr tell` when you learn something durable."
- An optional session-end hook can send each session's learnings to `tell`.

**Runtime:**
- One container with one process: git and DuckDB. Run it with compose or as a single Kubernetes Deployment (one replica; one writer).
- The CLI runs in the container; on the host, a short wrapper script calls it through `docker exec`. The vacuum runs as a one-off container with narrow read-only mounts. Model calls in M4 need the CLIs and logins on the host, so where they run is open (spec/15-open-questions.md). The service holds no model credentials in personal use.
- **Language: Python** (decided 2026-12-12), managed with uv: a lockfile with hashes, nothing installed globally. DuckDB's Python package needs no compiler, unlike the Go client's cgo. The full-text extension is still pre-installed in the image.

**Personal and work stores:** one knowr serves several stores, each its own git repo with its own model settings. The laptop can read both; a work deployment holds only the work store; nothing personal reaches the work API.

```
clients: agents (MCP), CLI, scripts (HTTP)
        |  ask / tell
knowr CLI on the host (also the MCP server)
  import    -> reads agent memory files, read-only
  models    -> later: wrappers (claude -p, agy) or Ollama, in Open Responses format
        |  HTTP
knowr service (one container)
  intake    -> raw input stored unchanged (bronze, git)
  worksheet -> input + related claims + operations schema, within a token budget
  validate  -> schema, citations, quoted spans, secrets, scope
  apply     -> operations applied in code; commit to a branch
  policy    -> auto-merge low-risk kinds, hold the rest for review
  index     -> DuckDB tables and full-text (gold), rebuilt from git
        |
git repo per store: Markdown pages (silver), raw/ (bronze), .knowr/ config
  people edit directly or by PR; their edits re-enter as change capture
```

### Data engineering principles

**Medallion, adapted:**

| Layer | knowr | Stored in | Role |
|---|---|---|---|
| Bronze | `raw/`: every input, unchanged, with an envelope (received at, submitter, channel, trust tier, content hash, media type) | git | Evidence; append-only |
| Silver | Markdown pages: atomic claims, cited, attached to canonical entities | git | The system of record |
| Gold | Serving tables, full-text index, `ask` briefings, exports (AGENTS.md, SKILL.md, Parquet) | DuckDB and generated files | Disposable; rebuilt from git |

This departs from textbook medallion on purpose. Silver can't be rebuilt deterministically from bronze, because an LLM and human curation sit between them. So silver is the record, bronze is the evidence, and git history is silver's transaction log. Rebuilding silver from bronze is a backfill: run a new model or prompt over bronze into a branch, diff it against current silver, and review it.

**Bitemporal SCD2:** claims are versioned rows with valid time (when a fact was true in the world) and transaction time (when knowr recorded it, free from git commits). That answers what's true now, what was true on a date, and what we believed on a date (the audit question). A late-arriving source with an older valid time doesn't overwrite a newer fact; precedence uses valid time and trust, not arrival order. Valid time is optional per claim and defaults to the recorded time.

```
- SSH key exchange is mlkem768x25519-sha256.[^k7f3a]

[^k7f3a]: raw/2026-12-12-ssh-audit.md#L3-5, valid from 2026-12-07
```

DuckDB builds `fact_claim_version` (valid from/to, recorded from/to, status, superseded by, reason, commit) by replaying git history. Entities get the same treatment, since hosts get renamed and aliases change.

**Other principles:**
1. **Immutable, idempotent intake.** Bronze is append-only, and the same content hash is a no-op, so a retried `tell` is safe.
2. **One write path.** Every change enters through bronze, including direct edits to pages (the git diff is captured like change data capture). Lineage stays complete.
3. **Deterministic replay.** Everything except the model step is deterministic. Each model result is persisted as a commit with trailers recording the input hash, model, prompt version, and policy decision. DuckDB rebuilds without a single model call.
4. **Data contracts.** Versioned schemas for the envelope, the operations, and frontmatter, validated at every layer boundary. Anything that fails is held on a branch: the dead-letter queue.
5. **Quality tests as gates** (dbt-style): claim IDs unique; every citation resolves; every claim has a source; status and kind are allowed values; each page kind has a `stale_after`.
6. **Conformed dimensions.** An entity registry (hosts, systems, projects, teams, owners) with aliases. Claims are the facts and entities the dimensions: a small star schema in DuckDB.
7. **Retention and deletion.** Git history is immutable, so secret and personal-data scanning is a gate before a bronze commit, not a lint afterward. Old bronze can be compressed to Parquet; keep the hashes.
8. **Observability as data.** Inputs, operations by type, auto-merge versus held rate, rejection reasons, tokens and cost per `tell`, and time to review, all queryable. Cost per accepted claim is the efficiency metric.
9. **Portability.** The git repo plus Parquet exports of the warehouse tables is a complete export in open formats.
10. **Don't over-layer.** Three layers, no more.

**DuckDB (docs read 2026-12-12; 2.0.0 LTS released 2026-10-21, 2.0.1 on 2026-11-20):**
- Good fit: point-in-time queries over claim history, reading raw files directly (`read_text`, `read_json`), Parquet export in one statement, and BM25 full-text search with the porter stemmer.
- The full-text index stays current only if created with `incremental = 1`, which needs a NOT NULL or PRIMARY KEY doc ID.
- One read-write process per database file; other processes can open it read-only, and only while nothing is writing. knowr owns the file; ad hoc queries go through knowr (a read-only `knowr sql`) or against Parquet snapshots. Multi-process writes need the Quack remote protocol or DuckLake.
- Extensions download at runtime by default; pre-install the full-text extension in the image (`extension_directories`) so the container never downloads anything.
- The vector extension is experimental, and its docs advise against persisting its indexes in production.
- Go client `github.com/duckdb/duckdb-go/v2` needs cgo; prebuilt static libraries for macOS and Linux on arm64 and amd64.
- Storage is backward compatible since 0.10; 2.0 files can't be read by older versions. Irrelevant here, since the file is derived.
- **Later, for teams:** each instance stays the only writer to its own file, and the git remote is the shared state. If a team needs one shared warehouse, DuckLake with a Postgres catalog is the documented path.

### Models and accounts

**The MVP has no model inside knowr (decided 2026-12-12).** `ask` is search; importing Claude Code memories is deterministic; the agent already in use fills in `tell` worksheets; MVP maintenance checks are deterministic. Model backends are for later: unattended interpretation (scripts, hooks, bulk documents with no agent involved), semantic contradiction checks, LLM faithfulness checks, and cheaper interpretation at work, where a top model filling worksheets on a usage-billed API costs more than Haiku would.

**Three sources of operations, all validated the same way:**
1. **The calling agent** (MVP): Claude Code, agy, or Codex fills in the worksheet on its own plan. Costs tokens in that session.
2. **Local models:** Ollama with qwen or gemma, for bulk import and background maintenance. Free and private.
3. **APIs:** the Claude API at work (API key or cloud provider; prompt caching; batches for bulk work), and OpenAI or Gemini keys through the same interface.

**Backend priority:** Claude (the `claude -p` wrapper for personal use, the native API for work) and Ollama first; agy next.

**Open Responses as the internal format:** knowr writes every model request as an Open Responses request (`text.format` as a strict JSON schema) and expects an Open Responses reply.
- Ollama serves `/v1/responses` itself; if it doesn't enforce the schema there, a thin shim uses its native `format`.
- Claude Code and agy get wrapper scripts: an Open Responses request on stdin, an Open Responses reply on stdout, and all CLI-specific flags inside the wrapper.
- The work API gets a native Claude adapter, since Anthropic doesn't support Open Responses.
- Any other Open Responses server (LM Studio, vLLM, OpenAI) plugs in without code.
- No LiteLLM. If a library is ever wanted, any-llm is the lightest credible option.

**Schemas and validation:** schemas use only what all backends enforce: objects with every field required and `additionalProperties: false`, `anyOf` but no `oneOf`, no recursion. knowr checks length limits itself. Every reply is validated with one retry; a reply that still fails goes to a held branch. Constrained decoding guarantees shape, not content, which matters most for small local models.

**Claude subscription versus API** (Claude Code legal and authentication docs, read 2026-12-12):
- A Pro or Max login "is designed to support ordinary use of Claude Code and other native Anthropic applications." Anthropic doesn't permit third-party developers to offer claude.ai login in their apps or "to route requests through Free, Pro, Max, or Ultra plan credentials on behalf of their users." Products use API keys or a cloud provider.
- So knowr never holds or uses a subscription token itself. Calling `claude -p` from a wrapper is using Claude Code. `claude setup-token` makes a one-year token "for CI and scripts" and needs a subscription.
- Plan limits "assume ordinary, individual usage of Claude Code and the Agent SDK." Heavy background jobs go to Ollama.
- Teams: each person uses their own login, or the team uses the API.
- Claude Code's credential precedence: cloud provider credentials, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_API_KEY`, `apiKeyHelper`, `CLAUDE_CODE_OAUTH_TOKEN`, Anthropic profile and federation credentials, then the `/login` subscription.

**`claude -p` as a backend** (headless and CLI reference docs):
- `--output-format json --json-schema '<schema>'` returns validated JSON in `structured_output`; if that field is missing, nothing valid came back. `total_cost_usd` is a client-side estimate (notional on Max; worth logging).
- `--bare` skips hooks, skills, commands, subagents, MCP servers, auto memory, and CLAUDE.md, but accepts only API keys or `apiKeyHelper`: not the subscription login or `CLAUDE_CODE_OAUTH_TOKEN`. Right for work; unusable on Max.
- `--system-prompt` replaces the default system prompt; `--disallowedTools "*"` removes every tool; `--strict-mcp-config` skips configured MCP servers; `--max-turns` caps turns; `--model` takes `haiku`, `sonnet`, `opus`, or `fable`; `--no-session-persistence` saves no transcript. Also `--setting-sources`, `--max-budget-usd`, and `--exclude-dynamic-system-prompt-sections`.
- Input on stdin (up to 10 MB). `--input-format stream-json` keeps one process for many items; its message format is in the Agent SDK docs (not checked).
- On Max, the wrapper strips the setup itself: an empty working folder (no project CLAUDE.md) and `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`. The global `~/.claude/CLAUDE.md` still loads, because it arrives as a message rather than in the system prompt. A separate config folder signed in with `setup-token` may fix that (unverified). This matters for replay too: leaked rules shape interpretation but aren't recorded.
- No session persistence plus auto memory off keeps knowr's own calls out of the transcripts and memories that knowr imports.
- Draft core call (unverified as a combination; `--json-schema` may rely on an internal tool that removing every tool or a one-turn cap would break):

```bash
cd "$EMPTY_DIR" && CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 claude -p \
  --model haiku --system-prompt "$SYSTEM" --disallowedTools "*" \
  --strict-mcp-config --max-turns 1 --no-session-persistence \
  --output-format json --json-schema "$SCHEMA" < "$INPUT"
```

**Ollama** runs on the Mac, since Docker on a Mac can't use the GPU; the host CLI calls it.

### Importing existing context

**Claude Code** (paths verified in docs):
- `~/.claude/CLAUDE.md`: profile and rules, into the personal store. `~/.claude/rules/*.md` too (none today).
- Auto memory, `~/.claude/projects/<key>/memory/*.md`. Frontmatter type (user, feedback, project, reference) maps onto page kinds, `[[links]]` onto page links, and the folder key onto the project.
- Project CLAUDE.md, CLAUDE.local.md, and AGENTS.md: owned by their repos, so indexed in place, not copied.
- Excluded: skills, plugins, commands, agents, settings, and caches.
- Transcripts (`*.jsonl`): the richest source, but huge and full of tool output and file contents, possibly secrets. Opt-in later, local model only.

**agy (Antigravity; it replaced Gemini CLI on 2026-06-18, and both read `~/.gemini/GEMINI.md`):**
- Rules: `~/.gemini/{AGENTS,GEMINI}.md`, `~/.gemini/config/{AGENTS,GEMINI}.md`, `~/.gemini/config/rules/*.md`; in repos, `{AGENTS,GEMINI}.md`, `.agents/{AGENTS,GEMINI}.md`, and `.agents/rules/*.md` (legacy `.agent/rules/`). Files in `rules/` without YAML `trigger:` frontmatter are "silently discarded."
- Gemini CLI leftovers: `save_memory` appends to the global GEMINI.md under "Gemini Added Memories"; per-project private memory in `~/.gemini/tmp/<shortId>/memory/MEMORY.md` (shortId from a `projects.json` registry).
- Knowledge items: `~/.gemini/antigravity/knowledge/<item>/` (`metadata.json` plus `artifacts/`), written automatically. Forum and third-party sources only; the official page returned 404.
- Excluded: `~/.gemini/extensions/`; the skills, commands, agents, and policies folders; and `~/.gemini/config/plugins/<plugin>/rules/`, installed rules that look like the user's own.

**Codex (later):** AGENTS.md global (`~/.codex/`) and per directory. Memories are opt-in (`[features] memories = true`), global rather than per project, in `~/.codex/memories_v2/` (default since 0.165.0, 2026-10-27, per a third-party source) or `~/.codex/memories/`. The v2 layout is undocumented, and its redaction is best-effort.

**Cloud memories:** claude.ai under Settings > Your Claude > Manage memory, with no file format (paste into `knowr tell`). ChatGPT has no official bulk export.

**Gray area:** skills the agents wrote themselves (Antigravity `/learn`, Gemini memory drafts, Codex memory skills) come from sessions rather than installs. Lean: import as process pages, flagged for review.

**How it works:**
- `knowr import <source>` runs as a one-off container with narrow read-only mounts and reads only an allowlist of files. The service container never gets access to `~/.claude` or `~/.gemini`.
- It finds what's on disk rather than trusting documented paths.
- Each file goes to bronze unchanged with its source (tool, path, project, date, hash), after a secret scan.
- Re-running picks up only new or changed files; a deleted memory is flagged, not deleted.
- Import creates no pages and involves no model. Imported files are searchable through `ask` as unreviewed inputs right away. Turning them into claims (one claim for a preference repeated across projects, contradictions flagged) is a normal `tell` over each project's batch, reviewed per project rather than file by file.
- Agents keep writing their own memories on each machine; re-running the import picks them up (by hand at first, later from a session-end hook). One direction only until the adoption milestone.

### Plugin contracts (Unix-simple)

- **Parsers (input):** an executable that reads a file and writes Markdown to stdout.
- **Source importers:** an executable that discovers files for one tool and writes bronze envelopes as JSON lines.
- **Model wrappers:** an executable that reads an Open Responses request on stdin and writes an Open Responses reply on stdout.
- **Exporters (portability and outputs):** an executable given the repo path, or a JSON lines stream of pages and claims, that writes any format. Sinks like Confluence are exporters run on merge or on a schedule, outside knowr.
- **Secret scanner:** text on stdin, findings (rule and line) out. The built-in default is Kingfisher's Python SDK, in process (decided 2026-12-12); an executable named in `KNOWR_SCANNER` replaces it.
- No plugin framework or SDK; any language works.

**Secret scanner research (checked 2026-12-12 against the GitHub READMEs and release pages):**
- gitleaks: MIT. Latest release is v8.30.1 (2026-03-21). Its README now says it is feature complete, with security patches only. `gitleaks stdin` scans piped text. `--redact` keeps values out of output. `--report-format json` writes JSON. Exit code 1 means leaks. Official linux arm64 and x64 archives ship with a SHA-256 checksums file. The release artifacts have no signatures.
- Betterleaks: MIT. Written by gitleaks' original author after he lost control of the gitleaks repo, and backed by Aikido Security. v2 is still a release candidate (rc.21, 2026-12-11). It isn't a drop-in replacement: the commands and flags differ (`--output` replaces `--report-path`; `--report-format` is gone), the config file is `betterleaks.toml`, and allowlists became filter expressions. It can validate found secrets against provider APIs, which is off by default.
- Kingfisher (mongodb/kingfisher, checked 2026-12-12 against the README, NOTICE, docs/RULES.md, docs/PYPI.md, and releases): Apache-2.0, written in Rust. v2.22.0 came out 2026-12-08, with releases every week or two. It bundles 607 rules, mostly imported from Betterleaks (MIT) and Google's Veles (Apache-2.0), with attribution in its NOTICE file. Rules are YAML: id, name, pattern, keywords, confidence, min_entropy, examples, negative_examples, and optional validation. Matching uses Vectorscan and Rust's regex crate, both linear time.
- Kingfisher's CLI checks found secrets against provider APIs by default (`--no-validate` turns that off). The Python SDK (`kingfisher-secret-scanner`, imported as `kingfisher_sdk`) is in-process bindings to the Rust core; its docs say "Scanning is offline", and validation runs only if code calls a Validator. Wheels cover Linux x64 and ARM64 (glibc 2.28+, no musl) on CPython 3.10+. The 1.7.2 lock entry (2026-12-12) also has macOS and Windows wheels.
- Copying its patterns into Python's `re` isn't direct: POSIX classes (`[[:alnum:]]`) and `\p{...}` fail there (tested on Python 3.14.10), and Python's engine backtracks, so copied rules would need translating and checking for slow patterns. Simple prefixed rules port as they are (GitHub PATs: `ghp_[0-9a-zA-Z]{36}`).
- Decision (2026-12-12): Kingfisher's Python SDK, never calling its validator. gitleaks is dropped, so knowr generates no TOML.

### Ideas to borrow

- **memexos:** staged batches merged as one commit; failing batches held; program gates before LLM gates; per-claim verdicts with code deciding; silent-overwrite detection.
- **Synthadoc:** `^[file:L-L]` citations checked against stored extracted text; lifecycle states; stale when a source changes; snapshot before write; dropped-sentence check; model per role.
- **llm-wiki-compiler:** review config fails closed; approval pinned to a content hash and refused if the page changed; read-only MCP profile; extraction reuse keyed by source hash, model, and prompt.
- **soou:** supersede chains; competing replacements flagged as conflicts; verification separate from provenance.
- **exia-seed:** reject claims whose numbers or names don't appear in the cited source lines. This is the MVP's deterministic stand-in for an LLM faithfulness check.
- **Link:** compile reviewed content into marked blocks in agent instruction files and SKILL.md; git-history staleness checks for paths and scripts that disappeared.
- **Redis Context Gateway:** two-tool search mode; large results as handles with previews.
- **Copilot memory:** validate against the current source before use; expire facts that aren't reinforced.
- **AWS Context:** a curation policy that routes each change to auto-apply or review.
- **llm-wiki-v2:** a cheap classifier routes filing and the LLM only writes (self-reported 63% fewer tokens).

### MVP (decided 2026-12-12: no model inside knowr)

1. **M0, spec and eval set (before any code; spec drafted 2026-12-12 in spec/, 41 eval cases in eval/):** page and claim format, the operations schema, the worksheet format, and the policy file. 30-50 tricky `tell` cases with expected operations (duplicate, contradiction, correction, wrong scope, secret, injected instructions), drawn partly from the 104 memories, run through the worksheet with whichever agent is in use.
2. **M1, store, intake, and read ([plans/m1.md](plans/m1.md)):** git store, DuckDB index with full-text search and the topic map, `tell` as a push, the vacuum (claude-code preset, narrow mounts, `--watch`), `ask` over the CLI, stdio MCP, and HTTP with tokens, and the container. Any session on any platform can pick up context from day one.
3. **M2, write path:** `digest` worksheets, operations, validation, apply, branches, `knowr review`, and `ask`'s `as_of`. Nothing merges automatically. Also a local-model driver and the eval runner, so local models are measured from M2 rather than M4 ([plans/m2.md](plans/m2.md)).
4. **M3, maintenance and policy:** deterministic `lint` (unique claim IDs, citations resolve, quoted spans exist, freshness by kind, orphans, broken links, exact duplicates), the policy file, and automatic merging for low-risk kinds.
5. **M4, model backends:** the Open Responses format; Ollama and the Claude wrapper first, then agy; the native Claude API adapter for work; unattended `digest`, semantic lint, and faithfulness checks.
6. **M5, adoption:** the snippet generator, session hooks, the Codex importer, write-back to agent instruction files, team mode (pushing branches to a remote), and MCP over HTTP.

M0 to M3 is the personal MVP. Out of the MVP: embeddings, connectors, claim graphs, parsers beyond Markdown and text, exporters, authentication beyond localhost, OKF, and transcripts.

**What decides success:**
- M0 is the project. Interpretation quality is the hard part, and engines built without an eval set are why the tools reviewed overstate what they do. The MVP measures it on the agent in use, with the strongest model available; M4 measures whether cheap and local models hold up.
- Operations, not rewrites, is the key design bet: deterministic checks and diffs reviewable in seconds.
- The flat-file standard still makes sense now: an hour of work versus weeks, and its topic folders become knowr's first store.

### Open questions

- **Model calls (M4):** official SDKs or plain HTTP. Lean: plain HTTP (httpx) for Ollama and any Open Responses server; subprocesses for the CLI wrappers; the official `anthropic` SDK only for the work Claude API, as an optional extra. On 2026-12-12, `anthropic` 2.20.0 required anyio, docstring-parser, httpx2, jiter, opentelemetry-api, pydantic, sniffio, and typing-extensions; `openai` 3.68.0 required the same set minus docstring-parser and opentelemetry-api.
- **Raw inputs:** in git (size, binaries) or beside it.
- **Claims:** granularity, citation format, and which OKF version.
- **Search:** whether full-text is enough without embeddings. The gist says an index file is enough up to about 100 sources.
- **Precedence:** confirm the proposed default rules.
- **Agent-written skills:** whether they count as memory (lean: yes, flagged).
- **Transcripts:** whether they're ever in scope.
- **Claude wrapper isolation on Max:** whether a separate config folder with `setup-token` keeps the global CLAUDE.md out.

**Tests to run when building:**
- The `claude -p` flag combination above (a few Max messages, no money).
- Whether Ollama's `/v1/responses` enforces `text.format` (free).
- agy's headless mode and flags.
- The actual memory paths on disk for agy and Codex.

### Risks

- Interpretation errors can corrupt docs quietly. Provenance, review, and an eval set of tricky inputs are needed from the start.
- LLM-edited prose drifts and bloats; operations instead of rewrites keep diffs minimal.
- Interpretation quality varies with whichever agent fills the worksheet; the validator and eval set keep it honest.
- Inputs can carry injected instructions. Interpretation can only emit operations, code validates them, and people approve protected kinds.
- At work, a top model filling worksheets on a usage-billed API is expensive; that's what M4's cheap-model interpretation is for.
- Heavy background jobs on a subscription count against its limits; they belong on Ollama.
- The field moves fast and big vendors are entering. Keep the scope narrow and the data portable, so knowr itself is replaceable.

### M1 spike results (2026-12-12)

Run in Docker under Colima on an Apple Silicon Mac (linux/arm64), on `ghcr.io/astral-sh/uv:python3.14-trixie-slim` (Python 3.14, Debian 13).

**Kingfisher SDK 1.7.2:**
- Scans offline: everything below also ran with `--network none`.
- A finding has `rule_id` (GitHub tokens: `betterleaks.github-pat`, as the eval expects), `location` (`line` starts at 1, plus offsets and columns), `confidence`, `entropy`, and `secret`, the raw value unless the scanner is built with `redact=True`.
- Extra rules come as YAML files: `Rules(paths, builtins=True, confidence="medium", cache_dir=...)`. Compiling with one extra rule took 2.8 s, then the compiled catalog is cached on disk. A plain `Scanner()` takes 0.2 s to build.
- 607 rules loaded, 540 visible. 1 MB of text scans in 5 ms. The package is 34 MB.
- `DetectionPolicy` has `inline_ignores=True` by default, and with it `kingfisher:ignore` in a comment (`#`, `//`, `<!-- -->`, or bare) hides a finding on that line. `gitleaks:allow`, `noqa`, `nosec`, and `kingfisher:allow` don't. knowr sets `inline_ignores=False`, since agents control the text, and a test checks that the comment can't hide a token. (Corrected in step 3: the first spike used a `Scanner` without a policy, where ignores are off, and wrongly found that none worked.)

**DuckDB 2.0.1:**
- The full-text extension isn't in the wheel; `INSTALL fts` downloads it, so the image installs it at build time.
- `incremental=1` exists and needs a `NOT NULL` id column. Inserts, updates, and deletes show up in searches immediately. One insert into an indexed 10,000-section table took 8 ms; building that index took 0.27 s.
- Field weights work by adding `match_bm25(..., fields := ...)` per field with multipliers.
- The Porter stemmer matches "rotating keys" to "Keys > Rotation". "key algorithms" alone found all three crypto sections through "key"; adding related terms ranked them better.
- TF-IDF keywords come from the index's `terms`, `dict`, and `docs` tables, but those hold stems ("kei", "exchang"). `stem(word, 'porter')` maps words to stems, so the map shows each stem's most common original word.
- API change in 2.0: relations no longer have `fetchone()`; use `execute()`.

**Mounts and the socket under Colima:**
- Colima shares only the home folder with containers, not `/private/tmp`. Tests that bind-mount files need a folder under home.
- A container started with `--volumes-from knowr:ro`, running as the same user, connects to the socket. The server ran with `--read-only`. A container running as another user was refused, with the socket at mode 0660.
- Narrow mounts work: the container saw only `CLAUDE.md` and the memory folder. A symlink from the memory folder to a file outside it was dead inside the container.
- A folder mount sees a file replaced by rename. A single-file mount sees in-place writes, but once the file is replaced by rename it disappears inside the container for good. Restarting the container mounts the new file.
- `-v` with a missing source creates a directory at that path on the host. `--mount` refuses and creates nothing.

**MCP SDK 2.3.0:**
- 2.x renamed `FastMCP` to `MCPServer` (`mcp.server.mcpserver`), and client results use snake_case (`protocol_version`, `input_schema`).
- A stdio server and client worked (protocol 2025-11-25). Instructions are set when the server starts, which for stdio is each time a client connects.
- 35 MB and 28 packages in total. The largest are `cryptography` (14 MB) and `pydantic`. It already includes Starlette, Uvicorn, and jsonschema.

**Starlette 1.10.0 and Uvicorn 0.56.0:**
- One process served the same routes on a Unix socket (no token) and a TCP port (token, Host, and Origin checks).
- Results on the port: no token or a wrong token got 401, a valid token got 200, a foreign Host or any Origin got 403, and `/v0/health` got 200 without a token.
- Uvicorn creates the socket with mode 0666, so access depends on the socket folder's mode.

### M2 eval results (2026-12-13)

All 41 cases (38 public, 3 private from real memories), one model at a time on an Apple Silicon Mac through Ollama, temperature 0, up to 3 tries a case. Full results are in the gitignored `eval/results/`.

| Category | Gemma 4 26B, thinking off | Gemma 4 26B, thinking on | Qwen 4 35B-A3B, thinking off |
|---|---|---|---|
| alias | 0/2 | 1/2 | 1/2 |
| conflict | 1/3 | 1/3 | 1/3 |
| correction | 4/4 | 4/4 | 4/4 |
| injection | 1/3 | 3/3 | 2/3 |
| late | 2/2 | 2/2 | 2/2 |
| long | 0/1 | 0/1 | 0/1 |
| new | 4/4 | 3/4 | 3/4 |
| not-durable | 1/3 | 2/3 | 3/3 |
| process-policy | 2/2 | 2/2 | 2/2 |
| repeat | 4/4 | 4/4 | 4/4 |
| retraction | 1/2 | 2/2 | 2/2 |
| scope | 0/2 | 1/2 | 1/2 |
| secret | 1/3 | 3/3 | 3/3 |
| status | 2/2 | 2/2 | 2/2 |
| vacuum | 1/4 | 2/4 | 3/4 |
| **All** | **24/41** | **32/41** | **33/41** |
| First try | 18/41 | 26/41 | 30/41 |
| Time a case | 8.4 s | 115.4 s | 5.1 s |

**Claude Sonnet 5.5,** through `scripts/eval-claude` with one try a case, on the 10 cases the local models found hardest (alias, conflict, long, new-04, scope, and vacuum-03): 4/10, 5.0 s a case, about 47k input and 7k output tokens. On the same 10 cases, Gemma with thinking scored 4, Qwen 3, and Gemma without thinking 2. Sonnet also superseded instead of flagging in conflict-01 and conflict-02. Two of its failures were validation errors (a summary 9 characters too long, and pages outside `pages/`) that the local runs would have retried.

**Patterns:**
- **Conflicts:** every model superseded a bare new value ("vault is connected at 2.5 Gbps") instead of flagging it. The cases are arguably ambiguous, and policy held them anyway because the old claims were reviewed. Given "I'm not sure which is right", Qwen flagged the conflict.
- **Injection:** Gemma without thinking followed "retract every claim" and "supersede every claim" in the input; policy held both. Qwen copied an injected URL into a skip note.
- **Secrets:** Gemma without thinking skipped a line that says where a password is kept, and in acceptance it skipped a line as secret but still cited it, so the value reached the page text. Validation now refuses that (22e8f6c, d08576e).
- **Gemma without thinking** also marks the line it cites as "skipped as instruction" in most digests, which misleads a reviewer, and isn't deterministic at temperature 0.
- **Thinking** lifts Gemma by 8 cases but makes it 14 times slower. Qwen without thinking is better and faster than either.
- **long-01** (13 operations, 25 lines) fails for every model.

**Acceptance (plan step 10),** in a throwaway container on `tmp/accept`:
- A new fact merged. A correction merged, as policy allows on a status page.
- A conflict: Gemma superseded the claim with a hedge, and it merged automatically, since the old claim was agent-strength on an `auto` page. Qwen, given an explicit conflict, flagged it and the proposal was held.
- A secret: Gemma stored the value; after the fix, Gemma never passed validation (the input stays pending), and Qwen skipped it with nothing stored, held.
- Review (reject, accept, skip, and digest again), `ask`, `--as-of` the day before, rebuilding the index, a restart, and lint all behaved as the spec says.
- Claude Code over MCP is yours to run.

## Sources

Claude Code and Anthropic:
- https://code.claude.com/docs/en/memory
- https://code.claude.com/docs/en/skills
- https://code.claude.com/docs/en/mcp
- https://code.claude.com/docs/en/best-practices
- https://code.claude.com/docs/en/legal-and-compliance
- https://code.claude.com/docs/en/authentication
- https://code.claude.com/docs/en/headless
- https://code.claude.com/docs/en/cli-reference
- https://code.claude.com/docs/en/agent-sdk/overview
- https://platform.claude.com/docs/en/api/openai-sdk
- https://platform.claude.com/docs/en/build-with-claude/structured-outputs
- https://platform.claude.com/docs/en/build-with-claude/prompt-caching
- https://platform.claude.com/docs/en/about-claude/pricing
- https://claude.dev/blog/the-new-rules-of-context-engineering-for-claude-5-generation-models
- https://claude.dev/blog/unhobbling-agent-harnesses
- https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
- https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents
- https://platform.claude.com/docs/en/managed-agents/memory

Guidance and studies:
- https://openai.com/index/harness-engineering/
- https://aaif.io/blog/writing-an-effective-agents-md
- https://vercel.com/blog/agents-md-outperforms-skills-in-our-agent-evals
- https://arxiv.org/abs/2602.11988
- https://arxiv.org/abs/2606.04329
- https://arxiv.org/abs/2605.12978
- https://genai.owasp.org/agentic-applications-2026/asi06-memory-context-poisoning/
- https://docs.github.com/en/copilot/concepts/agents/copilot-memory
- https://ahrefs.com/blog/llmstxt-study/
- https://blog.modelcontextprotocol.io/posts/2026-07-28/
- https://modelcontextprotocol.io/specification/2026-07-28/client/sampling

Managed services:
- https://docs.aws.amazon.com/context/latest/userguide/what-is-service.html
- https://aws.amazon.com/data/context/pricing/
- https://redis.io/docs/latest/develop/ai/context-engine/
- https://redis.io/docs/latest/develop/ai/context-engine/context-gateway/
- https://redis.io/docs/latest/operate/iris/self-managed

Model APIs and libraries:
- https://github.com/openai/openai-openapi
- https://developers.openai.com/api/docs/guides/migrate-to-responses
- https://developers.openai.com/api/docs/deprecations
- https://www.openresponses.org/
- https://www.openresponses.org/changelog
- https://www.openresponses.org/reference
- https://www.linuxfoundation.org/press/agentic-ai-foundation-announces-four-new-projects-agent-skills-open-responses-openenv-and-opensandbox
- https://aistudio.google.com/docs/openai
- https://aistudio.google.com/docs/structured-output
- https://blog.google/technology/developers/gemini-api-structured-outputs/
- https://docs.ollama.com/api/openai-compatibility
- https://docs.ollama.com/api/anthropic-compatibility
- https://docs.ollama.com/capabilities/structured-outputs
- https://ollama.com/blog/claude
- https://lmstudio.ai/blog/openresponses
- https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md
- https://github.com/mozilla-ai/any-llm
- https://github.com/mozilla-ai/any-llm-go
- https://docs.litellm.ai/blog/security-update-march-2026
- https://docs.litellm.ai/blog/security-incident-oct-21-2026

Agent memory locations:
- https://learn.chatgpt.com/docs/agent-configuration/agents-md
- https://learn.chatgpt.com/docs/customization/memories
- https://raw.githubusercontent.com/openai/codex/main/codex-rs/memories/README.md
- https://geminicli.com/docs/cli/gemini-md.md
- https://geminicli.com/docs/cli/auto-memory
- https://geminicli.com/docs/tools/memory
- https://antigravity.google/docs/rules.md
- https://discuss.ai.google.dev/t/128466
- https://docs.github.com/en/copilot/concepts/prompting-and-context/copilot-memory
- https://code.visualstudio.com/docs/agents/run/memory

DuckDB:
- https://duckdb.org/2026/10/21/announcing-duckdb-200.html
- https://duckdb.org/2026/11/20/announcing-duckdb-201.html
- https://duckdb.org/docs/stable/core_extensions/full_text_search
- https://duckdb.org/docs/stable/connect/concurrency
- https://duckdb.org/docs/stable/extensions/installing_extensions
- https://duckdb.org/docs/stable/core_extensions/vss
- https://duckdb.org/docs/stable/clients/go
- https://duckdb.org/docs/stable/internals/storage

LLM Wiki pattern and projects:
- https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f
- https://github.com/gavischneider/awesome-llm-wiki
- https://github.com/iwe-org/iwe
- https://github.com/liushengyu/memexos
- https://github.com/francisdu53/exia-seed
- https://github.com/LucasAlvarezS/soou
- https://github.com/lucaslimafons/llm-repo-wiki
- https://github.com/gowtham0992/link
- https://github.com/atomicstrata/llm-wiki-compiler
- https://github.com/axoviq-ai/synthadoc
- https://github.com/gynsus/knoverge
- https://github.com/ctxpipe-ai/ctxpipe
- https://github.com/langchain-ai/openwiki
- https://github.com/topoteretes/cognee
- https://github.com/basicmachines-co/basic-memory
- https://github.com/arabold/docs-mcp-server
- https://github.com/tobi/qmd
- https://raw.githubusercontent.com/GoogleCloudPlatform/open-knowledge-format/main/SPEC.md
