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

Open **Devices** in the user menu at the top right of the web UI, and press **Change** on one. It does everything here, and an administrator sees everyone's devices there. In a terminal:

```bash
knowr device set laptop2 --space kiln-app --add
knowr device set laptop2 --space user --add
knowr device set laptop2 --no-space kiln-app
knowr device list
```

- **`--add` lets the agents on it add to the space.** Without it, they can only read.
- **It applies at once,** to every agent on the device. One that should have fewer gets a list of its own: `knowr client set codex-mcp-client-laptop2 --space kiln-app`.
- **A device's own space** always stays with it, and can't be given to another.
- **A new device** gets the spaces you pick when you [approve it](connecting-agents.md#from-another-computer): your own, unless you say otherwise, and only to read.

`knowr device rename laptop2 travel-laptop` gives a device another name, and its agents stay connected.

## Folders that other people can read

A repo that other people can read, such as a public one, isn't a place for notes from your other work. Mark its folder on each device that has it:

```bash
knowr device set laptop1 --public-folder ~/src/kiln-app
```

In a session there, or in a folder inside it, [the hooks](connecting-agents.md#hooks) add your standing rules, and only the notes that belong to that project. If knowr has none for it, they add only the rules. When you or an agent asks, `ask` still finds everything. `--no-public-folder` ends it.

Give the folder's real path, as `pwd -P` prints it there. A session that opens it through a link, or with other capitals, counts too.

## Keep copies for when the other knowr is off

A laptop with a knowr of its own can keep read-only copies of the spaces that another knowr gives it, and answer from them while that one is off or out of reach. It has to reach the other one [over HTTPS](https.md) to get them.

1. On the laptop, link to that knowr, which shows a code:

   ```bash
   knowr link https://knowr.example.com --rules
   ```

2. On the computer with the other knowr, type the code within 10 minutes, under **Devices** in the web UI's user menu, and tick the spaces that the laptop can read. In a terminal, that's `knowr device approve CODE --space user --space kiln-app`.

- **`--rules`** makes rules in the copies apply to the laptop's agents. Without it, they're notes like any other.
- **A certificate that you made yourself,** or one from a private authority, needs `--ca-file FILE`, with that certificate or the authority's. knowr runs in a container, which can't see what the laptop trusts.
- **The copies are of every space the laptop can read there,** so [change those](#choose-what-a-device-gets) to change what's copied.
- **Where nobody can type a code,** make a token with `knowr client add copy --type copy --device laptop2` on the computer with the other knowr. Keep it in a file that only you can read, and add `--token-file FILE`.
- **Copies follow within a minute** while the other knowr answers. What's erased there, or taken from the laptop, is deleted here too.
- **They're only for reading.** Add and change things on the knowr that keeps the space.
- **An old copy says so.** After a week without reaching the other knowr, answers from a copy give its age.
- **No model distills them,** but the laptop's [search model](search.md) reads them, so with a hosted one, their claims are sent to it.
- **A device's own space** is never copied.
- **`knowr link`** lists the links, and the Health page says when each last answered. `knowr link https://knowr.example.com --remove` deletes one, with its copies.

Agents on the laptop ask the copies along with the laptop's own spaces, unless they name one.

## An example: two laptops

laptop1 keeps the knowledge. laptop2 has a knowr of its own, so it works on a train too, and links to laptop1's, which it has to reach [over HTTPS](https.md).

1. **On laptop1,** make a space for what goes everywhere, and one for a project that both work on:

   ```bash
   knowr space create everywhere --user
   knowr space create kiln-app
   knowr device set laptop1 --space kiln-app --add
   ```

2. **On laptop2,** link to it, which shows a code. With [a certificate that you made](https.md), add `--ca-file ~/knowr.crt`:

   ```bash
   knowr link https://knowr.example.com --rules
   ```

3. **On laptop1,** open **Devices** in the web UI's user menu, type the code, and tick `kiln-app`. `everywhere` is ticked already, since it's your own space.

4. **Add a rule for both** on laptop1. Once it's [distilled](distill.md), agents on laptop2 follow it within a minute:

   ```bash
   echo "Indent with tabs." | knowr tell - --space everywhere
   ```

| What | Kept on | Agents on laptop1 | Agents on laptop2 |
|---|---|---|---|
| laptop1's own space | laptop1 | Read and add | Can't see it, or tell that it's there |
| `everywhere` | laptop1 | Read and add | Read |
| `kiln-app` | laptop1 | Read and add | Read |
| laptop2's own space | laptop2 | Can't see it, or tell that it's there | Read and add |

- **To take a project from laptop2,** run `knowr device set laptop2 --no-space kiln-app` on laptop1. Its copy is deleted the next time laptop2 connects.
- **What laptop2 learns stays there.** For both to have it, add it on laptop1.
- **If laptop2 needs to add to the shared spaces,** leave out its own knowr, and [connect its agents to laptop1's](connecting-agents.md#from-another-computer). They then need laptop1 to be on.

## If you lose a device

**Remove** on the Devices page, or `knowr device remove laptop2`, stops the tokens of all its agents and its vacuum at once. What they sent stays, in the device's space too, and you can still read it. A knowr on it can't fetch copies any more, and deletes the ones it has the next time it connects.

## Where agents ask and add

- **An agent asks every space its device gets,** all at once, and each page it's given says which space it's in. Where rules disagree, the device's own come first, then a shared space's, then yours. It can also ask only one, by its name.
- **An agent adds to its device's own space,** unless it names another that the device can add to. `device` and `user` name the device's own space and yours.
- **You,** in the web UI and with `knowr`, use your [default space](maintaining.md#rename-a-space-or-choose-your-default), unless you choose another.
- **[The vacuum](vacuum.md)** collects into its device's own space, unless its `space` names another, or [its list gives a file one](vacuum.md#choose-where-files-go).
- **[The model that distills](distill.md)** works in every space, or if it's a hosted one, in those you [picked for it](distill.md#pick-what-a-hosted-model-is-sent).
