"""Make the committed eval vectors with Voyage, once (and again whenever the chunker or questions change).

    cd api && uv run python -m evals.embed

Reads VOYAGE_API_KEY from the environment, or asks for it without echoing. The key is never written
anywhere. Cost: the five labels are about 80K tokens, well inside Voyage's free allowance.
"""

import getpass
import gzip
import json
import os

from cradle.embeddings.client import VoyageEmbedder
from evals.retrieval import VECTORS, all_queries, chunk_input, chunk_key, digest, drafts, labels

MODEL = "voyage-4"
PLACES = 6  # rounding keeps the file small; cosine scores move by far less than the floor's step


def main() -> None:
    key = os.environ.get("VOYAGE_API_KEY") or getpass.getpass("Voyage API key (not shown): ")
    embedder = VoyageEmbedder(key.strip(), MODEL)

    keys, texts = [], []
    for name in labels():
        for draft in drafts(name):
            keys.append(chunk_key(name, draft))
            texts.append(chunk_input(draft))
    chunk_vectors = embedder.embed_documents(texts)
    queries = all_queries()
    query_vectors = [embedder.embed_query(q["question"]) for q in queries]

    out = {
        "model": MODEL,
        "chunks": {
            k: {"sha": digest(t), "v": [round(x, PLACES) for x in v]}
            for k, t, v in zip(keys, texts, chunk_vectors, strict=True)
        },
        "queries": {
            q["id"]: {"sha": digest(q["question"]), "v": [round(x, PLACES) for x in v]}
            for q, v in zip(queries, query_vectors, strict=True)
        },
    }
    VECTORS.write_bytes(gzip.compress(json.dumps(out, separators=(",", ":")).encode(), mtime=0))
    print(f"Wrote {len(keys)} chunk and {len(queries)} query vectors to {VECTORS}")


if __name__ == "__main__":
    main()
