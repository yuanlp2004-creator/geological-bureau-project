"""Application errors shared by validators and services. No transport dependency."""

from __future__ import annotations

from typing import Any


class DomainError(ValueError):
    """The error code and details remain stable across HTTP and desktop calls."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None, status_code: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.status_code = status_code

    def detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}
