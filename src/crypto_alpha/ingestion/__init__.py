"""Async data ingestion layer (HTTP client, CEX WS, DeFi sources, EVM watcher, news)."""

from crypto_alpha.ingestion.cex_ws import (
    BINANCE_MINI_TICKER_WS,
    DEFAULT_MEXC_CHANNELS,
    MEXC_SPOT_WS,
    CexWebSocketClient,
    TickerTick,
    build_mexc_subscribe_payload,
    parse_binance_mini_ticker,
    parse_mexc_mini_ticker,
)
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
    "BINANCE_MINI_TICKER_WS",
    "CHAINS",
    "DEFAULT_MEXC_CHANNELS",
    "MEXC_SPOT_WS",
    "TRANSFER_TOPIC",
    "AsyncHTTPClient",
    "CexWebSocketClient",
    "DeFiSources",
    "EvmWatcher",
    "NewsFeedClient",
    "TickerTick",
    "build_mexc_subscribe_payload",
    "decode_abi_string",
    "extract_news_flags",
    "is_official_domain",
    "parse_binance_mini_ticker",
    "parse_mexc_mini_ticker",
    "parse_rss_xml",
    "parse_transfer_log",
]
