from django.core.management.base import BaseCommand

from apps.api.feed import INDEX_READY, index_news_items
from apps.legacy.models import ParsedItem
from apps.workers.models import WorkerState

BATCH_SIZE = 500


class Command(BaseCommand):
    help = "Backfill the editorial news index from ParsedItem. Safe to rerun."

    def handle(self, *args, **options):
        ceiling = ParsedItem.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
        last_id = None
        count = 0
        while True:
            rows = ParsedItem.objects.filter(pk__lte=ceiling).order_by("pk")
            if last_id is not None:
                rows = rows.filter(pk__gt=last_id)
            batch = list(rows[:BATCH_SIZE])
            if not batch:
                break
            index_news_items(batch)
            last_id = batch[-1].pk
            count += len(batch)
        WorkerState.objects.update_or_create(name=INDEX_READY, defaults={"integer_value": ceiling})
        self.stdout.write(f"Processed {count} archive rows. Editorial news index ready.")
