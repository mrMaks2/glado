from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import Subscription, TrafficSource, User, UserProfile
from api_tokens.models import UserWBToken
from feedback_tools.models import AutoReplyRule
from finance_tools.services import aggregate_demo_finance_rows_from_stats, save_finance_snapshot
from leftovers.models import UserResidual
from payments.models import Payment
from statistics_app.models import Statics
from statistics_app.views import invalidate_user_stats_cache
from unit_economics.models import ProductCost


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
                "is_staff": True,
                "is_superuser": True,
            },
        )
        user.email = "demo@glado.local"
        user.first_name = "Demo"
        user.last_name = "Seller"
        user.is_staff = True
        user.is_superuser = True
        user.set_password("demo12345")
        user.save()

        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.subscription_plan = "advanced"
        profile.subscription_end = now + timedelta(days=30)
        profile.user_agreement = True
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

        snapshot_from = today - timedelta(days=demo_days - 1)
        snapshot_to = today
        finance_rows = aggregate_demo_finance_rows_from_stats(user, token, snapshot_from, snapshot_to)
        saved_finance_rows = save_finance_snapshot(user, token, finance_rows)

        Payment.objects.update_or_create(
            user=user,
            tbank_order_id="demo-order-advanced",
            defaults={
                "amount": Decimal("1490.00"),
                "subscription_plan": "advanced",
                "status": "succeeded",
                "tbank_payment_id": "demo-payment-001",
                "payment_url": "https://example.com/demo-payment",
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
            traffic = TrafficSource.objects.create(
                user=user if index % 3 != 0 else None,
                visitor_id=f"demo-visitor-{index:02d}",
                session_key=f"demo-session-{index:02d}",
                utm_source=source,
                utm_medium=medium,
                utm_campaign=campaign,
                landing_page="http://localhost:5173/",
                ip_address="127.0.0.1",
                user_agent="GlaDO local seed",
                converted=index % 2 == 0,
                converted_at=visit_time + timedelta(minutes=18) if index % 2 == 0 else None,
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
        self.stdout.write(f"Finance rows saved: {saved_finance_rows}")
