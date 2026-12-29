"""Additive, keyset-paginated reader for parsed news cards."""

import re
from datetime import datetime
from typing import Annotated
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.core import signing
from django.db.models import Q
from django.utils import timezone
from ninja import Schema
from ninja.errors import HttpError
from pydantic import PlainSerializer

from apps.legacy.models import ParsedItem

from .news_markup import plain_text

LOCALES = {"uk", "en", "es"}
CURSOR_SALT = "bugaga.news.feed.v1"
# Preserve the database precision across the JSON boundary so Core can
# compare the scan boundary and publication timestamps without false ties.
FeedTimestamp = Annotated[datetime, PlainSerializer(datetime.isoformat, return_type=str)]
SUMMARY_PATH = re.compile(r"/news/[^/]+-[0-9]+\.html\Z")


class FeedCard(Schema):
    id: str
    kind: str
    published_at: FeedTimestamp
    locale: str | None
    title: str
    description: str
    url: str
    image: str | None
    cursor: str


class FeedPage(Schema):
    items: list[FeedCard]
    next_cursor: str | None
    scanned_through: FeedTimestamp | None


def web_url(value):
    if not isinstance(value, str) or not value or len(value) > 2048 or any(
        char.isspace() or char == "\\" or ord(char) < 32 for char in value
    ):
        return None
    try:
        parts = urlsplit(value)
        if (
            parts.scheme not in {"https", "http"} or not parts.hostname
            or parts.username is not None or parts.password is not None
        ):
            return None
        if parts.port == 0:
            return None
    except ValueError:
        return None
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", parts.query, ""))


def is_internal_url(url):
    if not url:
        return False
    parts = urlsplit(url)
    return parts.hostname in settings.BUGAGA_NEWS_HOSTS and parts.port in {None, 80, 443}


def _position(locale, row):
    return signing.dumps([locale, row.created.isoformat(), row.pk], salt=CURSOR_SALT)


def _starting_query(locale, cursor):
    rows = ParsedItem.objects.filter(created__isnull=False, created__lte=timezone.now()).order_by("-created", "-pk")
    if cursor:
        try:
            if len(cursor) > 1024:
                raise ValueError
            requested_locale, timestamp, pk = signing.loads(cursor, salt=CURSOR_SALT)
            if requested_locale != locale:
                raise ValueError
            created = datetime.fromisoformat(timestamp)
            if timezone.is_naive(created) or not isinstance(pk, int):
                raise ValueError
        except (signing.BadSignature, TypeError, ValueError):
            raise HttpError(400, "Invalid feed cursor") from None
        rows = rows.filter(Q(created__lt=created) | Q(created=created, pk__lt=pk))
    return rows


def news_cards(decode_json, *, locale, cursor, limit):
    if locale not in {*LOCALES, ""} or not 1 <= limit <= 100:
        raise HttpError(400, "Choose a supported locale and a limit between 1 and 100")
    scan_limit = max(limit * 4, 20)
    rows = list(_starting_query(locale, cursor)[:scan_limit + 1])
    items = []
    position = None
    scanned = 0
    for row in rows[:scan_limit]:
        scanned += 1
        position = _position(locale, row)
        data = decode_json(row.data)
        title = plain_text(data.get("title"), 500)
        url = web_url(data.get("link"))
        internal = is_internal_url(url)
        kind = "summary" if internal and SUMMARY_PATH.fullmatch(urlsplit(url).path) else "news"
        raw_locale = data.get("locale") or data.get("language")
        language = raw_locale.strip().lower() if isinstance(raw_locale, str) else None
        language = language if language in LOCALES else None
        if not title or not url or (locale and language != locale and not (
            language is None and locale == settings.BUGAGA_NEWS_DEFAULT_LOCALE
        )):
            continue
        if kind == "summary":
            parts = urlsplit(url)
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        items.append({
            "id": f"parsed:{row.pk}",
            "kind": kind,
            "published_at": row.created,
            "locale": language,
            "title": title,
            "description": plain_text(data.get("description"), 500),
            "url": url,
            "image": web_url(data.get("image")),
            "cursor": position,
        })
        if len(items) == limit:
            break
    return {
        "items": items,
        "next_cursor": position if scanned < len(rows) else None,
        "scanned_through": rows[scanned - 1].created if scanned else None,
    }
