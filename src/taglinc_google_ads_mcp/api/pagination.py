"""Pagination results for Google Ads API search calls."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class Page(BaseModel):
    """Items from one or more API pages.

    ``next_page_token`` is set when more items exist; pass it back to continue exactly
    where this page stopped.
    """

    items: list[dict[str, Any]] = Field(default_factory=list)
    next_page_token: str | None = None
    pages_fetched: int = 0

    @property
    def has_more(self) -> bool:
        return self.next_page_token is not None
