from io import StringIO
from cryptography.fernet import Fernet

from django.contrib import admin
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from common.admin_localization import RussianAdminMixin, localize_admin_metadata
from common.wb_capacity import (
    BasicCapacityScenario,
    basic_daily_capacities,
    simulate_basic_capacity,
)


class AdminLocalizationTests(SimpleTestCase):
    @staticmethod
    def _contains_russian_text(value):
        return any("а" <= character.lower() <= "я" or character.lower() == "ё" for character in str(value))

    def test_every_registered_admin_model_uses_russian_labels(self):
        localize_admin_metadata(admin.site)

        self.assertEqual(admin.site.site_header, "Администрирование GlaDO")
        self.assertTrue(
            all(isinstance(model_admin, RussianAdminMixin) for model_admin in admin.site._registry.values())
        )

        for model in admin.site._registry:
            with self.subTest(model=model._meta.label):
                self.assertTrue(self._contains_russian_text(model._meta.app_config.verbose_name))
                self.assertTrue(self._contains_russian_text(model._meta.verbose_name))
                self.assertTrue(self._contains_russian_text(model._meta.verbose_name_plural))

            for field in model._meta.fields:
                with self.subTest(field=f"{model._meta.label}.{field.name}"):
                    self.assertTrue(
                        self._contains_russian_text(field.verbose_name) or str(field.verbose_name) == "ID",
                        f"Поле {model._meta.label}.{field.name} не локализовано: {field.verbose_name}",
                    )


class ProductionConfigAuditTests(SimpleTestCase):
    audit_key = Fernet.generate_key().decode()
    secure_settings = {
        "DEBUG": False,
        "SECRET_KEY": "x" * 64,
        "FIELD_ENCRYPTION_KEYS": [audit_key],
        "FIELD_ENCRYPTION_KEY": [audit_key],
        "DATABASES": {"default":{"ENGINE":"django.db.backends.postgresql","NAME":"audit_only"}},
        "CACHES": {"default":{"BACKEND":"django_redis.cache.RedisCache","LOCATION":"redis://localhost:6379/1"}},
        "METRICS_TOKEN": "m" * 32,
        "SENTRY_DSN": "https://public@example.invalid/1",
        "ERROR_REPORTING_VERIFIED": True,
        "ALLOWED_HOSTS": ["stg.glado.systems"],
        "SECURE_SSL_REDIRECT": True,
        "SESSION_COOKIE_SECURE": True,
        "CSRF_COOKIE_SECURE": True,
        "SECURE_HSTS_SECONDS": 31536000,
        "FRONTEND_URL": "https://stg.glado.systems",
    }

    @override_settings(**secure_settings)
    def test_secure_configuration_passes(self):
        from unittest.mock import patch
        self.enterContext(patch.dict("os.environ", WB_SIMULATOR_URL=""))
        output = StringIO()
        call_command("audit_production_config", require_sentry=True, stdout=output)
        self.assertIn("passed", output.getvalue())

    @override_settings(
        DEBUG=True,
        SECRET_KEY="replace-with-a-secret-key",
        FIELD_ENCRYPTION_KEYS=[],
        FIELD_ENCRYPTION_KEY="",
        METRICS_TOKEN="",
        SENTRY_DSN="",
        ALLOWED_HOSTS=["*"],
        SECURE_SSL_REDIRECT=False,
        SESSION_COOKIE_SECURE=False,
        CSRF_COOKIE_SECURE=False,
        SECURE_HSTS_SECONDS=0,
        FRONTEND_URL="http://localhost:5173",
    )
    def test_insecure_configuration_fails_without_echoing_values(self):
        with self.assertRaises(CommandError) as context:
            call_command("audit_production_config", require_sentry=True)
        message = str(context.exception)
        self.assertIn("DEBUG must be False", message)
        self.assertIn("SENTRY_DSN is required", message)
        self.assertNotIn("replace-with-a-secret-key", message)


class WBBasicCapacityTests(SimpleTestCase):
    def test_capacities_are_derived_from_the_production_basic_limiter(self):
        capacities = basic_daily_capacities()

        self.assertEqual(capacities["statistics:orders"], 8)  # one request per three hours
        self.assertEqual(capacities["promotion:fullstats"], 24)
        self.assertEqual(capacities["prices"], 96)

    def test_unregistered_basic_tokens_cannot_sustain_the_old_workload(self):
        result = simulate_basic_capacity(
            BasicCapacityScenario(samples=500, seed=11)
        )

        self.assertGreater(result["critical_probability"], 0)
        self.assertGreater(result["maximum_utilization"]["max"], 1)
        self.assertTrue(result["bounded_retry_stress"]["critical"])

    def test_tokens_sharing_one_seller_exhaust_reduced_limits(self):
        result = simulate_basic_capacity(
            BasicCapacityScenario(
                tokens_sharing_seller_limit=5,
                samples=500,
                seed=12,
            )
        )

        self.assertGreater(result["critical_probability"], 0)
        self.assertGreater(result["maximum_utilization"]["max"], 1)
        self.assertTrue(result["bounded_retry_stress"]["critical"])
        self.assertEqual(
            result["bounded_retry_stress"]["bottleneck"],
            "promotion:fullstats",
        )
