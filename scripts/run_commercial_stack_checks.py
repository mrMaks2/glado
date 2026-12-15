"""Disposable PostgreSQL/Redis/Celery acceptance; no production env files.

Requires a running Docker engine. --check-config validates without starting it.
Containers remain after failure for inspection; cleanup is explicitly scoped.
"""
import argparse
import os
from pathlib import Path
import secrets
import shutil
import subprocess

ROOT=Path(__file__).resolve().parents[1]
PROJECT='glado-commercial-acceptance'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-config', action='store_true')
    args=parser.parse_args()
    docker=shutil.which('docker')
    if not docker:
        raise SystemExit('Docker CLI unavailable; production-like checks NOT VERIFIED')
    env=os.environ.copy()
    env['WB_SIMULATOR_CONTROL_KEY']=secrets.token_urlsafe(24)
    env['GLADO_FRONTEND_PATH']=str(ROOT.parent/'glado-frontend')
    base=[docker,'compose','-p',PROJECT,'--env-file','wb_simulator/empty.env',
          '-f','docker-compose.wb-sim.yml','-f','docker-compose.commercial-checks.yml']
    def run(arguments):
        subprocess.run(base+arguments, cwd=ROOT, env=env, check=True)
    run(['config','--quiet'])
    if args.check_config:
        print('Isolated stack configuration valid; no services started')
        return
    if subprocess.run([docker,'info','--format','{{.ServerVersion}}'], env=env).returncode:
        raise SystemExit('Docker engine unavailable; PostgreSQL/Celery/restore NOT VERIFIED')
    run(['up','-d','--build','--wait'])
    run(['exec','-T','web','python','manage.py','test','payments','accounts.test_usage','accounts.test_workspace_entitlements','--noinput'])
    run(['exec','-T','web','python','manage.py','verify_commercial_stack'])
    run(['cp','scripts/backup_postgres.sh','db:/tmp/backup_postgres.sh'])
    run(['cp','scripts/verify_postgres_restore.sh','db:/tmp/verify_postgres_restore.sh'])
    run(['exec','-T','db','sh','/tmp/backup_postgres.sh'])
    run(['exec','-T','db','sh','/tmp/verify_postgres_restore.sh'])
    print('Production-like checks passed. Stop only project '+PROJECT+' with the same compose files; preserve backups for review.')


if __name__ == '__main__':
    main()
