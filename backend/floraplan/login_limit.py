"""Bound password verification before contacting the database or identity provider."""
from math import ceil
from threading import Lock
from time import monotonic

from fastapi import HTTPException, Request


class LoginLimiter:
    window = 60
    per_peer = 60
    per_login = 8
    max_keys = 4096

    def __init__(self):
        self._lock = Lock()
        self._until = 0.0
        self._peers: dict[str, int] = {}
        self._logins: dict[str, int] = {}

    def check(self, request: Request, login: str) -> None:
        peer = request.client.host if request.client else ""
        key = login.casefold()[:64]
        with self._lock:
            now = monotonic()
            if now >= self._until:
                self._until = now + self.window
                self._peers.clear()
                self._logins.clear()
            peer_count = self._peers.get(peer, 0)
            login_count = self._logins.get(key, 0)
            if (peer_count >= self.per_peer or login_count >= self.per_login
                    or (peer not in self._peers and len(self._peers) >= self.max_keys)
                    or (key not in self._logins and len(self._logins) >= self.max_keys)):
                raise HTTPException(
                    429, "Слишком много попыток входа. Повторите позже",
                    headers={"Retry-After": str(ceil(self._until - now))},
                )
            self._peers[peer] = peer_count + 1
            self._logins[key] = login_count + 1
