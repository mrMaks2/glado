"""Disposable PostgreSQL/Redis/Celery acceptance; no production env files.

Requires a running Docker engine. --check-config validates without starting it.
Containers remain after failure for inspection; cleanup is explicitly scoped.
"""
import argparse
import os
import re
from pathlib import Path
import secrets
import shutil
import subprocess

ROOT=Path(__file__).resolve().parents[1]
PROJECT='glado-commercial-acceptance'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-config', action='store_true')
    parser.add_argument('--project', default=PROJECT)
    parser.add_argument('--overlay', type=Path)
    parser.add_argument('--full', action='store_true')
    parser.add_argument('--parallel', type=int, default=1)
    parser.add_argument('--resume', action='store_true', help='Reuse only the explicitly named isolated acceptance project')
    args=parser.parse_args()
    if not re.fullmatch(r'glado-(?:commercial|release)-[a-z0-9-]+', args.project):
        parser.error('Project must be a dedicated glado-commercial-* or glado-release-* sandbox')
    docker=shutil.which('docker')
    if not docker:
        raise SystemExit('Docker CLI unavailable; production-like checks NOT VERIFIED')
    env=os.environ.copy()
    env['WB_SIMULATOR_CONTROL_KEY']=secrets.token_urlsafe(24)
    env['GLADO_FRONTEND_PATH']=str(ROOT.parent/'glado-frontend')
    base=[docker,'compose','-p',args.project,'--env-file','wb_simulator/empty.env',
          '-f','docker-compose.wb-sim.yml','-f','docker-compose.commercial-checks.yml']
    if args.overlay:
        overlay=args.overlay.resolve()
        if not overlay.is_relative_to(ROOT) or not overlay.is_file():
            parser.error('Overlay must be an existing file inside the backend workspace')
        base += ['-f',str(overlay)]
    def run(arguments):
        subprocess.run(base+arguments, cwd=ROOT, env=env, check=True)
    run(['config','--quiet'])
    if args.check_config:
        print('Isolated stack configuration valid; no services started')
        return
    if subprocess.run([docker,'info','--format','{{.ServerVersion}}'], env=env).returncode:
        raise SystemExit('Docker engine unavailable; PostgreSQL/Celery/restore NOT VERIFIED')
    existing=subprocess.check_output([docker,'ps','-aq','--filter',f'label=com.docker.compose.project={args.project}'],env=env,text=True).strip()
    if existing and not args.resume:
        raise SystemExit('Sandbox already exists; choose a fresh project or explicitly use --resume. No containers changed.')
    run(['up','-d','--build','--wait'])
    labels=[] if args.full else ['payments','accounts.test_usage','accounts.test_workspace_entitlements']
    # Unit cases use the real isolated PostgreSQL but their own in-process
    # cache/broker and unrewritten mocked transports. Real Redis/worker are
    # exercised separately below; test messages must not reach demo workers.
    unit_env=['-e','DJANGO_SETTINGS_MODULE=glado_project.settings',
              '-e','DJANGO_ENV_FILE=wb_simulator/empty.env',
              '-e','WB_SIMULATOR_URL=','-e','WB_SIMULATOR_PUBLIC_URL=',
              '-e','WB_DOM_PAGE_TIMEOUT=6','-e','USE_LOCMEM_CACHE=True',
              '-e','WB_SIMULATOR_SMTP_CAPTURE=',
              '-e','EMAIL_BACKEND=django.core.mail.backends.locmem.EmailBackend',
              '-e','CELERY_BROKER_URL=memory://','-e','CELERY_RESULT_BACKEND=cache+memory://']
    run(['exec','-T',*unit_env,'web','python','manage.py','test',*labels,'--noinput','--parallel',str(max(1,args.parallel))])
    run(['exec','-T','web','python','manage.py','verify_commercial_stack'])
    run(['cp','scripts/backup_postgres.sh','db:/tmp/backup_postgres.sh'])
    run(['cp','scripts/verify_postgres_restore.sh','db:/tmp/verify_postgres_restore.sh'])
    run(['exec','-T','db','sh','/tmp/backup_postgres.sh'])
    run(['exec','-T','db','sh','/tmp/verify_postgres_restore.sh'])
    print('Production-like checks passed. Stop only project '+args.project+' with the same compose files; preserve backups for review.')


if __name__ == '__main__':
    main()
