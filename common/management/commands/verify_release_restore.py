"""Compare all restored application tables, money and decrypted token hashes."""
import hashlib
import json
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from api_tokens.models import UserWBToken
from api_tokens.security import token_fingerprint
from payments.models import Payment
from django.db.models import Sum

class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument('--manifest', required=True)
        parser.add_argument('--snapshot', action='store_true')

    def handle(self, *args, **options):
        name=connection.settings_dict['NAME']
        if connection.vendor != 'postgresql' or name not in {'glado_sim','glado_sim_restore_check'}:
            raise CommandError('Only disposable simulator PostgreSQL databases are allowed')
        manifest={'tables':{},'decrypted_tokens':[], 'payment_sum':str(Payment.objects.aggregate(total=Sum('amount'))['total'] or 0)}
        with connection.cursor() as cursor:
            for table in sorted(connection.introspection.table_names()):
                # All rows/columns, including comments/history/paid rights.
                cursor.execute('SELECT row_to_json(t)::text FROM '+connection.ops.quote_name(table)+' t ORDER BY row_to_json(t)::text')
                rows=cursor.fetchall()
                manifest['tables'][table]={'rows':len(rows),'sha256':hashlib.sha256(json.dumps(rows,ensure_ascii=True).encode()).hexdigest()}
        for token in UserWBToken.objects.order_by('pk'):
            manifest['decrypted_tokens'].append(token_fingerprint(token.wb_api_token))
        path=Path(options['manifest'])
        if options['snapshot']:
            if name != 'glado_sim': raise CommandError('Snapshot requires the source simulator database')
            path.write_text(json.dumps(manifest,sort_keys=True),encoding='utf-8')
        else:
            if name != 'glado_sim_restore_check': raise CommandError('Verification requires the restored database')
            if manifest != json.loads(path.read_text(encoding='utf-8')):
                raise CommandError('Restored data differ from snapshot; no row values logged')
        self.stdout.write(f"Application {'snapshot' if options['snapshot'] else 'restore'} verified: {len(manifest['tables'])} tables; {len(manifest['decrypted_tokens'])} decryptable tokens; money sum matched")
