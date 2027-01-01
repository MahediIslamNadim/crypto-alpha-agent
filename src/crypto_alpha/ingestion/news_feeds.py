"""Async news & official exchange announcement ingestion with strict domain verification."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

from crypto_alpha.ingestion.http_client import AsyncHTTPClient
from crypto_alpha.storage.db import Database

DEFAULT_RSS_FEEDS: dict[str, str] = {
    "Cointelegraph": "https://cointelegraph.com/rss",
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "The Block": "https://www.theblock.co/rss.xml",
    "Decrypt": "https://decrypt.co/feed",
    "Bitcoin Magazine": "https://bitcoinmagazine.com/feed",
    "NewsBTC": "https://www.newsbtc.com/feed/",
    "Bitcoin.com News": "https://news.bitcoin.com/feed/",
    "BeInCrypto": "https://beincrypto.com/feed/",
}

OFFICIAL_DOMAINS: tuple[str, ...] = (
    "binance.com",
    "mexc.com",
    "okx.com",
    "bybit.com",
    "bitget.com",
    "gate.io",
    "kucoin.com",
    "coinbase.com",
    "upbit.com",
    "htx.com",
)

CATALYST_REGEX = re.compile(
    r"\b(airdrop|will list|new listing|lists?|listing|launchpool|launchpad|ido|ieo|"
    r"presale|token sale|tge|binance alpha|snapshot|testnet incentive|delist)\b",
    re.IGNORECASE,
)

BINANCE_ANNOUNCEMENTS_URL = (
    "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
)
BYBIT_ANNOUNCEMENTS_URL = "https://api.bybit.com/v5/announcements/index"


def extract_news_flags(title: str) -> list[str]:
    """Extract normalized catalyst keywords from a headline."""
    return sorted({m.group(1).lower() for m in CATALYST_REGEX.finditer(title or "")})


def is_official_domain(url: str) -> bool:
    """Return True strictly if `url` hostname matches or is a subdomain of OFFICIAL_DOMAINS."""
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    return any(host == dom or host.endswith("." + dom) for dom in OFFICIAL_DOMAINS)


def parse_rss_xml(source_name: str, xml_text: str) -> list[dict[str, Any]]:
    """Parse RSS 2.0 or Atom XML string into normalized news items."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    raw_items: list[tuple[str | None, str | None, str | None]] = []
    for item in root.iter("item"):
        raw_items.append((item.findtext("title"), item.findtext("link"), item.findtext("pubDate")))

    if not raw_items:
        ns = "{http://www.w3.org/2005/Atom}"
        for entry in root.iter(ns + "entry"):
            ln = entry.find(ns + "link")
            href = ln.get("href") if ln is not None else None
            raw_items.append(
                (entry.findtext(ns + "title"), href, entry.findtext(ns + "updated"))
            )

    out: list[dict[str, Any]] = []
    for title, link, date_str in raw_items:
        if not title or not link:
            continue
        ts = _parse_date(date_str)
        clean_title = title.strip()
        clean_link = link.strip()
        out.append(
            {
                "source": source_name,
                "title": clean_title,
                "link": clean_link,
                "ts": ts,
                "flags": extract_news_flags(clean_title),
                "official": is_official_domain(clean_link),
            }
        )
    return out


def _parse_date(date_str: str | None) -> float:
    if not date_str:
        return time.time()
    with contextlib.suppress(TypeError, ValueError):
        return parsedate_to_datetime(date_str).timestamp()
    with contextlib.suppress(TypeError, ValueError):
        normalized = date_str[:-1] + "+00:00" if date_str.endswith("Z") else date_str
        return datetime.fromisoformat(normalized).timestamp()
    return time.time()


class NewsFeedClient:
    """Async news & official exchange announcement aggregator."""

    def __init__(
        self,
        http: AsyncHTTPClient,
        rss_feeds: dict[str, str] | None = None,
    ) -> None:
        self.http = http
        self.rss_feeds = dict(DEFAULT_RSS_FEEDS if rss_feeds is None else rss_feeds)

    async def fetch_binance_official(self, page_size: int = 10) -> list[dict[str, Any]]:
        """Fetch official Binance new-listing & announcement items directly from Binance CMS."""
        data = await self.http.get_json(
            BINANCE_ANNOUNCEMENTS_URL,
            params={"type": 1, "catalogId": 48, "pageNo": 1, "pageSize": page_size},
        )
        catalogs = ((data or {}).get("data") or {}).get("catalogs") or []
        out: list[dict[str, Any]] = []
        for cat in catalogs:
            for art in cat.get("articles") or []:
                title = (art.get("title") or "").strip()
                code = (art.get("code") or "").strip()
                if not title or not code:
                    continue
                link = f"https://www.binance.com/en/support/announcement/{code}"
                ts = float(art.get("releaseDate") or 0) / 1000.0 or time.time()
                out.append(
                    {
                        "source": "Binance Official",
                        "title": title,
                        "link": link,
                        "ts": ts,
                        "flags": extract_news_flags(title),
                        "official": True,
                    }
                )
        return out

    async def fetch_bybit_official(self, limit: int = 10) -> list[dict[str, Any]]:
        """Fetch official Bybit listing & launch announcements."""
        data = await self.http.get_json(
            BYBIT_ANNOUNCEMENTS_URL,
            params={"locale": "en-US", "limit": limit},
        )
        items = ((data or {}).get("result") or {}).get("list") or []
        out: list[dict[str, Any]] = []
        for item in items:
            title = (item.get("title") or "").strip()
            link = (item.get("url") or "").strip()
            if not title or not link:
                continue
            ts = float(item.get("dateTimestamp") or 0) / 1000.0 or time.time()
            out.append(
                {
                    "source": "Bybit Official",
                    "title": title,
                    "link": link,
                    "ts": ts,
                    "flags": extract_news_flags(title),
                    "official": is_official_domain(link),
                }
            )
        return out

    async def fetch_rss(self, name: str, url: str) -> list[dict[str, Any]]:
        xml_text = await self.http.get_text(url)
        if not xml_text:
            return []
        return parse_rss_xml(name, xml_text)

    async def fetch_all(self, include_official: bool = True) -> list[dict[str, Any]]:
        """Concurrently fetch all RSS feeds plus official exchange announcement feeds."""
        tasks = [self.fetch_rss(name, url) for name, url in self.rss_feeds.items()]
        if include_official:
            tasks.append(self.fetch_binance_official())
            tasks.append(self.fetch_bybit_official())
        results = await asyncio.gather(*tasks, return_exceptions=True)
        combined: list[dict[str, Any]] = []
        for res in results:
            if isinstance(res, list):
                combined.extend(res)
        combined.sort(key=lambda item: item["ts"], reverse=True)
        return combined

    async def fetch_fresh_news(
        self,
        db: Database,
        max_seen: int = 1500,
        include_official: bool = True,
    ) -> list[dict[str, Any]]:
        """Fetch all feeds and return only items unseen in SQLite FIFO `seen_items`."""
        items = await self.fetch_all(include_official=include_official)
        fresh: list[dict[str, Any]] = []
        for item in items:
            if await db.mark_seen_if_new("news", item["link"], max_items=max_seen):
                fresh.append(item)
        return fresh
