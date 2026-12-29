# Sharing

A shared space is for one project, and has its name. What a device's own space says about that project goes there by itself, so nobody names a space, and agents do nothing different.

## What's shared

knowr puts each claim on the page of what it's about ([08-operations.md](08-operations.md)), so a project's page has what's known about it, wherever that came from.

- **The project's pages** are the ones with the space's name, `<name>.md` and everything in `<name>/`, of any kind but `policy`, in the device's own space.
- **Their current claims** go: each one's text, with its valid time if it has one, on a line of its own, in the order they were recorded. Standing rules don't, nor claims whose `valid_until` has passed.
- **Never** a source, a note, a path, a claim's ID, a page's other text, or what a claim said before.
- **A claim that looks like it has a secret** by the space's rules is left out. The space's `personal_data` settings redact the rest, and with nobody to ask, `approve` redacts too ([03-security.md](03-security.md#personal-data)).

## Which spaces

Every minute, knowr looks at each device whose own space it keeps, and each `shared` space that the device gets. The project's page goes there, as far as [how the device shares](#how-a-device-shares) lets it, when all of these are so:

- The device has `tell` there, and its user's role allows it.
- The space wasn't made with `--team` (`team` in its `space.yaml`), and no other user has a role in it.

## How a device shares

`mode` is one of three, for a device in a space:

| Mode | Shown as | What it does |
|---|---|---|
| `automatic` | Automatic | What's on the project's page goes there by itself |
| `ask_first` | Ask first | A new or changed claim waits until the device's user shares it |
| `off` | Off | Nothing more goes there, removals neither. What was shared stays |

`sharing.mode` in `/data/config.yaml` is for every device and space where nothing else is set, and `automatic` by default. The rest is in `/data/sharing.yaml` (mode 0600), as [`sharing.schema.json`](../src/knowr/schemas/sharing.schema.json) describes: for a device and a space, its mode, the claims that are shared, each with the SHA-256 of its line, and those kept back. While either file can't be read, nothing is shared.

- **Clients on a device that isn't on `automatic`** can only `ask` in that space, whatever they and the device were given, so none can tell, distill, or send a file there. What an agent tells it goes in the device's own space, with a note that it's about that project, and the receipt says so (`kept_in`). Someone who signed in can still tell and share there.
- **What waits** isn't kept anywhere: it's what's on the page that isn't shared or kept back.
- **While a change waits,** the space keeps the text that was shared before. A removal doesn't wait.
- **A claim that's kept back** stays back in every mode, and goes from the space if it was shared. So does whatever replaces it, or is merged with it, until that's shared itself.
- **When the mode changes,** what's shared already stays so. A change to `automatic` that would share more at once says how much, and has to be confirmed.
- **Making or renaming a shared space, or letting a device tell in one,** has to be confirmed too if a device would then share something by itself. The answer to an unconfirmed request is 409, and its `confirm` lists each claim for the device's own user, and only says how many to anyone else.
- **What's decided goes** with its claim, once the device's own space has nothing of it, or with the device.

Only the device's user, signed in, can see and change these (`GET` and `POST /v0/admin/sharing`). To share a claim, a request names the SHA-256 of what they saw, and one that changed since is refused.

## One source for each device

What a device shares is one source in the space, whose versions follow the page. Its channel is `share`, and its `origin` has the preset `sharing`, the label `project-page`, the path `project page`, the device, and as `modified_at` when its newest claim was recorded. It never sets rules.

- **A new version** is stored when the text isn't what the newest one says. One that still waits gives way to it, and distilling sees only the lines that changed ([07-tell-distill.md](07-tell-distill.md)).
- **When nothing is left on the page,** a record says so, as for a deleted file.
- **A version that a person rejects** isn't stored again. The next one is, once the page changes.
- **A claim goes** once nothing it came from says it any more: each of its sources is a page that a device shares, and none of the newest versions has its line. That's checked as lines that a person took out of a file are, with the same setting, `tell.deleted` ([13-index-lint.md](13-index-lint.md#checks)). What the space was told in another way stays, and so does a claim that a person brings back with an undo.
- **Erasing** the newest version is refused, since the device still shares it. It's erased on the device first.

In read-only mode, nothing is shared until it's off.
