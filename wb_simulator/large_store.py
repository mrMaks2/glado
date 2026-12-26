"""Bulk load a dedicated local SQLite store. Never run this in the regular profile."""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.utils import timezone

from .scale import COUNT, DAYS, daily


def load_large_store(user, token):
    from api_tokens.models import UserWBToken
    from catalog.models import CabinetProduct, ProductSnapshot
    from catalog.services import sync_token_catalog
    from common.wb_api import wb_request
    from statistics_app.models import Statics
    from unit_economics.models import ProductCost

    if settings.SETTINGS_MODULE != "wb_simulator.settings" or connection.vendor != "sqlite":
        raise CommandError("The large store requires the isolated SQLite simulator.")
    if UserWBToken.objects.exclude(pk=token.pk).exists():
        raise CommandError("A separate database is required.")
    today = timezone.localdate()
    existing = Statics.objects.filter(token=token)
    if existing.filter(date=today - timedelta(days=1)).count() == COUNT and existing.count() == COUNT * DAYS:
        return token.cabinet
    products = []
    cursor = {"limit": 100}
    for _ in range(COUNT // 100):
        page = wb_request("POST", "https://content-api.wildberries.ru/content/v2/get/cards/list",
                          token.wb_api_token, json={"settings": {"cursor": cursor}}, use_cache=False)
        products.extend(page["cards"])
        cursor = {"limit": 100, "updatedAt": page["cursor"]["updatedAt"], "nmID": page["cursor"]["nmID"]}
    if len(set(p["nmID"] for p in products)) != COUNT or not all("base_price" in p for p in products):
        raise CommandError("Unexpected simulator inventory.")
    from catalog.wb_catalog import _card_details

    with transaction.atomic():
        token.articul_numbers = [str(p["nmID"]) for p in products]
        token.save(update_fields=["articul_numbers"])
        cabinet = sync_token_catalog(token, product_details=[_card_details(p, p["nmID"]) for p in products])
        cp = {p.product.external_id: p.pk for p in CabinetProduct.objects.filter(
            cabinet=cabinet, is_active=True).select_related("product")}
        if len(cp) != COUNT:
            raise CommandError("The premium tariff must allow 1500 products per token.")
        start = today - timedelta(days=DAYS)
        captured = timezone.now()
        if not ProductCost.objects.filter(token=token).exists():
            ProductCost.objects.bulk_create([
                ProductCost(user=user, token=token, article_number=str(p["nmID"]), effective_from=start,
                            cost_price=p["base_price"] * (0.90 if i % 6 == 1 else 0.30),
                            packaging_cost=25, tax_rate=6, wb_commission_rate=20, logistics_cost=60)
                for i, p in enumerate(products)
            ], batch_size=100)
        ProductSnapshot.objects.bulk_create([
            ProductSnapshot(cabinet_product_id=cp[str(p["nmID"])], captured_at=captured, stock=p["stock"],
                            price=p["price"], sale_price=p["price"] * (100 - p["discount"]) // 100,
                            data_quality="actual") for p in products
        ], batch_size=100)
        existing.filter(date__lt=start).delete()
        # The dataset has 547500 rows. Bind numeric values directly rather than
        # materializing half a million Django objects and query strings in memory.
        columns = ("user_id", "token_id", "token_name", "date", "article_number_WB", "article_number_seller",
                   "product_name", "total_num_orders", "total_sum_orders", "total_clicks", "total_basket",
                   "adv_expenses", "ad_spend_source", "views_PK", "clicks_PK", "basket_PK", "orders_num_PK",
                   "orders_sum_PK", "avg_spp", "buyouts_num", "buyouts_sum", "buyouts_missing_price_count",
                   "openCardCount", "addToCartCount")
        sql = ("INSERT INTO " + connection.ops.quote_name(Statics._meta.db_table) +
               " (" + ",".join(columns) + ") VALUES (" + ",".join(["?"] * len(columns)) + ")" +
               " ON CONFLICT (user_id,token_id,date,article_number_WB) DO NOTHING")
        present = set(existing.values_list("date", flat=True).distinct().order_by())
        for offset in range(DAYS):
            day = start + timedelta(days=offset)
            if day in present:
                continue
            rows = []
            for p in products:
                f = daily(p, day)
                rows.append((user.pk, token.pk, token.token_name, day.isoformat(), str(p["nmID"]), p["vendorCode"],
                             p["title"], f.orders, f.orders * f.final, f.opens, f.carts, f.spend, "wb_campaign_sku",
                             f.views, f.clicks, f.ad_carts, f.ad_orders, f.ad_orders * f.final, 0,
                             f.sold, f.sold * f.final, 0, f.opens, f.carts))
            connection.connection.executemany(sql, rows)
            if offset % 60 == 0:
                print(f"Generated {offset + 1} of {DAYS} days", flush=True)
        if existing.count() != COUNT * DAYS:
            raise CommandError("Daily SKU history incomplete")
    return cabinet
