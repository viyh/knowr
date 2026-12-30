# Sharing

A shared space is a named set of pages that a person picks from their devices' own spaces. The pages stay where they are, and the space follows them. A device with a knowr of its own sends nothing to a space, and gets nothing from it, until someone accepts the space there.

## A shared space

`shared.yaml` in the data folder (mode 0600) has each one that this knowr keeps, as [`shared.schema.json`](../src/knowr/schemas/shared.schema.json) describes: an ID like any space's (`s_` and 12 letters and digits), a name, a description, and when it was made. A name is letters, digits, spaces, and simple punctuation, at most 48 characters, with at least one letter or digit. No other space on this knowr has it, in capitals or not, and it can't be `me`, `user`, or `device`.

- **It has no git repo, sources, or model.** `shared/<space>/<device>.json` has what each device shares with it, as that device says it now, and nothing it said before. What the knowr on a device sends is apart from what's shared from the space that the device has here, in `<device>-linked.json`.
- **Reads** use an index in `shared/` in the cache folder, of the same kind as [a copy's](15-copies.md#the-index-of-a-copy), filled again when a part changes. A search model reads its claims.
- **Who gets it** follows the devices' permissions ([03-security.md](03-security.md#devices)): `ask` reads it, and `tell` also lets the device share pages with it. Whoever makes it is its `manager`, and only a manager changes its name, its devices, or deletes it.
- **Nobody tells or distills it.** What a client tells it is kept in the device's own space, with a note that it was told to that space, and the receipt says so (`kept_in`).
- **Nothing in it is a standing rule,** here or in a copy.

A `shared` space made with `knowr space create` is a git space that its devices tell directly ([04-store.md](04-store.md#whose-a-space-is)). Devices share no pages with it.

## What's shared

A device shares pages of its own space, each with its subpages: `kiln-app.md`, and everything in `kiln-app/`. A `policy` page can't be one.

- **Their current claims** go, word for word: each one's ID, text, strength, the date it was recorded, and its valid time, under the page's path, title, and headings.
- **Never** a source, a note, a file's path, what a claim said before, or a page's other text.
- **Left out:** standing rules, archived claims, claims whose `valid_until` has passed, and those in which something, their page's title and headings included, looks like a secret by the rules of the device's own space. How many looked like a secret is shown.
- **Email addresses and phone numbers** are redacted, in a page's path, title, and headings too ([03-security.md](03-security.md#personal-data)). In a path, the marker is words joined by hyphens, such as `redacted-phone-number`.

`sharing.yaml` in the data folder (mode 0600), as [`sharing.schema.json`](../src/knowr/schemas/sharing.schema.json) describes, has for a device and a space: the pages, the mode if it isn't the default, each claim that's shared, with the SHA-256 of the line that the space got and the path, title, and headings that it's under there, and the claims kept back. While it can't be read, nothing is shared.

**Adding pages** takes a yes to what's on them. The request has the ID of each claim to keep back, and for each one to share, the SHA-256 that it was shown with, of its line, path, title, and headings. If a claim on the pages is in neither, or changed since, it's refused with 409, and nothing is shared.

## When a page changes

`mode` says what happens to a claim that's new or changed on a page that's shared, or whose path, title, or headings changed:

| Mode | Shown as | What it does |
|---|---|---|
| `automatic` | Automatic | It goes to the space |
| `ask_first` | Ask first | It waits until the device's user shares it |
| `off` | Off | It stays, and nothing waits |

`sharing.mode` in `config.yaml` is for every device and space where nothing else is set, and `automatic` by default.

- **A claim from another page** waits in `automatic` too, until it's shared: one that was on a page the device doesn't share there, or that replaced one that was, or that one was merged into. For a claim that's shared already, only what happened since counts.
- **While a change waits,** or in `off`, the space keeps the text that was shared before, under the path, title, and headings that it had.
- **A page's new title** goes with the first claim that's shared under it.
- **A change to `automatic`,** for a space or as the default, that would let go what was held back answers 409 with what would go in `confirm`, and is made once it's sent again with `confirm: true`. For the default, that's what the user's own devices hold back. A device of someone else's that holds something back keeps the mode it has now, as one of its own.
- **A claim that goes from the page** goes from the space, in every mode.
- **A claim that's kept back** stays back in every mode, and goes from the space if it was shared. So does whatever replaces it, or is merged with it, until that's shared itself.
- **What waits** isn't kept anywhere: it's what's on the pages that isn't shared or kept back.
- **A page that's renamed** is followed if everything on the page it became was shared or kept back already. Otherwise it's shown as gone, with the pages that its claims are on now, and the space has nothing from it.
- **What was decided goes** with its claim, once the device's own space has nothing of it, and with the device or the space.

A round runs every minute, and when any of this is changed. In read-only mode, nothing is shared until it's off.

Only the device's user, signed in, can see and change what it shares ([12-interfaces.md](12-interfaces.md#local-socket)).

## Several devices

The space has each page once, by its path. If more than one device shares it, each one's sections are under a heading with its name, `From laptop2`, and nothing merges them. A claim that two of them have, by its ID, is there once. Each claim's source says which device it's from.

A device finds what it shared in its own space, so when it searches all its spaces, the same from a shared one is left out ([10-ask.md](10-ask.md#several-spaces)).

## Accepting

A knowr that's linked to another one ([15-copies.md](15-copies.md#links)) is offered each space that its device can `ask` there, of kind `user` or `shared`. Until someone there accepts one, neither side has anything of the other's:

- **The knowr that keeps the space** refuses its copy, and pages for it, to a link whose device hasn't accepted it. The answer is kept in `devices.yaml`, as `answer` with the device's permissions in the space.
- **The knowr on the device** doesn't ask for the copy, or send pages. The answer is kept in `links.yaml`, in `accepted` or `declined`.

`GET /v0/spaces` lists the offers apart from the spaces, for a client of type `link`: each one's ID, name, kind, description, the device that keeps it, the permissions, how many pages and claims it has, and the answer so far. No title, path, or text is in it.

- **Accepting** (`POST /v0/admin/sharing/answer`) needs an administrator of the knowr on the device. That knowr tells the other one (`POST /v0/answer`), then gets the copy. If the other one is away, the space stays offered.
- **Pages added later** need no further yes.
- **Declining,** or leaving a space that was accepted, deletes the copy, what the device shared there, and its picks. If the other knowr is away, it's told in a later round. A space that was declined can be accepted later.
- **A space that's taken away** and given again is offered again.
- **A yes is for one link.** The knowr that keeps the space forgets a device's answers when its client of type `link` is removed, gets a new token, or is joined by another.
- **When only one side has a yes,** nothing goes. A knowr that's given a space it doesn't have as accepted, such as after it was restored from a backup, says so (`offered`, or `declined`). The other one then forgets the yes, takes out what the device shared there, and offers the space again.
- **A device whose agents use this knowr directly** isn't asked, since nothing goes to another knowr.

- **A yes is for one link.** The knowr that keeps the space forgets a device's answers when its client of type `link` is removed, gets a new token, or is joined by another.
- **When only one side has a yes,** nothing goes. A knowr that's given a space it doesn't have as accepted, such as after it was restored from a backup, says so (`offered`, or `declined`). The other one then forgets the yes, takes out what the device shared there, and offers the space again.
## Over a link

Which spaces a device shares with is in `links.yaml` and `sharing.yaml`, never only in the cache folder: without the cache, copies are fetched again, and nothing that's shared changes.

A device with a knowr of its own shares with the spaces that a linked knowr keeps, as the device that knowr runs on. Which pages, which claims, and how are all decided there, and the other knowr has only the device's permissions in the space.

Which spaces a device shares with is in `links.yaml` and `sharing.yaml`, never only in the cache folder: without the cache, copies are fetched again, and nothing that's shared changes.

- **What the other knowr says** in `GET /v0/spaces`, for each shared space that was accepted: `sharing` has why the device can't share with it (`refused`), and the SHA-256 of what it has from the device (`has`).
- **Checked before it's sent,** as [above](#whats-shared).
- **Sent** (`POST /v0/s/{space}/share`) in the link's round, before the copy is fetched, when what the other knowr has isn't what's shared now: all of the pages (`pages`), and when the device's own space last changed (`as_of`). An empty list takes everything out.
- **Checked as it arrives:** the pages have to be what a copy could have, with no `policy` page, and only the fields above are kept. The route sets which device it's from.
- **An older version is refused** with 409: one whose `as_of` is before the last one's, such as from a device that was restored from a backup. Once the device's own space changes, it's sent again.
- **While the other knowr is away,** in read-only mode, or answers 429 or a server error, nothing is lost: a later round sends what the pages say then.
- **Anything else it refuses** is a problem on the Health page of the knowr that sent it, and is sent again in the next round.
