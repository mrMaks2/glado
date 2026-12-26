"""Disposable PostgreSQL restore/key rotation/encrypted transfer. No production env."""
import argparse
import tempfile
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from cryptography.fernet import Fernet

ROOT=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--project',required=True)
parser.add_argument('--artifacts',type=Path,required=True)
args=parser.parse_args()
if not re.fullmatch(r'glado-release-[a-z0-9-]+',args.project): parser.error('Dedicated release sandbox required')
reports=args.artifacts.resolve()
reports.mkdir(parents=True, exist_ok=True)
web=args.project+'-web-1'; db=args.project+'-db-1'
def run(*arguments,capture=False):
    result=subprocess.run(['docker',*arguments],check=True,text=True,capture_output=capture)
    return result.stdout.strip() if capture else None
info=json.loads(run('inspect',web,capture=True))[0]
env=dict(item.split('=',1) for item in info['Config']['Env'])
if env.get('DJANGO_SETTINGS_MODULE')!='wb_simulator.settings' or env.get('DB_NAME')!='glado_sim':
    parser.error('Refusing a non-simulator database')
result={}
# The report directory may be shared. Keys and PostgreSQL dumps must never land there.
scratch = tempfile.TemporaryDirectory(prefix='glado-sim-restore-')
directory = Path(scratch.name)
stopped=[args.project+'-'+name+'-1' for name in ('worker','beat','frontend')]
try:
    run('stop','--timeout','10',*stopped)
    # Keep the web container alive for isolated management commands. No host web
    # port is reachable on the internal network; the frontend is stopped.
    seed="""
from django.contrib.auth import get_user_model
from payments.models import Payment
from accounts.models import UserProfile
from payments.services import activate_subscription
from statistics_app.models import Statics
from decimal import Decimal
u,_=get_user_model().objects.get_or_create(username='release-restore-fixture',defaults={'is_active':False})
UserProfile.objects.get_or_create(user=u)
p,_=Payment.objects.get_or_create(tbank_order_id='release-restore-fixture',defaults={'user':u,'amount':Decimal('1290.00'),'subscription_plan':'beginner','status':'CONFIRMED'})
activate_subscription(p)
row=Statics.objects.filter(article_number_WB='101').first()
if row:
 row.comments='Synthetic restore fixture'; row.save(update_fields=['comments'])
print('Synthetic payment grant and worksheet fixture saved')
"""
    run('exec',web,'python','manage.py','shell','-c',seed)
    for path in ('backup_postgres.sh','verify_postgres_restore.sh'):
        run('cp',str(ROOT/'scripts'/path),db+':/tmp/'+path)
    run('cp',str(ROOT/'common/management/commands/verify_release_restore.py'),web+':/app/common/management/commands/verify_release_restore.py')
    run('exec',web,'python','manage.py','verify_release_restore','--snapshot','--manifest','/artifacts/restore-manifest.json')
    run('exec',db,'sh','/tmp/backup_postgres.sh')
    run('exec','-e','RESTORE_KEEP_DATABASE=true',db,'sh','/tmp/verify_postgres_restore.sh')
    restored=['exec','-e','DJANGO_SETTINGS_MODULE=glado_project.settings','-e','DJANGO_ENV_FILE=wb_simulator/empty.env','-e','DB_NAME=glado_sim_restore_check','-e','WB_SIMULATOR_URL=']
    run(*restored,web,'python','manage.py','migrate','--plan')
    run(*restored,web,'python','manage.py','migrate','--noinput')
    run(*restored,web,'python','manage.py','migrate','--check')
    result['migrations_on_disposable_restore']='passed'
    run(*restored,web,'python','manage.py','verify_release_restore','--manifest','/artifacts/restore-manifest.json')
    result['all_tables_money_comments_token_decryption']='passed'
    # Only the disposable restore can lose the cursor table. Preserve its
    # contents even here by rehearsing the schema rollback in a transaction.
    rehearsal = """
from django.core.management import call_command
from django.db import connection, transaction
assert connection.settings_dict['NAME']=='glado_sim_restore_check'
with transaction.atomic():
    call_command('migrate','statistics_app','0005',interactive=False,verbosity=0)
    assert 'statistics_app_historysync' not in connection.introspection.table_names()
    call_command('migrate','statistics_app','0006',interactive=False,verbosity=0)
    assert 'statistics_app_historysync' in connection.introspection.table_names()
    transaction.set_rollback(True)
"""
    run(*restored,web,'python','manage.py','shell','-c',rehearsal)
    run(*restored,web,'python','manage.py','verify_release_restore','--manifest','/artifacts/restore-manifest.json')
    result['schema_roundtrip_in_disposable_transaction']='passed'
    old=env['FIELD_ENCRYPTION_KEY']; new=Fernet.generate_key().decode()
    ring=directory/'rotation.env'; primary=directory/'primary.env'
    for path,value in ((ring,new+','+old),(primary,new)):
        path.write_text('FIELD_ENCRYPTION_KEYS='+value+'\n',encoding='utf-8'); os.chmod(path,0o600)
    run('exec','--env-file',str(ring),*restored[1:],web,'python','manage.py','rotate_token_encryption','--apply','--acknowledge-maintenance','--expect-database','glado_sim_restore_check')
    run('exec','--env-file',str(primary),*restored[1:],web,'python','manage.py','rotate_token_encryption','--verify-primary')
    result['rotation_primary_only_after_process_restart']='passed'
    smoke="""
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken
from api_tokens.models import UserWBToken
from api_tokens.security import token_fingerprint
user=get_user_model().objects.get(username='wb-sim')
assert user.check_password('Glado-Simulator-123!')
for token in UserWBToken.objects.all(): assert token_fingerprint(token.wb_api_token)==token.token_hash
client=APIClient(); client.credentials(HTTP_AUTHORIZATION='Bearer '+str(RefreshToken.for_user(user).access_token))
assert client.get('/api/frontend/bootstrap/',HTTP_HOST='localhost').status_code==200
print('Restored authentication, bootstrap and token decryption passed in a new process')
"""
    run('exec','--env-file',str(primary),*restored[1:],web,'python','manage.py','shell','-c',smoke)
    result['restored_account_smoke']='passed'
    latest=run('exec',db,'sh','-c',"find /backups -maxdepth 1 -name '*.dump' | sort | tail -n 1",capture=True)
    source=directory/Path(latest).name
    run('cp',db+':'+latest,str(source))
    key=directory/'backup.key'; key.write_bytes(Fernet.generate_key()); os.chmod(key,0o600)
    encrypted=source.with_suffix('.sealed'); returned=source.with_suffix('.returned')
    for mode,input_path,output_path in [('encrypt',source,encrypted),('decrypt',encrypted,returned)]:
        subprocess.run([sys.executable,str(ROOT/'scripts/seal_backup.py'),mode,'--key-file',str(key),'--input',str(input_path),'--output',str(output_path)],check=True)
    assert hashlib.sha256(source.read_bytes()).digest()==hashlib.sha256(returned.read_bytes()).digest()
    corrupt=directory/'corrupted.sealed'; data=bytearray(encrypted.read_bytes()); data[-1]^=1; corrupt.write_bytes(data)
    bad=subprocess.run([sys.executable,str(ROOT/'scripts/seal_backup.py'),'decrypt','--key-file',str(key),'--input',str(corrupt),'--output',str(directory/'must-not-exist.dump')],capture_output=True)
    assert bad.returncode and not (directory/'must-not-exist.dump').exists()
    result['authenticated_encrypted_transfer_and_tamper_rejection']='passed'
    result['real_remote_offsite']='not configured; filesystem transfer drill only'
    run('exec',db,'dropdb','-U','glado_sim','--if-exists','--force','glado_sim_restore_check')
finally:
    try:
        run('start',*stopped)
    finally:
        scratch.cleanup()
        (reports/'summary.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
print(json.dumps(result))
