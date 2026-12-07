"""In-memory sliding-window rate limiting and the daily Claude extraction quota.

In-memory is enough because the backend runs a single uvicorn worker (see the
Dockerfile). If it ever runs several workers/instances, each would keep its own
counters and this should move to a shared store (e.g. Redis/Postgres)."""
from __future__ import annotations

import math
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models.document import Document
from app.models.document_extraction import DocumentExtraction


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._calls = 0

    def hit(self, key: str, limit: int, window_seconds: float) -> float | None:
        """Records one request for `key`. Returns None if it is allowed, or the number
        of seconds until the next request would be allowed if the limit is exceeded
        (a rejected request is not counted)."""
        now = time.monotonic()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - window_seconds:
                hits.popleft()
            if len(hits) >= limit:
                return max(hits[0] + window_seconds - now, 0.0)
            hits.append(now)
            self._calls += 1
            if self._calls % 1000 == 0:
                self._prune(now)
            return None

    def _prune(self, now: float, max_window_seconds: float = 3600) -> None:
        # Drop keys that have been idle for longer than any window, so memory stays bounded.
        stale = [k for k, hits in self._hits.items() if not hits or hits[-1] <= now - max_window_seconds]
        for key in stale:
            del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def retry_after_header(seconds: float) -> dict[str, str]:
    return {"Retry-After": str(max(1, math.ceil(seconds)))}


def ai_extractions_last_24h(db: Session, company_id: uuid.UUID) -> int:
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24)
    return (
        db.query(DocumentExtraction.id)
        .join(Document, Document.id == DocumentExtraction.document_id)
        .filter(
            Document.company_id == company_id,
            DocumentExtraction.extraction_method == "ai",
            DocumentExtraction.created_at >= since,
        )
        .count()
    )
