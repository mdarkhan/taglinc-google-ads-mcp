"""Retry with exponential backoff and full jitter, only for retryable failures."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

from taglinc_google_ads_mcp._logging import get_logger
from taglinc_google_ads_mcp.api.errors import map_exception

T = TypeVar("T")

_log = get_logger("api.retry")


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 4
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False, compare=False)
    rand: Callable[[], float] = field(default=random.random, repr=False, compare=False)

    def delay_for(self, attempt: int) -> float:
        """Full-jitter delay before retry number ``attempt`` (1-based)."""
        cap = min(self.max_delay_s, self.base_delay_s * (2 ** (attempt - 1)))
        return float(cap * self.rand())


NO_RETRY = RetryPolicy(max_attempts=1)


def call_with_retry(fn: Callable[[], T], policy: RetryPolicy, *, operation: str) -> T:
    """Run ``fn``; on retryable errors back off and try again up to ``max_attempts``.

    Every failure leaves as a :class:`AdsApiError`.
    """
    attempt = 1
    while True:
        try:
            return fn()
        except Exception as raw:
            error = map_exception(raw)
            if not error.retryable or attempt >= policy.max_attempts:
                raise error from None
            delay = policy.delay_for(attempt)
            _log.warning(
                "%s failed (%s), retry %d/%d in %.2fs",
                operation,
                error.kind,
                attempt,
                policy.max_attempts - 1,
                delay,
            )
            policy.sleep(delay)
            attempt += 1
