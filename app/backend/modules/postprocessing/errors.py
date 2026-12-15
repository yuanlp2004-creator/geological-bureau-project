"""后处理业务错误。"""

from __future__ import annotations

from ...errors import DomainError


class PostProcessingError(DomainError):
    pass
