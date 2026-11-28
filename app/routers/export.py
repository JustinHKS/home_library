"""CSV download of the library, honouring the same search/filters as the library page."""

from collections.abc import Iterator
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app.routers.deps import PROTECTED
from app.services.books import Filters
from app.services.export import iter_csv

router = APIRouter(dependencies=PROTECTED)


@router.get("/export.csv")
def export_csv(
    request: Request,
    q: Annotated[str, Query(max_length=200)] = "",
    genre: str = "",
    location: str = "",
    format: str = "",
) -> StreamingResponse:
    filters = Filters(q=q.strip(), genre=genre, location=location, format=format)
    factory = request.app.state.sessionmaker

    def stream() -> Iterator[str]:
        # Own session: the request's session may be closed before streaming finishes.
        with factory() as db:
            yield from iter_csv(db, filters)

    filename = f"library-{date.today().isoformat()}.csv"
    return StreamingResponse(
        stream(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
