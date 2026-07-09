from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from api_tokens.models import UserWBToken
from common.wb_api import WBAPIError, is_demo_token

from .services import (
    aggregate_demo_finance_rows_from_stats,
    aggregate_wb_finance_rows,
    attach_ad_costs,
    fetch_wb_finance_rows,
    save_finance_snapshot,
)


@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def fetch_daily_finance_reports(self, days=14):
    date_to = timezone.localdate() - timedelta(days=1)
    date_from = date_to - timedelta(days=max(1, int(days)) - 1)
    results = []

    tokens = UserWBToken.objects.get_active_tokens().select_related("user")
    for token in tokens:
        try:
            if is_demo_token(token):
                rows = aggregate_demo_finance_rows_from_stats(token.user, token, date_from, date_to)
            else:
                raw_rows = fetch_wb_finance_rows(token, date_from, date_to)
                rows = aggregate_wb_finance_rows(raw_rows, date_to)
                rows = attach_ad_costs(token.user, token, rows)
            saved = save_finance_snapshot(token.user, token, rows)
            results.append({"token_id": token.id, "saved": saved})
        except WBAPIError as exc:
            results.append({"token_id": token.id, "error": str(exc), "status_code": exc.status_code})
        except Exception as exc:
            results.append({"token_id": token.id, "error": str(exc)})

    return {"date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "results": results}

