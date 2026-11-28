"""Shared router dependencies."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from app.auth import require_user, verify_csrf
from app.db import get_db

Db = Annotated[Session, Depends(get_db)]

# Every logged-in router uses this: requires a user and checks CSRF on POST.
PROTECTED = [Depends(require_user), Depends(verify_csrf)]
