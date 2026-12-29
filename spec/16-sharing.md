# Sharing

A shared space is for one project, and has its name. What a device's own space says about that project goes there by itself, so nobody names a space, and agents do nothing different.

## What's shared

knowr puts each claim on the page of what it's about ([08-operations.md](08-operations.md)), so a project's page has what's known about it, wherever that came from.

- **The project's pages** are the ones with the space's name, `<name>.md` and everything in `<name>/`, of any kind but `policy`, in the device's own space.
- **Their current claims** go: each one's text, with its valid time if it has one, on a line of its own, in the order they were recorded. Standing rules don't, nor claims whose `valid_until` has passed.
- **Never** a source, a note, a path, a claim's ID, a page's other text, or what a claim said before.
- **A claim that looks like it has a secret** by the space's rules is left out. The space's `personal_data` settings redact the rest, and with nobody to ask, `approve` redacts too ([03-security.md](03-security.md#personal-data)).

## Which spaces

Every minute, knowr looks at each device whose own space it keeps, and each `shared` space that the device gets. The project's page goes there when all of these are so:

- The device has `tell` there, and its user's role allows it.
- The space wasn't made with `--team` (`team` in its `space.yaml`), and no other user has a role in it.

## One source for each device

What a device shares is one source in the space, whose versions follow the page. Its channel is `share`, and its `origin` has the preset `sharing`, the label `project-page`, the path `project page`, the device, and as `modified_at` when its newest claim was recorded. It never sets rules.

- **A new version** is stored when the text isn't what the newest one says. One that still waits gives way to it, and distilling sees only the lines that changed ([07-tell-distill.md](07-tell-distill.md)).
- **When nothing is left on the page,** a record says so, as for a deleted file.
- **A version that a person rejects** isn't stored again. The next one is, once the page changes.
- **A claim goes** once nothing it came from says it any more: each of its sources is a page that a device shares, and none of the newest versions has its line. That's checked as lines that a person took out of a file are, with the same setting, `tell.deleted` ([13-index-lint.md](13-index-lint.md#checks)). What the space was told in another way stays, and so does a claim that a person brings back with an undo.
- **Erasing** the newest version is refused, since the device still shares it. It's erased on the device first.

In read-only mode, nothing is shared until it's off.
