"""Real Redis/prefork worker crash, retry, backlog and restart. Test stack only."""
import argparse
import json
import re
import subprocess
from pathlib import Path
parser=argparse.ArgumentParser()
parser.add_argument('--project',required=True)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
if not re.fullmatch('glado-release-[a-z0-9-]+',args.project): parser.error('Disposable release project required')
web=args.project+'-web-1'; worker=args.project+'-worker-1'
info=json.loads(subprocess.check_output(['docker','inspect',web]))[0]
if 'DJANGO_SETTINGS_MODULE=wb_simulator.settings' not in info['Config']['Env']: parser.error('Not a simulator')
def execute(code):
    raw=subprocess.check_output(['docker','exec',web,'python','-c',"import os;os.environ['DJANGO_SETTINGS_MODULE']='wb_simulator.settings';import django;django.setup();"+code],text=True)
    return json.loads(raw.strip().splitlines()[-1])
result={}
result['parallel']=execute("from glado_project.celery import app;import time,json;t=time.monotonic();rs=[app.send_task('wb_simulator.tasks.parallel_probe',queue='api') for _ in range(12)];v=[r.get(timeout=30,interval=.1) for r in rs];print(json.dumps({'seconds':time.monotonic()-t,'distinct_pids':len({r['pid'] for r in v}),'results':len(v)}))")
subprocess.run(['docker','stop','--timeout','10',worker],check=True,capture_output=True)
try:
    pending=execute("from glado_project.celery import app;import json;from monitoring.broker import client;r=app.send_task('accounts.tasks.resource_worker_probe',queue='api');c=client();print(json.dumps({'id':r.id,'queued':c.llen('api')}))")
finally: subprocess.run(['docker','start',worker],check=True,capture_output=True)
result['backlog_after_stop']=pending['queued']
result['restart_result']=execute("from glado_project.celery import app;import json;v=app.AsyncResult('"+pending['id']+"').get(timeout=45,interval=.1);print(json.dumps({'completed':bool(v['pid'])}))")
# The task is a bounded test-only function. Kill only its prefork child; the
# parent must reject the unacked message and schedule it again immediately.
code="""
from glado_project.celery import app
from monitoring.broker import client
import json,time,uuid
key='release-crash:'+uuid.uuid4().hex
r=app.send_task('wb_simulator.tasks.release_crash_probe',args=[key],queue='api')
with client() as c:
 end=time.monotonic()+15
 while not c.get(key+':pid') and time.monotonic()<end: time.sleep(.1)
 pid=int(c.get(key+':pid') or 0)
 assert pid>1
 print(json.dumps({'id':r.id,'pid':pid}))
"""
crash=execute(code)
subprocess.run(['docker','exec',worker,'python','-c','import os,signal,sys; os.kill(int(sys.argv[1]),signal.SIGKILL)',str(crash['pid'])],check=True)
result['child_crash_redelivery']=execute("from glado_project.celery import app;import json;v=app.AsyncResult('"+crash['id']+"').get(timeout=45,interval=.1);assert v['attempt']==2;print(json.dumps(v))")
print(json.dumps(result))
assert result['parallel']['distinct_pids']>=2 and result['backlog_after_stop']>=1
args.output.parent.mkdir(parents=True,exist_ok=True)
args.output.write_text(json.dumps(result,indent=2),encoding='utf-8')
print(json.dumps(result))
