"""Translate only the application failures explicitly handled by each route."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Protocol, runtime_checkable

from fastapi import HTTPException


@runtime_checkable
class PublicError(Protocol):
    status_code: int

    def detail(self) -> dict[str, Any]: ...


def http_error(exc: PublicError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail())


@contextmanager
def translate_errors(*exception_types: type[Exception]) -> Iterator[None]:
    try:
        yield
    except exception_types as exc:
        if not isinstance(exc, PublicError):
            raise
        raise http_error(exc) from exc
