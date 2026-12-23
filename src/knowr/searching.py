"""The search model in use: the built-in one, or one in models.yaml that a server runs. The choice, and whether to use
it at all, are kept in config.yaml in the data folder, for every space."""

import contextlib
import hashlib
import http.client
import json
import logging
import math
import os
import threading
import time
import urllib.parse
from collections.abc import Iterable, Sequence

from knowr import choice, edit, files, meaning, models
from knowr.instance import Instance

log = logging.getLogger(__name__)

COMMENT = "# The model that searches by meaning: built-in, or a search model in models.yaml. Choose one with knowr model use --search, or in the web UI."
QUESTION_WAIT = 10
RETRY = 60
LONGEST = 4000
SAMPLES = (
    ("How do I reset a forgotten password?", "Accounts > Sign-in: A lost password is changed from the sign-in page, with a link sent by email."),
    ("When does the shop open on weekends?", "Shop > Hours: On Saturday and Sunday the store is open from ten until four."),
    ("Which database does the billing service use?", "Billing > Storage: Invoices are kept in PostgreSQL."),
    ("Who do I call if the heating breaks?", "Building > Repairs: For a broken boiler, phone the caretaker."),
    ("What temperature should bread bake at?", "Baking > Oven: Loaves go in at 230 degrees for the first fifteen minutes."),
    ("How often are backups made?", "Servers > Backups: A copy of every disk is taken each night."),
    ("Can I bring my dog to the office?", "Office > Pets: Animals are welcome on Fridays."),
    ("Where are the train tickets kept?", "Travel > Bookings: Rail passes are in the blue folder by the door."),
)
"""Questions, each with the passage that answers it."""
CLOSENESS = (0.25, 0.70)
"""Where a served model's cutoffs are, from how close it puts samples that don't belong together (0) to how close it
puts those that do (1)."""


class Served(meaning.Model):
    """A model that a server runs, asked through an OpenAI-compatible embeddings API. When it can't answer, it isn't
    asked again for a minute."""

    def __init__(self, name: str, entry: dict):
        super().__init__()
        self.describe(name, entry)
        made_by = [entry["url"], entry["model"], entry["query_prefix"], entry["passage_prefix"], entry["settings"]]
        self.name = "served:" + hashlib.sha256(json.dumps(made_by, sort_keys=True).encode()).hexdigest()
        self._lock = threading.Lock()

    def describe(self, name: str, entry: dict) -> None:
        """Takes on an entry that makes the same vectors, and asks again."""
        self._name, self._entry, self._again = name, entry, 0.0

    def ready(self) -> bool:
        return time.monotonic() >= self._again

    def passages(self, texts: Sequence[str]) -> list[list[float]]:
        return self._answered([self._entry["passage_prefix"] + text for text in texts], self._entry["timeout"])

    def _question(self, text: str) -> list[float]:
        return self._answered([self._entry["query_prefix"] + text], min(QUESTION_WAIT, self._entry["timeout"]))[0]

    def connect(self) -> None:
        """Asks for the samples' vectors, which gives their size and the cutoffs."""
        with self._lock:
            if self.dimensions is not None:
                return
            count = len(SAMPLES)
            vectors = self._request(
                [self._entry["query_prefix"] + question for question, _ in SAMPLES] + [self._entry["passage_prefix"] + passage for _, passage in SAMPLES], self._entry["timeout"]
            )
            scores = [[math.sumprod(question, passage) for passage in vectors[count:]] for question in vectors[:count]]
            near = sum(scores[item][item] for item in range(count)) / count
            far = sum(score for row, held in enumerate(scores) for column, score in enumerate(held) if row != column) / (count * (count - 1))
            if near - far < 0.01:
                raise models.ModelError(f"{self._name}: its vectors don't tell which text belongs together, so it can't search")
            self.cutoffs = tuple(far + share * (near - far) for share in CLOSENESS)
            self.dimensions = len(vectors[0])

    def reconnect(self) -> None:
        """Connects as if for the first time, since the model on the server may be another one now. Changes nothing if it can't."""
        fresh = Served(self._name, self._entry)
        fresh.connect()
        with self._lock:
            self.dimensions, self.cutoffs = fresh.dimensions, fresh.cutoffs
            self.problem, self._again = None, 0.0

    def wake(self) -> None:
        """Connects, or tries again after a problem."""
        if self.ready() and (self.dimensions is None or self.problem):
            with contextlib.suppress(meaning.Unavailable):
                self._answered([self._entry["query_prefix"] + SAMPLES[0][0]], self._entry["timeout"])

    def _answered(self, texts: list[str], wait: int) -> list[list[float]]:
        if not self.ready():
            raise meaning.Unavailable(self.problem)
        try:
            self.connect()
            vectors = self._request(texts, wait)
            if len(vectors[0]) != self.dimensions:
                raise models.ModelError(f"{self._name}: its vectors changed size, so its claims need a reindex")
        except models.ModelError as error:
            if self.problem is None:
                log.warning("the search model can't answer, so searches match words only: %s", error)
            self.problem = str(error)
            self._again = time.monotonic() + RETRY
            raise meaning.Unavailable(self.problem) from None
        self.problem = None
        return vectors

    def _request(self, texts: list[str], wait: int) -> list[list[float]]:
        body = {**self._entry["settings"], "model": self._entry["model"], "input": [text[:LONGEST] for text in texts]}
        try:
            answer = models.post(self._name, self._entry, "/embeddings", body, wait)
        except http.client.HTTPException:
            raise models.ModelError(f"{self._name}: {self._entry['url']} stopped in the middle of its answer") from None
        try:
            items = sorted(answer["data"], key=lambda item: item["index"])
            if [item["index"] for item in items] != list(range(len(texts))):
                raise ValueError
            return _whole([[float(number) for number in item["embedding"]] for item in items])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise models.ModelError(f"{self._name}: {self._entry['url']} answered without a vector for each text") from None


def _whole(vectors: list[list[float]]) -> list[list[float]]:
    """The vectors with a length of 1. They must all have the same size."""
    if len({len(vector) for vector in vectors}) != 1:
        raise ValueError
    found = []
    for vector in vectors:
        length = math.hypot(*vector)
        if not math.isfinite(length) or length == 0:
            raise ValueError
        found.append([number / length for number in vector])
    return found


def chosen(instance: Instance) -> str:
    """The name of the search model: built-in, or a model's name in models.yaml."""
    return instance.settings()["search"]["model"]


class Search:
    """The chosen search model, kept while the choice and its entry stay the same."""

    def __init__(self, instance: Instance):
        self.instance = instance
        self._lock = threading.Lock()
        self._seen: tuple | None = None
        self._model: meaning.Model | None = None
        self._on = self._built_in = False
        self._problem: str | None = None

    def model(self) -> meaning.Model | None:
        """The model to search with now; None to match words only."""
        with self._lock:
            seen = (*(_mark(path) for path in (self.instance.config_file, self.instance.root / models.FILE)), os.environ.get("KNOWR_SEARCH_MODEL"))
            if seen != self._seen:
                self._read()
                self._seen = seen
            return self._model

    def _read(self) -> None:
        before, self._model = self._model, None
        self._on, self._built_in, self._problem = False, False, None
        try:
            settings = self.instance.settings()["search"]
            self._on = settings["enabled"]
            if not self._on:
                return
            name = settings["model"]
            entry = _entry(self.instance, name)
            if name == models.BUILT_IN:
                self._built_in = True
                self._model = meaning.load()
            else:
                model = Served(name, entry)
                if isinstance(before, Served) and before.name == model.name:
                    before.describe(name, entry)
                    model = before
                self._model = model
            if self._model:
                self._model.wanted = entry["cutoff"], entry["notes_cutoff"]
        except (files.FileError, models.ModelError, choice.ChoiceError) as error:
            self._problem = str(error)
            log.warning("searches match words only: %s", error)

    def wake(self) -> None:
        """Connects to the server that runs the model, if one does, unless it's connected and answers."""
        model = self.model()
        if isinstance(model, Served):
            model.wake()

    def reconnect(self) -> None:
        """Connects again to the server that runs the model, if one does. Raises ChoiceError if it can't answer."""
        model = self.model()
        if isinstance(model, Served):
            try:
                model.reconnect()
            except models.ModelError as error:
                raise choice.ChoiceError(str(error)) from None

    def listing(self) -> dict:
        """The search models there are, the chosen one, and whether it's used. A model in knowr's container has no URL or host."""
        try:
            settings, entries = self.instance.settings()["search"], _entries(self.instance)
        except (files.FileError, models.ModelError):
            return {"model": models.BUILT_IN, "enabled": False, "models": []}
        found = [
            {
                "name": name,
                "model": entry.get("model", meaning.BUILT_IN),
                "url": entry.get("url"),
                "host": urllib.parse.urlsplit(entry["url"]).netloc if "url" in entry else None,
                "leaves": leaves(entry),
                "problem": _unusable(name, entry),
            }
            for name, entry in entries.items()
        ]
        return {"model": settings["model"], "enabled": settings["enabled"], "models": found}

    def status(self, progress: Iterable[tuple[int, int]]) -> dict:
        """The listing, and what the model is doing. progress has each space's claims with a vector, and all of them."""
        model = self.model()
        counts = list(progress)
        read, claims = sum(done for done, _ in counts), sum(total for _, total in counts)
        problem = self._problem or (model.problem if model else None)
        if self._built_in and meaning.failed():
            problem = "the built-in search model can't load; knowr's log says why"
        doing = "problem" if problem else "off" if not self._on else "missing" if model is None else "connecting" if model.dimensions is None else "reading" if read < claims else "ready"
        return {
            **self.listing(),
            "status": doing,
            "problem": problem,
            "read": read,
            "claims": claims,
            "dimensions": model.dimensions if model else None,
            "cutoffs": [model.cutoff(False), model.cutoff(True)] if model and model.dimensions else None,
            "automatic": list(model.cutoffs) if model and model.cutoffs else None,
            "searches": model.asked if model else 0,
            "average": round(model.seconds / model.asked, 4) if model and model.asked else None,
        }

    def use(self, name: str) -> str:
        """Makes a model the one that searches, once it has answered, and returns the name of the one it replaces."""
        entry = _entry(self.instance, name)
        if problem := _unusable(name, entry):
            raise choice.ChoiceError(f"{name} can't search yet: {problem}")
        if name != models.BUILT_IN:
            try:
                Served(name, entry).connect()
            except models.ModelError as error:
                raise choice.ChoiceError(str(error)) from None
        with edit.LOCK:
            before = chosen(self.instance)
            if before != name:
                choice.write(self.instance, "search", name, COMMENT)
        return before


def _entries(instance: Instance) -> dict[str, dict]:
    """The search models, the built-in one first."""
    entries = models.load(instance.root) if (instance.root / models.FILE).exists() else {}
    found = {models.BUILT_IN: entries.get(models.BUILT_IN) or {"adapter": models.BUILT_IN, "cutoff": None, "notes_cutoff": None}}
    return found | {name: entry for name, entry in entries.items() if entry["adapter"] == "embeddings"}


def leaves(entry: dict) -> bool:
    """Whether what a search model reads may leave this computer."""
    return entry["adapter"] != models.BUILT_IN and choice.leaves(entry)


def _entry(instance: Instance, name: str) -> dict:
    entries = _entries(instance)
    if name not in entries:
        raise choice.ChoiceError(f"{models.FILE} has no search model named {name!r}; it has {', '.join(entries)}")
    return entries[name]


def _unusable(name: str, entry: dict) -> str | None:
    """Why a search model can't be used, or None if it can."""
    if name == models.BUILT_IN:
        return None if meaning.included() else "this knowr doesn't include it"
    try:
        models.key(name, entry)
    except models.ModelError as error:
        return str(error)
    return None


def _mark(path) -> tuple | None:
    """Changes when a file does."""
    try:
        found = path.stat()
    except FileNotFoundError:
        return None
    return found.st_mtime_ns, found.st_size, found.st_ino
