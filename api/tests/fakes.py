"""Stand-ins for paid providers. The fake embedder is a hashed bag of words: texts sharing words land
close together, so retrieval tests behave like the real thing without a key or network."""

import math
import re
import zlib
from collections.abc import Sequence

from cradle.models import EMBED_DIMENSIONS

_WORD = re.compile(r"[a-z0-9]+")


def bag_of_words(text: str) -> list[float]:
    vector = [0.0] * EMBED_DIMENSIONS
    for word in _WORD.findall(text.lower()):
        vector[zlib.crc32(word.encode()) % EMBED_DIMENSIONS] += 1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


class FakeEmbedder:
    model = "fake-bag-of-words"

    def __init__(self) -> None:
        self.document_calls: list[int] = []

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.document_calls.append(len(texts))
        return [bag_of_words(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return bag_of_words(text)
