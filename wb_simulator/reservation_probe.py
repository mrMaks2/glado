"""One abandoned reservation recovered by a separate real worker, twice."""
import json
import os
import uuid
os.environ['DJANGO_SETTINGS_MODULE']='wb_simulator.settings'
import django
django.setup()
from datetime import timedelta
from django.conf import settings
from django.test import override_settings
from django.utils import timezone
from django.contrib.auth import get_user_model
from accounts.usage import reserve_parser_run
from accounts.models import ResourceReservation,ExternalBudget
from api_tokens.models import UserWBToken
from glado_project.celery import app
assert settings.DATABASES['default']['NAME']=='glado_sim' and not app.conf.task_always_eager
actor=get_user_model().objects.get(username='wb-sim')
with override_settings(PARSER_BILLING_CAP_VERIFIED=True,EXTERNAL_MONTHLY_BUDGET_KOPECKS=500000):
    row,_=reserve_parser_run(UserWBToken.objects.filter(user=actor).first(),'release-expiry:'+uuid.uuid4().hex)
ResourceReservation.objects.filter(pk=row.pk).update(expires_at=timezone.now()-timedelta(seconds=1))
app.send_task('accounts.tasks.recover_resource_reservations',queue='api').get(timeout=30,interval=.1)
row.refresh_from_db(); assert row.state=='committed'
before=ExternalBudget.objects.get(month=row.budget_month).committed_kopecks
app.send_task('accounts.tasks.recover_resource_reservations',queue='api').get(timeout=30,interval=.1)
after=ExternalBudget.objects.get(month=row.budget_month).committed_kopecks
assert before==after
print(json.dumps({'expired_state':row.state,'outcome':row.outcome,'repeated_recovery_did_not_double_charge':True,'real_provider_charge':False}))
