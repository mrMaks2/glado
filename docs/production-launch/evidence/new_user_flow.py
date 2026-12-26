"""Continue the latest SMTP-verified synthetic signup through WB sync/report."""
import datetime
import json
import subprocess
import time
from pathlib import Path
import requests

web='glado-release-acceptance-20261216-web-1'
base='http://127.0.0.1:4183'
def inside(code):
    guard="import os;assert os.getenv('DJANGO_SETTINGS_MODULE')=='wb_simulator.settings';import django;django.setup();"
    return subprocess.check_output(['docker','exec',web,'python','-c',guard+code],text=True).strip()
email=inside("from django.contrib.auth import get_user_model;u=get_user_model().objects.filter(username__startswith='release-',is_active=True).order_by('-id').first();assert u and u.email.endswith('@example.test') and u.profile.email_verified_at;print(u.email)")
session=requests.Session()
login=session.post(base+'/api/frontend/auth/login/',json={'username':email,'password':'Release-Synthetic-2026!'},timeout=15)
login.raise_for_status(); session.headers['Authorization']='Bearer '+login.json()['auth']['access']
token=inside("from wb_simulator.tokens import issue_token,_encode,SIGNING_KEY;import time,secrets,base64,json,hmac,hashlib;raw=issue_token(expires=int(time.time())+3600+secrets.randbelow(10000));head,body,_=raw.split('.');p=json.loads(base64.urlsafe_b64decode(body+'='*(-len(body)%4)));p['acc']=1;body=_encode(json.dumps(p).encode());signed=head+'.'+body;print(signed+'.'+_encode(hmac.new(SIGNING_KEY,signed.encode(),hashlib.sha256).digest()))")
before=session.get(base+'/api/frontend/bootstrap/',timeout=15);before.raise_for_status()
existing=[t for t in before.json()['tokens']['active'] if t.get('token_name')=='Release onboarding fixture']
if not existing:
    created=session.post(base+'/api/frontend/tokens/',json={'token_name':'Release onboarding fixture','api_token_wb':token,'has_jem':True},timeout=45)
    assert created.ok, created.json()
end=time.monotonic()+180
current=None
while time.monotonic()<end:
    response=session.get(base+'/api/frontend/bootstrap/',timeout=15); response.raise_for_status()
    current=next((t for t in response.json()['tokens']['active'] if (t.get('name') or t.get('token_name'))=='Release onboarding fixture'),None)
    if current and current.get('initial_sync_status')=='completed': break
    time.sleep(1)
assert current and current.get('initial_sync_status')=='completed', 'Initial sync did not complete'
day=(datetime.date.today()-datetime.timedelta(days=1)).isoformat()
report=session.post(base+'/api/frontend/statistics/',json={'token':current['id'],'article':'101','date_start':day,'date_end':day},timeout=45)
report.raise_for_status(); assert report.json()['result']['stats_data']
facts=json.loads(inside("import json;from django.contrib.auth import get_user_model;from accounts.models import ProductJourneyEvent;from statistics_app.models import Statics;u=get_user_model().objects.get(email='"+email+"');print(json.dumps({'milestones':sorted(set(ProductJourneyEvent.objects.filter(user=u,source='server').values_list('event',flat=True))),'statistics_rows':Statics.objects.filter(user=u).count()}))"))
assert {'email_verified','cabinet_connected','sync_ready'} <= set(facts['milestones']), facts
assert facts['statistics_rows']>0
result={'scope':'synthetic SMTP-verified signup; real HTTP to WB simulator and separate Celery worker',
        'login':True,'cabinet_connected':True,'sync_ready':True,'nonempty_report':True,**facts,
        'real_WB_or_bank':False}
Path(__file__).with_name('new-user-flow.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
print(json.dumps(result))
