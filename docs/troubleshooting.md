# Troubleshooting

Start with the web UI's **Health** page, which says what's wrong with each part, then the logs: `docker logs knowr`, and `knowr-distill` or `knowr-vacuum` in place of `knowr`. For what an agent asked and got, use the [debug log](maintaining.md#see-what-was-used).

## knowr doesn't start

The last lines of `docker logs knowr` say why.

| It says | Do this |
|---|---|
| `knowr doesn't run as root` | Leave out `--user`, or use `--user "$(id -u):$(id -g)"` as a user that isn't root |
| `can't write to` a folder, or a folder `belongs to user` | Start knowr as the folder's owner, with `--user "$(id -u):$(id -g)"` |
| The name of a file and a setting | Correct that setting, or remove it to use the default |
| The port is already allocated (from Docker) | Stop what uses it, or [use another port](maintaining.md#change-a-port-or-another-option) |

## The web UI doesn't open

- **The page doesn't load:** knowr was started without `-p 127.0.0.1:8767:8767`. [Start it again](maintaining.md#change-a-port-or-another-option) with that option.
- **The setup link doesn't work:** it works once, within an hour. Get a new one with `knowr setup`.
- **You forgot your password:** run `knowr setup --reset`, and open the link it prints.
- **You need it from another computer:** the web UI answers only on the computer it runs on.

## An agent doesn't use knowr

- **It has no knowr tools:** check that `docker ps` lists knowr, then start a new session. An agent that starts while knowr is down gets no tools.
- **Its token doesn't work, or it never had one:** run `knowr connect AGENT --apply` again.
- **It can't distill:** agents can't until you [let them](connecting-agents.md#what-a-client-may-do).
- **It has them, but doesn't call them:** add the [hooks](connecting-agents.md#hooks), which bring in your rules and matching notes on their own.
- **Codex ignores the hooks:** run `/hooks` in Codex and trust them. It skips new and changed hooks without saying so.
- **`agy -p` refuses knowr's tools:** [allow them](connecting-agents.md#agy-in-print-mode) in its settings.
- **Claude Desktop can't find docker:** use its full path in the config, from `command -v docker`.

## What I told knowr isn't on a page

Something has to [distill](distill.md) it first. Home lists what's **Queued**.

- **No model distills:** [choose one](distill.md), or ask an agent to "distill what's waiting in knowr".
- **A model is chosen, but distilling isn't running:** run `knowr start`.
- **Distill is paused:** choose **Resume** on the Health page.
- **knowr is in read-only mode:** turn it off with the button at the top of the web UI, or `knowr read-only off`.
- **It failed every try:** it's under **Needs you** on Home, with the reason. Choose **Try again**, or use a more capable model.
- **It's waiting for you:** approve it in **Review**.
- **The model skipped it:** open the change in **Recent**. It lists the lines left out, and why.

## The model doesn't answer

- **Ollama on this computer:** use `http://host.docker.internal:11434/v1` as its URL, not `127.0.0.1`, which is the container itself. On Linux, Ollama also has to listen on more than loopback, so that a container can reach it.
- **A command-line model:** [`knowr-runner`](distill.md#a-command-line-model-on-your-computer) has to be running.
- **A new API key:** run `knowr start`, so the watcher gets the file.
- **It stopped partway through the day:** it may have reached its `daily_limit`.

## The vacuum doesn't send a file

- `knowr vacuum claude-code --dry-run` lists what it would send.
- With `--watch`, a file is sent once it has been unchanged for five minutes.
- It reads only [these files](vacuum.md#what-it-reads). After adding a folder to the list, run `knowr start`.
- A file with a password or key in it is skipped. `docker logs knowr-vacuum` names the file and the line.

## A search doesn't find something

- Try other words, or turn off **Exact** and the filters.
- If **Search** on the Health page says the model is still reading claims, searches match words, and the claims it has read.
- If searches find the wrong claims, see [Cutoffs](search.md#cutoffs).
