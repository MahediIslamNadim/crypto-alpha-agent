"""Async data ingestion layer (HTTP client, DeFi/CEX sources, EVM watcher, news feeds)."""

from crypto_alpha.ingestion.defi_sources import DeFiSources
from crypto_alpha.ingestion.evm_watcher import (
    CHAINS,
    TRANSFER_TOPIC,
    EvmWatcher,
    decode_abi_string,
    parse_transfer_log,
)
from crypto_alpha.ingestion.http_client import AsyncHTTPClient
from crypto_alpha.ingestion.news_feeds import (
    NewsFeedClient,
    extract_news_flags,
    is_official_domain,
    parse_rss_xml,
)

__all__ = [
    "CHAINS",
    "TRANSFER_TOPIC",
    "AsyncHTTPClient",
    "DeFiSources",
    "EvmWatcher",
    "NewsFeedClient",
    "decode_abi_string",
    "extract_news_flags",
    "is_official_domain",
    "parse_rss_xml",
    "parse_transfer_log",
]
