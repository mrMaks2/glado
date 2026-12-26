from datetime import timedelta
from decimal import Decimal
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog
from .models import Statics
from .views import invalidate_user_stats_cache, prepare_statistics_data


class CoreModulesMethodologyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user=User.objects.create_user(username='core-methodology',is_staff=True)
        self.token=UserWBToken.objects.create(user=self.user,wb_api_token='demo-wb-token-core',articul_numbers=['123456'])
        sync_token_catalog(self.token)
        self.today=timezone.localdate()-timedelta(days=1)
        self.client=APIClient(); self.client.force_authenticate(self.user)

    def row(self,**changes):
        values=dict(user=self.user,token=self.token,article_number_WB='123456',date=self.today,
            total_num_orders=2,total_sum_orders=1000,total_clicks=10,total_basket=4,
            views_PK=100,clicks_PK=10,basket_PK=4,orders_num_PK=2,orders_sum_PK=400,
            adv_expenses=50,buyouts_num=1,buyouts_sum=Decimal('199.99'),
            views_AYK=100,clicks_AYK=10,basket_AYK=4,orders_AYK=2,cost_AYK=50)
        values.update(changes)
        return Statics.objects.create(**values)

    def report(self,start=None):
        return prepare_statistics_data(Statics.objects.filter(token=self.token),start or self.today,self.today)

    def test_placement_never_borrows_total_revenue_daily_or_aggregate(self):
        self.row()
        result=self.report()
        for value in (result['daily_stats'][str(self.today)]['123456']['search'],
                      result['totals']['search'],result['articles_data']['123456']['totals']['search']):
            self.assertIsNone(value['ad_orders_sum'])
            self.assertIsNone(value['drr_ad_orders'])
        self.assertEqual(result['totals']['all']['ad_orders_sum'],400)

    def test_aggregate_rates_use_summed_counts_not_average_of_daily_percentages(self):
        self.row()
        self.row(date=self.today-timedelta(days=1),views_PK=900,clicks_PK=9)
        result=self.report(self.today-timedelta(days=1))
        self.assertEqual(result['totals']['all']['ad_ctr'],1.9)  # 19 / 1000 * 100
        self.assertEqual(result['articles_data']['123456']['totals']['all']['ad_ctr'],1.9)

    def test_unknown_counts_and_zero_denominators_stay_unknown(self):
        self.row(orders_num_PK=0,orders_sum_PK=0,clicks_PK=0,total_num_orders=None)
        result=self.report()
        self.assertIsNone(result['totals']['all']['orders_count'])
        self.assertIsNone(result['totals']['all']['cpo'])
        self.assertIsNone(result['totals']['all']['cpc'])
        self.assertIsNone(result['totals']['all']['drr_ad_orders'])

    def test_missing_dates_and_quality_survive_cache_hit(self):
        self.row(comments='preserved comment')
        first=self.report(self.today-timedelta(days=1))
        second=self.report(self.today-timedelta(days=1))
        self.assertFalse(first['data_quality']['period_complete'])
        self.assertEqual(second['data_quality'],first['data_quality'])
        self.assertEqual(second['dates'],[str(self.today-timedelta(days=1)),str(self.today)])
        self.assertNotIn(str(self.today-timedelta(days=1)),second['articles_data']['123456'])
        self.assertEqual(second['articles_data']['123456'][str(self.today)]['all']['comments'],'preserved comment')
        self.assertIn('search',second['articles_data']['123456'][str(self.today)])
        self.assertIn('rack',second['articles_data']['123456'][str(self.today)])

    def second_cabinet(self):
        other=UserWBToken.objects.create(user=self.user,token_name='second',wb_api_token='demo-wb-token-other',articul_numbers=['123456'])
        sync_token_catalog(other)
        self.row(token=other,total_num_orders=7)
        return other

    def test_funnel_respects_cabinet_even_when_article_is_specified(self):
        self.row(); self.second_cabinet()
        payload={'article':'123456','token':self.token.pk,'date_start':str(self.today),'date_end':str(self.today)}
        response=self.client.post('/api/frontend/statistics/',payload,format='json')
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json()['result']['stats_data']['totals']['all']['orders_count'],2)

    def test_funnel_all_cabinets_includes_only_accessible_articles(self):
        self.row()
        other = self.second_cabinet()
        Statics.objects.filter(token=other).update(article_number_WB="987654")
        other.articul_numbers = ["987654"]
        other.save(update_fields=["articul_numbers"])
        from catalog.services import sync_token_catalog
        sync_token_catalog(other)
        outsider = User.objects.create_user(username="other-seller")
        private = UserWBToken.objects.create(user=outsider, wb_api_token="demo-wb-token-private")
        self.row(user=outsider, token=private, article_number_WB="789", total_num_orders=90)
        day = str(self.today)
        payload = dict(scope="all", date_start=day, date_end=day, date_start_2=day)
        response = self.client.post("/api/frontend/statistics/", payload, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()["result"]
        self.assertEqual(result["articles_count"], 2)
        for key in ("stats_data", "stats_data_2"):
            self.assertEqual(result[key]["totals"]["all"]["orders_count"], 9)

    def test_funnel_all_cabinets_refuses_ambiguous_comparison(self):
        self.row()
        other = self.second_cabinet()
        yesterday = self.today - timedelta(days=1)
        Statics.objects.filter(token=other).update(date=yesterday)
        payload = dict(scope="all", date_start=str(self.today), date_end=str(self.today), date_start_2=str(yesterday))
        response = self.client.post("/api/frontend/statistics/", payload, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "cabinet_required")

    def test_ambiguous_sku_is_explicit_in_both_core_modules(self):
        self.row(); self.second_cabinet()
        for path in ('statistics','rabochka'):
            response=self.client.post('/api/frontend/'+path+'/',{
                'article':'123456','date_start':str(self.today),'date_end':str(self.today)},format='json')
            self.assertEqual(response.status_code,409,response.content)
            self.assertEqual(response.json()['code'],'cabinet_required')

    def test_worksheet_and_comment_keep_cabinet_identity(self):
        row=self.row(); other=self.second_cabinet()
        payload={'article':'123456','token':self.token.pk,'date_start':str(self.today),'date_end':str(self.today)}
        response=self.client.post('/api/frontend/rabochka/',payload,format='json')
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json()['result']['article_tokens']['123456'],self.token.pk)
        comment=self.client.post('/api/frontend/rabochka/comment/',{
            'article_number':'123456','token':self.token.pk,'comment_date':str(self.today),'comment_text':'only first cabinet'},format='json')
        self.assertEqual(comment.status_code,200,comment.content)
        row.refresh_from_db(); self.assertEqual(row.comments,'only first cabinet')
        self.assertFalse(Statics.objects.get(token=other).comments)

    def test_comment_write_and_delete_invalidate_cached_worksheet(self):
        self.row()
        self.assertEqual(self.report()['articles_data']['123456'][str(self.today)]['all']['comments'],'')
        payload={'article_number':'123456','token':self.token.pk,'comment_date':str(self.today),
                 'comment_text':'fresh after cache hit'}
        response=self.client.post('/api/frontend/rabochka/comment/',payload,format='json')
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(self.report()['articles_data']['123456'][str(self.today)]['all']['comments'],'fresh after cache hit')
        # Evicting a generation must not resurrect the initial stale cache key.
        cache.delete(f'stats_generation_u{self.user.pk}')
        self.assertEqual(self.report()['articles_data']['123456'][str(self.today)]['all']['comments'],'fresh after cache hit')
        response=self.client.delete('/api/frontend/rabochka/comment/',payload,format='json')
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(self.report()['articles_data']['123456'][str(self.today)]['all']['comments'],'')

    def test_aggregate_cache_invalidation_tracks_all_row_owners(self):
        self.row()
        other_user=User.objects.create_user(username='other-data-owner')
        other_token=UserWBToken.objects.create(user=other_user,wb_api_token='demo-wb-token-other-owner')
        row=Statics.objects.create(user=other_user,token=other_token,article_number_WB='999999',date=self.today)
        def combined():
            return prepare_statistics_data(Statics.objects.filter(date=self.today),self.today,self.today)
        combined()
        row.comments='second owner changed'; row.save(update_fields=['comments'])
        invalidate_user_stats_cache(other_user.pk)
        self.assertEqual(combined()['articles_data']['999999'][str(self.today)]['all']['comments'],'second owner changed')
