"""Searching by meaning: a search model turns text into vectors, and text with a close meaning has close vectors. This
has what every search model does, and the built-in one, which is read from the folder KNOWR_SEARCH_MODEL names, never
from the network."""

import logging
import os
import threading
import time
from collections.abc import Sequence

log = logging.getLogger(__name__)

BUILT_IN = "mdbr-leaf-ir"
NAME = "MongoDB/mdbr-leaf-ir@4262131b"
FILE = "onnx/model_quantized.onnx"
DIMENSIONS = 768
CUTOFFS = (0.25, 0.40)
THREADS = 2
QUESTION = "Represent this sentence for searching relevant passages: "


class Unavailable(Exception):
    """A search model that can't answer now."""


class Model:
    """A search model. One can serve several threads."""

    name: str
    """What its vectors are kept under: two models with the same name make the same vectors."""
    dimensions: int | None = None
    cutoffs: tuple[float, float] | None = None
    """How close to a query's meaning a claim must be to be found by it, from 0 to 1: for a search, and for notes on a
    prompt."""
    wanted: tuple[float | None, float | None] = (None, None)
    """Cutoffs that someone set, used instead."""
    quick = False
    """Whether a few passages can be read while a search waits."""
    problem: str | None = None

    def __init__(self) -> None:
        self.asked = 0
        self.seconds = 0.0

    def passages(self, texts: Sequence[str]) -> list[list[float]]:
        """Each text's vector, with a length of 1."""
        raise NotImplementedError

    def question(self, text: str) -> list[float]:
        """A query's vector."""
        started = time.perf_counter()
        vector = self._question(text)
        self.seconds += time.perf_counter() - started
        self.asked += 1
        return vector

    def _question(self, text: str) -> list[float]:
        raise NotImplementedError

    def cutoff(self, notes: bool) -> float:
        """The one for notes on a prompt, or for a search."""
        wanted = self.wanted[notes]
        return wanted if wanted is not None else (self.cutoffs or (1.0, 1.0))[notes]

    def ready(self) -> bool:
        """Whether it's worth asking now."""
        return True


class BuiltIn(Model):
    """The model in knowr's image, loaded from a folder."""

    name = NAME
    dimensions = DIMENSIONS
    cutoffs = CUTOFFS
    quick = True

    def __init__(self, folder: str):
        from fastembed import TextEmbedding
        from fastembed.common.model_description import ModelSource, PoolingType

        super().__init__()
        if all(known["model"] != NAME for known in TextEmbedding.list_supported_models()):
            TextEmbedding.add_custom_model(
                model=NAME, pooling=PoolingType.DISABLED, normalization=True, sources=ModelSource(hf=NAME), dim=DIMENSIONS, model_file=FILE, output_name="sentence_embedding"
            )
        self._model = TextEmbedding(NAME, specific_model_path=folder, local_files_only=True, threads=min(THREADS, os.cpu_count() or 1))
        if len(self._question("test")) != DIMENSIONS:
            raise ValueError(f"its vectors don't have {DIMENSIONS} numbers")

    def passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [vector.tolist() for vector in self._model.embed(texts, batch_size=1)]

    def _question(self, text: str) -> list[float]:
        return next(iter(self._model.embed([QUESTION + text], batch_size=1))).tolist()


_lock = threading.Lock()
_loaded: dict[str, BuiltIn | None] = {}


def included() -> bool:
    """Whether this knowr has a built-in model."""
    return bool(os.environ.get("KNOWR_SEARCH_MODEL"))


def load() -> BuiltIn | None:
    """The built-in model, loaded once per process; None without one, or if it can't load."""
    folder = os.environ.get("KNOWR_SEARCH_MODEL")
    if not folder:
        return None
    with _lock:
        if folder not in _loaded:
            try:
                _loaded[folder] = BuiltIn(folder)
            except Exception as error:
                log.warning("the built-in search model can't load, so searches match words only: %s", error)
                _loaded[folder] = None
        return _loaded[folder]


def failed() -> bool:
    """Whether the built-in model was needed and couldn't load."""
    return _loaded.get(os.environ.get("KNOWR_SEARCH_MODEL", ""), True) is None


def main() -> None:
    """Exits with an error if the built-in model can't load."""
    BuiltIn(os.environ["KNOWR_SEARCH_MODEL"])


if __name__ == "__main__":
    main()
