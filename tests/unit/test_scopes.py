from __future__ import annotations

from taglinc_google_ads_mcp.auth.scopes import ADWORDS, missing_scopes, required_scopes
from taglinc_google_ads_mcp.config import Capability


def test_every_group_uses_the_single_adwords_scope() -> None:
    assert required_scopes({Capability.READ, Capability.ANALYZE}) == (ADWORDS,)
    assert required_scopes(set(Capability)) == (ADWORDS,)


def test_adwords_scope_value() -> None:
    assert ADWORDS == "https://www.googleapis.com/auth/adwords"


def test_missing_scopes_reported() -> None:
    other = "https://www.googleapis.com/auth/analytics.readonly"
    assert missing_scopes([other], [ADWORDS]) == (ADWORDS,)
    assert missing_scopes([ADWORDS, other], [ADWORDS]) == ()
