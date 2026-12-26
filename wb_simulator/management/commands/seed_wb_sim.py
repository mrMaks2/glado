import os
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone


class Command(BaseCommand):
    help = "Seed the isolated WB simulator database (never use production settings)."

    def handle(self, *args, **options):
        from django.conf import settings
        if settings.SETTINGS_MODULE != "wb_simulator.settings":
            raise CommandError("Use DJANGO_SETTINGS_MODULE=wb_simulator.settings")
        from accounts.models import Subscription, User, UserProfile
        from api_tokens.models import UserWBToken
        from api_tokens.security import token_fingerprint
        from catalog.models import CabinetProduct, ProductSnapshot
        from catalog.services import sync_token_catalog
        from common.wb_api import WB_TOKEN_CATEGORY_BITS, wb_request
        from price_tools.models import RepricerArticleRule, RepricerRule
        from promotion_tools.models import AutoBidderRule
        from statistics_app.models import Statics
        from unit_economics.models import ProductCost
        from wb_simulator.tokens import issue_token
        from workspaces.models import AutomationPolicy, Membership

        user, _ = User.objects.get_or_create(username="wb-sim", defaults={"email": "wb-sim@example.test"})
        user.set_password("Glado-Simulator-123!")
        user.save()
        UserProfile.objects.update_or_create(user=user, defaults={"email_verified_at": timezone.now(),
            "email_verification_pending": False, "user_agreement": True})
        Subscription.objects.update_or_create(user=user, defaults={"plan": "business", "is_active": True,
            "end_date": timezone.now() + timedelta(days=365)})
        # Unknown plan names are rejected by entitlements: choose the top actual plan.
        from accounts.plans import PLAN_DEFINITIONS
        subscription = user.subscription
        subscription.plan = next(name for name, value in reversed(list(PLAN_DEFINITIONS.items()))
                                 if "repricer" in value["features"] and "autobidder" in value["features"])
        subscription.save()
        scale = os.getenv("WB_SIM_SCALE") == "1"
        for seller in ((9001,) if scale else (9001, 9002)):
            raw_token = issue_token(seller)
            token, _ = UserWBToken.objects.update_or_create(token_hash=token_fingerprint(raw_token),
                defaults={"user": user, "token_name": f"WB Simulator {seller}", "wb_api_token": raw_token,
                          "seller_id": str(seller), "has_jem": True, "token_permissions": list(WB_TOKEN_CATEGORY_BITS),
                          "initial_sync_status": "completed", "articles_synced_at": timezone.now(), "token_type": "test"})
            if scale:
                from wb_simulator.large_store import load_large_store
                cabinet = load_large_store(user, token)
            else:
                payload = wb_request("POST", "https://content-api.wildberries.ru/content/v2/get/cards/list",
                                     raw_token, json={"settings": {"cursor": {"limit": 100}}}, use_cache=False)
                token.articul_numbers = [str(p["nmID"]) for p in payload["cards"]]
                token.save()
                details = [{"external_id": str(p["nmID"]), "title": p["title"], "vendor_code": p["vendorCode"],
                            "brand": p["brand"], "category": p["subjectName"],
                            "variants": [{"external_id": str(s["chrtID"]), "size": s["techSize"], "barcode": s["skus"][0]}
                                         for s in p["sizes"]]} for p in payload["cards"]]
                cabinet = sync_token_catalog(token, product_details=details)
                for article in token.articul_numbers:
                    ProductCost.objects.update_or_create(user=user, token=token, article_number=article,
                        effective_from=timezone.localdate() - timedelta(days=90),
                        defaults={"cost_price": 200, "packaging_cost": 10, "tax_rate": 6,
                                  "wb_commission_rate": 20, "logistics_cost": 20})
                    cp = CabinetProduct.objects.get(cabinet=cabinet, product__external_id=article)
                    p = next(p for p in payload["cards"] if str(p["nmID"]) == article)
                    ProductSnapshot.objects.create(cabinet_product=cp, captured_at=timezone.now(), stock=p["stock"],
                        price=p["price"], sale_price=p["price"] * (1 - p["discount"] / 100), data_quality="actual")
                    values = {"product_name": p["title"], "article_number_seller": p["vendorCode"],
                              "total_num_orders": 4, "total_sum_orders": 3600, "buyouts_num": 4,
                              "buyouts_sum": "3422.00", "total_views": 1000, "total_clicks": 40,
                              "adv_expenses": 400, "views_PK": 1000, "clicks_PK": 40,
                              "orders_num_PK": 4, "orders_sum_PK": 3600, "openCardCount": 100, "addToCartCount": 20}
                    Statics.objects.bulk_create([Statics(user=user, token=token, article_number_WB=article,
                        date=timezone.localdate() - timedelta(days=offset), **values) for offset in range(1, 31)],
                        update_conflicts=True, unique_fields=["user", "token", "date", "article_number_WB"],
                        update_fields=list(values))
            if scale and RepricerRule.objects.filter(token=token).exists():
                continue
            rule, _ = RepricerRule.objects.update_or_create(user=user, token=token, name="Репрайсер WB", defaults={"is_enabled": True})
            RepricerArticleRule.objects.update_or_create(rule=rule, article_id=token.articul_numbers[0],
                defaults={"is_enabled": True, "strategy": "raise_to_max", "min_price": 700 if scale else 850, "max_price": 1100,
                          "price_step": 50, "max_change_percent": 10, "minimum_profit": 10})
            AutoBidderRule.objects.update_or_create(user=user, token=token, name="Автобиддер WB",
                defaults={"is_enabled": True, "campaign_ids": [str(seller + 1000)], "article_ids": [token.articul_numbers[0]],
                          "strategy": "target_cpo", "target_cpo": 50, "min_bid": 100, "max_bid": 500,
                          "bid_step": 10, "daily_budget": 10000, "min_views": 1, "min_clicks": 1,
                          "use_wb_recommendations": True})
            for kind in ("repricer", "autobidder", "auto_reply"):
                AutomationPolicy.objects.update_or_create(workspace=cabinet.workspace, cabinet=cabinet,
                    automation_type=kind, defaults={"kill_switch": False, "dry_run_by_default": False,
                        "daily_budget": 100000, "max_step_percent": 20, "max_daily_change_percent": 50})
        viewer, _ = User.objects.get_or_create(username="wb-sim-viewer", defaults={"email": "viewer@example.test"})
        viewer.set_password("Glado-Simulator-123!")
        viewer.save()
        UserProfile.objects.update_or_create(user=viewer, defaults={"email_verified_at": timezone.now(), "email_verification_pending": False})
        Membership.objects.update_or_create(workspace=cabinet.workspace, user=viewer,
                                            defaults={"role": "viewer", "is_active": True})
        self.stdout.write(self.style.SUCCESS("Prepared WB simulator. Login: wb-sim / Glado-Simulator-123!"))
