from getpass import getpass

from django.core.management.base import BaseCommand, CommandError

from wb_sandbox.client import SandboxError
from wb_sandbox.services import local_account, synchronize


class Command(BaseCommand):
    help = "Создать локальный вход, подключить песочницу WB и проверить учебные данные."

    def add_arguments(self, parser):
        parser.add_argument("--ensure", action="store_true", help="При первом запуске запросить токен и добавить примеры")
        parser.add_argument("--reset-password", action="store_true")
        parser.add_argument("--connect", action="store_true", help="Подключить или заменить токен того же кабинета")
        parser.add_argument("--seed", action="store_true", help="Добавить недостающие учебные данные")

    def handle(self, *args, **options):
        user, password = local_account(reset=options["reset_password"])
        self.stdout.write(f"Локальный пользователь {user.username}")
        if password:
            self.stdout.write(f"Пароль для входа в GlaDO  {password}")
        if options["ensure"] and not user.wb_tokens.filter(token_type="test", deleted_at__isnull=True).exists():
            options["connect"] = options["seed"] = True
        try:
            token = getpass("Тестовый токен WB  ").strip() if options["connect"] else None
            if token is not None or options["seed"]:
                items = synchronize(user, credential=token, seed=options["seed"])
                for row in items:
                    self.stdout.write(f'{row["code"]} · WB {row["article"]} · {row["final"]} ₽ · отзывов {len(row["reviews"])}')
        except SandboxError as exc:
            raise CommandError(str(exc)) from None
