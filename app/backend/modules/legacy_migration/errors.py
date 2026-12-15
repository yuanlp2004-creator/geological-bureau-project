"""旧方法迁移业务错误。"""

from __future__ import annotations

from ...errors import DomainError


class LegacyMigrationError(DomainError):
    pass
