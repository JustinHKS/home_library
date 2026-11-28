"""Friendly HTML error pages for browsers; plain responses for everything else."""

import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect

from app.templating import templates

logger = logging.getLogger(__name__)

MESSAGES = {
    400: ("Something's not right", "That request didn't make sense. Go back and try again."),
    403: ("Not allowed", "You don't have permission to do that. Try reloading the page."),
    404: ("Not found", "That page or book doesn't exist. It may have been deleted."),
    405: ("Not allowed", "That action isn't available here."),
    422: (
        "Something's not right",
        "Some of the details sent weren't valid. Go back and try again.",
    ),
    500: ("Something went wrong", "An unexpected error happened. Try again in a moment."),
}


def _wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "") and not request.headers.get(
        "HX-Request"
    )


def _render(request: Request, status_code: int, detail: str | None = None) -> Response:
    heading, message = MESSAGES.get(status_code, MESSAGES[500 if status_code >= 500 else 400])
    if not _wants_html(request):
        # htmx and API callers get a short body (htmx shows nothing for 4xx/5xx by default).
        return JSONResponse({"detail": detail or heading}, status_code=status_code)
    context = {"status_code": status_code, "heading": heading, "message": message}
    response: HTMLResponse = templates.TemplateResponse(
        request, "error.html", context, status_code=status_code
    )
    return response


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
        response = _render(request, exc.status_code, str(exc.detail))
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> Response:
        return _render(request, status.HTTP_422_UNPROCESSABLE_CONTENT)

    @app.exception_handler(ClientDisconnect)
    async def _client_gone(request: Request, exc: ClientDisconnect) -> Response:
        # The browser cancelled (navigated away, retried, lost signal): nothing to answer.
        logger.info("Client disconnected during %s %s", request.method, request.url.path)
        return Response(status_code=499)

    @app.exception_handler(Exception)
    async def _server_error(request: Request, exc: Exception) -> Response:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return _render(request, status.HTTP_500_INTERNAL_SERVER_ERROR)
