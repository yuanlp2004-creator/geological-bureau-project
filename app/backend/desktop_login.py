"""Windows desktop sign-in. Only the verifier goes into the application database."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path


def is_local_administrator() -> bool:
    """Check the signed-in Windows account, without elevating the application."""
    if os.name != "nt":
        return False
    import pywintypes
    import win32api
    import win32net
    import win32netcon
    import win32security

    try:
        # Use the qualified account name and the localized built-in group name.
        account = win32api.GetUserNameEx(win32api.NameSamCompatible)
        sid = win32security.CreateWellKnownSid(win32security.WinBuiltinAdministratorsSid)
        administrators = win32security.LookupAccountSid(None, sid)[0]
        groups = win32net.NetUserGetLocalGroups(None, account, win32netcon.LG_INCLUDE_INDIRECT)
        return administrators in groups
    except pywintypes.error:
        return False


@dataclass(frozen=True)
class DesktopTicket:
    user_id: int
    secret: bytes = field(repr=False)

    @staticmethod
    def _scope(startup_dir: Path) -> bytes:
        # Keep the binding stable when the application moves its database.
        return ("GeoSpectrum/desktop/v1/" + os.path.normcase(str(startup_dir.resolve()))).encode("utf-8")

    @classmethod
    def issue(cls, user_id: int, startup_dir: Path) -> tuple[DesktopTicket, str]:
        import win32crypt

        ticket = cls(user_id, secrets.token_bytes(32))
        data = user_id.to_bytes(8, "big") + ticket.secret
        # CRYPTPROTECT_UI_FORBIDDEN only. Do not use the machine-wide flag.
        blob = win32crypt.CryptProtectData(data, "GeoSpectrum", cls._scope(startup_dir), None, None, 1)
        return ticket, base64.b64encode(blob).decode("ascii")

    @classmethod
    def open(cls, encoded: str, startup_dir: Path) -> DesktopTicket | None:
        import pywintypes
        import win32crypt

        try:
            blob = base64.b64decode(encoded, validate=True)
            _, data = win32crypt.CryptUnprotectData(blob, cls._scope(startup_dir), None, None, 1)
        except (ValueError, pywintypes.error):
            return None
        if len(data) != 40:
            return None
        user_id = int.from_bytes(data[:8], "big")
        return cls(user_id, data[8:]) if 0 < user_id < 2**63 else None

    def verifier(self, account, roles, permissions) -> str:
        state = json.dumps([
            self.user_id, account["username"], account["password_hash"], account["updated_at"],
            roles, sorted(permissions),
        ], separators=(",", ":")).encode("utf-8")
        return hmac.new(self.secret, state, hashlib.sha256).hexdigest()
