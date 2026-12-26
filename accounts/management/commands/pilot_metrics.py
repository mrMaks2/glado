"""Local aggregate counts only. Unlinked account and visit groups stay separate."""
import json
from django.core.management.base import BaseCommand
from django.db.models import Q, Min
from django.utils import timezone
from datetime import timedelta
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
        for name in sorted(n for n in PUBLIC_EVENTS if not n.startswith("example_")):
            result["visitors_by_event"][name] = unique(guests.filter(event=name), "visit_hash")
        for name in sorted((CLIENT_EVENTS - PUBLIC_EVENTS) | SERVER_EVENTS):
            group = users.filter(event=name, source="server" if name in SERVER_EVENTS else "client")
            result["accounts_by_event"][name] = unique(group, "user_id")
        # Intersect cohorts, enforce order and only compare identifiers within their own scope.
        def first(query, key, event):
            return dict(query.filter(event=event).order_by().values(key).annotate(at=Min("first_seen_at")).values_list(key,"at"))
        def pair(before, after, window=None):
            count = sum(key in after and after[key] >= at and (window is None or after[key]-at <= window)
                        for key,at in before.items())
            return {"numerator":count, "denominator":len(before)}
        def account(name):
            return first(users.filter(source="server" if name in SERVER_EVENTS else "client"),"user_id",name)
        visit = first(guests,"visit_hash","landing_view")
        verified, connected, ready = map(account, ("email_verified","cabinet_connected","sync_ready"))
        paid = account("payment_succeeded")
        result["cohorts"] = {
            "description_per_visitor":pair(visit,first(guests,"visit_hash","tool_open")),
            "trial_click_per_visitor":pair(visit,first(guests,"visit_hash","primary_cta")),
            "connected_per_verified":pair(verified,connected),
            "ready_per_connected":pair(connected,ready),
            "report_within_20min_per_ready":pair(ready,account("first_useful_report"),timedelta(minutes=20)),
            "paid_per_verified":pair(verified,paid), "renewed_per_paid":pair(paid,account("renewal"))}
        mature = {k:v for k,v in ready.items() if timezone.now()-v >= timedelta(days=7)}
        returned = set()
        for uid,at in users.filter(user_id__in=mature,source="client",
                event__in=("first_useful_report","note_saved","report_exported","first_report_viewed")).values_list("user_id","first_seen_at"):
            if timedelta(days=1) <= at-mature[uid] <= timedelta(days=7):
                returned.add(uid)
        result["cohorts"]["return_24h_to_7d"]={"numerator":len(returned),"denominator":len(mature)}
        self.stdout.write(json.dumps(result,ensure_ascii=False,indent=2))
