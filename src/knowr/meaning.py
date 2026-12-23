"""The search model: turns text into vectors, so ask can match by meaning. It's read from the folder
KNOWR_SEARCH_MODEL names, never from the network; without that, or if it can't load, ask matches words only."""

import logging
import os
import threading
from collections.abc import Iterable, Iterator

log = logging.getLogger(__name__)

NAME = "MongoDB/mdbr-leaf-ir@4262131b"
FILE = "onnx/model_quantized.onnx"
DIMENSIONS = 768
THREADS = 2
QUESTION = "Represent this sentence for searching relevant passages: "

_lock = threading.Lock()
_loaded: dict[str, Model | None] = {}


class Model:
    """The model, loaded from a folder. One can serve several threads."""

    name = NAME

    def __init__(self, folder: str):
        from fastembed import TextEmbedding
        from fastembed.common.model_description import ModelSource, PoolingType

        if all(known["model"] != NAME for known in TextEmbedding.list_supported_models()):
            TextEmbedding.add_custom_model(
                model=NAME, pooling=PoolingType.DISABLED, normalization=True, sources=ModelSource(hf=NAME), dim=DIMENSIONS, model_file=FILE, output_name="sentence_embedding"
            )
        self._model = TextEmbedding(NAME, specific_model_path=folder, local_files_only=True, threads=min(THREADS, os.cpu_count() or 1))
        if len(self.question("test")) != DIMENSIONS:
            raise ValueError(f"its vectors don't have {DIMENSIONS} numbers")

    def passages(self, texts: Iterable[str]) -> Iterator[list[float]]:
        """Each text's vector, made one text at a time."""
        return (vector.tolist() for vector in self._model.embed(texts, batch_size=1))

    def question(self, text: str) -> list[float]:
        return next(iter(self._model.embed([QUESTION + text], batch_size=1))).tolist()


def load() -> Model | None:
    """The model, loaded once per process; None without one."""
    folder = os.environ.get("KNOWR_SEARCH_MODEL")
    if not folder:
        return None
    with _lock:
        if folder not in _loaded:
            try:
                _loaded[folder] = Model(folder)
            except Exception as error:
                log.warning("the search model can't load, so ask matches words only: %s", error)
                _loaded[folder] = None
        return _loaded[folder]


def problem() -> str | None:
    """What's wrong, if the model was needed and couldn't load."""
    return "The search model can't load, so searches match words only" if _loaded.get(os.environ.get("KNOWR_SEARCH_MODEL", ""), True) is None else None


def main() -> None:
    """Exits with an error if the model can't load."""
    Model(os.environ["KNOWR_SEARCH_MODEL"])


if __name__ == "__main__":
    main()
