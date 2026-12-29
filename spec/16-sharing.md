# Sharing

A shared space is for one project, and has its name. What a device's own space says about that project goes there by itself, after one yes from the device's user, so nobody names a space, and agents do nothing different.

## What's shared

knowr puts each claim on the page of what it's about ([08-operations.md](08-operations.md)), so a project's page has what's known about it, wherever that came from.

- **The project's pages** are the ones with the space's name, `<name>.md` and everything in `<name>/`, of any kind but `policy`, in the device's own space.
- **When it has none yet,** the worksheets of the device's own space list the page it would have ([07-tell-distill.md](07-tell-distill.md#worksheet)), so what's learned about the project goes there, under the space's name. With `off`, they don't.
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
| `automatic` | Automatic | What's on the project's page goes there by itself, after [one yes](#one-yes) |
| `ask_first` | Ask first | A new or changed claim waits until the device's user shares it |
| `off` | Off | Nothing more goes there, removals neither. What was shared stays |

`sharing.mode` in `/data/config.yaml` is for every device and space where nothing else is set, and `automatic` by default. The rest is in `/data/sharing.yaml` (mode 0600), as [`sharing.schema.json`](../src/knowr/schemas/sharing.schema.json) describes: for a device and a space, its mode, the name that was [agreed to](#one-yes) (`agreed`), the claims that are shared, each with the SHA-256 of its line, and those kept back. While either file can't be read, nothing is shared.

- **Clients on a device that isn't on `automatic`** can only `ask` in that space, whatever they and the device were given, so none can tell, distill, or send a file there. What an agent tells it goes in the device's own space, with a note that it's about that project, and the receipt says so (`kept_in`). Someone who signed in can still tell and share there.
- **What waits** isn't kept anywhere: it's what's on the page that isn't shared or kept back.
- **While a change waits,** the space keeps the text that was shared before. A removal doesn't wait.
- **A claim that's kept back** stays back in every mode, and goes from the space if it was shared. So does whatever replaces it, or is merged with it, until that's shared itself.
- **When the mode changes,** what's shared already stays so.
- **What's decided goes** with its claim, once the device's own space has nothing of it, or with the device.

Only the device's user, signed in, can see and change these (`GET` and `POST /v0/admin/sharing`). To share a claim, a request names the SHA-256 of what they saw, and one that changed since is refused.

### One yes

On `automatic`, nothing goes by itself until the device's user has said yes to that for the space and the name it has. Until then, the page's claims wait as with `ask_first`, on the knowr that has the device's own space, and `asks_once` says so. What the device and its clients were given in the space isn't changed by it. These are a yes:

- **Making the space** for the device, **renaming** it, or **letting the device tell in it,** by the device's own user, on the knowr that has the device's own space.
- **Setting the device to `automatic`** for the space, or to the default when that's `automatic`.
- **Sharing the last of what waits.** Keeping it back isn't one.

Each of the first two needs to be confirmed if it would share something at once: the answer to an unconfirmed request is 409, and its `confirm` lists each claim. It counts only while the device [can share with the space](#which-spaces).

`agreed` has the name. When the space gets another in any other way, such as from another user or on a linked knowr, the device asks again. A change of the default to `automatic` isn't a yes for any space.

## One source for each device

What a device shares is one source in the space, whose versions follow the page. Its channel is `share`, and its `origin` has the preset `sharing`, the label `project-page`, the path `project page`, the device, and as `modified_at` when its newest claim was recorded. It never sets rules.

- **A new version** is stored when the text isn't what the newest one says. One that still waits gives way to it, and distilling sees only the lines that changed ([07-tell-distill.md](07-tell-distill.md)).
- **When nothing is left on the page,** a record says so, as for a deleted file.
- **A version that a person rejects** isn't stored again. The next one is, once the page changes.
- **A claim goes** once nothing it came from says it any more: each of its sources is a page that a device shares, and none of the newest versions has its line. That's checked as lines that a person took out of a file are, with the same setting, `tell.deleted` ([13-index-lint.md](13-index-lint.md#checks)). What the space was told in another way stays, and so does a claim that a person brings back with an undo.
- **Erasing** the newest version is refused while the device still shares it, since it would come back. It goes once what's in it is off the device's page, and also when the device is gone or doesn't share with the space any more: on `off`, without `tell` there, or for one with a knowr of its own, without its link.

In read-only mode, nothing is shared until it's off.

A device finds what it shared in its own space, so when it searches all its spaces, the same from a shared one is left out ([10-ask.md](10-ask.md#several-spaces)).

## Over a link

A device with a knowr of its own shares with the spaces that a linked knowr keeps ([15-copies.md](15-copies.md#links)), as the device that knowr runs on. The knowr that has the device's own space decides what goes, so [how it shares](#how-a-device-shares) with such a space is set there, and the other knowr only has the device's `tell`, which stops it.

- **What the other knowr says** in `GET /v0/spaces`, for a client of type `link`: for each shared space, `sharing` has why the device can't share with it (`refused`), which kinds of personal data are redacted there (`redact`), and the SHA-256 of what it has from the device (`has`).
- **Checked before it's sent:** a claim that looks like it has a secret by the rules of the device's own space is left out, and personal data of those kinds is redacted. The other knowr checks again as it arrives, by its own settings.
- **Sent** (`POST /v0/s/{space}/share`) in the link's round, before the copy is fetched, when the text or what the other knowr has changed: the claims, each on a line, when the newest was recorded, and when the device's own space last changed (`as_of`). An empty text says that nothing is left on the page.
- **What it becomes** there is one source, as above, with the path `linked project page`, so it's apart from what the device has in a space of its own on that knowr. The route sets where it came from, and a request that names anything else is refused.
- **An older version is refused** with 409: one whose `as_of` is before the newest one's, such as from a device that was restored from a backup. Once the device's own space changes, it's sent again. A time that's still to come counts as now.
- **While the other knowr is away,** in read-only mode, or answers 429 or a server error, nothing is lost: the next round sends what the page says then.
- **One that's refused** is a problem on the Health page of the knowr that sent it, unless a person there rejected it, and is sent again once something changes.
- **An agent on the device that tells such a space** has it kept in the device's own space, with a note that it's about that project.

The other knowr names its spaces, and the name says which project's page one gets, so a linked space needs its [one yes](#one-yes) on the device, and another after each new name.
