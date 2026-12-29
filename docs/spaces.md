# Spaces and devices

A **space** is where knowledge is kept, and it decides who gets it. Everything knowr knows is in one space. A **device** is a laptop, a server, or anything else that your agents and vacuums run on.

| Kind of space | Who gets it | Made |
|---|---|---|
| **`device`** | The one device it belongs to, which can ask it and tell it | With the device |
| **`user`** | All of your devices, which can ask it; the one knowr runs on can tell it too | When you make it |
| **`shared`** | The one knowr runs on, and the devices picked for it | When an administrator makes it |

knowr starts with one space, `me`, which is the `device` space of the device it runs on. With one device, that's all you need.

With a second laptop, for example:

- **What only one laptop should get** goes in its `device` space. New knowledge goes there unless an agent is told otherwise.
- **Rules for every laptop** go in your `user` space.
- **A project you work on from both** gets a `shared` space, and so does a group of people ([Teams](teams.md)).

An agent can't tell that a space it doesn't get exists. Whoever administers a knowr can read everything on it, so keep what they shouldn't see on another knowr.

## Make a space

```bash
knowr space create everywhere --user
knowr space create kiln-app --device laptop2
```

`--user` makes your `user` space, which all of your devices can ask, new ones too. The one knowr runs on can also tell it, and another can once you [let it](#choose-what-a-device-can-do). Without `--user`, the space is `shared`. The device knowr runs on gets it, and so does each `--device`, and they can all ask it and tell it. Email addresses and phone numbers are redacted there, unless its [approval rules](reference.md#approvals) say otherwise.

If these devices know something about a project with the space's name already, `knowr space create` lists it and asks before anything is shared. After that, they share without asking.

## What a shared space gets

Give a `shared` space the name of its project. Once you've said yes for a device, what it knows about the project goes there within a few minutes, without anyone telling it to the space:

- **It's what the project's page says** in the device's own space: `kiln-app`, and any subpages of it. Open the page to see exactly what's shared.
- **Only claims are shared,** never the notes and files they came from. What's about anything else stays on its device, and so do standing rules.
- **It follows the page.** A claim that changes on the device changes in the space, and one that goes there goes from the space, unless something else in it says the same.
- **A device shares only where it can `tell`,** so `knowr device set laptop2 --space kiln-app --allow ask` has it only ask. What it shared stays.
- **Nothing is shared by itself** in a [team's](teams.md) space, or in one where someone else has a role.

A model decides which page a claim goes on, so a private detail about the project can be on its page too. To look at each claim before it goes, use Ask first.

### Ask first, or share nothing

**Sharing** is one of three:

- **Automatic,** as above, unless you change it. It asks you once for each space and device: until then, what the device would share waits on the Review page, and once you share the last of it, the rest goes by itself. Making the space, renaming it, or letting your device tell in it is a yes too, on the knowr that has the device's own space. When someone else gives the space another name, it asks again.
- **Ask first:** each new or changed claim waits until you share it. The space keeps what it had until then. What goes from the device's page goes from the space without asking.
- **Off:** nothing more is shared. What the space has stays.

```bash
knowr sharing
knowr sharing set ask_first
knowr sharing set off --space kiln-app --device laptop2
knowr sharing approve kiln-app
knowr sharing keep kiln-app k9d2m4x
```

`knowr sharing` shows what's set, and what waits for you. Without `--space`, `set` changes it for every space where you set nothing else, and without `--device`, it's about the device that knowr runs on. `approve` shares everything that waits, or only the claims you name. `keep` keeps a claim back, with any that replaces it, and also takes back one that was shared. If the claim goes from the page and a model learns the same thing again later, that's a new claim, so on Automatic it's shared.

On a laptop with [a knowr of its own](#keep-copies-for-when-the-other-knowr-is-off), all of this is set on the laptop, since nothing leaves it before that knowr has looked. The other knowr can only stop it, by taking away the laptop's `tell`.

In the web UI, **Review** has what waits, under **To share**. **Devices** has how each device shares, with what's shared and kept back.

With Ask first and Off, the agents and the vacuum on a device can only ask the space. What an agent tells it stays in the device's own space. An `automation` client isn't on a device, so this doesn't limit one: [its own permissions](connecting-agents.md#what-a-client-may-do) do.

## Choose what a device can do

A device has permissions in each space it gets: `ask`, to find what's there, and `tell`, to add to it. Open **Devices** in the user menu at the top right of the web UI to see and change them for all of your devices, or as an administrator, for everyone's. A device opens to what it can do, the clients on it, and its settings. In a terminal:

```bash
knowr device set laptop2 --space kiln-app
knowr device set laptop2 --space user --allow ask --allow tell
knowr device set laptop2 --no-space kiln-app
knowr device list
```

- **`--allow` says what it can do** in the spaces named, in place of what it could before. Without it, that's both in a `shared` space, and `ask` in your `user` space.
- **It applies at once,** to every client on the device. What one can do is what both have: a client that can `tell` does it only where its device can. `rules` and the vacuum need a device that can `tell`, and `distill` one that can both `ask` and `tell`.
- **A client can do less** than its device, [in each space](connecting-agents.md#what-a-client-may-do): `knowr client set laptop2-codex-mcp-client --space kiln-app --allow ask`.
- **A device's own space** stays with it. It can always ask it and tell it, and no other device can.
- **A new device** gets its own space, and can `ask` your `user` space.

`knowr device rename laptop2 travel-laptop` gives a device another name. Its clients' names change with it, such as `laptop2-claude-code` to `travel-laptop-claude-code`, and they stay connected.

## Folders that other people can read

A repo that other people can read, such as a public one, isn't a place for notes from your other work. Mark its folder on each device that has it:

```bash
knowr device set laptop1 --public-folder ~/src/kiln-app
```

In a session there, or in a folder inside it, [the hooks](connecting-agents.md#hooks) add your standing rules, and only the notes that belong to that project. If knowr has none for it, they add only the rules. When you or an agent asks, `ask` still finds everything. `--no-public-folder` ends it.

Give the folder's real path, as `pwd -P` prints it there. A session that opens it through a link, or with other capitals, counts too.

## Keep copies for when the other knowr is off

A laptop with a knowr of its own can keep copies of the spaces that it can `ask` on another knowr, and answer from them while that one is off or out of reach. It has to reach the other one [over HTTPS](https.md) to get them.

1. On the laptop, link to that knowr, which shows a device setup code:

   ```bash
   knowr link https://knowr.example.com --rules
   ```

2. On the device with the other knowr, enter the device setup code within 10 minutes, under **Devices** in the web UI's user menu, or with `knowr device approve CODE`. The laptop gets your `user` space. Give it others there, or with `knowr device set laptop2 --space kiln-app`. What the laptop knows about kiln-app can then [go there](#what-a-shared-space-gets) too: say yes once on the laptop, on its Review page or with `knowr sharing approve kiln-app`.

- **The other knowr names its spaces,** so before a `shared` one gets anything, the laptop [asks you](#ask-first-or-share-nothing) once for each, and again when one gets another name. If a project of that name is another one here, choose Off for it.
- **`--rules`** makes rules in the copies apply to the laptop's agents. Without it, they're notes like any other.
- **A certificate that you made yourself,** or one from a private authority, needs `--ca-file FILE`, with that certificate or the authority's. knowr runs in a container, which can't see what the laptop trusts.
- **The copies are of every space the laptop can `ask` there,** so [change those](#choose-what-a-device-can-do) to change what's copied.
- **Where nobody can enter a device setup code,** make a token with `knowr client add link --type link --device laptop2` on the device with the other knowr. Keep it in a file that only you can read, and add `--token-file FILE`.
- **Copies follow within a minute** while the other knowr answers. What's erased there, or taken from the laptop, is deleted here too.
- **A copy can only be asked.** What an agent tells a `shared` one stays in the laptop's own space, and goes from there with the rest of the project's page. Change things on the knowr that keeps the space.
- **An old copy says so.** After a week without reaching the other knowr, answers from a copy give its age.
- **No model distills them,** but the laptop's [search model](search.md) reads them, so with a hosted one, their claims are sent to it.
- **A `device` space** is never copied.
- **`knowr link`** lists the links, and the Health page says when each last answered. `knowr link https://knowr.example.com --remove` deletes one, with its copies, and ends its token on the other knowr. If that one is off, it says what to remove there.

Agents on the laptop ask the copies along with the laptop's own spaces, unless they name one.

## An example: two laptops

laptop1 keeps the knowledge. laptop2 has a knowr of its own, so it works on a train too, and links to laptop1's, which it has to reach [over HTTPS](https.md).

1. **On laptop1,** make a space for what goes everywhere, and one for a project that both work on:

   ```bash
   knowr space create everywhere --user
   knowr space create kiln-app
   ```

2. **On laptop2,** link to it, which shows a device setup code. With [a certificate that you made](https.md), add `--ca-file ~/knowr.crt`:

   ```bash
   knowr link https://knowr.example.com --rules
   ```

3. **On laptop1,** approve it, and give it the project. It can ask `everywhere` already, since that's your `user` space:

   ```bash
   knowr device approve CODE
   knowr device set laptop2 --space kiln-app
   ```

4. **Add a rule for both** on laptop1. Once it's [distilled](distill.md), agents on laptop2 follow it within a minute:

   ```bash
   echo "Indent with tabs." | knowr tell - --space everywhere
   ```

| What | Kept on | Agents on laptop1 | Agents on laptop2 |
|---|---|---|---|
| laptop1's `device` space | laptop1 | `ask`, `tell` | Nothing, and can't find out that it's there |
| `everywhere` | laptop1 | `ask`, `tell` | `ask` |
| `kiln-app` | laptop1 | `ask`, `tell` | `ask`. What laptop2 knows about kiln-app goes there by itself, after one yes on laptop2 |
| laptop2's `device` space | laptop2 | Nothing, and can't find out that it's there | `ask`, `tell` |

- **To take a project from laptop2,** run `knowr device set laptop2 --no-space kiln-app` on laptop1. Its copy is deleted the next time laptop2 connects.
- **What laptop2 learns about anything else stays there.** For both to have it, tell it on laptop1.
- **If agents on laptop2 need to `tell` in those spaces themselves,** leave out its own knowr, and [connect its agents to laptop1's](connecting-agents.md#from-another-device). They then need laptop1 to be on.

## If you lose a device

**Remove device** in the device's settings on the Devices page, or `knowr device remove laptop2`, stops the tokens of all its agents and its vacuum at once. What they sent stays, in the device's space too, and you can still ask it. A knowr on it can't fetch copies any more, and deletes the ones it has the next time it connects.

## Where agents ask and tell

- **An agent asks every space its device can,** all at once, and each page it's given says which space it's in. What the device shared itself comes from its own space, not twice. Where rules disagree, the `device` space's come first, then a `shared` one's, then the `user` space's. It can also ask only one, by its name.
- **An agent tells its device's own space,** unless it names another where the device can `tell`. `device` and `user` name the device's own space and yours.
- **You,** in the web UI and with `knowr`, use your [default space](maintaining.md#rename-a-space-or-choose-your-default), unless you choose another.
- **[The vacuum](vacuum.md)** collects into its device's own space, unless its `space` names another, or [its list gives a file one](vacuum.md#choose-where-files-go).
- **[The model that distills](distill.md)** works in every space, or if it's a hosted one, in those you [picked for it](distill.md#pick-what-a-hosted-model-is-sent).
