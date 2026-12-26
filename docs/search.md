# Searching by meaning

A search finds claims with your words in them. A search model also finds claims that say the same thing in other words: "what keeps data safe if a laptop is stolen" finds "Laptops use full-disk encryption."

knowr's image includes a small one, mdbr-leaf-ir, and uses it from the start. It runs in knowr's container, on the CPU, and never uses the network. It reads English.

## Seeing it, and turning it off

The web UI's Health page shows under **Search** which model is used, how many claims it has read, how much time it adds to a search, and its cutoffs.

To match words only, turn off **Use a search model** on the Configuration page, under Search. The model isn't used until you turn it on again.

## Reindexing

knowr reads new and changed claims by itself, and reads every claim again when you choose another model or change how one is asked. **Reindex** on the Health page does it now, for every space. Use it after the model on a server changed under the same name, or if searches find the wrong claims. Until it's done, searches match words, and the claims it has read. With a hosted model, every claim is sent again, so knowr asks first. To rebuild the whole index from git, use `docker exec knowr knowr index --rebuild`.

## Using another model

A model that a server runs works too, such as one in Ollama on your computer or a hosted one, for another language, for example. It must be an embedding model, behind an OpenAI-compatible embeddings API. Add it on the Configuration page, under Models, with **Used for** set to **Searching by meaning**, or in `models.yaml` in the data folder:

```yaml
version: 0
models:
  multilingual:
    adapter: embeddings
    url: http://host.docker.internal:11434/v1
    model: my-embedding-model
    query_prefix: "query: "
    passage_prefix: "passage: "
```

Then choose it under Search, on the Models tab or the Health page, or with `docker exec knowr knowr model use --search multilingual`. knowr tries it first, and doesn't switch if it can't answer.

- **What it's sent:** every claim, with its page's title and headings, and everything that's searched for, including the prompts that [hooks](connecting-agents.md#hooks) search with. With a hosted model, all of that leaves your computer, and knowr asks before you add one.
- **Text before each search and claim:** some models expect it, and find less without it. The model's page says so.
- **Switching** has the new model read every claim. Until it's done, searches match words, and the claims it has read.
- **If the server doesn't answer,** searches match words only, the Health page says so, and knowr tries again with the next search, and every few minutes.

## Cutoffs

Each claim gets a score from 0 to 1 for how close it is to a search, and only close ones are found. Notes that hooks add to prompts need a closer match than searches do. Both cutoffs can be changed for each model, under **Edit** on the Models tab, or as `cutoff` and `notes_cutoff` in `models.yaml`. The built-in model takes them too:

```yaml
  built-in:
    adapter: built-in
    cutoff: 0.3
```

Too low shows claims that have nothing to do with the search, and too high hides ones that do. The scale differs from model to model, so for a model you add, knowr works out both by trying it on a few sample questions.
