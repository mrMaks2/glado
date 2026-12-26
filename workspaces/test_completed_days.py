from datetime import timedelta
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from api_tokens.models import UserWBToken
from catalog.models import MarketplaceCabinet
from catalog.services import sync_token_catalog
from statistics_app.models import Statics


class CompletedDaysTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="closed-days", is_staff=True)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.today = timezone.localdate()
        self.url = "/api/frontend/dashboard/"

    def token(self, number, value):
        token = UserWBToken.objects.create(user=self.user, token_name=f"Store {number}",
            wb_api_token=f"synthetic-{number}", articul_numbers=["310001"])
        sync_token_catalog(token)
        Statics.objects.bulk_create([Statics(user=self.user, token=token, article_number_WB="310001",
            date=self.today-timedelta(days=i), total_num_orders=value if i==1 else 0 if i else 9000)
            for i in range(15)])
        return token

    def test_calendar_collision_and_missing_sku_day(self):
        UserWBToken.objects.create(user=self.user, token_name="unused", wb_api_token="unused-fixture")
        b, c = self.token(1,987), self.token(2,456)
        # Cabinet IDs and token IDs have independent sequences.  Manufacture
        # the collision instead of relying on whatever sequence values prior
        # tests happened to consume.
        collision_id = b.pk
        collision_cabinet = MarketplaceCabinet.objects.filter(pk=collision_id).first()
        if collision_cabinet and collision_cabinet.token_id == b.pk:
            collision_cabinet.delete()
            b_cabinet = sync_token_catalog(b)
            collision_cabinet = None
        else:
            b_cabinet = b.cabinet
        if collision_cabinet is None:
            dummy = UserWBToken.objects.create(
                user=self.user, token_name="collision cabinet", wb_api_token="collision-fixture"
            )
            MarketplaceCabinet.objects.create(
                pk=collision_id, token=dummy, workspace=b_cabinet.workspace,
                name="Collision cabinet"
            )
        self.assertEqual(self.client.get(self.url, {"cabinet_id": b.pk}).status_code, 409)
        for token, count in [(b,987),(c,456)]:
            data = self.client.get(self.url, {"token_id":token.pk}).json()
            self.assertEqual(data["kpis"]["orders"]["value"],count)
            self.assertEqual(data["filters"]["end_date"],str(self.today-timedelta(days=1)))
            self.assertEqual(data["coverage"]["current"]["observed"],7)
            self.assertEqual(data["data_quality"],"actual")
        data = self.client.get(self.url).json()
        self.assertEqual(data["kpis"]["orders"]["value"],1443)
        self.assertEqual(len(data["products"]),2)
        Statics.objects.filter(token=b,date=self.today-timedelta(days=3)).delete()
        data = self.client.get(self.url).json()
        self.assertEqual(data["data_quality"],"partial")
        self.assertIsNone(data["kpis"]["orders"]["change"])
        self.assertEqual(self.client.get(self.url, {"token_id":999999}).status_code,403)

