"""Bearer token authentication store (SHA-256 hashed secrets, optional expiry)."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

from .models import TokenMeta, TokenSecret


class TokenStore:
    """Persists SHA-256 hashed API tokens.

    Following docs/api.md: when ZERO tokens have been issued, open local access is allowed;
    once at least one token exists (or if bearer header is sent), valid Bearer auth is enforced
    for non-browser / token-protected calls while same-origin UI works smoothly.
    Wait: let's match the exact Go auth/store.go behavior!
    """

    def __init__(self, state_dir: str | Path):
        self._file = Path(state_dir) / "tokens.json"
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._records: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not self._file.exists():
            return
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            for rec in data:
                self._records[rec["id"]] = rec
        except Exception:
            pass

    def _save_locked(self) -> None:
        tmp = self._file.with_suffix(".tmp.json")
        tmp.write_text(json.dumps(list(self._records.values()), indent=2), encoding="utf-8")
        os.replace(tmp, self._file)

    @staticmethod
    def _hash(secret: str) -> str:
        return hashlib.sha256(secret.encode("utf-8")).hexdigest()

    def create(self, name: str, expires_at: datetime | None = None) -> TokenSecret:
        if not name:
            raise ValueError("token name is required")
        token_id = f"tok_{secrets.token_hex(6)}"
        raw_secret = f"d777_{secrets.token_urlsafe(24)}"
        now = datetime.now(timezone.utc)
        rec = {
            "id": token_id,
            "name": name,
            "secret_hash": self._hash(raw_secret),
            "created_at": now.isoformat(),
            "expires_at": expires_at.isoformat() if expires_at else None,
        }
        with self._lock:
            self._records[token_id] = rec
            self._save_locked()
        return TokenSecret(
            id=token_id,
            name=name,
            secret=raw_secret,
            created_at=now,
            expires_at=expires_at,
        )

    def list_tokens(self) -> list[TokenMeta]:
        with self._lock:
            out = [
                TokenMeta(
                    id=r["id"],
                    name=r["name"],
                    created_at=datetime.fromisoformat(r["created_at"]),
                    expires_at=datetime.fromisoformat(r["expires_at"]) if r.get("expires_at") else None,
                )
                for r in self._records.values()
            ]
        out.sort(key=lambda t: t.created_at, reverse=True)
        return out

    def revoke(self, token_id: str) -> None:
        with self._lock:
            if token_id not in self._records:
                raise KeyError(f"token {token_id} not found")
            del self._records[token_id]
            self._save_locked()

    def has_any_tokens(self) -> bool:
        with self._lock:
            return len(self._records) > 0

    def validate(self, secret: str) -> TokenMeta | None:
        if not secret:
            return None
        target_hash = self._hash(secret)
        now = datetime.now(timezone.utc)
        with self._lock:
            for r in self._records.values():
                if secrets.compare_digest(r["secret_hash"], target_hash):
                    exp = datetime.fromisoformat(r["expires_at"]) if r.get("expires_at") else None
                    if exp is not None:
                        if exp.tzinfo is None:
                            exp = exp.replace(tzinfo=timezone.utc)
                        if exp <= now:
                            return None
                    return TokenMeta(
                        id=r["id"],
                        name=r["name"],
                        created_at=datetime.fromisoformat(r["created_at"]),
                        expires_at=exp,
                    )
        return None
