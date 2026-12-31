# Spaces and devices

A **space** is where knowledge is kept, and it decides who gets it. A **device** is a laptop, a server, or anything else that your agents and vacuums run on.

| Kind of space | What's in it | Who gets it |
|---|---|---|
| **`device`** | What one device's agents tell knowr, and what its vacuum collects | That device, which can ask it and tell it |
| **`user`** | What you want on every device, such as your rules | All of your devices, which can ask it; the one knowr runs on can tell it too |
| **`shared`** | Pages that you pick from your devices | The devices you pick for it |

knowr starts with one space, `me`, which is the `device` space of the device it runs on. With one device, that's all you need. `me` is always your own: what another device shares with you never goes in it.

An agent can't tell that a space it doesn't get exists. Whoever administers a knowr can read everything on it, so keep what they shouldn't see on another knowr.

## Share pages

A shared space is a set of pages with a name you choose, such as Workshop. You pick the pages from what a device knows. They stay where they are, the space keeps up with them, and a page can be in several spaces. Nothing is shared because of its name.

In the web UI, open a page and choose **Share**, or open **Shared** and choose **New shared space**. You see each claim that would go before anything does, and can untick the ones that shouldn't. In a terminal:

```bash
knowr sharing create Workshop --page pages/reference/kiln-app.md --with laptop2
knowr sharing add Workshop pages/reference/glazes.md
```

- **A page goes with its subpages,** and `me` keeps both.
- **Claims go word for word,** without the notes and files they came from. Email addresses and phone numbers are redacted, in a page's path too.
- **Some never go:** standing rules, `policy` pages, claims that no longer hold, archived ones, and any that look like they have a secret. For rules on every device, use your [`user` space](#make-a-space-of-your-own-for-every-device).
- **Each device can read the space, and add pages of its own,** or with `--read-only`, only read it. You can change that later under **Who gets it** on the space's page.
- **When devices share the same page,** the space has it once, with what each says under its name.
- **The space is kept where you made it.** A device with a knowr of its own can add pages to it, and has a copy for when the other one is off.

**Shared** lists every shared space and page, who gets each, and what waits for you. A page that's shared has a users icon next to its name in every list, and says where it's shared at the top.

### Accept a space

A device with [a knowr of its own](#keep-copies-for-when-the-other-knowr-is-off) gets nothing from a space, and sends nothing to it, until you accept the space there. Open **Shared** on that device, or run:

```bash
knowr sharing
knowr sharing accept Workshop
```

Until then, all it's told is the space's name and description, which device keeps it, what you could do there, and how many pages and claims it has. After that, pages added later come without asking. `knowr sharing decline Workshop` says no, or leaves a space you accepted: its copy is deleted, and so is what the device shared there. You can still accept it later.

A yes is for one link. If you remove the link and make it again, give it a new token, or restore the device from a backup made before you accepted, the space is offered again, and has nothing from the device until you accept it. If the backup is from before you last stopped sharing something, pick its pages again, which **Shared** names.

A device whose agents use this knowr directly has nothing to accept, since nothing is copied to it.

### Ask first, or share nothing more

When you share a page, **Sharing** says what happens to what's learned about it later:

- **Automatic,** as it starts out: it goes to the space by itself, and so do new subpages. What moves to the page, or is merged into a claim on it, from a page that isn't shared waits for you first.
- **Ask first:** each new or changed claim waits on the **Review** page, and so does one whose page, title, or heading changed. The space keeps what it had until you share it.
- **Off:** nothing more goes, not even a new title or heading. What the space has stays as it is, unless it goes from your page.

Before a change to Automatic, you see everything that was held back and would go now, and nothing goes until you say yes.

```bash
knowr sharing set ask_first
knowr sharing set off --space Workshop
knowr sharing approve Workshop
knowr sharing keep Workshop k9d2m4x
```

Without `--space`, `set` changes it for every space where you set nothing else. `approve` shares everything that waits, or only the claims you name. `keep` keeps a claim back, with any that replaces it, and also takes back one that was shared. These are about the device that knowr runs on, unless you name another with `--device`.

A model decides which page a claim goes on, so a private detail can end up on a page you share. To look at each claim before it goes, use Ask first.

### Stop sharing

Choose **Stop sharing** next to a page, or run `knowr sharing remove Workshop pages/reference/glazes.md`. The space loses what the device shared from it, and keeps no history of it. Copies on other devices lose it within a minute, or when they next connect. If another knowr keeps the space and doesn't answer, knowr says that it still has them, and tells it every minute until it does. **Take away** next to a device stops it from getting the space, and takes out the pages it shared there. If you give it the space again, or let it add pages after it was read only, pick its pages again, which **Shared** names until you do or dismiss it. How it shares and what you kept back are as before.

`knowr sharing delete Workshop` deletes a shared space from every device. The pages stay where they came from.

If you rename a shared page, the space follows it. If its claims go on a page with others that aren't shared, the space keeps nothing of them, and **Shared** says so, so you can share that page instead.

## Make a space of your own for every device

```bash
knowr space create everywhere --user
```

This makes your `user` space, which all of your devices can ask, new ones too. The one knowr runs on can also tell it, and another can once you [let it](#choose-what-a-device-can-do). It's the place for rules that hold on every device.

Without `--user`, `knowr space create crew --device laptop2` makes a `shared` space that devices tell directly instead of sharing pages with, such as for [a team](teams.md). A model distills what they tell it.

## Choose what a device can do

A device has permissions in each space it gets: `ask`, to find what's there, and `tell`, to add to it. Open **Devices** in the user menu at the top right of the web UI to see and change them for all of your devices, or as an administrator, for everyone's. A device opens to what it can do, the clients on it, and its settings. In a terminal:

```bash
knowr device set laptop2 --space Workshop --allow ask
knowr device set laptop2 --space user --allow ask --allow tell
knowr device set laptop2 --no-space Workshop
knowr device list
```

- **`--allow` says what it can do** in the spaces named, in place of what it could before. Without it, that's both in a `shared` space, and `ask` in your `user` space.
- **In a shared space,** `ask` lets a device read it, and `tell` lets it add pages of its own.
- **It applies at once,** to every client on the device. What one can do is what both have: a client that can `tell` does it only where its device can. `rules` and the vacuum need a device that can `tell`, and `distill` one that can both `ask` and `tell`.
- **A client can do less** than its device, [in each space](connecting-agents.md#what-a-client-may-do): `knowr client set laptop2-codex-mcp-client --space user --allow ask`.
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

2. On the device with the other knowr, enter the device setup code within 10 minutes, under **Devices** in the web UI's user menu, or with `knowr device approve CODE`. That knowr then offers the laptop your `user` space. Pick others for it there, or with `knowr device set laptop2 --space Workshop`.

3. On the laptop, [accept each one](#accept-a-space), on its **Shared** page or with `knowr sharing accept everywhere`. Nothing is copied before that.

- **`--rules`** makes rules in your `user` space apply to the laptop's agents. Without it, they're notes like any other. Nothing in a shared space is ever a rule.
- **A certificate that you made yourself,** or one from a private authority, needs `--ca-file FILE`, with that certificate or the authority's. knowr runs in a container, which can't see what the laptop trusts.
- **It's offered every space it can `ask` there,** so [change those](#choose-what-a-device-can-do) to change what it's offered.
- **Where nobody can enter a device setup code,** make a token with `knowr client add link --type link --device laptop2` on the device with the other knowr. Keep it in a file that only you can read, and add `--token-file FILE`.
- **Copies follow within a minute** while the other knowr answers. What's erased there, or taken from the laptop, is deleted here too.
- **A copy can only be asked.** What an agent tells a `shared` one stays in the laptop's own space, and goes from there only if it's on a page that the laptop shares. Change a claim on the device it came from.
- **An old copy says so.** After a week without reaching the other knowr, answers from a copy give its age.
- **No model distills them,** but the laptop's [search model](search.md) reads them, so with a hosted one, their claims are sent to it.
- **A `device` space** is never copied.
- **`knowr link`** lists the links, and the Health page says when each last answered. `knowr link https://knowr.example.com --remove` deletes one, with its copies, and ends its token on the other knowr. If that one is off, it says what to remove there.

Agents on the laptop ask the copies along with the laptop's own spaces, unless they name one.

## An example: two laptops

laptop1 keeps the knowledge. laptop2 has a knowr of its own, so it works on a train too, and links to laptop1's, which it has to reach [over HTTPS](https.md).

1. **On laptop1,** make a space for what goes everywhere:

   ```bash
   knowr space create everywhere --user
   ```

2. **On laptop2,** link to it, which shows a device setup code. With [a certificate that you made](https.md), add `--ca-file ~/knowr.crt`:

   ```bash
   knowr link https://knowr.example.com --rules
   ```

3. **On laptop1,** approve it, and share a page with it. It can ask `everywhere` already, since that's your `user` space:

   ```bash
   knowr device approve CODE
   knowr sharing create Workshop --page pages/reference/kiln-app.md --with laptop2
   ```

4. **On laptop2,** accept both, and add a page of its own to the shared one:

   ```bash
   knowr sharing accept everywhere
   knowr sharing accept Workshop
   knowr sharing add Workshop pages/reference/glazes.md
   ```

5. **Add a rule for both** on laptop1. Once it's [distilled](distill.md), agents on laptop2 follow it within a minute:

   ```bash
   echo "Indent with tabs." | knowr tell - --space everywhere
   ```

| What | Kept on | Agents on laptop1 | Agents on laptop2 |
|---|---|---|---|
| laptop1's `device` space | laptop1 | `ask`, `tell` | Nothing, and can't find out that it's there |
| `everywhere` | laptop1 | `ask`, `tell` | `ask` |
| `Workshop` | laptop1 | `ask` | `ask` |
| laptop2's `device` space | laptop2 | Nothing, and can't find out that it's there | `ask`, `tell` |

- **To take the space from laptop2,** run `knowr device set laptop2 --no-space Workshop` on laptop1. Its copy is deleted the next time laptop2 connects.
- **What either learns about the shared pages** goes to Workshop by itself. What laptop2 learns about anything else stays there.
- **If laptop2 doesn't need to work while laptop1 is off,** leave out its own knowr, and [connect its agents to laptop1's](connecting-agents.md#from-another-device). Nothing is copied to laptop2 then.

## If you lose a device

**Remove device** in the device's settings on the Devices page, or `knowr device remove laptop2`, stops the tokens of all its agents and its vacuum at once. What they sent stays, in the device's space too, and you can still ask it. A knowr on it can't fetch copies any more, and deletes the ones it has the next time it connects.

## Where agents ask and tell

- **An agent asks every space its device can,** all at once, and each page it's given says which space it's in. What the device shared itself comes from its own space, not twice. Where rules disagree, the `device` space's come first, then those of a `shared` one that devices tell directly, then the `user` space's. It can also ask only one, by its name.
- **An agent tells its device's own space,** unless it names another where the device can `tell`. `device` and `user` name the device's own space and yours. What it tells a shared space that has pages goes in the device's own space, and is shared from there if it's on a page that the device shares.
- **You,** in the web UI and with `knowr`, use your [default space](maintaining.md#rename-a-space-or-choose-your-default), unless you choose another.
- **[The vacuum](vacuum.md)** collects into its device's own space, unless its `space` names another, or [its list gives a file one](vacuum.md#choose-where-files-go).
- **[The model that distills](distill.md)** works in every space, or if it's a hosted one, in those you [picked for it](distill.md#pick-what-a-hosted-model-is-sent).
