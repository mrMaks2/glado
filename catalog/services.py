from datetime import datetime, time
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.utils import timezone

from accounts.entitlements import plan_limit
from workspaces.services import get_or_create_personal_workspace

from .models import CabinetProduct, MarketplaceCabinet, Product, ProductSnapshot, ProductVariant, SyncState


def record_stock_snapshots(token, rows, *, captured_at=None):
    """Capture available stock from a successful WB stock response, excluding transit."""
    if not isinstance(rows, list) or not rows:
        return 0
    amounts, invalid = {}, set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        article = str(row.get("nmId") or row.get("nmID") or "")
        try:
            amount = Decimal(str(row.get("quantity")))
            if not amount.is_finite() or amount < 0 or amount != amount.to_integral_value():
                raise ValueError()
        except (InvalidOperation, ValueError, TypeError):
            invalid.add(article)
            continue
        amounts[article] = amounts.get(article, 0) + int(amount)
    captured_at = captured_at or timezone.now()
    products = CabinetProduct.objects.filter(cabinet__token=token, is_active=True, product__external_id__in=amounts).select_related("product")
    snapshots = [ProductSnapshot(cabinet_product=product, captured_at=captured_at,
        stock=amounts[product.product.external_id], data_quality="actual", metrics={"source": "wb_available_stock"})
        for product in products if product.product.external_id not in invalid]
    ProductSnapshot.objects.bulk_create(snapshots, batch_size=500)
    return len(snapshots)


def _distinct_ids(values):
    return list(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))


def source_article_count(token):
    return len(_distinct_ids(token.articul_numbers or []))


def normalized_article_ids(token):
    # Apply the owner's allowance before combining cabinets, including the
    # period before the first sync or between a downgrade and the next sync.
    owner = getattr(token, "user", None)
    if not owner or not getattr(token, "is_active", True) or getattr(token, "deleted_at", None):
        return []
    limit = plan_limit(owner, "products", token=token)
    if limit == 0:
        return []
    try:
        cabinet = token.cabinet
    except (AttributeError, ObjectDoesNotExist):
        return _distinct_ids(token.articul_numbers or [])[:limit]

    if not cabinet.is_active:
        return []
    active = cabinet.cabinet_products.filter(is_active=True).order_by("pk").values_list(
        "product__external_id", flat=True
    )
    selected = list(active[:limit])
    # After an upgrade, fill newly available slots from the saved WB response.
    # Only a recorded plan truncation can extend the active list.
    if (limit is None or len(selected) < limit) and len(token.articul_numbers or []) > len(selected):
        state = cabinet.sync_states.filter(entity_type="products", status="success").first()
        meta = state.metadata if state else {}
        if meta.get("truncated_by_plan") is True and meta.get("plan_limit") == len(selected):
            source = _distinct_ids(token.articul_numbers)
            if (meta.get("requested_products_count") == len(source)
                    and set(selected).issubset(source) and meta.get("source_complete", True)):
                return _distinct_ids([*selected, *source])[:limit]
    return selected


def scope_statistics(rows, tokens):
    """Match each SKU to its own token. Use SQL subqueries for synchronized catalogues."""
    from django.db.models import Q
    scope = Q(pk__in=[])
    for token in tokens:
        ids = normalized_article_ids(token)
        if not ids and not token.articul_numbers and getattr(token.user,"is_staff",False):
            scope |= Q(token=token)
            continue
        if not ids:
            continue
        if hasattr(token, "cabinet"):
            active = token.cabinet.cabinet_products.filter(is_active=True).order_by("pk")
            if active.count() >= len(ids):
                ids = active.values("product__external_id")[:len(ids)]
        scope |= Q(token=token, article_number_WB__in=ids)
    return rows.filter(scope)


@transaction.atomic
def sync_token_catalog(token, articles=None, *, product_details=None):
    try:
        # A token already belongs to a concrete desktop. Background refreshes
        # must not move it merely because the account has several memberships.
        workspace = token.cabinet.workspace
    except ObjectDoesNotExist:
        workspace = get_or_create_personal_workspace(token.user)
    status_map = {
        "pending": "pending",
        "running": "syncing",
        "completed": "ready",
        "failed": "error",
    }
    cabinet, _ = MarketplaceCabinet.objects.update_or_create(
        token=token,
        defaults={
            "workspace": workspace,
            "name": token.token_name,
            "seller_id": token.seller_id,
            "permissions": token.token_permissions,
            "status": status_map.get(token.initial_sync_status, "pending"),
            "is_active": token.is_active and token.deleted_at is None,
            "last_synced_at": token.articles_synced_at,
        },
    )
    requested_article_ids = _distinct_ids(articles if articles is not None else token.articul_numbers or [])
    products_limit = plan_limit(token.user, "products", default=0, token=token)
    # Keep previously accessible goods across WB reordering. Only a genuinely
    # removed item, a plan change or a new connection should change the slice.
    present = set(requested_article_ids)
    previous = cabinet.cabinet_products.filter(is_active=True).order_by("pk").values_list(
        "product__external_id", flat=True)
    retained = [value for value in previous if value in present]
    ordered = list(dict.fromkeys(retained + requested_article_ids))
    article_ids = ordered if products_limit is None else ordered[:max(int(products_limit), 0)]
    details = {str(item.get("external_id")): item for item in product_details or [] if item.get("external_id")}
    active_product_ids = []
    # The initial WB response often contains just nmIDs. Avoid several SQL
    # round trips per SKU and never overwrite a shared title with empty data.
    from statistics_app.models import Statics
    bare = not details and not Statics.objects.filter(token=token).exists()
    if bare:
        for index in range(0, len(article_ids), 400):
            chunk = article_ids[index:index + 400]
            Product.objects.bulk_create(
                [Product(marketplace="wildberries", external_id=value) for value in chunk],
                ignore_conflicts=True, batch_size=400)
            products = dict(Product.objects.filter(marketplace="wildberries", external_id__in=chunk)
                            .values_list("external_id", "pk"))
            ids = [products[value] for value in chunk]
            CabinetProduct.objects.bulk_create(
                [CabinetProduct(cabinet=cabinet, product_id=pk) for pk in ids],
                ignore_conflicts=True, batch_size=400)
            cabinet.cabinet_products.filter(product_id__in=ids).update(is_active=True, last_seen_at=timezone.now())
            active_product_ids.extend(ids)
    for article_id in ([] if bare else article_ids):
        detail = details.get(article_id, {})
        if not detail:
            detail = _latest_statistics_detail(token, article_id)
        product, _ = Product.objects.update_or_create(
            marketplace="wildberries",
            external_id=article_id,
            defaults={
                "title": detail.get("title", ""),
                "brand": detail.get("brand", ""),
                "category": detail.get("category", ""),
            },
        )
        cabinet_product, _ = CabinetProduct.objects.update_or_create(
            cabinet=cabinet,
            product=product,
            defaults={"vendor_code": detail.get("vendor_code", ""), "is_active": True},
        )
        _sync_variants(cabinet_product, detail.get("variants") or [])
        _sync_statistics_snapshot(cabinet_product, detail)
        active_product_ids.append(product.id)
    active_set = set(active_product_ids)
    removed = [pk for pk, product_id in cabinet.cabinet_products.filter(is_active=True)
               .values_list("pk", "product_id").iterator() if product_id not in active_set]
    for index in range(0, len(removed), 400):
        cabinet.cabinet_products.filter(pk__in=removed[index:index + 400]).update(is_active=False)
    SyncState.objects.update_or_create(
        cabinet=cabinet,
        entity_type="products",
        defaults={
            "status": "success",
            "last_attempt_at": timezone.now(),
            "last_success_at": token.articles_synced_at or timezone.now(),
            "error_code": "",
            "error_message": "",
            "retryable": True,
            "metadata": {
                "products_count": len(active_product_ids),
                "requested_products_count": len(requested_article_ids),
                "plan_limit": products_limit,
                "source_complete": requested_article_ids == _distinct_ids(token.articul_numbers or []),
                "truncated_by_plan": len(article_ids) < len(requested_article_ids),
            },
        },
    )
    return cabinet


def _latest_statistics_detail(token, article_id):
    """Enrich the normalized catalogue from the latest persisted WB statistic."""

    from statistics_app.models import Statics

    row = (
        Statics.objects.filter(token=token, article_number_WB=article_id)
        .order_by("-date")
        .values(
            "date",
            "product_name",
            "article_number_seller",
            "img_url",
            "total_num_orders",
            "total_sum_orders",
            "adv_expenses",
            "total_views",
            "total_clicks",
            "total_basket",
            "buyouts_num",
            "buyouts_sum",
        )
        .first()
    )
    if not row:
        return {}
    return {
        "title": row["product_name"] or "",
        "vendor_code": row["article_number_seller"] or "",
        "captured_date": row["date"],
        "orders": row["total_num_orders"],
        "revenue": row["total_sum_orders"],
        "ad_spend": row["adv_expenses"],
        "metrics": {
            "image_url": row["img_url"] or "",
            "views": row["total_views"],
            "clicks": row["total_clicks"],
            "baskets": row["total_basket"],
            "buyouts": row["buyouts_num"],
            "buyout_revenue": str(row["buyouts_sum"]) if row["buyouts_sum"] is not None else None,
        },
    }


def _sync_variants(cabinet_product, variants):
    active_ids = []
    for item in variants:
        external_id = str(item.get("external_id") or item.get("chrtID") or item.get("techSize") or "").strip()
        if not external_id:
            continue
        ProductVariant.objects.update_or_create(
            cabinet_product=cabinet_product,
            external_id=external_id,
            defaults={
                "size": str(item.get("size") or item.get("techSize") or "")[:100],
                "barcode": str(item.get("barcode") or (item.get("skus") or [""])[0] or "")[:100],
                "metadata": item,
            },
        )
        active_ids.append(external_id)
    if variants:
        cabinet_product.variants.exclude(external_id__in=active_ids).delete()


def _sync_statistics_snapshot(cabinet_product, detail):
    captured_date = detail.get("captured_date")
    if not captured_date:
        return
    captured_at = timezone.make_aware(datetime.combine(captured_date, time.min), timezone.get_current_timezone())
    ProductSnapshot.objects.update_or_create(
        cabinet_product=cabinet_product,
        captured_at=captured_at,
        defaults={
            "orders": detail.get("orders"),
            "revenue": detail.get("revenue"),
            "ad_spend": detail.get("ad_spend"),
            "data_quality": "actual",
            "source_error": "",
            "metrics": detail.get("metrics") or {},
        },
    )
