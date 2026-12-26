"""Only extend a previously truncated catalogue when the saved source is complete."""
from django.core.management.base import BaseCommand
from django.db import transaction

from api_tokens.models import UserWBToken
from catalog.services import normalized_article_ids, sync_token_catalog


class Command(BaseCommand):
    help = "Check recoverable product rights. Use --apply to reconcile each token atomically."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--after", type=int, default=0)

    def handle(self, *args, **options):
        candidates = UserWBToken.objects.get_active_tokens().filter(
            pk__gt=options["after"], cabinet__is_active=True, cabinet__workspace__is_active=True,
            cabinet__sync_states__entity_type="products",
            cabinet__sync_states__metadata__truncated_by_plan=True,
        ).order_by("pk").values_list("pk", flat=True)
        recovered = 0
        for pk in candidates.iterator(chunk_size=50):
            with transaction.atomic():
                token = UserWBToken.objects.get_active_tokens().select_for_update().get(pk=pk)
                active = token.cabinet.cabinet_products.filter(is_active=True).count()
                allowed = normalized_article_ids(token)
                delta = max(0, len(allowed) - active)
                if delta and options["apply"]:
                    sync_token_catalog(token)
                recovered += delta
            self.stdout.write(f"checkpoint={pk} additional={delta} previous={active}")
        self.stdout.write(f"apply={options['apply']} additional={recovered}")
