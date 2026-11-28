"""Glue between the web app and the recommendation engine (embedder + cached index)."""

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings
from app.services.recs.embed import Embedder, load_embedder
from app.services.recs.index import IndexCache, RecIndex

logger = logging.getLogger(__name__)


def embedder_for(state: Any, *, wait: bool = False) -> Embedder | None:
    """The embedder for this app: an injected one (tests), the real model, or None.

    By default this doesn't wait while the model is still loading (keywords only meanwhile).
    """
    injected: Embedder | None = getattr(state, "embedder", None)
    if injected is not None:
        return injected
    settings: Settings = state.settings
    if not settings.semantic_search:
        return None
    return load_embedder(settings.embedding_model, settings.embedding_model_dir, wait=wait)


def index_for(state: Any, db: Session) -> RecIndex:
    cache: IndexCache = state.rec_cache
    return cache.get(db, embedder_for(state))


def warm_up(state: Any) -> None:
    """Load the model at startup so the first question isn't slow (runs in a thread)."""
    try:
        embedder_for(state, wait=True)
    except Exception:  # never block startup on recommendations
        logger.exception("Couldn't warm up the recommendation model")
