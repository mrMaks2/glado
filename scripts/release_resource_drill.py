"""Bounded HTTP/read load and container resource sampling, isolated loopback only."""
import argparse
import concurrent.futures
import json
import statistics
import subprocess
import time
from pathlib import Path
import requests
parser=argparse.ArgumentParser(); parser.add_argument('--output',type=Path,required=True)
parser.add_argument('--project',required=True)
args=parser.parse_args()
import re
if not re.fullmatch('glado-release-[a-z0-9-]+',args.project):
    parser.error("Use an isolated release project")
web=json.loads(subprocess.check_output(['docker','inspect',args.project+'-web-1']))[0]
if 'DJANGO_SETTINGS_MODULE=wb_simulator.settings' not in web['Config']['Env']:
    parser.error("Simulator only")
target=subprocess.check_output(['docker','port',args.project+'-frontend-1','80/tcp'],text=True).strip()
if not re.fullmatch(r'127\.0\.0\.1:[0-9]+',target):
    parser.error("Loopback preview required")
base='http://'+target
login=requests.post(base+'/api/frontend/auth/login/',json={'username':'wb-sim','password':'Glado-Simulator-123!'},timeout=15)
login.raise_for_status(); token=login.json()['auth']['access']
def read(_):
    start=time.monotonic()
    response=requests.get(base+'/api/frontend/bootstrap/',headers={'Authorization':'Bearer '+token},timeout=15)
    return {'ms':(time.monotonic()-start)*1000,'status':response.status_code,'bytes':len(response.content)}
start=time.monotonic()
with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool: samples=list(pool.map(read,range(100)))
times=sorted(row['ms'] for row in samples)
resources=[]
for _ in range(6):
    raw=subprocess.check_output(['docker','stats','--no-stream','--format','{{json .}}'],text=True)
    resources.extend(json.loads(line) for line in raw.splitlines() if args.project+'-' in line)
peak={}
for name in ('web','worker'):
    value=subprocess.check_output(['docker','exec',args.project+'-'+name+'-1','cat','/sys/fs/cgroup/memory.peak'],text=True)
    peak[name]=int(value)
result={'scope':'synthetic four-product fixture, read bootstrap only; no real WB/proxy calls',
        'requests':len(samples),'concurrency':5,'duration_s':time.monotonic()-start,
        'http_ms':{'mean':statistics.mean(times),'p95':times[94],'maximum':max(times)},
        'errors':sum(row['status']!=200 for row in samples),'response_bytes':sum(row['bytes'] for row in samples),
        'container_memory_peak_bytes':peak,'container_samples':resources,
        'provider_billed_proxy_bytes':None,'production_customer_capacity':'not established by this small fixture'}
assert not result['errors']
args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(result,indent=2),encoding='utf-8')
print(json.dumps({key:value for key,value in result.items() if key!='container_samples'}))
