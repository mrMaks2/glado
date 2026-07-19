import requests
from django.utils import timezone

from .models import SeoTrackingRule, SeoTrackingSnapshot


WB_SEARCH_URL = "https://search.wb.ru/exactmatch/ru/common/v18/search"


def normalize_keywords(value):
    if isinstance(value, (list, tuple, set)):
        raw_items = value
    elif value:
        raw_items = str(value).replace(";", "\n").replace(",", "\n").splitlines()
    else:
        raw_items = []

    keywords = []
    seen = set()
    for item in raw_items:
        text = str(item or "").strip()
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            keywords.append(text)
    return keywords


def serialize_seo_rule(rule):
    return {
        "id": rule.id,
        "token_id": rule.token_id,
        "token_name": rule.token.token_name,
        "name": rule.name,
        "article_id": rule.article_id,
        "keywords": rule.keywords or [],
        "is_enabled": rule.is_enabled,
        "max_pages": rule.max_pages,
        "last_run_at": rule.last_run_at,
        "updated_at": rule.updated_at,
    }


def upsert_seo_rule(user, token, data):
    article_id = str(data.get("article_id") or data.get("article") or "").strip()
    if not article_id:
        raise ValueError("Укажите артикул WB для SEO-трекинга")

    name = data.get("name") or "SEO-трекинг WB"
    rule, _ = SeoTrackingRule.objects.get_or_create(
        user=token.user,
        token=token,
        article_id=article_id,
        name=name,
    )
    rule.keywords = normalize_keywords(data.get("keywords"))
    rule.is_enabled = bool(data.get("is_enabled"))
    rule.max_pages = max(1, min(10, int(data.get("max_pages") or rule.max_pages or 3)))
    rule.save()
    return rule


def find_article_rank(keyword, article_id, *, max_pages=3):
    article_text = str(article_id)
    for page in range(1, max_pages + 1):
        response = requests.get(
            WB_SEARCH_URL,
            params={
                "query": keyword,
                "page": page,
                "resultset": "catalog",
                "curr": "rub",
                "dest": "-1257786",
                "spp": "30",
            },
            timeout=30,
        )
        if response.status_code >= 400:
            raise ValueError(f"WB search returned {response.status_code}")
        data = response.json()
        products = ((data.get("data") or {}).get("products") or [])
        for index, product in enumerate(products, start=1):
            nm_id = str(product.get("id") or product.get("nmId") or "")
            if nm_id == article_text:
                return {
                    "rank": (page - 1) * len(products) + index,
                    "page": page,
                    "position": index,
                    "raw_payload": {"name": product.get("name"), "brand": product.get("brand")},
                }
    return {"rank": None, "page": None, "position": None, "raw_payload": {}}


def run_seo_tracking_rule(rule):
    snapshots = []
    for keyword in normalize_keywords(rule.keywords):
        result = find_article_rank(keyword, rule.article_id, max_pages=rule.max_pages)
        snapshot = SeoTrackingSnapshot.objects.create(
            user=rule.user,
            token=rule.token,
            rule=rule,
            article_id=rule.article_id,
            keyword=keyword,
            rank=result["rank"],
            page=result["page"],
            position=result["position"],
            raw_payload=result.get("raw_payload", {}),
        )
        snapshots.append(snapshot)

    rule.last_run_at = timezone.now()
    rule.save(update_fields=["last_run_at", "updated_at"])
    return [serialize_seo_snapshot(snapshot) for snapshot in snapshots]


def serialize_seo_snapshot(snapshot):
    return {
        "id": snapshot.id,
        "article_id": snapshot.article_id,
        "keyword": snapshot.keyword,
        "rank": snapshot.rank,
        "page": snapshot.page,
        "position": snapshot.position,
        "source": snapshot.source,
        "created_at": snapshot.created_at,
    }


def latest_seo_snapshots(user, limit=50):
    from common.wb_api import get_accessible_wb_tokens

    return [
        serialize_seo_snapshot(snapshot)
        for snapshot in SeoTrackingSnapshot.objects.filter(token__in=get_accessible_wb_tokens(user)).select_related("token", "rule").order_by("-created_at")[:limit]
    ]
