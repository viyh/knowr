# Spaces and devices

A **space** is where knowledge is kept, and it decides who gets it. Everything knowr knows is in one space. A **device** is a laptop, a server, or anything else that your agents and vacuums run on.

| Kind of space | Who gets it | Made |
|---|---|---|
| **A device's own** | That device | With the device |
| **Your own** | All of your devices, to read; the one knowr runs on adds to it too | When you make it |
| **A shared space** | The devices picked for it | When an administrator makes it |

knowr starts with one space, `me`, which is the own space of the device it runs on. With one device, that's all you need.

With a second laptop, for example:

- **What only one laptop should get** goes in its own space. New knowledge goes there unless an agent is told otherwise.
- **Rules for every laptop** go in your own space.
- **A project you work on from both** gets a shared space, and so does a group of people ([Teams](teams.md)).

An agent can't tell that a space it doesn't get exists. Whoever administers a knowr can read everything on it, so keep what they shouldn't see on another knowr.

## Make a space

```bash
knowr space create everywhere --user
knowr space create kiln-app
```

`--user` makes your own, which all of your devices get to read, new ones too. The one knowr runs on can also add to it, and another can once you [let it](#choose-what-a-device-gets). Without it, the space is shared, and no device gets it until you pick one.

## Choose what a device gets

```bash
knowr device set laptop2 --space kiln-app --add
knowr device set laptop2 --space user --add
knowr device set laptop2 --no-space kiln-app
knowr device list
```

- **`--add` lets the agents on it add to the space.** Without it, they can only read.
- **It applies at once,** to every agent on the device. One that should have fewer gets a list of its own: `knowr client set codex-mcp-client-laptop2 --space kiln-app`.
- **A device's own space** always stays with it, and can't be given to another.
- **A new device** gets the spaces you name when you add its first agent: `knowr client add --tool codex --device laptop2 --space kiln-app`.

`knowr device rename laptop2 travel-laptop` gives a device another name, and its agents stay connected.

## Folders that other people can read

A repo that other people can read, such as a public one, isn't a place for notes from your other work. Mark its folder on each device that has it:

```bash
knowr device set laptop1 --public-folder ~/src/kiln-app
```

In a session there, or in a folder inside it, [the hooks](connecting-agents.md#hooks) add your standing rules, and only the notes that belong to that project. If knowr has none for it, they add only the rules. When you or an agent asks, `ask` still finds everything. `--no-public-folder` ends it.

## If you lose a device

`knowr device remove laptop2` stops the tokens of all its agents and its vacuum at once. What they sent stays, in the device's space too, and you can still read it.

## Where agents ask and add

- **An agent asks every space its device gets,** all at once, and each page it's given says which space it's in. Where rules disagree, the device's own come first, then a shared space's, then yours. It can also ask only one, by its name.
- **An agent adds to its device's own space,** unless it names another that the device can add to. `device` and `user` name the device's own space and yours.
- **You,** in the web UI and with `knowr`, use your [default space](maintaining.md#rename-a-space-or-choose-your-default), unless you choose another.
- **[The vacuum](vacuum.md)** collects into its device's own space, unless its `space` names another, or [its list gives a file one](vacuum.md#choose-where-files-go).
- **[The model that distills](distill.md)** works in every space, or if it's a hosted one, in those you [picked for it](distill.md#pick-what-a-hosted-model-is-sent).
