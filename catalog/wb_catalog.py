from django.core.exceptions import ValidationError

from common.wb_api import wb_request


WB_PRODUCT_CARDS_LIST_URL = "https://content-api.wildberries.ru/content/v2/get/cards/list"


def get_all_wb_articles(api_token_wb, *, include_details=False):
    """Read the complete WB card catalog with guarded cursor pagination."""

    results = []
    product_details = []
    seen_articles = set()
    seen_cursors = set()
    page_limit = 100
    params = {"settings": {"cursor": {"limit": page_limit}, "filter": {"withPhoto": -1}}}

    for _page in range(1000):
        response_json = wb_request(
            "POST",
            WB_PRODUCT_CARDS_LIST_URL,
            api_token_wb,
            json=params,
            timeout=30,
            use_cache=False,
        )
        if not isinstance(response_json, dict):
            raise ValidationError("WB API вернул некорректный список карточек.")

        cards = response_json.get("cards") or []
        cursor = response_json.get("cursor", {})
        for card in cards:
            raw_article = card.get("nmID") if isinstance(card, dict) else None
            try:
                article = int(raw_article)
            except (TypeError, ValueError):
                continue
            if article <= 0 or article in seen_articles:
                continue
            seen_articles.add(article)
            results.append(article)
            if include_details:
                product_details.append(_card_details(card, article))

        if len(cards) < page_limit:
            break
        next_updated_at = cursor.get("updatedAt")
        next_nm_id = cursor.get("nmID")
        cursor_key = (str(next_updated_at or ""), str(next_nm_id or ""))
        if not all(cursor_key) or cursor_key in seen_cursors:
            raise ValidationError("WB API вернул повторяющийся cursor списка карточек.")
        seen_cursors.add(cursor_key)
        params = {
            "settings": {
                "cursor": {"limit": page_limit, "updatedAt": next_updated_at, "nmID": next_nm_id},
                "filter": {"withPhoto": -1},
            }
        }
    else:
        raise ValidationError("Превышен безопасный лимит страниц при загрузке карточек WB.")

    return (results, product_details) if include_details else results


def _card_details(card, article):
    return {
        "external_id": str(article),
        "vendor_code": str(card.get("vendorCode") or ""),
        "title": str(card.get("title") or ""),
        "brand": str(card.get("brand") or ""),
        "category": str(card.get("subjectName") or ""),
        "variants": [
            {
                "external_id": str(size.get("chrtID") or size.get("techSize") or size.get("wbSize") or ""),
                "size": str(size.get("techSize") or size.get("wbSize") or ""),
                "barcode": str((size.get("skus") or [""])[0] or ""),
                "skus": size.get("skus") or [],
            }
            for size in card.get("sizes") or []
            if isinstance(size, dict)
        ],
    }


def split_wb_catalog_result(result):
    """Keep compatibility with integrations returning the historic plain list."""

    if isinstance(result, tuple) and len(result) == 2:
        return result
    return result, []
