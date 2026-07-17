from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class TrafficSourceMigrationTests(TransactionTestCase):
    migrate_from = ("accounts", "0008_alter_user_options_and_more")
    migrate_to = ("accounts", "0009_trafficsource_human_classification")

    def setUp(self):
        executor = MigrationExecutor(connection)
        self.latest_targets = executor.loader.graph.leaf_nodes()
        executor.migrate([self.migrate_from])
        self.old_apps = executor.loader.project_state([self.migrate_from]).apps
        self.addCleanup(self._restore_latest_migrations)

    def _restore_latest_migrations(self):
        MigrationExecutor(connection).migrate(self.latest_targets)

    def test_deduplicates_existing_rows_before_adding_constraints(self):
        User = self.old_apps.get_model("auth", "User")
        TrafficSource = self.old_apps.get_model("accounts", "TrafficSource")
        user = User.objects.create(username="migration-user")

        common_fields = {
            "user": user,
            "landing_page": "https://stg.glado.systems/",
            "converted": False,
        }
        TrafficSource.objects.create(
            visitor_id="11111111-1111-4111-8111-111111111111",
            session_key="first-session",
            user_agent="curl/8.8.0",
            **common_fields,
        )
        TrafficSource.objects.create(
            visitor_id="22222222-2222-4222-8222-222222222222",
            session_key="second-session",
            user_agent=(
                "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
                "AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1"
            ),
            **common_fields,
        )

        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_to])
        new_apps = executor.loader.project_state([self.migrate_to]).apps
        TrafficSource = new_apps.get_model("accounts", "TrafficSource")

        rows = list(TrafficSource.objects.filter(user_id=user.pk))
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].is_human)
