from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import Subscription, TrafficSource, User, UserProfile
from ab_tests.models import ABTest, ABTestVariant
from api_tokens.models import UserWBToken
from catalog.models import ProductSnapshot
from catalog.services import sync_token_catalog
from feedback_tools.models import AutoReplyRule
from leftovers.models import UserResidual
from payments.models import Payment
from price_tools.models import RepricerArticleRule, RepricerRule
from promotion_tools.models import AutoBidderRule
from statistics_app.models import Statics
from statistics_app.views import invalidate_user_stats_cache
from unit_economics.models import ProductCost
from workspaces.models import AuditEvent, AutomationPolicy, AutomationRun, Notification
from workspaces.services import get_or_create_personal_workspace


class Command(BaseCommand):
    help = "Create a minimal local demo dataset for the React frontend."

    def handle(self, *args, **options):
        now = timezone.now()
        today = timezone.localdate()

        user, created = User.objects.get_or_create(
            username="demo",
            defaults={
                "email": "demo@glado.local",
                "first_name": "Demo",
                "last_name": "Seller",
                "is_staff": False,
                "is_superuser": False,
            },
        )
        user.email = "demo@glado.local"
        user.first_name = "Demo"
        user.last_name = "Seller"
        # The demo must exercise real plan entitlements instead of admin bypasses.
        user.is_staff = False
        user.is_superuser = False
        user.set_password("demo12345")
        user.save()

        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.subscription_plan = "advanced"
        profile.subscription_end = now + timedelta(days=30)
        profile.user_agreement = True
        profile.agreement_version = "2026-07-18"
        profile.agreement_accepted_at = now
        profile.agreement_ip = "127.0.0.1"
        profile.agreement_user_agent = "GlaDO local demo seed"
        profile.is_active = True
        profile.save()

        Subscription.objects.update_or_create(
            user=user,
            defaults={
                "plan": "advanced",
                "end_date": now + timedelta(days=30),
                "is_active": True,
            },
        )

        UserResidual.objects.update_or_create(
            user=user,
            defaults={"min_residual": 48},
        )

        token, _ = UserWBToken.objects.update_or_create(
            user=user,
            token_name="Demo WB cabinet",
            defaults={
                "wb_api_token": "demo-wb-token-for-local-development",
                "articul_numbers": ["1001001", "1001002"],
                "is_active": True,
                "deleted_at": None,
                "has_jem": True,
                "initial_sync_status": "completed",
                "articles_synced_at": now,
                "token_permissions": ["Контент", "Аналитика", "Цены и скидки", "Статистика", "Продвижение", "Отзывы и вопросы"],
                "token_read_only": False,
                "token_type": "basic",
                "token_expires_at": now + timedelta(days=180),
            },
        )

        articles = [
            {
                "wb": "1001001",
                "seller": "GLD-BASIL-01",
                "name": "Набор кухонных контейнеров Basil",
                "image": "https://images.unsplash.com/photo-1556911220-bff31c812dba?auto=format&fit=crop&w=640&q=80",
                "multiplier": 1.0,
            },
            {
                "wb": "1001002",
                "seller": "GLD-LEMON-02",
                "name": "Органайзер для ванной Lemon",
                "image": "https://images.unsplash.com/photo-1584622650111-993a426fbf0a?auto=format&fit=crop&w=640&q=80",
                "multiplier": 0.82,
            },
        ]

        cabinet = sync_token_catalog(
            token,
            [item["wb"] for item in articles],
            product_details=[
                {
                    "external_id": item["wb"],
                    "vendor_code": item["seller"],
                    "title": item["name"],
                    "brand": "GlaDO Home",
                    "category": "Товары для дома",
                }
                for item in articles
            ],
        )
        workspace = get_or_create_personal_workspace(user)

        created_stats = 0
        demo_days = 14
        for day_index in range(demo_days):
            stat_date = today - timedelta(days=demo_days - 1 - day_index)
            for article_index, article in enumerate(articles):
                factor = article["multiplier"]
                views = int((14200 + day_index * 740 + article_index * 1180) * factor)
                clicks = int(views * (0.055 + day_index * 0.0015))
                baskets = int(clicks * (0.14 + article_index * 0.012))
                orders = max(4, int(baskets * (0.34 + day_index * 0.004)))
                revenue = orders * (1980 + article_index * 420)
                adv_cost = int(revenue * (0.15 + article_index * 0.018))
                pk_views = int(views * 0.38)
                pk_clicks = int(clicks * 0.42)
                pk_baskets = int(baskets * 0.44)
                pk_orders = int(orders * 0.46)
                organic_orders = orders - pk_orders

                _, stat_created = Statics.objects.update_or_create(
                    user=user,
                    token=token,
                    date=stat_date,
                    article_number_WB=article["wb"],
                    defaults={
                        "token_name": token.token_name,
                        "img_url": article["image"],
                        "article_number_seller": article["seller"],
                        "product_name": article["name"],
                        "total_num_orders": orders,
                        "total_sum_orders": revenue,
                        "total_views": views,
                        "total_clicks": clicks,
                        "total_basket": baskets,
                        "adv_expenses": adv_cost,
                        "views_PK": pk_views,
                        "clicks_PK": pk_clicks,
                        "basket_PK": pk_baskets,
                        "orders_num_PK": pk_orders,
                        "orders_sum_PK": pk_orders * (1980 + article_index * 420),
                        "avg_spp": round(17.4 + day_index * 0.18 + article_index * 0.4, 2),
                        "views_AYK": int(pk_views * 0.56),
                        "clicks_AYK": int(pk_clicks * 0.58),
                        "basket_AYK": int(pk_baskets * 0.6),
                        "orders_AYK": int(pk_orders * 0.62),
                        "cost_AYK": int(adv_cost * 0.54),
                        "views_APK": int(pk_views * 0.44),
                        "clicks_APK": int(pk_clicks * 0.42),
                        "basket_APK": int(pk_baskets * 0.4),
                        "orders_APK": pk_orders - int(pk_orders * 0.62),
                        "cost_APK": adv_cost - int(adv_cost * 0.54),
                        "buyouts_num": max(2, int(orders * 0.72)),
                        "buyouts_sum": int(revenue * 0.72),
                        "openCardCount": int(views * 0.18),
                        "addToCartCount": baskets + organic_orders,
                        "comments": "Проверить ставку и остаток" if day_index in (4, 9) and article_index == 0 else "",
                    },
                )
                created_stats += int(stat_created)

        Payment.objects.update_or_create(
            user=user,
            tbank_order_id="demo-order-advanced",
            defaults={
                "amount": Decimal("1490.00"),
                "subscription_plan": "advanced",
                "status": "succeeded",
                "tbank_payment_id": "demo-payment-001",
                "payment_url": "https://example.com/demo-payment",
                "action": "purchase",
                "period_start": now - timedelta(days=2),
                "period_end": now + timedelta(days=28),
            },
        )

        ProductCost.objects.update_or_create(
            user=user,
            article_number="1001001",
            defaults={
                "cost_price": Decimal("620.00"),
                "packaging_cost": Decimal("45.00"),
                "other_cost": Decimal("30.00"),
                "tax_rate": Decimal("6.00"),
                "wb_commission_rate": Decimal("18.50"),
                "logistics_cost": Decimal("95.00"),
                "storage_cost": Decimal("14.00"),
                "penalty_cost": Decimal("3.00"),
                "paid_acceptance_cost": Decimal("7.00"),
            },
        )
        ProductCost.objects.update_or_create(
            user=user,
            article_number="1001002",
            defaults={
                "cost_price": Decimal("790.00"),
                "packaging_cost": Decimal("55.00"),
                "other_cost": Decimal("40.00"),
                "tax_rate": Decimal("6.00"),
                "wb_commission_rate": Decimal("19.00"),
                "logistics_cost": Decimal("110.00"),
                "storage_cost": Decimal("16.00"),
                "penalty_cost": Decimal("4.00"),
                "paid_acceptance_cost": Decimal("9.00"),
            },
        )

        AutoReplyRule.objects.update_or_create(
            user=user,
            token=token,
            defaults={
                "name": "Демо-правило для 5 звезд",
                "is_enabled": False,
                "ratings": [5],
                "daily_limit": 12,
                "only_unanswered": True,
                "common_pool": [
                    "Здравствуйте! Спасибо за отзыв и высокую оценку. Очень рады, что товар вам понравился!",
                    "Добрый день! Благодарим за доверие и теплый отзыв. Пользуйтесь с удовольствием!",
                ],
                "article_pools": {
                    "1001001": [
                        "Спасибо за отзыв! Для кухни этот набор особенно удобен, пусть служит долго.",
                        "Благодарим за высокую оценку набора контейнеров. Нам очень приятно!",
                    ],
                    "1001002": [
                        "Спасибо за отзыв! Рады, что органайзер помог сделать пространство удобнее.",
                    ],
                },
            },
        )

        # Normalized product history powers the SKU page and stock alerts.
        ProductSnapshot.objects.filter(cabinet_product__cabinet=cabinet).delete()
        for product_index, cabinet_product in enumerate(
            cabinet.cabinet_products.select_related("product").order_by("product__external_id")
        ):
            for day_index in range(14):
                ProductSnapshot.objects.create(
                    cabinet_product=cabinet_product,
                    captured_at=now - timedelta(days=13 - day_index),
                    price=Decimal("2490.00") + product_index * Decimal("350.00"),
                    sale_price=Decimal("1980.00") + product_index * Decimal("420.00"),
                    stock=max(3, 36 - day_index * 2 - product_index * 7),
                    orders=12 + day_index + product_index * 2,
                    revenue=(Decimal("1980.00") + product_index * Decimal("420.00")) * (12 + day_index),
                    ad_spend=Decimal("3200.00") + day_index * Decimal("145.00"),
                    data_quality="actual",
                    metrics={"ctr": round(5.4 + day_index * 0.08, 2), "cr": round(10.8 + day_index * 0.12, 2)},
                )

        repricer, _ = RepricerRule.objects.update_or_create(
            user=user,
            token=token,
            name="Репрайсер WB",
            defaults={"is_enabled": False, "last_run_at": now - timedelta(hours=2)},
        )
        RepricerRule.objects.filter(user=user, token=token, name="Безопасный коридор цен").delete()
        RepricerArticleRule.objects.update_or_create(
            rule=repricer,
            article_id="1001001",
            defaults={
                "strategy": "corridor",
                "min_price": Decimal("1750.00"),
                "max_price": Decimal("2290.00"),
                "price_step": Decimal("40.00"),
                "max_change_percent": Decimal("5.00"),
                "is_enabled": True,
            },
        )
        RepricerArticleRule.objects.update_or_create(
            rule=repricer,
            article_id="1001002",
            defaults={
                "strategy": "target_margin",
                "min_price": Decimal("2100.00"),
                "max_price": Decimal("2950.00"),
                "target_margin": Decimal("28.00"),
                "price_step": Decimal("50.00"),
                "max_change_percent": Decimal("5.00"),
                "is_enabled": True,
            },
        )
        AutoBidderRule.objects.update_or_create(
            user=user,
            token=token,
            name="Автобиддер WB",
            defaults={
                "is_enabled": False,
                "strategy": "target_cpo",
                "campaign_ids": ["501", "502"],
                "article_ids": ["1001001", "1001002"],
                "target_cpo": Decimal("350.00"),
                "placement": "search",
                "min_bid": Decimal("150.00"),
                "max_bid": Decimal("900.00"),
                "bid_step": Decimal("50.00"),
                "daily_budget": Decimal("12000.00"),
                "budget_stop_percent": Decimal("95.00"),
                "auto_resume_after_budget": True,
                "last_run_at": now - timedelta(hours=1),
            },
        )
        AutoBidderRule.objects.filter(user=user, token=token, name="ДРР не выше 15%").delete()

        ab_test, _ = ABTest.objects.update_or_create(
            user=user,
            token=token,
            name="Первое фото — светлый фон",
            defaults={
                "nm_id": "1001001",
                "status": ABTest.STATUS_COMPLETED,
                "started_at": now - timedelta(days=10),
                "completed_at": now - timedelta(days=3),
                "last_success_at": now - timedelta(days=3),
                "final_action": "winner",
                "final_summary": {"winner": "Светлый фон", "cr_growth_percent": 12.4, "confidence": "medium"},
            },
        )
        ABTestVariant.objects.update_or_create(
            test=ab_test,
            position=0,
            defaults={
                "name": "Исходное фото",
                "source_url": articles[0]["image"],
                "status": "active",
                "total_views": 18400,
                "total_clicks": 1045,
                "total_orders": 92,
            },
        )
        ABTestVariant.objects.update_or_create(
            test=ab_test,
            position=1,
            defaults={
                "name": "Светлый фон",
                "source_url": articles[0]["image"],
                "status": "winner",
                "total_views": 18120,
                "total_clicks": 1198,
                "total_orders": 108,
            },
        )

        policies = {}
        for automation_type, values in {
            "repricer": {"min_value": 1750, "max_value": 2950, "daily_budget": 0},
            "autobidder": {"min_value": 150, "max_value": 900, "daily_budget": 12000},
            "auto_reply": {"min_value": None, "max_value": None, "daily_budget": 0},
        }.items():
            policy, _ = AutomationPolicy.objects.update_or_create(
                workspace=workspace,
                cabinet=cabinet,
                automation_type=automation_type,
                defaults={
                    "kill_switch": True,
                    "dry_run_by_default": True,
                    "min_value": values["min_value"],
                    "max_value": values["max_value"],
                    "daily_budget": values["daily_budget"],
                    "max_step_percent": 5,
                    "max_daily_change_percent": 12,
                    "confirmation_threshold_percent": 8,
                    "schedule": {"enabled": True, "start": "08:00", "end": "22:00"},
                    "notification_channels": ["in_app", "email"],
                    "updated_by": user,
                },
            )
            policies[automation_type] = policy

        AutomationRun.objects.filter(policy__workspace=workspace).delete()
        AutomationRun.objects.create(
            policy=policies["repricer"],
            actor=user,
            entity_id="1001001",
            before={"price": 1980},
            after={"price": 2020},
            reason="Демо-предпросмотр: цена ниже середины безопасного коридора",
            status="preview",
            can_rollback=False,
        )
        AutomationRun.objects.create(
            policy=policies["repricer"],
            actor=user,
            entity_id="1001002",
            before={"price": 2400, "base_price": 2927, "discount": 18},
            after={"price": 2450, "base_price": 2988, "discount": 18},
            reason="Демо-применение для проверки безопасного отката",
            status="applied",
            can_rollback=True,
        )

        Notification.objects.filter(workspace=workspace, metadata__seed="demo").delete()
        Notification.objects.create(
            workspace=workspace,
            user=user,
            kind="low_stock",
            title="SKU 1001002 заканчивается",
            message="Текущего остатка хватит примерно на 4 дня при сохранении темпа продаж.",
            severity="critical",
            action_url="/products/1001002",
            channels=["in_app", "email"],
            metadata={"seed": "demo", "article_id": "1001002"},
        )
        Notification.objects.create(
            workspace=workspace,
            user=user,
            kind="automation_review",
            title="Репрайсер ожидает разрешения",
            message="Предпросмотр готов; глобальный стоп оставлен включённым для безопасности.",
            severity="warning",
            action_url="/workspace",
            channels=["in_app"],
            metadata={"seed": "demo", "article_id": "1001001"},
        )

        AuditEvent.objects.filter(workspace=workspace, reason__startswith="[demo]").delete()
        for offset, action, entity_type, entity_id, reason, before, after in [
            (9, "product_photo_changed", "product", "1001001", "[demo] Запущен вариант со светлым фоном", {"variant": "original"}, {"variant": "light"}),
            (5, "repricer_preview", "repricer", "1001001", "[demo] Проверен безопасный коридор", {"price": 1980}, {"price": 2020}),
            (2, "stock_alert_created", "product", "1001002", "[demo] Остаток ниже безопасного уровня", {"stock": 11}, {"stock": 7}),
        ]:
            event = AuditEvent.objects.create(
                workspace=workspace,
                actor=user,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                reason=reason,
                before=before,
                after=after,
                request_id=f"demo-{action}",
                ip_address="127.0.0.1",
            )
            AuditEvent.objects.filter(pk=event.pk).update(created_at=now - timedelta(days=offset))

        TrafficSource.objects.filter(session_key__startswith="demo-session-").delete()
        sources = [
            ("direct", "none", "brand"),
            ("yandex", "cpc", "search_basil"),
            ("telegram", "social", "seller_chat"),
            ("vk", "social", "retarget"),
            ("email", "newsletter", "june_digest"),
        ]
        for index in range(18):
            source, medium, campaign = sources[index % len(sources)]
            visit_time = now - timedelta(hours=index * 3)
            traffic_defaults = {
                "visitor_id": f"demo-visitor-{index:02d}",
                "utm_source": source,
                "utm_medium": medium,
                "utm_campaign": campaign,
                "landing_page": "http://localhost:5173/",
                "ip_address": "127.0.0.1",
                "user_agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/126.0.0.0 Safari/537.36"
                ),
                "is_human": True,
                "converted": index % 2 == 0,
                "converted_at": visit_time + timedelta(minutes=18) if index % 2 == 0 else None,
            }
            if index == 1:
                # A login can attribute an existing anonymous visit to the
                # demo user. Reuse that unique acquisition row on every seed.
                traffic_defaults["session_key"] = f"demo-session-{index:02d}"
                traffic, _ = TrafficSource.objects.update_or_create(
                    user=user,
                    defaults=traffic_defaults,
                )
            else:
                traffic_defaults["user"] = None
                traffic, _ = TrafficSource.objects.update_or_create(
                    session_key=f"demo-session-{index:02d}",
                    defaults=traffic_defaults,
                )
            TrafficSource.objects.filter(pk=traffic.pk).update(
                first_visit=visit_time,
                last_activity=visit_time + timedelta(minutes=24),
            )

        invalidate_user_stats_cache(user.id)

        self.stdout.write(self.style.SUCCESS("Local demo data is ready."))
        self.stdout.write("Login: demo")
        self.stdout.write("Password: demo12345")
        self.stdout.write(f"Stats rows newly created: {created_stats}")
