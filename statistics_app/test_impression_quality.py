from datetime import date
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.core.cache import cache
from api_tokens.models import UserWBToken
from .models import Statics
from .views import prepare_statistics_data


class ImpressionQualityTests(TestCase):
    def test_old_synthetic_impressions_do_not_generate_organic_or_ctr(self):
        cache.clear()
        user = get_user_model().objects.create_user(username="impression-quality")
        token = UserWBToken.objects.create(user=user, wb_api_token="demo-wb-token-quality")
        day = date(2026, 12, 1)
        Statics.objects.create(user=user, token=token, date=day, article_number_WB="101",
            total_views=0, total_clicks=100, views_PK=500, clicks_PK=20)
        result = prepare_statistics_data(Statics.objects.filter(token=token), day, day)
        for metrics in (result['daily_stats']['2026-12-01']['101']['all'],
                        result['totals']['all'], result['articles_data']['101']['totals']['all']):
            self.assertIsNone(metrics['views'])
            self.assertIsNone(metrics['ctr'])
            self.assertIsNone(metrics['organic_orders_count'])
        self.assertEqual(result['totals']['all']['ad_views'], 500)
