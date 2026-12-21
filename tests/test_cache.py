"""Cache behaviour: live answers are stored, failures fall back to the stored copy with its date."""
import pytest

from jlcpcb_account_mcp import cached
from jlcpcb_account_mcp.cache import Cache
from jlcpcb_account_mcp.client import NoJlcTab
from test_catalog import FakeClient, row


class DownClient:
    """Simulates a closed debugging browser."""

    def post(self, path, body):
        raise NoJlcTab("browser closed")


def inv_row(code, stock):
    return {"componentCode": code, "componentModel": code + "-M", "privateStock": stock, "partsType": "BASIC"}


@pytest.fixture
def cache(tmp_path):
    return Cache(tmp_path / "c.sqlite3")


def test_inventory_falls_back_to_cache_with_date_and_error(cache):
    live = cached.get_inventory(FakeClient([], inv=[inv_row("C1", 5)]), cache)
    assert live["source"] == "live"
    offline = cached.get_inventory(DownClient(), cache)
    assert offline["source"] == "cache" and offline["updated_at"] == live["updated_at"]
    assert offline["items"][0]["quantity"] == 5 and "NoJlcTab" in offline["live_error"]


def test_no_cache_and_no_network_raises_live_error(cache):
    with pytest.raises(NoJlcTab):
        cached.get_inventory(DownClient(), cache)


def test_never_mode_does_not_use_cache(cache):
    cached.get_inventory(FakeClient([], inv=[inv_row("C1", 5)]), cache)
    with pytest.raises(NoJlcTab):
        cached.get_inventory(DownClient(), cache, "never")


def test_only_mode_skips_network(cache):
    cached.get_inventory(FakeClient([], inv=[inv_row("C1", 5)]), cache)
    assert cached.get_inventory(DownClient(), cache, "only")["source"] == "cache"


def test_line_refresh_updates_one_line_and_drops_vanished_ones(cache):
    cached.get_inventory(FakeClient([], inv=[inv_row("C1", 5), inv_row("C2", 7)]), cache)
    # C1 now has 9, C2 is gone from the live inventory (the fake returns the same list for any keyword).
    report = cached.refresh_inventory_lines(FakeClient([], inv=[inv_row("C1", 9)]), cache, ["C1", "C2"])
    assert [r["status"] for r in report] == ["updated", "not_in_inventory"]
    items = {i["code"]: i["quantity"] for i in cache.load_inventory()[0]}
    assert items == {"C1": 9}


def test_search_is_cached_per_exact_parameters_and_feeds_part_cache(cache):
    client = FakeClient([row("C1", "100mW", 10)])
    live = cached.search(client, cache, "1k 0603", package="0603")
    assert live["source"] == "live"
    hit = cached.search(DownClient(), cache, "1k 0603", package="0603")
    assert hit["source"] == "cache" and hit["matches"][0]["code"] == "C1"
    with pytest.raises(NoJlcTab):  # a different query has no cached answer
        cached.search(DownClient(), cache, "10k 0603", package="0603")
    assert cached.get_part(DownClient(), cache, "C1")["source"] == "cache"


def test_part_refresh_and_status(cache):
    cached.get_part(FakeClient([row("C1", "100mW", 10)]), cache, "C1")
    report = cached.refresh_parts(FakeClient([row("C1", "100mW", 3)]), cache, ["C1", "C9"])
    assert [r["status"] for r in report] == ["updated", "not_in_catalogue"]
    assert cache.get_part("C1")[0]["stock"] == 3
    assert cache.status()["parts"]["count"] == 1
