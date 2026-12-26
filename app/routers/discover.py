"""Discover (the landing page): ask for a book in plain English, get picks with reasons."""

import asyncio
import random
from datetime import date
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, Response

from app.auth import CurrentUser, require_admin
from app.routers.deps import PROTECTED, Db, HttpClient
from app.services.reading import my_readings
from app.services.recs import engine, pool
from app.services.recs.embed import Embedder
from app.services.recs.index import RecIndex
from app.services.recs.query import parse
from app.services.recs.service import embedder_for, index_for
from app.templating import flash, templates

router = APIRouter(dependencies=PROTECTED)

EXAMPLES = [
    "something like Dune but shorter",
    "a cozy mystery set in a village",
    "a hopeful book about grief",
    "funny books for a 10 year old",
    "a beginner book on stoicism",
    "a twisty thriller I can finish in a weekend",
    "recent science fiction under 300 pages",
]


def _suggestions(index: RecIndex, rng: random.Random) -> list[str]:
    owned = [i for i in index.items if i.owned]
    chips: list[str] = []
    if owned:
        chips.append(f"Something like {rng.choice(owned).title.split(':')[0]}")
    genres = [i.genre for i in owned if i.genre]
    for genre in dict.fromkeys(rng.sample(genres, min(len(genres), 6))):
        chips.append(f"A great {genre.lower()} book")
        if len(chips) >= 3:
            break
    chips += ["A short classic", "Funny and light", "A page-turner for the weekend"]
    return chips[:6]


def _home_sections(
    index: RecIndex, embedder: Embedder | None, request: Request
) -> dict[str, object]:
    """What the landing page shows before anyone types: something to tap straight away."""
    user_id = getattr(request.state.user, "id", 0)
    # Same picks all day for a given person (stable while browsing), fresh tomorrow.
    seed = f"{date.today().isoformat()}-{user_id}"
    # Ranking the pool three times is slow on a Pi: cache per person, day and index build.
    state = request.app.state
    if not hasattr(state, "home_picks"):
        state.home_picks = {}
    cache: dict[tuple[str, int], list[engine.Rec]] = state.home_picks
    key = (seed, id(index))
    if key not in cache:
        if len(cache) > 50:
            cache.clear()
        rng = random.Random(seed)  # noqa: S311
        cache[key] = engine.surprise(index, embedder, rng).discover[:10]
    picks = cache[key]
    owned = [i for i in index.items if i.owned]
    recent = sorted(owned, key=lambda i: i.ref_id, reverse=True)[:10]
    counts: dict[str, int] = {}
    for item in owned:
        if item.genre:
            counts[item.genre] = counts.get(item.genre, 0) + 1
    genres = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:8]
    return {"picks": picks, "recent": recent, "genre_tiles": genres}


def _results_context(request: Request, results: engine.Results, q: str) -> dict[str, object]:
    return {
        "results": results,
        "q": q,
        "is_admin": bool(getattr(request.state.user, "is_admin", False)),
    }


@router.get("/", response_class=HTMLResponse)
def discover(
    request: Request, db: Db, user: CurrentUser, q: Annotated[str, Query(max_length=300)] = ""
) -> HTMLResponse:
    state = request.app.state
    index = index_for(state, db)
    embedder = embedder_for(state)
    results = engine.recommend(index, embedder, q) if q.strip() else None
    home = _home_sections(index, embedder, request) if results is None else {}
    context = {
        **home,
        "reading_now": next((r for r in my_readings(db, user) if not r.feeling), None),
        "active": "discover",
        "q": q,
        "results": results,
        "suggestions": _suggestions(index, random.Random()),  # noqa: S311
        "example": random.choice(EXAMPLES),  # noqa: S311
        "pool_size": sum(1 for i in index.items if not i.owned),
        "owned_count": sum(1 for i in index.items if i.owned),
        "is_admin": bool(getattr(request.state.user, "is_admin", False)),
    }
    # htmx swaps just the results; a normal request (or shared link) gets the whole page.
    if request.headers.get("HX-Target") == "discover-results":
        if results is None:  # an empty question: back to the home rows, don't nest the page
            response: HTMLResponse = templates.TemplateResponse(
                request, "partials/discover_home.html", context
            )
        else:
            response = templates.TemplateResponse(
                request, "partials/discover_results.html", _results_context(request, results, q)
            )
    else:
        response = templates.TemplateResponse(request, "discover.html", context)
    response.headers["Vary"] = "HX-Request, HX-Target"
    return response


@router.get("/discover/surprise", response_class=HTMLResponse)
def surprise(request: Request, db: Db) -> HTMLResponse:
    state = request.app.state
    results = engine.surprise(index_for(state, db), embedder_for(state))
    return templates.TemplateResponse(
        request, "partials/discover_results.html", _results_context(request, results, "")
    )


@router.post("/discover/wider", response_class=HTMLResponse)
async def search_wider(
    request: Request, db: Db, http: HttpClient, q: Annotated[str, Form()] = ""
) -> HTMLResponse:
    """Few local matches: pull Open Library results for the question into the pool, re-rank."""
    state = request.app.state
    q = " ".join(q.split())[:300]
    query = parse(q)
    search_text = (
        " ".join([*query.like, query.by_author or "", query.text, *query.concepts]).strip() or q
    )
    added = await pool.live_search(db, http, embedder_for(state), search_text)
    # Building the index (it may embed books) and ranking are CPU-bound: keep them off the
    # event loop.
    results = await asyncio.to_thread(
        lambda: engine.recommend(index_for(state, db), embedder_for(state), q)
    )
    context = _results_context(request, results, q)
    context["searched_wider"] = added
    return templates.TemplateResponse(request, "partials/discover_results.html", context)


@router.get("/books/{book_id}/similar", response_class=HTMLResponse)
def similar(request: Request, db: Db, book_id: int) -> Response:
    state = request.app.state
    index = index_for(state, db)
    results = engine.more_like(index, embedder_for(state), f"b:{book_id}", limit=6)
    return templates.TemplateResponse(request, "partials/similar.html", {"results": results})


async def _refresh_job(state: object) -> None:
    sessionmaker = state.sessionmaker  # type: ignore[attr-defined]
    try:
        embedder = await asyncio.to_thread(embedder_for, state, wait=True)
        with sessionmaker() as db:
            await pool.refresh_pool(db, state.http, embedder)  # type: ignore[attr-defined]
    finally:
        state.rec_refreshing = False  # type: ignore[attr-defined]


@router.post("/discover/refresh", dependencies=[Depends(require_admin)])
def refresh(request: Request, background: BackgroundTasks) -> Response:
    state = request.app.state
    if getattr(state, "rec_refreshing", False):
        flash(request, "The discovery pool is already being refreshed.", "info")
        return Response(status_code=204, headers={"HX-Redirect": "/"})
    state.rec_refreshing = True
    background.add_task(_refresh_job, state)
    flash(
        request,
        "Refreshing the discovery pool in the background. This takes 10-40 minutes.",
        "info",
    )
    return Response(status_code=204, headers={"HX-Redirect": "/"})
