# Chatting with a local model

`scripts/knowr-chat` chats with an Ollama model that uses knowr. The chat starts with your standing rules and knowr's topic map, and each message gets the notes that match it, the way the [hooks](hooks.md) add them. The model can also call `knowr_ask` to search further, and `knowr_tell` to save what you ask it to keep. Notes come with each message because not every model calls a tool when it should.

It runs on the host with [uv](https://docs.astral.sh/uv/), and needs only Python's standard library:

```bash
./scripts/knowr-chat muse-glimmer-1.5:30b
./scripts/knowr-chat muse-glimmer-1.5:30b "How do I add a Python package?"
```

With no question, it starts a chat: `/clear` starts over, and `/bye` exits. What it asks and tells knowr is shown as it happens, and what it tells knowr carries the note `knowr-chat with MODEL`.

- `--space` picks the space (default: `me`).
- `KNOWR_CONTAINER` names knowr's container (default: `knowr`).
- `OLLAMA_HOST` is where Ollama answers, as Ollama reads it (default: `127.0.0.1:11434`).
