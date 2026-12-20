"""Offline demo mode: synthetic Google Ads accounts served by an in-memory fake API."""

from taglinc_google_ads_mcp.demo.backend import (
    DEMO_CUSTOMER_IDS,
    DEMO_DEFAULT_CUSTOMER,
    DEMO_MANAGER_ID,
    DEMO_NOTE,
    FakeAdsServer,
    demo_transport,
)

__all__ = [
    "DEMO_CUSTOMER_IDS",
    "DEMO_DEFAULT_CUSTOMER",
    "DEMO_MANAGER_ID",
    "DEMO_NOTE",
    "FakeAdsServer",
    "demo_transport",
]
