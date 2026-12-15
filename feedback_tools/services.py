import random
from datetime import timedelta

from django.utils import timezone
from django.db import IntegrityError, transaction

from accounts.entitlements import plan_limit
from catalog.services import normalized_article_ids
from common.wb_api import WBAPIError, is_demo_token, wb_request

from .models import FeedbackReplyLog
from .reply_safety import feedback_fingerprint, manual_review_reason


FEEDBACKS_URL = "https://feedbacks-api.wildberries.ru/api/v1/feedbacks"
FEEDBACK_ANSWER_URL = "https://feedbacks-api.wildberries.ru/api/v1/feedbacks/answer"


def normalize_text_pool(value):
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if not value:
        return []
    return [line.strip() for line in str(value).splitlines() if line.strip()]


def normalize_article_pools(value):
    if not isinstance(value, dict):
        return {}
    return {str(article).strip(): normalize_text_pool(pool) for article, pool in value.items() if str(article).strip()}


def article_pool_capacity(rule):
    token_articles = list(
        dict.fromkeys(
            str(article).strip()
            for article in normalized_article_ids(rule.token)
            if str(article).strip()
        )
    )
    token_article_count = len(token_articles)
    sku_limit = plan_limit(rule.user, "auto_reply_skus", default=0, token=rule.token)
    article_pool_limit = (
        token_article_count
        if sku_limit is None
        else min(token_article_count, max(int(sku_limit), 0))
    )
    return {
        "token_article_count": token_article_count,
        "sku_limit": sku_limit,
        "article_pool_limit": article_pool_limit,
        "article_pool_limited_by_plan": sku_limit is not None and int(sku_limit) < token_article_count,
    }


def serialize_rule(rule):
    capacity = article_pool_capacity(rule)
    return {
        "id": rule.id,
        "token_id": rule.token_id,
        "token_name": rule.token.token_name,
        "name": rule.name,
        "is_enabled": rule.is_enabled,
        "ratings": rule.ratings or [],
        "only_unanswered": rule.only_unanswered,
        "daily_limit": rule.daily_limit,
        **capacity,
        "common_pool": rule.common_pool or [],
        "article_pools": rule.article_pools or {},
        "last_run_at": rule.last_run_at,
        "updated_at": rule.updated_at,
    }


def build_demo_feedbacks(rule):
    articles = list((rule.article_pools or {}).keys()) or normalized_article_ids(rule.token) or ["1001001"]
    feedbacks = []
    for index, article in enumerate(articles[:4], start=1):
        feedbacks.append(
            {
                "id": f"demo-feedback-{rule.id}-{index}",
                "productValuation": int((rule.ratings or [5])[0]),
                "text": "Демо-отзыв для проверки автоответа",
                "productDetails": {"nmId": int(article) if str(article).isdigit() else article, "productName": f"Товар {article}"},
            }
        )
    return feedbacks


def choose_response(rule, nm_id):
    pools = rule.article_pools or {}
    pool = pools.get(str(nm_id)) or rule.common_pool or []
    pool = normalize_text_pool(pool)
    if not pool:
        return ""
    return random.choice(pool)


def process_rule(rule, *, dry_run=False, limit=None, prepared=None):
    today = timezone.now() - timedelta(hours=24)
    sent_today = FeedbackReplyLog.objects.filter(rule=rule, status="sent", created_at__gte=today).count()
    sku_limit = plan_limit(rule.user, "auto_reply_skus", default=0, token=rule.token)
    known_skus = normalized_article_ids(rule.token)
    if not known_skus:
        known_skus = list(
            dict.fromkeys(
                str(value).strip()
                for value in rule.token.articul_numbers or []
                if str(value).strip()
            )
        )
    if not known_skus:
        known_skus = list((rule.article_pools or {}).keys())
    eligible_skus = known_skus if sku_limit is None else known_skus[: max(int(sku_limit), 0)]
    eligible_sku_set = {str(value) for value in eligible_skus}

    reserved_today = FeedbackReplyLog.objects.filter(rule=rule, status__in=["sending", "unknown"], created_at__gte=today).count()
    daily_remaining = max(0, min(limit or rule.daily_limit, rule.daily_limit) - sent_today - reserved_today)
    allowed = daily_remaining
    if allowed <= 0:
        return {
            "processed": 0,
            "sent_today": sent_today,
            "sku_limit": sku_limit,
            "eligible_skus": len(eligible_sku_set),
            "items": [],
            "message": "Дневной лимит уже исчерпан",
        }

    if not eligible_sku_set:
        return {
            "processed": 0,
            "sent_today": sent_today,
            "sku_limit": sku_limit,
            "eligible_skus": 0,
            "items": [],
            "message": "Для автоответов нет доступных товаров",
        }

    if is_demo_token(rule.token):
        feedbacks = build_demo_feedbacks(rule)
    else:
        params = {"take": min(5000, max(allowed * 5, 100)), "skip": 0}
        if rule.only_unanswered:
            params["isAnswered"] = "false"
        response = wb_request("GET", FEEDBACKS_URL, rule.token.wb_api_token, params=params, timeout=50, use_cache=False)
        data = response.get("data", {}) if isinstance(response, dict) else {}
        if not isinstance(data, dict):
            raise WBAPIError("WB вернул неверную структуру отзывов")
        feedbacks = data.get("feedbacks")
        if not isinstance(feedbacks, list) or any(not isinstance(item, dict) for item in feedbacks):
            raise WBAPIError("WB не подтвердил структуру списка отзывов; отправка остановлена")

    prepared_items = {str(item.get("feedback_id")): item for item in (prepared or {}).get("items", [])}

    random.shuffle(feedbacks)
    ratings = {int(value) for value in (rule.ratings or [])}
    items = []
    processed = 0
    for feedback in feedbacks:
        if processed >= allowed:
            break
        rating = int(feedback.get("productValuation") or 0)
        if ratings and rating not in ratings:
            continue
        feedback_id = str(feedback.get("id") or "")
        details = feedback.get("productDetails") or {}
        nm_id = str(details.get("nmId") or details.get("nmID") or "")
        if not feedback_id or nm_id not in eligible_sku_set:
            continue
        if FeedbackReplyLog.objects.filter(token=rule.token, feedback_id=feedback_id, status__in=["sent", "sending", "unknown"]).exists():
            continue
        source_fingerprint = feedback_fingerprint(feedback)
        chosen = prepared_items.get(feedback_id)
        if prepared is not None and (not chosen or chosen.get("source_fingerprint") != source_fingerprint):
            items.append({"feedback_id": feedback_id, "nm_id": nm_id, "rating": rating, "status": "skipped",
                          "error": "Отзыв изменился или отсутствует в предпросмотре; подготовьте ответ заново"})
            continue
        if feedback.get("answer"):
            continue  # Automatic replies never overwrite an answer made outside GlaDO.
        if chosen and chosen.get("status") == "manual_review":
            items.append(chosen)
            continue
        response_text = chosen.get("response_text") if chosen else choose_response(rule, nm_id)
        if not response_text:
            items.append({"feedback_id": feedback_id, "nm_id": nm_id, "rating": rating, "status": "skipped", "error": "Нет подходящего пула ответов"})
            continue

        reason = manual_review_reason(feedback, response_text)
        if reason:
            if not FeedbackReplyLog.objects.filter(token=rule.token, feedback_id=feedback_id,
                    status="manual_review", source_fingerprint=source_fingerprint).exists():
                FeedbackReplyLog.objects.create(user=rule.user, token=rule.token, rule=rule,
                    feedback_id=feedback_id, nm_id=nm_id, rating=rating, status="manual_review",
                    error=reason, source_fingerprint=source_fingerprint)
            items.append({"feedback_id": feedback_id, "nm_id": nm_id, "rating": rating,
                          "status": "manual_review", "error": reason, "source_fingerprint": source_fingerprint})
            continue

        status = "preview" if dry_run else "sent"
        error = ""
        attempt = None
        if not dry_run:
            try:
                with transaction.atomic():
                    type(rule).objects.select_for_update().get(pk=rule.pk)
                    if FeedbackReplyLog.objects.filter(token=rule.token, feedback_id=feedback_id,
                            status__in=["sent", "sending", "unknown"]).exists():
                        continue
                    consumed = FeedbackReplyLog.objects.filter(rule=rule,
                        status__in=["sent", "sending", "unknown"], created_at__gte=today).count()
                    if consumed >= rule.daily_limit:
                        break
                    attempt = FeedbackReplyLog.objects.create(user=rule.user, token=rule.token, rule=rule,
                        feedback_id=feedback_id, nm_id=nm_id, rating=rating, status="sending",
                        response_text=response_text, source_fingerprint=source_fingerprint)
            except IntegrityError:
                continue
        if not dry_run and not is_demo_token(rule.token):
            try:
                wb_request("POST", FEEDBACK_ANSWER_URL, rule.token.wb_api_token, json={"id": feedback_id, "text": response_text}, timeout=40, expected=(200, 204))
            except WBAPIError as exc:
                status = "unknown"
                error = str(exc)

        if attempt is not None:
            attempt.status, attempt.error = status, error
            attempt.save(update_fields=["status", "error"])
        else:
            FeedbackReplyLog.objects.create(
            user=rule.user,
            token=rule.token,
            rule=rule,
            feedback_id=feedback_id,
            nm_id=nm_id,
            rating=rating,
            response_text=response_text,
            status=status,
            error=error,
            source_fingerprint=source_fingerprint,
        )
        items.append({"feedback_id": feedback_id, "nm_id": nm_id, "rating": rating, "response_text": response_text,
                      "source_fingerprint": source_fingerprint, "status": status, "error": error})
        if status in {"sent", "preview"}:
            processed += 1

    rule.last_run_at = timezone.now()
    rule.save(update_fields=["last_run_at", "updated_at"])
    return {
        "processed": processed,
        "sent_today": sent_today,
        "sku_limit": sku_limit,
        "eligible_skus": len(eligible_sku_set),
        "items": items,
    }
