"""Six-digit pairing codes (PROTOCOL.md §3). Ported from vr-vision-console/app/pairing.py.

Codes live in memory only. A code exists only while its headset is connected and
waiting, so nothing here needs to survive a restart: the headset gets a new code
when it reconnects.
"""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field


@dataclass
class _Guesses:
    count: int = 0
    since: float = field(default_factory=time.monotonic)


class PairingCodes:
    def __init__(self, ttl_s: float = 300, max_wrong: int = 5, window_s: float = 300):
        self.ttl_s = ttl_s
        self.max_wrong = max_wrong
        self.window_s = window_s
        self._by_code: dict[str, tuple[str, float]] = {}   # code -> (deviceId, expires at, monotonic)
        self._by_device: dict[str, str] = {}               # deviceId -> code
        self._wrong: dict[str, _Guesses] = {}              # client address -> wrong guesses

    def issue(self, device_id: str) -> tuple[str, int]:
        """A fresh code for this headset; any older one stops working.

        Returns (code, expiresAt in ms since 1970), as `pair.code` needs.
        """
        self.revoke(device_id)
        while True:
            code = f"{secrets.randbelow(1_000_000):06d}"
            if code not in self._by_code:
                break
        self._by_code[code] = (device_id, time.monotonic() + self.ttl_s)
        self._by_device[device_id] = code
        return code, int((time.time() + self.ttl_s) * 1000)

    def revoke(self, device_id: str) -> None:
        code = self._by_device.pop(device_id, None)
        if code:
            self._by_code.pop(code, None)

    def may_try(self, client: str) -> bool:
        """False once this client has guessed wrong too often recently."""
        guesses = self._wrong.get(client)
        if guesses is None:
            return True
        if time.monotonic() - guesses.since > self.window_s:
            del self._wrong[client]
            return True
        return guesses.count < self.max_wrong

    def claim(self, code: str, client: str) -> str | None:
        """Use a code. Returns its deviceId, or None if it is wrong or expired.

        A correct code is deleted at once, so it works only once.
        """
        clean = "".join(ch for ch in code if not ch.isspace())
        entry = self._by_code.get(clean)
        if entry is None or entry[1] < time.monotonic():
            self._wrong.setdefault(client, _Guesses()).count += 1
            return None
        device_id = entry[0]
        self.revoke(device_id)
        return device_id
