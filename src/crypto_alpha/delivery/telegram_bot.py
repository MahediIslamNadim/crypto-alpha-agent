"""Interactive Telegram Bot: Bengali alert cards, inline buttons, and slash commands."""

from __future__ import annotations

import html
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
from pydantic import BaseModel, Field

from crypto_alpha.scoring.outcome_tracker import OutcomeTracker
from crypto_alpha.storage.models import SmartWalletRecord

if TYPE_CHECKING:
    from types import TracebackType
    from typing import Self

    from crypto_alpha.storage.db import Database

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"

AuditCallback = Callable[[str, str], Awaitable[str]]
ChartCallback = Callable[[str, str], Awaitable[Path | None]]


class InlineButton(BaseModel):
    """Telegram inline keyboard button descriptor."""

    text: str
    callback_data: str = Field(max_length=64)


def _trim_cb(value: str, max_len: int = 64) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= max_len:
        return value
    return encoded[:max_len].decode("utf-8", errors="ignore")


def format_alert_card_bn(
    *,
    symbol: str,
    chain: str,
    score: int,
    grade: str,
    verdict: str,
    entry_price: float,
    summary_bn: str = "",
    reasons: list[str] | None = None,
    liquidity_usd: float | None = None,
    volume_24h: float | None = None,
) -> str:
    """Format a high-priority Bengali HTML alert card safe for Telegram `HTML` mode."""
    esc_symbol = html.escape(symbol.upper())
    esc_chain = html.escape(chain.upper())
    esc_grade = html.escape(grade)
    esc_verdict = html.escape(verdict)

    badge = "🚨" if grade == "A+" else "🔥" if score >= 75 else "📊"
    lines = [
        f"{badge} <b>CryptoAlpha অ্যালার্ট — {esc_symbol}</b> ({esc_chain})",
        f"⭐ <b>স্কোর:</b> {score}/100 (গ্রেড <b>{esc_grade}</b>) | ভার্ডিক্ট: <b>{esc_verdict}</b>",
        f"💵 <b>এন্ট্রি প্রাইস:</b> ${entry_price:,.6g}",
    ]
    if volume_24h is not None and volume_24h > 0:
        lines.append(f"📈 <b>২৪ ঘণ্টা ভলিউম:</b> ${volume_24h:,.0f}")
    if liquidity_usd is not None and liquidity_usd > 0:
        lines.append(f"💧 <b>লিকুইডিটি:</b> ${liquidity_usd:,.0f}")

    if summary_bn.strip():
        lines.append("")
        lines.append(f"🧠 <b>AI থিসিস:</b> {html.escape(summary_bn.strip())}")

    if reasons:
        lines.append("")
        lines.append("<b>মূল কারণ:</b>")
        for item in reasons[:4]:
            cleaned = item.strip()
            if cleaned:
                lines.append(f"• {html.escape(cleaned)}")

    lines.append("")
    lines.append("<i>⚠️ এটি কোনো আর্থিক পরামর্শ নয় — নিজস্ব রিসার্চ (DYOR) করুন।</i>")
    return "\n".join(lines)


def build_alert_keyboard(
    *,
    chain: str,
    symbol: str,
    wallet_or_token: str = "",
) -> dict[str, list[list[dict[str, str]]]]:
    """Build Telegram `reply_markup` inline keyboard for an alpha alert card."""
    c_key = chain.strip().lower()[:16]
    s_key = symbol.strip().upper()[:16]
    target = (wallet_or_token.strip() or s_key)[:28]

    row1 = [
        InlineButton(
            text="🔍 Deep Audit",
            callback_data=_trim_cb(f"audit:{c_key}:{s_key}"),
        ).model_dump(),
        InlineButton(
            text="🐋 Track Wallet",
            callback_data=_trim_cb(f"track:{c_key}:{target}"),
        ).model_dump(),
    ]
    row2 = [
        InlineButton(
            text="🔇 Mute 24h",
            callback_data=_trim_cb(f"mute:{c_key}:{s_key}"),
        ).model_dump(),
        InlineButton(
            text="📉 Show Chart",
            callback_data=_trim_cb(f"chart:{c_key}:{s_key}"),
        ).model_dump(),
    ]
    return {"inline_keyboard": [row1, row2]}


def parse_command(text: str) -> tuple[str, list[str]]:
    """Parse a Telegram slash command (stripping optional `@botname` suffix)."""
    parts = text.strip().split()
    if not parts or not parts[0].startswith("/"):
        return "", []
    cmd = parts[0].split("@", 1)[0].lower()
    return cmd, parts[1:]


class TelegramBotHandler:
    """Routes Telegram commands and inline button callbacks against SQLite storage."""

    def __init__(
        self,
        *,
        db: Database,
        audit_callback: AuditCallback | None = None,
        chart_callback: ChartCallback | None = None,
    ) -> None:
        self.db = db
        self.audit_callback = audit_callback
        self.chart_callback = chart_callback
        self._local_mutes: dict[str, float] = {}

    async def is_muted(self, chain: str, symbol: str, *, now: float | None = None) -> bool:
        """Return True if `(chain, symbol)` is currently within a 24h mute window."""
        ts = now if now is not None else time.time()
        key = f"tg_mute:{chain.strip().lower()}:{symbol.strip().upper()}"
        local_until = self._local_mutes.get(key)
        if local_until is not None and ts < local_until:
            return True

        try:
            cur = await self.db.conn.execute(
                "SELECT value_json FROM kv_state WHERE key = ?",
                (key,),
            )
            row = await cur.fetchone()
            if row is not None:
                data = json.loads(str(row[0]))
                until = float(data.get("until", 0.0)) if isinstance(data, dict) else 0.0
                return ts < until
        except Exception:  # noqa: BLE001
            return False
        return False

    async def mute_symbol(
        self,
        chain: str,
        symbol: str,
        *,
        hours: float = 24.0,
        now: float | None = None,
    ) -> float:
        """Mute alerts for `(chain, symbol)` for `hours` and persist if `kv_state` exists."""
        ts = now if now is not None else time.time()
        until = ts + (hours * 3600.0)
        key = f"tg_mute:{chain.strip().lower()}:{symbol.strip().upper()}"
        self._local_mutes[key] = until

        try:
            await self.db.conn.execute(
                """
                INSERT INTO kv_state (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, json.dumps({"until": until}), int(ts)),
            )
            await self.db.conn.commit()
        except Exception:  # noqa: BLE001
            logger.debug("kv_state unavailable; mute kept in memory for %s", key)
        return until

    async def handle_command(self, text: str) -> str:
        """Handle `/start`, `/help`, `/audit`, `/top`, and `/stats` commands."""
        cmd, args = parse_command(text)
        if cmd in ("/start", "/help"):
            return (
                "🤖 <b>CryptoAlpha AI Bot কমান্ড তালিকা</b>\n\n"
                "• <code>/audit SYMBOL [chain]</code> — টোকেনের সর্বশেষ অডিট ও সিগন্যাল সারাংশ\n"
                "• <code>/top [limit]</code> — সর্বোচ্চ কনভিকশন স্কোরের টোকেন তালিকা\n"
                "• <code>/stats</code> — স্ট্র্যাটেজি-ভিত্তিক Win-Rate ও পারফরম্যান্স রিপোর্ট"
            )

        if cmd == "/audit":
            if not args:
                return "ব্যবহার: <code>/audit SYMBOL [chain]</code> (যেমন: <code>/audit AERO base</code>)"
            symbol = args[0].upper()
            chain = args[1].lower() if len(args) > 1 else ""
            return await self._handle_audit(chain, symbol)

        if cmd == "/top":
            limit = 5
            if args:
                try:
                    limit = max(1, min(15, int(args[0])))
                except ValueError:
                    limit = 5
            return await self._handle_top(limit)

        if cmd == "/stats":
            return await self._handle_stats()

        return "অজানা কমান্ড। সাহায্য পেতে <code>/help</code> লিখুন।"

    async def _handle_audit(self, chain: str, symbol: str) -> str:
        if self.audit_callback is not None:
            return await self.audit_callback(chain, symbol)

        if chain:
            cur = await self.db.conn.execute(
                """
                SELECT chain, symbol, signal_type, entry_price, conviction_score,
                       verdict, ai_summary_bn
                FROM signals
                WHERE UPPER(symbol) = ? AND LOWER(chain) = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (symbol.upper(), chain.lower()),
            )
        else:
            cur = await self.db.conn.execute(
                """
                SELECT chain, symbol, signal_type, entry_price, conviction_score,
                       verdict, ai_summary_bn
                FROM signals
                WHERE UPPER(symbol) = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (symbol.upper(),),
            )
        row = await cur.fetchone()
        if row is None:
            return f"ℹ️ <b>{html.escape(symbol.upper())}</b>-এর জন্য কোনো সংরক্ষিত অডিট পাওয়া যায়নি।"

        summary = str(row["ai_summary_bn"] or "কোনো AI সারাংশ সংরক্ষিত নেই।")
        return (
            f"🔍 <b>ডিপ অডিট — {html.escape(str(row['symbol']))}</b> "
            f"({html.escape(str(row['chain']).upper())})\n"
            f"• টাইপ: <code>{html.escape(str(row['signal_type']))}</code>\n"
            f"• স্কোর: <b>{int(row['conviction_score'])}/100</b> | "
            f"ভার্ডিক্ট: <b>{html.escape(str(row['verdict']))}</b>\n"
            f"• এন্ট্রি প্রাইস: ${float(row['entry_price']):,.6g}\n"
            f"• সারাংশ: {html.escape(summary)}"
        )

    async def _handle_top(self, limit: int = 5) -> str:
        cur = await self.db.conn.execute(
            """
            SELECT chain, symbol, entry_price, conviction_score, verdict
            FROM signals
            ORDER BY conviction_score DESC, created_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        rows = await cur.fetchall()
        if not rows:
            return "ℹ️ এখনো কোনো সিগন্যাল সংরক্ষিত নেই।"

        lines = [f"🏆 <b>টপ {len(rows)} কনভিকশন সিগন্যাল</b>"]
        for idx, row in enumerate(rows, start=1):
            lines.append(
                f"{idx}. <b>{html.escape(str(row['symbol']))}</b> "
                f"({html.escape(str(row['chain']).upper())}) — "
                f"<b>{int(row['conviction_score'])}/100</b> "
                f"[{html.escape(str(row['verdict']))}] @ ${float(row['entry_price']):,.6g}"
            )
        return "\n".join(lines)

    async def _handle_stats(self) -> str:
        tracker = OutcomeTracker(self.db)
        report = await tracker.compute_strategy_stats()
        lines = [
            "📊 <b>CryptoAlpha পারফরম্যান্স রিপোর্ট</b>",
            f"• মোট সিগন্যাল: <b>{report.total_signals}</b>",
            f"• ২৪ ঘণ্টা ইভ্যালুয়েটেড: <b>{report.evaluated_24h}</b>",
            f"• সামগ্রিক Win-Rate (24h): <b>{report.overall_win_rate_24h_pct:.2f}%</b>",
        ]
        if report.best_strategy:
            lines.append(f"• সেরা স্ট্র্যাটেজি: <code>{html.escape(report.best_strategy)}</code>")
        if report.strategies:
            lines.append("")
            for st in report.strategies[:5]:
                avg_24 = (
                    f"{st.avg_return_24h_pct:+.2f}%"
                    if st.avg_return_24h_pct is not None
                    else "N/A"
                )
                lines.append(
                    f"• <code>{html.escape(st.signal_type)}</code>: "
                    f"WR {st.win_rate_24h_pct:.1f}% ({st.wins_24h}/{st.evaluated_24h}), "
                    f"গড় 24h {avg_24}"
                )
        return "\n".join(lines)

    async def handle_callback_query(
        self,
        callback_data: str,
        *,
        now: float | None = None,
    ) -> tuple[str, Path | None]:
        """Handle inline button callback data; returns `(reply_text, optional_chart_path)`."""
        parts = callback_data.strip().split(":", 2)
        if len(parts) < 3:
            return "অবৈধ বাটন অ্যাকশন।", None

        action, chain, target = parts[0].lower(), parts[1].lower(), parts[2]

        if action == "audit":
            return await self._handle_audit(chain, target), None

        if action == "track":
            ts = int(now if now is not None else time.time())
            addr = target if chain == "solana" else target.lower()
            await self.db.upsert_smart_wallet(
                SmartWalletRecord(
                    chain=chain,
                    wallet_address=addr,
                    label="tg_watchlist",
                    win_rate_24h=0.0,
                    total_tracked_buys=0,
                    is_excluded=False,
                    updated_at=ts,
                )
            )
            msg = f"🐋 <b>{html.escape(target)}</b> ({html.escape(chain.upper())}) ওয়াচলিস্টে যুক্ত করা হয়েছে।"
            return msg, None

        if action == "mute":
            await self.mute_symbol(chain, target, hours=24.0, now=now)
            msg = f"🔇 <b>{html.escape(target.upper())}</b> ({html.escape(chain.upper())}) ২৪ ঘণ্টার জন্য মিউট করা হয়েছে।"
            return msg, None

        if action == "chart":
            if self.chart_callback is not None:
                chart_path = await self.chart_callback(chain, target)
                if chart_path is not None:
                    return f"📉 <b>{html.escape(target.upper())}</b> চার্ট পাঠানো হচ্ছে...", chart_path
            return (
                f"📉 <b>{html.escape(target.upper())}</b>-এর জন্য বর্তমানে কোনো চার্ট পাওয়া যায়নি।",
                None,
            )

        return "অজানা অ্যাকশন।", None


class TelegramBotClient:
    """Async Telegram Bot API client using aiohttp (zero extra SDK dependencies)."""

    def __init__(
        self,
        *,
        bot_token: str = "",
        chat_id: str = "",
        timeout_sec: float = 15.0,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = str(chat_id).strip()
        self.timeout_sec = timeout_sec
        self._session = session
        self._owns_session = session is None

    async def __aenter__(self) -> Self:
        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._owns_session = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Close any internally owned aiohttp session."""
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    def _method_url(self, method: str) -> str:
        return f"{TELEGRAM_API_BASE}/bot{self.bot_token}/{method}"

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._owns_session = True
        return self._session

    async def send_message(
        self,
        text: str,
        *,
        chat_id: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
    ) -> bool:
        """Send a Telegram message with optional inline keyboard."""
        target_chat = (chat_id or self.chat_id).strip()
        if not self.bot_token or not target_chat:
            logger.debug("TelegramBotClient skipped send_message: missing token or chat_id")
            return False

        payload: dict[str, Any] = {
            "chat_id": target_chat,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        session = await self._ensure_session()
        try:
            async with session.post(
                self._method_url("sendMessage"),
                json=payload,
                timeout=aiohttp.ClientTimeout(total=self.timeout_sec),
            ) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    logger.warning("Telegram sendMessage returned HTTP %s", resp.status)
                return ok
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            logger.warning("Telegram sendMessage failed: %s", exc)
            return False

    async def send_alert_card(
        self,
        *,
        symbol: str,
        chain: str,
        score: int,
        grade: str,
        verdict: str,
        entry_price: float,
        summary_bn: str = "",
        reasons: list[str] | None = None,
        liquidity_usd: float | None = None,
        volume_24h: float | None = None,
        wallet_or_token: str = "",
        chat_id: str | None = None,
    ) -> bool:
        """Send a formatted Bengali alert card with interactive inline buttons."""
        text = format_alert_card_bn(
            symbol=symbol,
            chain=chain,
            score=score,
            grade=grade,
            verdict=verdict,
            entry_price=entry_price,
            summary_bn=summary_bn,
            reasons=reasons,
            liquidity_usd=liquidity_usd,
            volume_24h=volume_24h,
        )
        keyboard = build_alert_keyboard(
            chain=chain,
            symbol=symbol,
            wallet_or_token=wallet_or_token,
        )
        return await self.send_message(text, chat_id=chat_id, reply_markup=keyboard)

    async def send_photo(
        self,
        photo_path: Path,
        *,
        caption: str = "",
        chat_id: str | None = None,
    ) -> bool:
        """Upload a local PNG chart via Telegram `sendPhoto`."""
        target_chat = (chat_id or self.chat_id).strip()
        if not self.bot_token or not target_chat or not photo_path.is_file():
            return False

        form = aiohttp.FormData()
        form.add_field("chat_id", target_chat)
        if caption:
            form.add_field("caption", caption)
            form.add_field("parse_mode", "HTML")
        form.add_field(
            "photo",
            photo_path.read_bytes(),
            filename=photo_path.name,
            content_type="image/png",
        )

        session = await self._ensure_session()
        try:
            async with session.post(
                self._method_url("sendPhoto"),
                data=form,
                timeout=aiohttp.ClientTimeout(total=self.timeout_sec),
            ) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    logger.warning("Telegram sendPhoto returned HTTP %s", resp.status)
                return ok
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            logger.warning("Telegram sendPhoto failed: %s", exc)
            return False

    async def answer_callback_query(self, callback_query_id: str, text: str = "") -> bool:
        """Acknowledge an inline button press to dismiss Telegram's loading spinner."""
        if not self.bot_token or not callback_query_id:
            return False
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text[:190]

        session = await self._ensure_session()
        try:
            async with session.post(
                self._method_url("answerCallbackQuery"),
                json=payload,
                timeout=aiohttp.ClientTimeout(total=self.timeout_sec),
            ) as resp:
                return 200 <= resp.status < 300
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            logger.warning("Telegram answerCallbackQuery failed: %s", exc)
            return False
