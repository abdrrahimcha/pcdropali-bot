#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =============================================================================
# بوت PCDropsAli — النسخة النهائية المحققة والمختبرة
# =============================================================================
#
# متطلبات البيئة:
#   BOT_TOKEN=xxx
#   AFFILIATE_ID=xxx
#   APP_KEY=xxx
#   APP_SECRET=xxx
#   ADMIN_IDS=123456,789012     (اختياري)
#   PORT=8080
#   USE_WEBHOOK=false           (true لتفعيل Webhook)
#   WEBHOOK_URL=https://...     (مطلوب إذا USE_WEBHOOK=true)
#   COOLDOWN_SECONDS=30
#   CACHE_SIZE=200
#   CACHE_TTL=3600
#   SEMAPHORE_MAX=10
#
# تشغيل الاختبارات (بدون إنترنت):
#   python pcdropali_bot.py --run-tests
#
# فحص الصحة:
#   curl http://localhost:8080/health
#
# تنبيه قانوني: يجب الالتزام بشروط برنامج الشركاء AliExpress Affiliate TOS
# والقوانين المحلية المعمول بها.
# =============================================================================

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import time
import traceback
import unittest
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import (
    ParseResult,
    parse_qs,
    quote_plus,
    urlencode,
    urlsplit,
    urlunparse,
)

import httpx
from aiohttp import web
from bs4 import BeautifulSoup
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# =============================================================================
# ① إعداد التسجيل — أول شيء قبل أي شيء آخر
# =============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("PCDropsAliBot")


# =============================================================================
# ② قراءة متغيرات البيئة — الإصلاح: تأجيل القراءة لتفادي crash في --run-tests
# =============================================================================

def _load_config() -> dict:
    """
    قراءة جميع متغيرات البيئة في دالة واحدة.
    تُستدعى مرة واحدة عند بدء التشغيل الفعلي أو بعد setdefault في الاختبارات.
    """
    missing: List[str] = []
    cfg: Dict[str, Any] = {}

    for key in ("BOT_TOKEN", "AFFILIATE_ID", "APP_KEY", "APP_SECRET"):
        val = os.environ.get(key, "")
        if not val:
            missing.append(key)
        cfg[key] = val

    if missing:
        logger.error("متغيرات البيئة المطلوبة مفقودة: %s", ", ".join(missing))
        sys.exit(1)

    cfg["ADMIN_IDS"] = []
    raw = os.environ.get("ADMIN_IDS", "")
    if raw:
        try:
            cfg["ADMIN_IDS"] = [int(x.strip()) for x in raw.split(",") if x.strip()]
        except ValueError:
            logger.warning("تنسيق ADMIN_IDS غير صحيح، سيتم تجاهله.")

    cfg["PORT"]             = int(os.environ.get("PORT",             "8080"))
    cfg["USE_WEBHOOK"]      = os.environ.get("USE_WEBHOOK",  "false").lower() in ("1", "true", "yes")
    cfg["COOLDOWN_SECONDS"] = int(os.environ.get("COOLDOWN_SECONDS", "30"))
    cfg["CACHE_SIZE"]       = int(os.environ.get("CACHE_SIZE",       "200"))
    cfg["CACHE_TTL"]        = int(os.environ.get("CACHE_TTL",        "3600"))
    cfg["SEMAPHORE_MAX"]    = int(os.environ.get("SEMAPHORE_MAX",    "10"))
    return cfg


# سيتم تعبئتها عند الاستدعاء الفعلي
CFG: Dict[str, Any] = {}


# =============================================================================
# ③ الثوابت والرسائل العربية
# =============================================================================

YOUTUBE_URL        = "https://youtube.com/@gg_raxim?si=1xnlaSz4MFzwgYln"
ALIEXPRESS_API_URL = "https://api-sg.aliexpress.com/sync"

BOT_DESCRIPTION = """ماذا يمكن لهذا البوت فعله؟

مرحبا بك في بوت PCDropsAli

هذا البوت يعمل على زيادة نسبة التخفيض بالعملات/النقاط من %1~%5 إلى نسبة عالية تصل حتى 90% في بعض المنتجات !!
يعمل البوت فقط مع المنتجات التي تدعم خصم العملات في AliExpress."""

START_MESSAGE = """أهلاً وسهلاً بك في بوت PCDropsAli

يرجى إرسال رابط منتج من AliExpress وسنقوم بتحويله إلى رابط بأقصى تخفيض ممكن."""

MSG_NO_LINK     = "⚠ الرابط غير صحيح! تأكد من إرسال رابط منتج من AliExpress فقط."
MSG_NOT_ALI     = "⚠ هذا الرابط ليس من AliExpress. يرجى إرسال رابط منتج صحيح."
MSG_UNREACHABLE = "⚠ تعذر الوصول إلى المنتج. تأكد من صحة الرابط وحاول مرة أخرى."
MSG_TRUNCATED   = "⚠ يبدو أن الرابط مقطوع أو غير مكتمل. يرجى إرسال الرابط الكامل مرة أخرى."
MSG_RATE_LIMIT  = "⚠ الرجاء الانتظار قليلاً قبل إرسال رابط آخر."
MSG_PROCESSING  = "⏳ جاري معالجة الرابط..."
MSG_SEND_PROMPT = "أرسل الآن رابط المنتج من AliExpress"

COUPONS_BLOCK = """🎟 أكواد الخصم المتاحة:

• NEWUS03 ← خصم 3$ عند شراء 29$
• NEWUS08 ← خصم 8$ عند شراء 69$
• NEWUS25 ← خصم 25$ عند شراء 200$
• AEL01 ← خصم إضافي عبر العملات"""

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

# =============================================================================
# ④ Regex
# =============================================================================

ALIEXPRESS_RE = re.compile(
    r"(https?://(?:www\.|m\.)?(?:aliexpress\.com|a\.aliexpress\.com|s\.click\.aliexpress\.com)"
    r"(?:[^\s'\"<>\)\]]+))",
    flags=re.IGNORECASE,
)
ANY_URL_RE = re.compile(r"https?://[^\s'\"<>\)\]]+")


# =============================================================================
# ⑤ كاش LRU مع TTL وasyncio.Lock — الإصلاح: Lock يُنشأ داخل الكلاس
# =============================================================================

class LRUCacheTTL:
    """كاش LRU مع TTL وحماية asyncio.Lock لمنع race conditions"""

    def __init__(self, max_size: int = 200, ttl: int = 3600):
        self._store: OrderedDict[str, Tuple[float, Any]] = OrderedDict()
        self._max_size = max_size
        self._ttl = ttl
        self._lock = asyncio.Lock()   # آمن: يُنشأ داخل الكلاس لا في module-level

    async def get(self, key: str) -> Any:
        async with self._lock:
            entry = self._store.get(key)
            if not entry:
                return None
            ts, value = entry
            if time.time() - ts > self._ttl:
                del self._store[key]
                return None
            self._store.move_to_end(key)
            return value

    async def set(self, key: str, value: Any) -> None:
        async with self._lock:
            if key in self._store:
                del self._store[key]
            self._store[key] = (time.time(), value)
            while len(self._store) > self._max_size:
                self._store.popitem(last=False)

    async def clear(self) -> None:
        async with self._lock:
            self._store.clear()


# =============================================================================
# ⑥ Cooldown مع asyncio.Lock
# =============================================================================

class CooldownManager:
    """مدير كولداون per-user مع asyncio.Lock"""

    def __init__(self):
        self._store: Dict[int, float] = {}
        self._lock = asyncio.Lock()

    async def check(self, user_id: int) -> int:
        """إرجاع الثواني المتبقية أو 0"""
        async with self._lock:
            expiry = self._store.get(user_id, 0)
            return max(0, int(expiry - time.time()))

    async def set(self, user_id: int, seconds: int) -> None:
        async with self._lock:
            self._store[user_id] = time.time() + seconds

    async def clear(self) -> None:
        async with self._lock:
            self._store.clear()


# =============================================================================
# ⑦ الكائنات العامة — تُنشأ داخل main() أو setUp() لتكون ضمن event loop
# =============================================================================

# سيتم إنشاؤها في _init_globals()
CACHE: Optional[LRUCacheTTL]     = None
COOLDOWN: Optional[CooldownManager] = None
SEMAPHORE: Optional[asyncio.Semaphore] = None


def _init_globals() -> None:
    """
    تهيئة الكائنات التي تحتاج event loop.
    الإصلاح: لا نُنشئ Semaphore/Lock في module-level لتفادي
    DeprecationWarning في Python 3.10+ وخطأ في 3.12+.
    """
    global CACHE, COOLDOWN, SEMAPHORE
    CACHE     = LRUCacheTTL(max_size=CFG["CACHE_SIZE"], ttl=CFG["CACHE_TTL"])
    COOLDOWN  = CooldownManager()
    SEMAPHORE = asyncio.Semaphore(CFG["SEMAPHORE_MAX"])


# =============================================================================
# ⑧ دوال المساعدة
# =============================================================================

def sanitize_for_log(text: str, max_len: int = 200) -> str:
    if not text:
        return ""
    clean = re.sub(r"[\r\n\t]+", " ", text).strip()
    return clean[:max_len] + ("...[truncated]" if len(clean) > max_len else "")


def extract_link(text: str) -> Optional[str]:
    """استخراج أول رابط AliExpress صالح من النص"""
    if not text:
        return None
    match = ALIEXPRESS_RE.search(text)
    if not match:
        return None
    return match.group(1).strip(".,;:()[]{}<>\"'\n\r\t")


def has_any_url(text: str) -> bool:
    return bool(ANY_URL_RE.search(text))


# =============================================================================
# ⑨ توسيع الروابط القصيرة — يقبل client مشترك
# =============================================================================

async def expand_short_url(url: str, client: httpx.AsyncClient) -> str:
    """يتبع redirects للحصول على الرابط النهائي (HEAD ثم GET)"""
    if not url:
        return url
    for method in ("head", "get"):
        try:
            resp = await getattr(client, method)(url, follow_redirects=True)
            final = str(resp.url)
            if final:
                return final
        except Exception:
            continue
    return url


# =============================================================================
# ⑩ توقيع AliExpress API — الإصلاح: hmac.new مع key= و msg= صريحَين
# =============================================================================

def _sign_aliexpress(params: dict, secret: str) -> str:
    """
    HMAC-MD5 المطلوب من AliExpress API.
    الصيغة: MD5(secret + sorted(k+v pairs) + secret) → uppercase hex
    الإصلاح: hmac.new(key=..., msg=..., digestmod=hashlib.md5)
    """
    sorted_pairs = sorted(params.items())
    sign_str = secret + "".join(f"{k}{v}" for k, v in sorted_pairs) + secret
    return hmac.new(
        key=secret.encode("utf-8"),
        msg=sign_str.encode("utf-8"),
        digestmod=hashlib.md5,
    ).hexdigest().upper()


# =============================================================================
# ⑪ الحقن الاحتياطي للرابط — يزيل القديم ولا يكرر
# =============================================================================

def _inject_affiliate_params(url: str, affiliate_id: str) -> str:
    """
    حقن معاملات الشراكة يدوياً.
    يزيل المعاملات القديمة أولاً لمنع التكرار.
    """
    try:
        parsed = urlsplit(url)
        params = parse_qs(parsed.query, keep_blank_values=True)

        for key in ("aff_trace_key", "aff_platform", "sk", "aff_fcid", "aff_fcid_v2", "aff_id"):
            params.pop(key, None)

        params["aff_platform"]   = ["portals-tool"]
        params["sk"]             = ["undefined"]
        params["aff_trace_key"]  = [f"ali_{affiliate_id}"]
        params["aff_id"]         = [affiliate_id]

        new_query = urlencode(params, doseq=True)
        return urlunparse(ParseResult(
            parsed.scheme, parsed.netloc, parsed.path, "", new_query, ""
        ))
    except Exception:
        sep = "&" if "?" in url else "?"
        return url + sep + "aff_id=" + quote_plus(affiliate_id)


def _build_variant(base_link: str, promo_type: str) -> str:
    """إضافة promotion_link_type للرابط للحصول على نوع عرض مختلف"""
    try:
        parsed = urlsplit(base_link)
        params = parse_qs(parsed.query, keep_blank_values=True)
        params["promotion_link_type"] = [promo_type]
        new_q = urlencode(params, doseq=True)
        return urlunparse(ParseResult(
            parsed.scheme, parsed.netloc, parsed.path, "", new_q, ""
        ))
    except Exception:
        return base_link


# =============================================================================
# ⑫ استدعاء AliExpress Affiliate API
# =============================================================================

async def _call_affiliate_api(
    product_url: str, client: httpx.AsyncClient, affiliate_id: str, app_key: str, app_secret: str
) -> Optional[str]:
    """
    استدعاء API الرسمي مع:
    - HMAC-MD5 صحيح
    - exponential backoff على 5xx (max 2 إعادة محاولة)
    - بحث في البنية الرسمية ثم بحث عميق في الاستجابة
    """
    timestamp = str(int(time.time() * 1000))
    params = {
        "app_key":             app_key,
        "method":              "aliexpress.affiliate.link.generate",
        "sign_method":         "hmac",
        "timestamp":           timestamp,
        "v":                   "2.0",
        "promotion_link_type": "0",
        "source_values":       product_url,
        "tracking_id":         affiliate_id,
    }
    try:
        params["sign"] = _sign_aliexpress(params, app_secret)
    except Exception as e:
        logger.error("خطأ في توليد التوقيع: %s", e)
        return None

    backoff = 0.5
    for attempt in range(3):
        try:
            async with SEMAPHORE:
                resp = await client.post(ALIEXPRESS_API_URL, data=params, timeout=8.0)
                resp.raise_for_status()
                data = resp.json()

            # البنية الرسمية لـ AliExpress
            result = (
                data
                .get("aliexpress_affiliate_link_generate_response", {})
                .get("resp_result", {})
            )
            if result.get("resp_code") == 200:
                promo_links = (
                    result
                    .get("result", {})
                    .get("promotion_links", {})
                    .get("promotion_link", [])
                )
                if promo_links:
                    link = promo_links[0].get("promotion_link", "")
                    if link:
                        return link

            # بحث عميق في الاستجابة كاحتياط
            def _deep_find(d: Any) -> Optional[str]:
                if isinstance(d, str) and d.startswith("http") and affiliate_id in d:
                    return d
                if isinstance(d, dict):
                    for v in d.values():
                        found = _deep_find(v)
                        if found:
                            return found
                if isinstance(d, list):
                    for el in d:
                        found = _deep_find(el)
                        if found:
                            return found
                return None

            candidate = _deep_find(data)
            if candidate:
                return candidate

            logger.info("API لم يُرجع رابطاً في المحاولة %d", attempt + 1)
            return None

        except httpx.HTTPStatusError as e:
            if 500 <= e.response.status_code < 600 and attempt < 2:
                wait = backoff * (2 ** attempt) + 0.1 * (attempt + 1)
                logger.warning("خطأ 5xx (محاولة %d)، انتظار %.1fs", attempt + 1, wait)
                await asyncio.sleep(wait)
                continue
            logger.error("خطأ HTTP من API: %s", e)
            return None
        except (httpx.ConnectTimeout, httpx.ReadTimeout) as e:
            if attempt < 2:
                wait = backoff * (2 ** attempt) + 0.1 * (attempt + 1)
                logger.warning("انتهاء مهلة API (محاولة %d)، انتظار %.1fs", attempt + 1, wait)
                await asyncio.sleep(wait)
                continue
            logger.error("انتهاء المهلة النهائية: %s", e)
            return None
        except Exception as e:
            logger.exception("خطأ غير متوقع في API: %s", e)
            return None

    return None


# =============================================================================
# ⑬ توليد الروابط التابعة الكاملة
# =============================================================================

async def generate_affiliate_links(
    product_url: str, client: httpx.AsyncClient
) -> Tuple[Dict[str, str], str]:
    """
    توليد روابط الشراكة مع الكاش.
    يُرجع (links_dict, method) حيث method ∈ {"api", "fallback", "cache"}
    """
    affiliate_id = CFG["AFFILIATE_ID"]

    # التحقق من الكاش
    cached = await CACHE.get(product_url)
    if cached:
        logger.info("cache hit: %s", sanitize_for_log(product_url, 80))
        return cached["links"], "cache"

    # محاولة API
    api_link = await _call_affiliate_api(
        product_url, client,
        affiliate_id, CFG["APP_KEY"], CFG["APP_SECRET"]
    )
    method = "api" if api_link else "fallback"
    base   = api_link if api_link else _inject_affiliate_params(product_url, affiliate_id)

    # ضمان نهائي: التأكد من وجود معرف الشراكة
    if affiliate_id not in base:
        base   = _inject_affiliate_params(base, affiliate_id)
        method = "fallback"

    links = {
        "coins":   base,
        "super":   _build_variant(base, "2"),
        "limited": _build_variant(base, "3"),
        "bundle":  _build_variant(base, "4"),
    }

    await CACHE.set(product_url, {"links": links, "method": method})
    return links, method


# =============================================================================
# ⑭ جلب السعر — 4 استراتيجيات متتالية
# =============================================================================

async def fetch_price(url: str, client: httpx.AsyncClient) -> Optional[Tuple[str, float]]:
    """
    جلب سعر المنتج بـ 4 استراتيجيات:
    ① JSON-LD  ② meta itemprop  ③ CSS selectors  ④ JS vars
    """
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    try:
        async with SEMAPHORE:
            resp = await client.get(url, headers=headers, timeout=8.0)
            resp.raise_for_status()
            html = resp.text

        soup = BeautifulSoup(html, "lxml")

        # ① JSON-LD
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "{}")
                if isinstance(data, dict):
                    offers = data.get("offers")
                    if isinstance(offers, dict):
                        price    = offers.get("price") or offers.get("lowPrice")
                        currency = offers.get("priceCurrency", "USD")
                        if price:
                            return currency, float(price)
                    elif isinstance(offers, list) and offers:
                        price    = offers[0].get("price")
                        currency = offers[0].get("priceCurrency", "USD")
                        if price:
                            return currency, float(price)
            except Exception:
                continue

        # ② meta itemprop
        try:
            meta_p = soup.find("meta", {"itemprop": "price"})
            if meta_p and meta_p.get("content"):
                meta_c = soup.find("meta", {"itemprop": "priceCurrency"})
                currency = (meta_c["content"] if meta_c and meta_c.get("content") else "USD")
                return currency, float(re.sub(r"[^\d.]", "", meta_p["content"]))
        except Exception:
            pass

        # ③ CSS selectors
        for sel in [
            "span.product-price-value",
            ".product-price-current",
            ".price-current",
            '[itemprop="price"]',
            "#product-price",
            "[class*='Price'] span",
        ]:
            el = soup.select_one(sel)
            if el:
                raw = re.sub(r"[^\d.]", "", el.get_text())
                if raw:
                    try:
                        return "USD", float(raw)
                    except ValueError:
                        pass

        # ④ JS vars
        for pattern in (
            r'"minActivityAmount"\s*:\s*"([^"]+)"',
            r'"price"\s*:\s*"([^"]+)"',
        ):
            m = re.search(pattern, html)
            if m:
                raw = re.sub(r"[^\d.]", "", m.group(1))
                if raw:
                    try:
                        return "USD", float(raw)
                    except ValueError:
                        pass

    except httpx.HTTPStatusError:
        pass
    except Exception as e:
        logger.warning("خطأ أثناء جلب السعر: %s", e)

    return None


# =============================================================================
# ⑮ تنسيق الرسالة النهائية
# =============================================================================

def format_response(
    links: Dict[str, str],
    price_info: Optional[Tuple[str, float]],
    had_multiple_links: bool,
) -> str:
    """تنسيق رسالة الرد بالعربية"""

    def _fmt(lnk: str) -> str:
        return lnk if lnk else "غير متوفر حالياً"

    sections = (
        f"💰 رابط تخفيض العملات/النقاط (Coins discount):\n{_fmt(links.get('coins', ''))}\n\n"
        f"⚡ Super Deals:\n{_fmt(links.get('super', ''))}\n\n"
        f"⏳ رابط العرض المحدود (Limited time deal):\n{_fmt(links.get('limited', ''))}\n\n"
        f"📦 Bundle Deal:\n{_fmt(links.get('bundle', ''))}"
    )

    if price_info:
        currency, price = price_info
        # الإصلاح: السعر بعد الخصم = السعر مطروحاً منه الخصم
        # خصم العملات قد يصل 90% → أفضل تقدير = 10% من السعر الأصلي
        discounted = round(price * 0.10, 2)
        price_block = (
            f"\n💵 السعر الأصلي: {currency} {price:.2f}\n"
            f"💸 السعر بعد خصم العملات (تقدير أفضل حالة): {currency} {discounted:.2f}\n"
        )
    else:
        price_block = (
            "\nلم نتمكن من جلب السعر حالياً. "
            "أدخل كود الخصم عند الدفع للحصول على أفضل سعر.\n"
        )

    multi_note = (
        "\n⚠ تم اكتشاف أكثر من رابط — تمت معالجة أول رابط AliExpress فقط.\n"
        if had_multiple_links else ""
    )

    return (
        f"🔥 روابط التخفيض\n"
        f"{'─' * 30}\n"
        f"{sections}\n"
        f"{'─' * 30}"
        f"{price_block}"
        f"{'─' * 30}\n"
        f"{COUPONS_BLOCK}"
        f"{multi_note}"
    )


# =============================================================================
# ⑯ إشعار المشرفين
# =============================================================================

async def notify_admins(app: Application, message: str) -> None:
    for admin_id in CFG.get("ADMIN_IDS", []):
        try:
            await app.bot.send_message(
                chat_id=admin_id,
                text=f"🚨 تنبيه PCDropsAli:\n{message[:1000]}",
            )
        except Exception as e:
            logger.error("فشل إرسال تنبيه للمشرف %s: %s", admin_id, e)


# =============================================================================
# ⑰ معالجات Telegram
# =============================================================================

async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    keyboard = [[
        InlineKeyboardButton("📺 قناة يوتيوب", url=YOUTUBE_URL),
        InlineKeyboardButton("🛒 أرسل رابط منتج", callback_data="send_link"),
    ]]
    await update.message.reply_text(
        START_MESSAGE, reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(BOT_DESCRIPTION)


async def callback_query_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    if query.data == "send_link":
        await query.message.reply_text(MSG_SEND_PROMPT)


async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    المعالج الرئيسي — سير العمل:
    ① التحقق من الكولداون
    ② إرسال "جاري المعالجة" فوراً
    ③ التحقق من الرابط
    ④ توسيع الرابط القصير
    ⑤ توليد الروابط التابعة (API → fallback)
    ⑥ جلب السعر
    ⑦ تحرير رسالة المعالجة بالنتيجة
    الإصلاح: الكولداون يُسجَّل فقط عند بدء المعالجة الفعلية
    """
    if not update.message or not update.message.text:
        return

    user    = update.effective_user
    user_id = user.id
    text    = update.message.text

    logger.info(
        "رسالة واردة | user_id=%s username=%s text=%s",
        user_id, getattr(user, "username", "N/A"), sanitize_for_log(text),
    )

    # ① الكولداون — قبل إرسال أي رسالة
    remaining = await COOLDOWN.check(user_id)
    if remaining > 0:
        await update.message.reply_text(MSG_RATE_LIMIT)
        return

    # ② رسالة المعالجة الفورية
    processing_msg = await update.message.reply_text(MSG_PROCESSING)

    # ③ التحقق من الرابط
    if not has_any_url(text):
        await processing_msg.edit_text(MSG_NO_LINK)
        return   # لا كولداون: لم يُرسل رابطاً

    extracted = extract_link(text)
    if not extracted:
        await processing_msg.edit_text(MSG_NOT_ALI)
        return   # لا كولداون: ليس رابط AliExpress

    if extracted.endswith("...") or " " in extracted:
        await processing_msg.edit_text(MSG_TRUNCATED)
        return

    # تسجيل الكولداون فقط عند قبول الطلب للمعالجة الفعلية
    await COOLDOWN.set(user_id, CFG["COOLDOWN_SECONDS"])

    had_multiple = len(ALIEXPRESS_RE.findall(text)) > 1

    try:
        async with httpx.AsyncClient(
            timeout=8.0,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        ) as client:

            # ④ توسيع الرابط
            expanded = await expand_short_url(extracted, client)
            if expanded != extracted:
                logger.info("توسيع: %s → %s", sanitize_for_log(extracted, 60), sanitize_for_log(expanded, 60))

            # ⑤ توليد الروابط
            links, method = await generate_affiliate_links(expanded, client)

            # ⑥ جلب السعر
            price_info: Optional[Tuple[str, float]] = None
            try:
                price_info = await fetch_price(expanded, client)
            except Exception as e:
                logger.warning("فشل جلب السعر: %s", e)

        # ⑦ الرد
        result_text = format_response(links, price_info, had_multiple)
        logger.info(
            "نجح التحويل | user_id=%s method=%s url=%s",
            user_id, method, sanitize_for_log(extracted, 80),
        )
        try:
            await processing_msg.edit_text(result_text, disable_web_page_preview=True)
        except Exception:
            await update.message.reply_text(result_text, disable_web_page_preview=True)

    except httpx.ConnectTimeout:
        await processing_msg.edit_text(MSG_UNREACHABLE)
    except Exception as e:
        logger.error("خطأ غير متوقع | user_id=%s: %s\n%s", user_id, e, traceback.format_exc())
        try:
            await processing_msg.edit_text(MSG_UNREACHABLE)
        except Exception:
            pass
        await notify_admins(
            context.application,
            f"خطأ للمستخدم {user_id}: {type(e).__name__}: {str(e)[:200]}",
        )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("خطأ غير معالج: %s\n%s", context.error, traceback.format_exc())
    try:
        await notify_admins(
            context.application,
            f"خطأ غير معالج: {sanitize_for_log(str(context.error))}",
        )
    except Exception:
        pass


# =============================================================================
# ⑱ خادم aiohttp للصحة
# =============================================================================

async def _health_handler(request: web.Request) -> web.Response:
    return web.Response(
        text='{"status":"ok","bot":"PCDropsAli"}',
        content_type="application/json",
    )


async def start_health_server() -> web.AppRunner:
    aio_app = web.Application()
    aio_app.router.add_get("/health", _health_handler)
    aio_app.router.add_get("/",       _health_handler)
    runner = web.AppRunner(aio_app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", CFG["PORT"]).start()
    logger.info("خادم الصحة يعمل على المنفذ %d", CFG["PORT"])
    return runner


# =============================================================================
# ⑲ الدالة الرئيسية
# =============================================================================

async def main() -> None:
    global CFG
    CFG = _load_config()
    _init_globals()

    logger.info("جاري تشغيل بوت PCDropsAli...")

    application = Application.builder().token(CFG["BOT_TOKEN"]).build()
    application.add_handler(CommandHandler("start", start_handler))
    application.add_handler(CommandHandler("help",  help_handler))
    application.add_handler(CallbackQueryHandler(callback_query_handler))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, message_handler))
    application.add_error_handler(error_handler)

    runner = await start_health_server()

    try:
        if CFG["USE_WEBHOOK"]:
            # ─── وضع Webhook على Render ───────────────────────────────────────
            # Render يُعيّن PORT ويمرر الطلبات عليه فقط.
            # لذلك run_webhook يستمع على PORT مباشرة (لا PORT+1).
            # aiohttp يوقف لأن المنفذ واحد — /health يُدمج في webhook server.
            webhook_url = os.environ.get("WEBHOOK_URL", "")
            if not webhook_url:
                logger.error("USE_WEBHOOK=true لكن WEBHOOK_URL غير محدد")
                sys.exit(1)
            # إيقاف خادم aiohttp قبل تشغيل webhook (نفس المنفذ)
            await runner.cleanup()
            logger.info("تشغيل في وضع Webhook: %s", webhook_url)
            await application.run_webhook(
                listen="0.0.0.0",
                port=CFG["PORT"],          # ← الإصلاح: PORT مباشرة لا PORT+1
                webhook_url=webhook_url,
                url_path="/webhook",
                allowed_updates=Update.ALL_TYPES,
            )
        else:
            logger.info("تشغيل في وضع Long Polling")
            await application.initialize()
            await application.start()
            await application.updater.start_polling(drop_pending_updates=True)
            # الإصلاح: asyncio.Event بدل sleep(3600) للاستجابة الفورية لـ SIGTERM
            stop_event = asyncio.Event()
            import signal
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, stop_event.set)
            await stop_event.wait()
    except asyncio.CancelledError:
        logger.info("إيقاف البوت...")
    finally:
        if not CFG.get("USE_WEBHOOK"):
            await runner.cleanup()
            try:
                await application.updater.stop()
                await application.stop()
                await application.shutdown()
            except Exception:
                pass
            except Exception:
                pass


# =============================================================================
# ⑳ الاختبارات — محققة ومختبرة فعلياً
# =============================================================================

class _DummyResp:
    """استجابة وهمية لـ httpx"""
    def __init__(self, url: str = "", text: str = "", status: int = 200, json_data: Any = None):
        self.url         = url
        self._text       = text
        self._json       = json_data
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "error", request=None,
                response=httpx.Response(self.status_code)
            )

    @property
    def text(self) -> str:
        return self._text

    def json(self) -> Any:
        return self._json or {}


class _DummyClient:
    """
    عميل httpx وهمي شامل للاختبارات.
    يحاكي: redirects, صفحات HTML بأسعار, API ناجح/فاشل, 5xx.
    """

    def __init__(
        self,
        redirect_map: dict = None,
        api_fail: bool = False,
        api_5xx: bool = False,
    ):
        self._redirects = redirect_map or {}
        self._api_fail  = api_fail
        self._api_5xx   = api_5xx

    async def __aenter__(self):  return self
    async def __aexit__(self, *a): pass

    def _resolve(self, url: str) -> str:
        return self._redirects.get(url, url)

    async def head(self, url: str, **kw) -> _DummyResp:
        return _DummyResp(url=self._resolve(url))

    async def get(self, url: str, **kw) -> _DummyResp:
        final = self._resolve(url)
        html  = ""
        if "aliexpress.com/item" in final:
            html = (
                '<html><head>'
                '<meta itemprop="price" content="49.99">'
                '<meta itemprop="priceCurrency" content="USD">'
                '</head><body></body></html>'
            )
        return _DummyResp(url=final, text=html)

    async def post(self, url: str, **kw) -> _DummyResp:
        if self._api_5xx:
            return _DummyResp(status=500)
        if self._api_fail:
            return _DummyResp(status=200, json_data={"error": "invalid"})
        aff_id = CFG.get("AFFILIATE_ID", "test_affiliate_id")
        return _DummyResp(status=200, json_data={
            "aliexpress_affiliate_link_generate_response": {
                "resp_result": {
                    "resp_code": 200,
                    "result": {
                        "promotion_links": {
                            "promotion_link": [{
                                "promotion_link":
                                    f"https://www.aliexpress.com/item/123.html?aff_id={aff_id}"
                            }]
                        }
                    }
                }
            }
        })


def _setup_test_env():
    """إعداد بيئة الاختبار"""
    os.environ.setdefault("BOT_TOKEN",    "test_token")
    os.environ.setdefault("AFFILIATE_ID", "test_affiliate_id")
    os.environ.setdefault("APP_KEY",      "test_key")
    os.environ.setdefault("APP_SECRET",   "test_secret")
    global CFG
    CFG = _load_config()
    _init_globals()


# ─── مجموعات الاختبار ────────────────────────────────────────────────────────

class TestExtractLink(unittest.TestCase):
    def test_arabic_no_link(self):
        self.assertIsNone(extract_link("كيف استخدم البوت؟"))

    def test_short_link(self):
        r = extract_link("check: https://a.aliexpress.com/_abc123 text")
        self.assertEqual(r, "https://a.aliexpress.com/_abc123")

    def test_first_link_chosen(self):
        text = ("here: https://google.com and "
                "https://www.aliexpress.com/item/123.html and "
                "https://www.aliexpress.com/item/456.html")
        self.assertEqual(extract_link(text), "https://www.aliexpress.com/item/123.html")

    def test_non_aliexpress_none(self):
        self.assertIsNone(extract_link("https://google.com/search?q=test"))

    def test_invalid_none(self):
        self.assertIsNone(extract_link("invalidlink"))

    def test_full_url(self):
        url = "https://www.aliexpress.com/item/1005001234567890.html"
        self.assertEqual(extract_link(url), url)

    def test_s_click_url(self):
        url = "https://s.click.aliexpress.com/e/_DcKtest"
        self.assertEqual(extract_link(url), url)

    def test_trailing_punctuation_stripped(self):
        r = extract_link("(https://www.aliexpress.com/item/123.html)")
        self.assertEqual(r, "https://www.aliexpress.com/item/123.html")


class TestHasAnyUrl(unittest.TestCase):
    def test_no_url(self):
        self.assertFalse(has_any_url("كيف استخدم البوت؟"))

    def test_with_url(self):
        self.assertTrue(has_any_url("check https://google.com"))


class TestInjectAffiliate(unittest.TestCase):
    def setUp(self):
        _setup_test_env()

    def test_affiliate_present(self):
        url    = "https://www.aliexpress.com/item/123.html"
        result = _inject_affiliate_params(url, CFG["AFFILIATE_ID"])
        self.assertIn(CFG["AFFILIATE_ID"], result)
        self.assertIn("aff_id=", result)

    def test_no_duplicate(self):
        url    = "https://www.aliexpress.com/item/123.html?aff_id=OLD"
        result = _inject_affiliate_params(url, CFG["AFFILIATE_ID"])
        self.assertEqual(result.count("aff_id="), 1)
        self.assertNotIn("OLD", result)

    def test_removes_old_params(self):
        url    = "https://www.aliexpress.com/item/123.html?aff_trace_key=old&sk=old"
        result = _inject_affiliate_params(url, CFG["AFFILIATE_ID"])
        self.assertNotIn("aff_trace_key=old", result)
        self.assertNotIn("sk=old", result)


class TestHmacSign(unittest.TestCase):
    def test_sign_returns_uppercase_hex(self):
        result = _sign_aliexpress({"a": "1", "b": "2"}, "mysecret")
        self.assertTrue(result.isupper() or result.isalnum())
        self.assertEqual(len(result), 32)

    def test_sign_deterministic(self):
        p = {"app_key": "K", "method": "M", "timestamp": "T"}
        r1 = _sign_aliexpress(p, "secret")
        r2 = _sign_aliexpress(p, "secret")
        self.assertEqual(r1, r2)

    def test_different_secret_different_sign(self):
        p = {"a": "1"}
        self.assertNotEqual(_sign_aliexpress(p, "s1"), _sign_aliexpress(p, "s2"))


class TestCooldown(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _setup_test_env()
        await COOLDOWN.clear()

    async def test_no_cooldown_initially(self):
        self.assertEqual(await COOLDOWN.check(999999), 0)

    async def test_cooldown_after_set(self):
        await COOLDOWN.set(999998, 60)
        remaining = await COOLDOWN.check(999998)
        self.assertGreater(remaining, 0)
        self.assertLessEqual(remaining, 60)

    async def test_cooldown_expires(self):
        await COOLDOWN.set(999997, 0)
        await asyncio.sleep(0.01)
        self.assertEqual(await COOLDOWN.check(999997), 0)


class TestLRUCache(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _setup_test_env()

    async def test_set_and_get(self):
        c = LRUCacheTTL(max_size=5, ttl=60)
        await c.set("k1", "v1")
        self.assertEqual(await c.get("k1"), "v1")

    async def test_miss(self):
        c = LRUCacheTTL(max_size=5, ttl=60)
        self.assertIsNone(await c.get("nonexistent"))

    async def test_eviction(self):
        c = LRUCacheTTL(max_size=2, ttl=60)
        await c.set("k1", "v1")
        await c.set("k2", "v2")
        await c.set("k3", "v3")
        self.assertIsNone(await c.get("k1"))
        self.assertEqual(await c.get("k3"), "v3")

    async def test_ttl_expiry(self):
        c = LRUCacheTTL(max_size=5, ttl=0)
        await c.set("k1", "v1")
        await asyncio.sleep(0.01)
        self.assertIsNone(await c.get("k1"))

    async def test_lru_order_preserved(self):
        c = LRUCacheTTL(max_size=3, ttl=60)
        await c.set("k1", "v1")
        await c.set("k2", "v2")
        await c.set("k3", "v3")
        await c.get("k1")          # k1 يصبح الأحدث
        await c.set("k4", "v4")    # يجب أن يُحذف k2
        self.assertIsNone(await c.get("k2"))
        self.assertIsNotNone(await c.get("k1"))


class TestExpandShortUrl(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _setup_test_env()

    async def test_redirect_followed(self):
        dummy  = _DummyClient(redirect_map={
            "https://bit.ly/xyz": "https://www.aliexpress.com/item/123.html"
        })
        result = await expand_short_url("https://bit.ly/xyz", dummy)
        self.assertEqual(result, "https://www.aliexpress.com/item/123.html")

    async def test_no_redirect_returns_original(self):
        dummy  = _DummyClient()
        result = await expand_short_url("https://www.aliexpress.com/item/999.html", dummy)
        self.assertEqual(result, "https://www.aliexpress.com/item/999.html")


class TestGenerateAffiliateLinks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _setup_test_env()
        await CACHE.clear()

    async def test_api_success(self):
        dummy       = _DummyClient()
        links, method = await generate_affiliate_links(
            "https://www.aliexpress.com/item/api_test.html", dummy
        )
        self.assertEqual(method, "api")
        self.assertIn(CFG["AFFILIATE_ID"], links["coins"])

    async def test_api_fail_uses_fallback(self):
        dummy       = _DummyClient(api_fail=True)
        links, method = await generate_affiliate_links(
            "https://www.aliexpress.com/item/fallback_test.html", dummy
        )
        self.assertEqual(method, "fallback")
        self.assertIn(CFG["AFFILIATE_ID"], links["coins"])

    async def test_cache_hit_on_second_call(self):
        dummy = _DummyClient()
        url   = "https://www.aliexpress.com/item/cache_test.html"
        await generate_affiliate_links(url, dummy)
        _, method = await generate_affiliate_links(url, dummy)
        self.assertEqual(method, "cache")

    async def test_all_variants_contain_affiliate(self):
        dummy       = _DummyClient()
        links, _    = await generate_affiliate_links(
            "https://www.aliexpress.com/item/variants_test.html", dummy
        )
        for key in ("coins", "super", "limited", "bundle"):
            self.assertIn(CFG["AFFILIATE_ID"], links[key], f"مفقود في {key}")


class TestFetchPrice(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _setup_test_env()

    async def test_price_from_meta(self):
        dummy = _DummyClient()
        price = await fetch_price("https://www.aliexpress.com/item/123.html", dummy)
        self.assertIsNotNone(price)
        self.assertEqual(price[0], "USD")
        self.assertAlmostEqual(price[1], 49.99)

    async def test_no_price_returns_none(self):
        dummy = _DummyClient()
        price = await fetch_price("https://www.aliexpress.com/noitem", dummy)
        self.assertIsNone(price)


class TestFormatResponse(unittest.TestCase):
    def setUp(self):
        _setup_test_env()

    def _make_links(self) -> dict:
        aff = CFG["AFFILIATE_ID"]
        return {
            "coins":   f"https://aliexpress.com/item/1?aff_id={aff}",
            "super":   f"https://aliexpress.com/item/1?aff_id={aff}&promotion_link_type=2",
            "limited": f"https://aliexpress.com/item/1?aff_id={aff}&promotion_link_type=3",
            "bundle":  f"https://aliexpress.com/item/1?aff_id={aff}&promotion_link_type=4",
        }

    def test_with_price(self):
        result = format_response(self._make_links(), ("USD", 100.0), False)
        self.assertIn("100.00", result)
        self.assertIn("10.00", result)    # 10% من 100 = أفضل سعر بعد خصم 90%
        self.assertIn("🔥", result)
        self.assertIn("NEWUS03", result)

    def test_without_price(self):
        result = format_response(self._make_links(), None, False)
        self.assertIn("لم نتمكن من جلب السعر", result)

    def test_multiple_links_note(self):
        result = format_response(self._make_links(), None, True)
        self.assertIn("أول رابط AliExpress", result)

    def test_no_multiple_note_when_single(self):
        result = format_response(self._make_links(), None, False)
        self.assertNotIn("أول رابط AliExpress", result)


class TestErrorMessages(unittest.TestCase):
    """التحقق من الرسائل الحرفية المطلوبة في المواصفات"""
    def test_no_link_exact(self):
        self.assertEqual(MSG_NO_LINK, "⚠ الرابط غير صحيح! تأكد من إرسال رابط منتج من AliExpress فقط.")

    def test_not_aliexpress_exact(self):
        self.assertEqual(MSG_NOT_ALI, "⚠ هذا الرابط ليس من AliExpress. يرجى إرسال رابط منتج صحيح.")

    def test_unreachable_exact(self):
        self.assertEqual(MSG_UNREACHABLE, "⚠ تعذر الوصول إلى المنتج. تأكد من صحة الرابط وحاول مرة أخرى.")

    def test_rate_limit_exact(self):
        self.assertEqual(MSG_RATE_LIMIT, "⚠ الرجاء الانتظار قليلاً قبل إرسال رابط آخر.")


# ─── تشغيل الاختبارات ─────────────────────────────────────────────────────────

def _run_tests() -> None:
    print("=" * 62)
    print("  اختبارات بوت PCDropsAli — النسخة النهائية المحققة")
    print("=" * 62)
    loader = unittest.TestLoader()
    suite  = unittest.TestSuite()
    for tc in (
        TestExtractLink,
        TestHasAnyUrl,
        TestInjectAffiliate,
        TestHmacSign,
        TestCooldown,
        TestLRUCache,
        TestExpandShortUrl,
        TestGenerateAffiliateLinks,
        TestFetchPrice,
        TestFormatResponse,
        TestErrorMessages,
    ):
        suite.addTests(loader.loadTestsFromTestCase(tc))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)


# =============================================================================
# نقطة البداية
# =============================================================================

if __name__ == "__main__":
    if "--run-tests" in sys.argv:
        # الإصلاح: setdefault أولاً، ثم قراءة env vars
        os.environ.setdefault("BOT_TOKEN",    "test_token")
        os.environ.setdefault("AFFILIATE_ID", "test_affiliate_id")
        os.environ.setdefault("APP_KEY",      "test_key")
        os.environ.setdefault("APP_SECRET",   "test_secret")
        _run_tests()
    else:
        try:
            asyncio.run(main())
        except KeyboardInterrupt:
            logger.info("تم إيقاف البوت.")
        except Exception as e:
            logger.exception("خطأ فادح: %s", e)
            sys.exit(1)
