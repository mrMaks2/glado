import random
import time

import requests
from common.wb_dom_parser import parser_allowance, WBDOMParserError
from common.wb_transport import simulator_url, wb_transport_url
from django.utils import timezone

from .models import SeoTrackingRule, SeoTrackingSnapshot


WB_SEARCH_URL = "https://search.wb.ru/exactmatch/ru/common/v18/search"
SEO_MAX_KEYWORDS = 25
SEO_REQUEST_TIMEOUT = 12
SEO_REQUEST_RETRIES = 3
SEO_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)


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
    return keywords[:SEO_MAX_KEYWORDS]


def boolean_value(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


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
        "region_name": rule.region_name,
        "destination": rule.destination,
        "last_status": rule.last_status,
        "last_error": rule.last_error,
        "last_run_at": rule.last_run_at,
        "updated_at": rule.updated_at,
    }


def upsert_seo_rule(user, token, data):
    article_id = str(data.get("article_id") or data.get("article") or "").strip()
    if not article_id:
        raise ValueError("Укажите артикул WB для SEO-трекинга")

    name = data.get("name") or "SEO-трекинг WB"
    rule_id = data.get("id") or data.get("rule_id")
    if rule_id:
        rule = SeoTrackingRule.objects.get(pk=rule_id, user=token.user, token=token)
        rule.article_id = article_id
        rule.name = str(name).strip()[:120]
    else:
        rule, _ = SeoTrackingRule.objects.get_or_create(
            user=token.user,
            token=token,
            article_id=article_id,
            name=name,
        )
    rule.keywords = normalize_keywords(data.get("keywords"))
    rule.is_enabled = boolean_value(data.get("is_enabled"), rule.is_enabled)
    rule.max_pages = max(1, min(10, int(data.get("max_pages") or rule.max_pages or 3)))
    rule.region_name = str(data.get("region_name") or rule.region_name or "Москва").strip()[:120]
    destination = str(data.get("destination") or rule.destination or "-1257786").strip()
    if not destination.lstrip("-").isdigit() or len(destination) > 40:
        raise ValueError("Код региона WB должен быть числом")
    rule.destination = destination
    rule.save()
    return rule


def products_from_payload(payload):
    if not isinstance(payload, dict):
        raise ValueError("WB search returned invalid JSON structure")
    block = payload.get("data", payload)
    if not isinstance(block, dict) or not isinstance(block.get("products"), list):
        raise ValueError("WB search returned no recognizable products array; not-found is not established")
    products = block["products"]
    if any(not isinstance(item, dict) or not (item.get("id") or item.get("nmId")) for item in products):
        raise ValueError("WB search returned invalid product rows")
    return products


def _search_page(session, keyword, page, destination, *, billing_token=None):
    last_error = None
    for attempt in range(SEO_REQUEST_RETRIES):
        try:
            with parser_allowance(billing_token) as measurement:
                response = session.get(
                wb_transport_url(WB_SEARCH_URL),
                **({"allow_redirects": False} if simulator_url() else {}),
                params={
                    "query": keyword,
                    "page": page,
                    "resultset": "catalog",
                    "curr": "rub",
                    "dest": destination,
                    "spp": "30",
                },
                headers={"User-Agent": SEO_USER_AGENT, "Accept": "application/json"},
                timeout=SEO_REQUEST_TIMEOUT,
                )
                if response.status_code < 400:
                    payload = response.json()
                    products = products_from_payload(payload)
                    measurement["outcome"] = "success" if products else "empty"
                else:
                    measurement["outcome"] = "blocked" if response.status_code == 429 else "http_error"
            if response.status_code == 429 or response.status_code >= 500:
                last_error = ValueError(f"WB search returned {response.status_code}")
                if attempt < SEO_REQUEST_RETRIES - 1:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        delay = min(10, max(1, float(retry_after)))
                    except (TypeError, ValueError):
                        delay = min(5, 2**attempt)
                    time.sleep(delay + random.uniform(0.05, 0.2))
                    continue
            if response.status_code >= 400:
                raise ValueError(f"WB search returned {response.status_code}")
            return payload
        except WBDOMParserError as exc:
            raise ValueError(str(exc)) from None  # Quota/budget exhaustion is not a retryable HTTP failure.
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < SEO_REQUEST_RETRIES - 1:
                time.sleep(min(5, 2**attempt) + random.uniform(0.05, 0.2))
                continue
    raise ValueError(str(last_error or "WB search is unavailable"))


def find_article_rank(keyword, article_id, *, max_pages=3, destination="-1257786", billing_token=None):
    if not isinstance(max_pages, int) or not 1 <= max_pages <= 10:
        raise ValueError("Публичный замер ограничен 1–10 страницами")
    article_text = str(article_id)
    rank_offset = 0
    with requests.Session() as session:
        for page in range(1, max_pages + 1):
            data = _search_page(session, keyword, page, destination, billing_token=billing_token)
            products = products_from_payload(data)
            for index, product in enumerate(products, start=1):
                nm_id = str(product.get("id") or product.get("nmId") or "")
                if nm_id == article_text:
                    return {
                        "rank": rank_offset + index,
                        "page": page,
                        "position": index,
                        "raw_payload": {"name": product.get("name"), "brand": product.get("brand"),
                                        "examined_results": rank_offset + len(products), "searched_pages": page,
                                        "rank_scope": "observed_public_results", "organic_position_verified": False},
                    }
            rank_offset += len(products)
            if not products:
                break
    return {"rank": None, "page": None, "position": None,
            "raw_payload": {"examined_results": rank_offset, "searched_pages": page,
                            "not_found_reason": "not_in_examined_results",
                            "rank_scope": "observed_public_results", "organic_position_verified": False}}


def run_seo_tracking_rule(rule):
    snapshots = []
    rule.last_status = "running"
    rule.last_error = ""
    rule.save(update_fields=["last_status", "last_error", "updated_at"])
    try:
        for keyword in normalize_keywords(rule.keywords):
            result = find_article_rank(
                keyword,
                rule.article_id,
                max_pages=rule.max_pages,
                destination=rule.destination,
                billing_token=rule.token,
            )
            snapshot = SeoTrackingSnapshot.objects.create(
                user=rule.user,
                token=rule.token,
                rule=rule,
                article_id=rule.article_id,
                keyword=keyword,
                rank=result["rank"],
                page=result["page"],
                position=result["position"],
                source="wb_search_unofficial",
                region_name=rule.region_name,
                destination=rule.destination,
                raw_payload=result.get("raw_payload", {}),
            )
            snapshots.append(snapshot)
        rule.last_status = "success"
    except Exception as exc:
        rule.last_status = "error"
        rule.last_error = str(exc)[:2000]
        raise
    finally:
        rule.last_run_at = timezone.now()
        rule.save(update_fields=["last_status", "last_error", "last_run_at", "updated_at"])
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
        "region_name": snapshot.region_name,
        "destination": snapshot.destination,
        "measurement": snapshot.raw_payload,
        "created_at": snapshot.created_at,
    }


def latest_seo_snapshots(user, limit=50):
    from common.wb_api import get_accessible_wb_tokens

    return [
        serialize_seo_snapshot(snapshot)
        for snapshot in SeoTrackingSnapshot.objects.filter(token__in=get_accessible_wb_tokens(user)).select_related("token", "rule").order_by("-created_at")[:limit]
    ]
