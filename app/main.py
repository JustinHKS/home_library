"""FastAPI application factory."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlencode

from fastapi import FastAPI, Request, status
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.auth import LoginRateLimiter, LoginRequiredError
from app.config import Settings, get_settings
from app.db import make_engine, make_sessionmaker
from app.error_pages import register_error_handlers
from app.routers import (
    admin_users,
    auth,
    books,
    discover,
    ebooks,
    export,
    genres,
    invites,
    loans,
    locations,
    pages,
    reading,
    scan,
)
from app.security import add_security_headers
from app.services.lookup import make_client
from app.services.recs.index import IndexCache
from app.services.recs.service import warm_up
from app.templating import STATIC_DIR, templates


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # One shared HTTP client (connection pooling) for book lookups and cover downloads.
        async with make_client() as client:
            app.state.http = client
            # Load the embedding model in the background; questions fall back to keywords
            # until it's ready.
            asyncio.get_running_loop().run_in_executor(None, warm_up, app.state)
            yield

    app = FastAPI(
        title=settings.app_name, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )

    engine = make_engine(settings)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.login_limiter = LoginRateLimiter()
    app.state.ip_login_limiter = LoginRateLimiter(max_attempts=20)
    app.state.rec_cache = IndexCache()
    app.state.embedder = None  # tests inject a fake; production loads the model lazily
    templates.env.globals["app_name"] = settings.app_name

    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie="library_session",
        max_age=settings.session_max_age_days * 24 * 60 * 60,
        same_site="lax",
        https_only=settings.https_only,
    )

    @app.exception_handler(LoginRequiredError)
    def _redirect_to_login(request: Request, exc: LoginRequiredError) -> Response:
        login_url = "/login?" + urlencode({"next": exc.next_path})
        if request.headers.get("HX-Request"):  # htmx: ask the browser to do a full redirect
            return Response(
                status_code=status.HTTP_204_NO_CONTENT, headers={"HX-Redirect": login_url}
            )
        return RedirectResponse(login_url, status_code=status.HTTP_303_SEE_OTHER)

    register_error_handlers(app)
    add_security_headers(app, settings)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> FileResponse:
        # Browsers ask for /favicon.ico regardless of <link rel="icon">.
        return FileResponse(STATIC_DIR / "icons" / "favicon-32.png", media_type="image/png")

    app.include_router(auth.router)
    app.include_router(invites.admin_router)
    app.include_router(admin_users.router)
    app.include_router(invites.public_router)
    app.include_router(locations.router)
    app.include_router(genres.router)
    app.include_router(discover.router)
    app.include_router(books.router)
    app.include_router(loans.router)
    app.include_router(reading.router)
    app.include_router(scan.router)
    app.include_router(export.router)
    app.include_router(ebooks.router)
    app.include_router(pages.router)
    return app
