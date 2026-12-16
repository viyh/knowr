# Pulling in memories: the vacuum

The vacuum copies existing memories and docs into a space. It runs in its own short-lived container, which sees only what it's allowed to read:

```mermaid
---
config:
  theme: base
  fontFamily: -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif
  flowchart:
    nodeSpacing: 28
    rankSpacing: 48
    padding: 12
  themeCSS: >-
    .labelBkg { background: #5f6b80 !important; padding: 3px 9px; border-radius: 6px; }
    .edgeLabel, .edgeLabel p, .edgeLabel span { background: transparent !important; }
    .labelBkg:has(.edgeLabel:empty) { display: none !important; }
  themeVariables:
    fontSize: 15px
    primaryColor: "#3b4a73"
    primaryTextColor: "#f8fafc"
    primaryBorderColor: "#3b4a73"
    lineColor: "#8b95a8"
    clusterBkg: "#8b95a814"
    clusterBorder: "#8b95a866"
    titleColor: "#7b8598"
---
flowchart LR
  subgraph home["~/.claude on your machine"]
    claudemd("CLAUDE.md")
    rules("rules/")
    mem("projects/*/memory/")
    subgraph never["Never mounted"]
      other("settings, credentials,<br/>transcripts, skills, plugins")
    end
  end
  subgraph vac["Vacuum container, no network"]
    src("/sources/claude-code<br/>read-only")
  end
  claudemd -->|"read-only mount"| src
  rules -->|"read-only mount"| src
  mem -->|"read-only mount"| src
  src -->|"batches, over the socket"| knowr("knowr")

  classDef muted fill:#8b95a833,stroke:#8b95a866,color:#7b8598,stroke-dasharray:4 3
  class other muted

```

- **Narrow mounts.** `knowr-vacuum` mounts only the files and folders on the allowlist, each read-only. Everything else in `~/.claude` doesn't exist inside the container. The container also has no network.
- **Nothing changes at the source.** Inputs are copies; removing knowr leaves your memories as they were.
- **Only changes are sent.** Re-running sends new and changed files, compared by SHA-256. With `--watch`, it checks every minute and sends a file once it has been unchanged for five minutes, so a memory edited several times in one session arrives once.
- **Deleted files stop showing.** A memory deleted at the source is recorded as deleted, so `ask` and the hooks stop showing it. The record merges on its own, with no digest. Its earlier versions stay in git, readable by path.
- **Secrets stay out.** A file that holds a secret is refused and named in the summary with the rule and line; the rest of its batch is stored.
- **Digested on its own.** Vacuumed inputs are searchable at once, and claims made from them merge as your policy decides; set `vacuum_action: review` to hold them all for a person. Only the newest waiting version of a file is digested.

Other folders, such as a notes directory, go in a `vacuum.yaml` sources file, passed with `--sources`. To push to knowr on another machine, add `--remote https://... --token-file FILE` with a `write` token. Details are in [spec/11-vacuum.md](../spec/11-vacuum.md). Presets for agy and Codex come later.
