from django.core.management.base import BaseCommand
from api_tokens.models import UserWBToken
from api_tokens.security import token_fingerprint

class Command(BaseCommand):
    help = 'Populate token_hash for existing UserWBToken records'

    def handle(self, *args, **options):
        tokens = UserWBToken.objects.filter(token_hash__isnull=True)
        count = 0
        
        for token in tokens:
            if token.wb_api_token:
                try:
                    token.token_hash = token_fingerprint(token.wb_api_token)
                    token.save()
                    count += 1
                except Exception as e:
                    self.stdout.write(
                        self.style.ERROR(f'Error processing token {token.id}: {e}')
                    )
        
        self.stdout.write(
            self.style.SUCCESS(f'Successfully populated token_hash for {count} tokens')
        )
