"""Local aggregate counts only. Unlinked account and visit groups stay separate."""
import json
from django.core.management.base import BaseCommand
from django.db.models import Q
from accounts.journey import PUBLIC_EVENTS, CLIENT_EVENTS, SERVER_EVENTS
from accounts.models import ProductJourneyEvent


class Command(BaseCommand):
    help = "Воронка наблюдений. Анонимные визиты и аккаунты считаются отдельно"

    def handle(self, *args, **options):
        rows = ProductJourneyEvent.objects.filter(is_demo=False).exclude(
            Q(user__is_staff=True) | Q(user__is_superuser=True))
        guests = rows.filter(user__isnull=True, source="client").exclude(visit_hash="")
        users = rows.filter(user__isnull=False)
        def unique(query, field):
            return query.values_list(field,flat=True).distinct().count()
        visits = unique(guests.filter(event="landing_view"), "visit_hash")
        accounts = unique(users.filter(event="email_verified",source="server"), "user_id")
        result = {"observed_visitors": visits, "verified_accounts": accounts,
                  "visitors_by_event": {}, "accounts_by_event": {}}
        for name in sorted(PUBLIC_EVENTS):
            result["visitors_by_event"][name] = unique(guests.filter(event=name), "visit_hash")
        for name in sorted((CLIENT_EVENTS - PUBLIC_EVENTS) | SERVER_EVENTS):
            group = users.filter(event=name, source="server" if name in SERVER_EVENTS else "client")
            result["accounts_by_event"][name] = unique(group, "user_id")
        self.stdout.write(json.dumps(result,ensure_ascii=False,indent=2))
