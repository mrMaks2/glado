from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("workspaces", "0002_notificationdelivery"),
    ]

    operations = [
        migrations.CreateModel(
            name="WorkspaceTask",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("title", models.CharField(max_length=200)),
                ("description", models.TextField(blank=True, default="")),
                ("status", models.CharField(choices=[("new", "Новая"), ("in_progress", "В работе"), ("done", "Выполнена"), ("canceled", "Отменена")], db_index=True, default="new", max_length=20)),
                ("priority", models.CharField(choices=[("low", "Низкий"), ("normal", "Обычный"), ("high", "Высокий"), ("critical", "Срочный")], db_index=True, default="normal", max_length=16)),
                ("due_date", models.DateField(blank=True, db_index=True, null=True)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("assignee", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="assigned_workspace_tasks", to=settings.AUTH_USER_MODEL)),
                ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="created_workspace_tasks", to=settings.AUTH_USER_MODEL)),
                ("workspace", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="tasks", to="workspaces.workspace")),
            ],
            options={
                "ordering": ["status", "due_date", "-updated_at"],
            },
        ),
        migrations.AddIndex(
            model_name="workspacetask",
            index=models.Index(fields=["workspace", "status", "due_date"], name="workspaces__workspa_26fa80_idx"),
        ),
    ]
