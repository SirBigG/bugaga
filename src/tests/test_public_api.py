import json
from datetime import datetime, timedelta

import pytest
from django.db import connection
from django.utils import timezone

from apps.legacy.models import Advert, Category, News, ParsedItem

LEGACY_TEST_MODELS = (Category, ParsedItem, Advert, News)


@pytest.fixture(scope="module", autouse=True)
def legacy_tables(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock(), connection.schema_editor() as schema_editor:
        for model in LEGACY_TEST_MODELS:
            schema_editor.create_model(model)
    yield
    with django_db_blocker.unblock(), connection.schema_editor() as schema_editor:
        for model in reversed(LEGACY_TEST_MODELS):
            schema_editor.delete_model(model)


@pytest.fixture
def category(db):
    return Category.objects.create(
        slug="grain",
        title="Зернові",
        is_active=True,
        lft=1,
        rgt=2,
        level=0,
        tree_id=1,
    )


@pytest.mark.django_db
def test_news_list_keeps_legacy_response_contract(client, category):
    ParsedItem.objects.create(
        data=json.dumps({"title": "Новина", "link": "https://agromega.in.ua/news/example"}),
        hash="news-hash",
        category=category,
        created=timezone.now(),
    )

    response = client.get("/news")

    assert response.status_code == 200
    assert response.json()["items"][0]["data"]["title"] == "Новина"
    assert response.json()["previous"] is None
    assert response.json()["next"] == "http://testserver/news?page=2"


@pytest.mark.django_db
def test_news_detail_keeps_legacy_fields(client):
    news = News.objects.create(
        title="Підсумок",
        description="Опис",
        image=None,
        created=timezone.now(),
    )

    response = client.get(f"/news/{news.pk}")

    assert response.status_code == 200
    assert response.json()["title"] == "Підсумок"
    assert response.json()["description"] == "Опис"
    assert response.json()["image"] is None


@pytest.mark.django_db
def test_adverts_and_categories_keep_legacy_contract(client):
    Advert.objects.create(
        data=json.dumps({"title": "Трактор"}),
        link="https://example.com/tractor",
        category=7,
        created=timezone.now() - timedelta(hours=1),
    )

    adverts_response = client.get("/adverts", {"category": 7})
    categories_response = client.get("/categories")

    assert adverts_response.status_code == 200
    assert adverts_response.json()["items"] == [{"data": {"title": "Трактор"}, "link": "https://example.com/tractor"}]
    assert adverts_response.json()["next"] == "http://testserver/adverts?category=7&page=2"
    assert categories_response.json() == [7]


@pytest.mark.django_db
def test_sitemap_includes_only_agromega_links(client, category):
    ParsedItem.objects.create(
        data=json.dumps({"link": "https://agromega.in.ua/news/one"}),
        hash="internal",
        category=category,
        created=timezone.now(),
    )
    ParsedItem.objects.create(
        data=json.dumps({"link": "https://example.com/news/two"}),
        hash="external",
        category=category,
        created=timezone.now(),
    )

    response = client.get("/news/sitemap")

    assert response.status_code == 200
    assert [item["loc"] for item in response.json()["items"]] == ["https://agromega.in.ua/news/one"]


@pytest.mark.django_db
def test_news_feed_cursor_filters_language_and_skips_malformed_items(client):
    now = timezone.now() - timedelta(seconds=1)
    for index, (language, link) in enumerate((
        ("es", "https://example.test/a"), (None, "https://agromega.in.ua/news/pidsumok-63.html"),
        (None, "https://example.test/b"), (None, "javascript:alert(1)"),
    )):
        ParsedItem.objects.create(data=json.dumps({
            "title": f"<b>News {index}</b>", "locale": language, "link": link,
        }), hash=f"hash-{index}", created=now)
    ParsedItem.objects.create(data="{invalid", hash="unknown", created=now)
    first = client.get("/news/feed", {"locale": "uk", "limit": 1})
    assert first.status_code == 200
    assert first.json()["items"][0]["title"] == "News 2"
    assert first.json()["items"][0]["locale"] is None
    cursor = first.json()["items"][0]["cursor"]
    second = client.get("/news/feed", {"locale": "uk", "limit": 1, "cursor": cursor})
    assert second.json()["items"][0]["kind"] == "summary"
    assert second.json()["items"][0]["url"].endswith("pidsumok-63.html")
    assert client.get("/news/feed", {"locale": "es", "cursor": cursor}).status_code == 400
    assert len(client.get("/news/feed", {"locale": "es"}).json()["items"]) == 1
    assert len(client.get("/news").json()["items"]) == 5


@pytest.mark.django_db
def test_sparse_locale_feed_exposes_the_last_scanned_timestamp(client):
    now = timezone.now().replace(microsecond=123456) - timedelta(seconds=2)
    ParsedItem.objects.create(
        data=json.dumps({"title": "English news", "locale": "en", "link": "https://example.test/older"}),
        hash="older", created=now - timedelta(minutes=20),
    )
    ParsedItem.objects.bulk_create([
        ParsedItem(data="{}", hash=f"ignored-{index}", created=now - timedelta(minutes=index))
        for index in range(20)
    ])

    first = client.get("/news/feed", {"locale": "en", "limit": 1}).json()
    assert first["items"] == []
    assert first["next_cursor"]
    assert datetime.fromisoformat(first["scanned_through"]) == now - timedelta(minutes=19)
    remaining = client.get("/news/feed", {"locale": "en", "limit": 1, "cursor": first["next_cursor"]}).json()
    assert [card["title"] for card in remaining["items"]] == ["English news"]
    assert datetime.fromisoformat(remaining["items"][0]["published_at"]) == now - timedelta(minutes=20)
    assert remaining["next_cursor"] is None


@pytest.mark.django_db
def test_legacy_html_is_cleaned_at_read_without_rewriting_the_archive(client):
    original = '<p onclick="oops()">Текст <a href="javascript:bad()">деталі</a></p><script>unexpected</script>'
    news = News.objects.create(title="Архів", description=original, created=timezone.now())
    result = client.get(f"/news/{news.pk}").json()
    assert result["description"] == "<p>Текст <a>деталі</a></p>"
    news.refresh_from_db()
    assert news.description == original


@pytest.mark.django_db
def test_archived_headings_and_relative_links_survive_detail_projection(client):
    original = '<h1>Огляд</h1><h6>Деталі</h6><a href="part.html">Джерело</a><img src="photo.webp" alt="Фото">'
    news = News.objects.create(title="Архів", description=original, created=timezone.now())
    result = client.get(f"/news/{news.pk}").json()
    assert result["description"] == original


@pytest.mark.django_db
def test_local_markdown_prototype_keeps_exact_source_and_requires_staff(client, settings, django_user_model):
    settings.DEBUG = True
    settings.BUGAGA_MARKDOWN_PROTOTYPE = True
    url = "/admin/legacy/news/markdown-preview/"
    assert client.get(url).status_code == 302
    client.force_login(django_user_model.objects.create(username="prototype-editor", is_staff=True))
    text = "## Українська\n\n| A | B |\n| -- | -- |\n| 0 | 10 |\n\n![Фото](/media/local.webp)"
    preview = client.post(url, {"markdown": text})
    assert preview.status_code == 200
    assert b"<table>" in preview.content
    assert b'<img src="/media/local.webp" alt="' in preview.content
    assert client.get(url).context["source"] == text
    assert News.objects.count() == 0
    settings.BUGAGA_MARKDOWN_PROTOTYPE = False
    assert client.get(url).status_code == 404


@pytest.mark.django_db
def test_archived_comments_keep_surrounding_text_in_detail_and_feed(client):
    from apps.api.news_markup import clean_news_html

    original = '<!-- note -->А<p>Вес<!-- note --><em>на<!-- note -->!</em><!-- note --></p><p>2026<br>рік</p>'
    expected = 'А<p>Вес<em>на!</em></p><p>2026<br>рік</p>'
    now = timezone.now()
    news = News.objects.create(title="Архів", description=original, created=now)
    item = ParsedItem.objects.create(
        data=json.dumps({"title": "Архів", "link": "https://example.test/older", "description": original}),
        hash="archived-comments", created=now,
    )

    detail = client.get(f"/news/{news.pk}")
    assert detail.status_code == 200
    assert detail.json()["description"] == expected
    assert clean_news_html(expected) == expected
    feed = client.get("/news/feed")
    assert feed.status_code == 200
    assert feed.json()["items"][0]["description"] == "А Весна! 2026 рік"
    news.refresh_from_db()
    item.refresh_from_db()
    assert news.description == original
    assert json.loads(item.data)["description"] == original
