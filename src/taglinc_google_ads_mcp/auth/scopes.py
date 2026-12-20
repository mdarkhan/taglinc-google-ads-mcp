"""OAuth scopes for the Google Ads API.

Google Ads has a single OAuth scope, ``https://www.googleapis.com/auth/adwords``, for both
reading and changing accounts; there is no read-only scope. What the server may do is
therefore enforced by TagLinc's capability groups (only enabled groups register tools),
not by the scope. The same scope is requested whichever groups are enabled.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from taglinc_google_ads_mcp.config import Capability

ADWORDS: Final = "https://www.googleapis.com/auth/adwords"


def required_scopes(capabilities: Iterable[Capability]) -> tuple[str, ...]:
    """Scopes needed for the given capability groups (always just ``adwords``)."""
    del capabilities  # every group uses the same scope
    return (ADWORDS,)


def missing_scopes(granted: Iterable[str], required: Iterable[str]) -> tuple[str, ...]:
    """Required scopes not covered by the granted ones."""
    return tuple(sorted(set(required) - set(granted)))
