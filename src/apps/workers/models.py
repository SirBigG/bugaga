from django.db import models


class WorkerState(models.Model):
    name = models.CharField(max_length=100, primary_key=True)
    integer_value = models.BigIntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class NewsFeedEntry(models.Model):
    """Rebuildable worker projection. ParsedItem remains the archive of record."""

    source = models.OneToOneField(
        "legacy.ParsedItem", primary_key=True, on_delete=models.DO_NOTHING, db_constraint=False, related_name="+",
    )
    published_at = models.DateTimeField()
    locale = models.CharField(max_length=2, blank=True)
    url_key = models.CharField(max_length=64)
    card = models.JSONField()

    class Meta:
        indexes = [
            models.Index(fields=["locale", "-published_at", "-source"], name="news_feed_locale_order"),
            models.Index(fields=["-published_at", "-source"], name="news_feed_order"),
            models.Index(fields=["url_key", "-published_at", "-source"], name="news_feed_url_order"),
        ]
