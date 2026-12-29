"""Additive, keyset-paginated reader for parsed news cards."""

import re
from datetime import datetime
from hashlib import sha256
from typing import Annotated
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.core import signing
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from ninja import Schema
from ninja.errors import HttpError
from pydantic import PlainSerializer

from apps.workers.models import NewsFeedEntry, WorkerState

from .news_markup import plain_text
from .payloads import json_object

LOCALES = {"uk", "en", "es"}
CURSOR_SALT = "bugaga.news.feed.v1"
# Preserve the database precision across the JSON boundary so Core can
# compare the scan boundary and publication timestamps without false ties.
FeedTimestamp = Annotated[datetime, PlainSerializer(datetime.isoformat, return_type=str)]
INDEX_READY = "news_feed_index_v1"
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
    start_cursor: str | None = None


def web_url(value):
    if not isinstance(value, str) or not value or len(value) > 2048 or any(
        char.isspace() or char == "\\" or ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value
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


def project_news_item(row):
    if row.created is None:
        return None
    data = json_object(row.data)
    title = plain_text(data.get("title"), 500)
    url = web_url(data.get("link"))
    if not title or not url:
        return None
    parts = urlsplit(url)
    summary = is_internal_url(url) and SUMMARY_PATH.fullmatch(parts.path)
    if summary:
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        url_identity = f"summary:{parts.path}"
    else:
        # Preserve query parameters and distinguish different protocols.
        default_port = 443 if parts.scheme == "https" else 80
        origin = parts.netloc.removesuffix(f":{default_port}") if parts.port == default_port else parts.netloc
        url_identity = urlunsplit((parts.scheme, origin, parts.path, parts.query, ""))
    raw_locale = data.get("locale") or data.get("language")
    language = raw_locale.strip().lower() if isinstance(raw_locale, str) else ""
    language = language if language in LOCALES else ""
    return NewsFeedEntry(
        source_id=row.pk, published_at=row.created, locale=language,
        url_key=sha256(url_identity.encode()).hexdigest(),
        card={
            "kind": "summary" if summary else "news",
            "title": title,
            "description": plain_text(data.get("description"), 500),
            "url": url,
            "image": web_url(data.get("image")),
        },
    )


def index_news_items(rows):
    entries = [entry for row in rows if (entry := project_news_item(row)) is not None]
    NewsFeedEntry.objects.bulk_create(entries, ignore_conflicts=True)


def _position(locale, cutoff, ceiling, row=None):
    return signing.dumps(
        [locale, row.published_at.isoformat() if row else None, row.pk if row else None, cutoff.isoformat(), ceiling],
        salt=CURSOR_SALT,
    )


def _read_position(locale, cursor):
    try:
        if len(cursor) > 1024:
            raise ValueError
        requested_locale, timestamp, pk, *snapshot = signing.loads(cursor, salt=CURSOR_SALT)
        if requested_locale != locale or len(snapshot) not in {0, 2}:
            raise ValueError
        created = datetime.fromisoformat(timestamp) if timestamp is not None else None
        if (created is None) != (pk is None) or (
            created is not None and (timezone.is_naive(created) or not isinstance(pk, int))
        ):
            raise ValueError
        if not snapshot:  # Existing clients may still hold a legacy resume cursor.
            return created, pk, None, None
        cutoff, ceiling = datetime.fromisoformat(snapshot[0]), snapshot[1]
        if timezone.is_naive(cutoff) or not isinstance(ceiling, int):
            raise ValueError
        return created, pk, cutoff, ceiling
    except (signing.BadSignature, TypeError, ValueError):
        raise HttpError(400, "Invalid feed cursor") from None


def news_cards(*, locale, cursor, limit, cutoff=None):
    if locale not in {*LOCALES, ""} or not 1 <= limit <= 100:
        raise HttpError(400, "Choose a supported locale and a limit between 1 and 100")
    if cutoff is not None and timezone.is_naive(cutoff):
        raise HttpError(400, "Use a timezone-aware cutoff")
    created, pk, snapshot_time, ceiling = _read_position(locale, cursor) if cursor else (None, None, None, None)
    if not WorkerState.objects.filter(pk=INDEX_READY).exists():
        raise HttpError(503, "The editorial feed index is not ready")
    cutoff = snapshot_time or min(cutoff or timezone.now(), timezone.now())
    if ceiling is None:
        ceiling = NewsFeedEntry.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
    eligible = NewsFeedEntry.objects.filter(
        source_id__lte=ceiling, published_at__lte=cutoff, source__created__isnull=False,
    )
    if locale:
        locales = (locale, "") if locale == settings.BUGAGA_NEWS_DEFAULT_LOCALE else (locale,)
        eligible = eligible.filter(locale__in=locales)
    newer = eligible.filter(url_key=OuterRef("url_key")).filter(
        Q(published_at__gt=OuterRef("published_at")) |
        Q(published_at=OuterRef("published_at"), pk__gt=OuterRef("pk"))
    )
    rows = eligible.filter(~Exists(newer))
    if created is not None:
        rows = rows.filter(Q(published_at__lt=created) | Q(published_at=created, pk__lt=pk))
    rows = list(rows.order_by("-published_at", "-pk")[:limit + 1])
    items = [
        row.card | {
            "id": f"parsed:{row.pk}",
            "published_at": row.published_at,
            "locale": row.locale or None,
            "cursor": _position(locale, cutoff, ceiling, row),
        }
        for row in rows[:limit]
    ]
    return {
        "items": items,
        "next_cursor": items[-1]["cursor"] if len(rows) > limit else None,
        "scanned_through": items[-1]["published_at"] if items else None,
        "start_cursor": _position(locale, cutoff, ceiling) if created is None else None,
    }
