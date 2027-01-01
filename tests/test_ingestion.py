"""Tests for async ingestion core and legacy bug fixes (Step 2)."""

from pathlib import Path
from typing import Any

import pytest

from crypto_alpha.ingestion import (
    CHAINS,
    TRANSFER_TOPIC,
    AsyncHTTPClient,
    DeFiSources,
    EvmWatcher,
    NewsFeedClient,
    decode_abi_string,
    extract_news_flags,
    is_official_domain,
    parse_rss_xml,
    parse_transfer_log,
)
from crypto_alpha.storage import Database


class _FakeHTTP(AsyncHTTPClient):
    """Offline stub for AsyncHTTPClient returning canned responses."""

    def __init__(self, get_map: dict[str, Any] | None = None, text_map: dict[str, str] | None = None):
        super().__init__()
        self.get_map = get_map or {}
        self.text_map = text_map or {}

    async def get_json(self, url: str, params=None, headers=None, retries=None, timeout_sec=None):
        return self.get_map.get(url)

    async def get_text(self, url: str, params=None, headers=None, retries=None, timeout_sec=None):
        return self.text_map.get(url)


def test_official_domain_anti_spoofing_and_flags():
    assert is_official_domain("https://www.binance.com/en/support/announcement/abc") is True
    assert is_official_domain("https://mexc.com/support/articles/123") is True
    assert is_official_domain("https://binance.com.evil.io/airdrop") is False
    assert is_official_domain("https://cointelegraph.com/news/btc") is False
    assert extract_news_flags("Binance will list XYZ; Launchpool & Airdrop live") == [
        "airdrop",
        "launchpool",
        "will list",
    ]


def test_parse_rss_and_atom_xml():
    rss = """<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item>
        <title>MEXC will list ALPHA</title>
        <link>https://www.mexc.com/support/alpha</link>
        <pubDate>Thu, 01 Jan 2027 10:00:00 GMT</pubDate>
      </item>
    </channel></rss>"""
    items = parse_rss_xml("TestRSS", rss)
    assert len(items) == 1
    assert items[0]["official"] is True
    assert "will list" in items[0]["flags"]

    atom = """<?xml version="1.0"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>New Airdrop Rumor</title>
        <link href="https://decrypt.co/rumor"/>
        <updated>2027-01-01T10:00:00Z</updated>
      </entry>
    </feed>"""
    atom_items = parse_rss_xml("TestAtom", atom)
    assert len(atom_items) == 1
    assert atom_items[0]["official"] is False
    assert atom_items[0]["flags"] == ["airdrop"]


def test_evm_transfer_parse_and_abi_decode():
    log = {
        "topics": [TRANSFER_TOPIC, "0x" + "0" * 24 + "ab" * 20, "0x" + "0" * 24 + "cd" * 20],
        "data": hex(2_500_000 * 10**18),
        "transactionHash": "0xtxhash",
        "blockNumber": hex(12345),
        "address": "0xToKeN",
    }
    parsed = parse_transfer_log(log)
    assert parsed is not None
    assert parsed["raw"] == 2_500_000 * 10**18
    assert parsed["block"] == 12345
    assert parsed["token"] == "0xtoken"

    dyn = "0x" + "20".rjust(64, "0") + "3".rjust(64, "0") + b"ABC".hex().ljust(64, "0")
    b32 = "0x" + b"WBNB".hex().ljust(64, "0")
    assert decode_abi_string(dyn) == "ABC"
    assert decode_abi_string(b32) == "WBNB"
    assert CHAINS["eth"]["default_block_time_sec"] == 12.0
    assert CHAINS["base"]["default_block_time_sec"] == 2.0


@pytest.mark.asyncio
async def test_scan_whales_does_not_advance_cursor_on_rpc_failure(tmp_path: Path):
    http = _FakeHTTP()
    defi = DeFiSources(http)
    watcher = EvmWatcher(http, defi)

    async def fake_block_number(_chain: str) -> int:
        return 5000

    async def failing_get_logs(*_args, **_kwargs):
        return [], False

    watcher.block_number = fake_block_number  # type: ignore[method-assign]
    watcher.get_logs = failing_get_logs  # type: ignore[method-assign]

    async with Database(tmp_path / "whales.db") as db:
        await db.set_kv("blocks:bsc", 4900)
        events = await watcher.scan_whales("bsc", db, min_usd=1_000_000.0)
        assert events == []
        # Cursor MUST stay at 4900 because get_logs failed
        assert await db.get_kv("blocks:bsc") == 4900

        # Now succeed -> cursor advances to 5000 and whale event is returned
        whale_log = {
            "topics": [TRANSFER_TOPIC, "0x" + "0" * 24 + "11" * 20, "0x" + "0" * 24 + "22" * 20],
            "data": hex(2_000_000 * 10**18),
            "transactionHash": "0xwhale1",
            "blockNumber": hex(4950),
            "address": CHAINS["bsc"]["tokens"]["USDT"][0],
        }

        async def ok_get_logs(_chain, _a, _b, flt, _calls, _depth=0):
            if flt["address"] == CHAINS["bsc"]["tokens"]["USDT"][0]:
                return [whale_log], True
            return [], True

        watcher.get_logs = ok_get_logs  # type: ignore[method-assign]
        events = await watcher.scan_whales("bsc", db, min_usd=1_000_000.0)
        assert len(events) == 1
        assert events[0]["usd"] == pytest.approx(2_000_000.0)
        assert await db.get_kv("blocks:bsc") == 5000


@pytest.mark.asyncio
async def test_wallet_flows_filters_low_liquidity_scam_tokens():
    scam_tok = "0x" + "aa" * 20
    legit_tok = "0x" + "bb" * 20
    wallet = "0x" + "cc" * 20

    http = _FakeHTTP(
        get_map={
            f"https://api.dexscreener.com/latest/dex/tokens/{scam_tok}": {
                "pairs": [{"chainId": "bsc", "priceUsd": "10.0", "liquidity": {"usd": 500.0}}]
            },
            f"https://api.dexscreener.com/latest/dex/tokens/{legit_tok}": {
                "pairs": [{"chainId": "bsc", "priceUsd": "2.0", "liquidity": {"usd": 150_000.0}}]
            },
        }
    )
    defi = DeFiSources(http)
    watcher = EvmWatcher(http, defi)

    async def fake_block_number(_chain: str) -> int:
        return 10_000

    async def fake_block_ts(_chain: str, _n: int) -> int | None:
        return None

    async def fake_token_meta(_chain: str, addr: str) -> tuple[str, int]:
        return ("SCAM", 18) if addr == scam_tok else ("LEGIT", 18)

    async def fake_get_logs(_chain, _a, _b, flt, _calls, _depth=0):
        # Only return logs for inbound direction (topics length == 3)
        if len(flt["topics"]) == 3:
            return [
                {
                    "topics": [TRANSFER_TOPIC, "0x" + "0" * 24 + "99" * 20, flt["topics"][2]],
                    "data": hex(1000 * 10**18),
                    "transactionHash": "0x1",
                    "blockNumber": hex(9990),
                    "address": scam_tok,
                },
                {
                    "topics": [TRANSFER_TOPIC, "0x" + "0" * 24 + "99" * 20, flt["topics"][2]],
                    "data": hex(500 * 10**18),
                    "transactionHash": "0x2",
                    "blockNumber": hex(9991),
                    "address": legit_tok,
                },
            ], True
        return [], True

    watcher.block_number = fake_block_number  # type: ignore[method-assign]
    watcher.block_timestamp = fake_block_ts  # type: ignore[method-assign]
    watcher.token_meta = fake_token_meta  # type: ignore[method-assign]
    watcher.get_logs = fake_get_logs  # type: ignore[method-assign]

    flows = await watcher.wallet_flows("bsc", wallet, hours=1.0, min_liquidity_usd=25_000.0)
    assert flows is not None
    assert [b["sym"] for b in flows["buys"]] == ["LEGIT"]
    assert flows["buys"][0]["liq"] == 150_000.0


@pytest.mark.asyncio
async def test_news_client_official_feeds_and_fifo_dedup(tmp_path: Path):
    http = _FakeHTTP(
        get_map={
            "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query": {
                "data": {
                    "catalogs": [
                        {
                            "articles": [
                                {
                                    "title": "Binance Will List ALPHA (ALPHA)",
                                    "code": "alpha123",
                                    "releaseDate": 1_700_000_000_000,
                                }
                            ]
                        }
                    ]
                }
            },
            "https://api.bybit.com/v5/announcements/index": {"result": {"list": []}},
        }
    )
    client = NewsFeedClient(http, rss_feeds={})
    async with Database(tmp_path / "news.db") as db:
        first_batch = await client.fetch_fresh_news(db, include_official=True)
        assert len(first_batch) == 1
        assert first_batch[0]["official"] is True
        assert first_batch[0]["source"] == "Binance Official"
        assert "will list" in first_batch[0]["flags"]

        # Second call returns empty due to SQLite FIFO deduplication
        second_batch = await client.fetch_fresh_news(db, include_official=True)
        assert second_batch == []
