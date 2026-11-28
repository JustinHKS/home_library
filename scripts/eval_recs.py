"""Qualitative evaluation of recommendations against a real database and the real model.

    DATA_DIR=data uv run python scripts/eval_recs.py            # default question set
    DATA_DIR=data uv run python scripts/eval_recs.py "a cosy mystery"   # your own questions

Prints what the engine understood and its top picks with reasons, plus timings. Use it
before and after changing the ranking to see whether results really improved.
"""

import sys
import time

from app.config import get_settings
from app.db import make_engine, make_sessionmaker
from app.services.recs import engine
from app.services.recs.embed import load_embedder
from app.services.recs.index import build_index

QUESTIONS = [
    "something like Dune but shorter",
    "a cozy mystery set in a village",
    "a hopeful book about grief",
    "funny books for a 10 year old",
    "a beginner book on stoicism",
    "a twisty thriller I can finish in a weekend",
    "recent science fiction under 300 pages",
    "epic fantasy with a great magic system",
    "classic gothic horror without vampires",
    "books about money and investing",
    "if I loved The Hobbit what should I read next",
    "a moving memoir",
]


def main(questions: list[str]) -> None:
    settings = get_settings()
    embedder = load_embedder(settings.embedding_model, settings.embedding_model_dir)
    with make_sessionmaker(make_engine(settings))() as db:
        start = time.perf_counter()
        index = build_index(db, embedder, max_new_vectors=10_000)
        owned = sum(1 for i in index.items if i.owned)
        took = time.perf_counter() - start
        vectors = int(index.has_vector.sum())
        candidates = len(index.items) - owned
        print(f"Index: {owned} owned + {candidates} candidates, {vectors} vectors, {took:.2f}s")
        for q in questions:
            start = time.perf_counter()
            res = engine.recommend(index, embedder, q, discover_limit=5, owned_limit=3)
            took = (time.perf_counter() - start) * 1000
            print(f"\n▶ {q}\n  understood: {res.understood}   ({took:.0f} ms)")
            for label, recs in (("shelf", res.owned), ("find", res.discover)):
                for r in recs:
                    reasons = " | ".join(r.reasons)
                    who = f"{r.item.title[:45]:45} {r.item.first_author[:20]:20}"
                    print(f"  [{label}] {r.score:.2f}  {who} {reasons}")


if __name__ == "__main__":
    main(sys.argv[1:] or QUESTIONS)
