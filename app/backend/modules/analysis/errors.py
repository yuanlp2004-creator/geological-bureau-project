"""分析模块共用的业务错误。"""

from __future__ import annotations

from typing import Any

from ...errors import DomainError


class AnalysisError(DomainError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None, status_code: int = 409):
        super().__init__(code, message, details=details, status_code=status_code)
