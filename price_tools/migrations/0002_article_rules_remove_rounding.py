import django.db.models.deletion
from decimal import Decimal

from django.db import migrations, models


def normalize_articles(value):
    if isinstance(value, (list, tuple, set)):
        raw_items = value
    elif value:
        raw_items = str(value).replace(";", ",").split(",")
    else:
        raw_items = []

    result = []
    seen = set()
    for item in raw_items:
        article = str(item or "").strip()
        if article and article not in seen:
            seen.add(article)
            result.append(article)
    return result


def create_article_rules(apps, schema_editor):
    RepricerRule = apps.get_model("price_tools", "RepricerRule")
    RepricerArticleRule = apps.get_model("price_tools", "RepricerArticleRule")

    for rule in RepricerRule.objects.select_related("token").iterator():
        articles = normalize_articles(rule.article_ids) or normalize_articles(rule.token.articul_numbers)
        RepricerArticleRule.objects.bulk_create(
            [
                RepricerArticleRule(
                    rule=rule,
                    article_id=article,
                    is_enabled=True,
                    strategy=rule.strategy,
                    min_price=rule.min_price,
                    max_price=rule.max_price,
                    target_margin=rule.target_margin,
                    price_step=rule.price_step,
                    max_change_percent=rule.max_change_percent,
                    keep_discount=rule.keep_discount,
                )
                for article in articles
            ],
            ignore_conflicts=True,
        )


def restore_shared_rule_fields(apps, schema_editor):
    RepricerRule = apps.get_model("price_tools", "RepricerRule")

    for rule in RepricerRule.objects.all():
        article_rules = list(rule.article_rules.all().order_by("article_id"))
        if not article_rules:
            continue
        first = article_rules[0]
        rule.article_ids = [item.article_id for item in article_rules]
        rule.strategy = first.strategy
        rule.min_price = first.min_price
        rule.max_price = first.max_price
        rule.target_margin = first.target_margin
        rule.price_step = first.price_step
        rule.max_change_percent = first.max_change_percent
        rule.rounding = "none"
        rule.keep_discount = first.keep_discount
        rule.save(
            update_fields=[
                "article_ids",
                "strategy",
                "min_price",
                "max_price",
                "target_margin",
                "price_step",
                "max_change_percent",
                "rounding",
                "keep_discount",
            ]
        )


class Migration(migrations.Migration):

    dependencies = [
        ("price_tools", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="RepricerArticleRule",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("article_id", models.CharField(db_index=True, max_length=100)),
                ("is_enabled", models.BooleanField(default=True)),
                (
                    "strategy",
                    models.CharField(
                        choices=[
                            ("corridor", "Коридор цен"),
                            ("target_margin", "Целевая маржа"),
                            ("raise_to_max", "Поднимать к максимуму"),
                        ],
                        default="corridor",
                        max_length=32,
                    ),
                ),
                ("min_price", models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=12)),
                ("max_price", models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=12)),
                ("target_margin", models.DecimalField(decimal_places=2, default=Decimal("20.00"), max_digits=5)),
                ("price_step", models.DecimalField(decimal_places=2, default=Decimal("50.00"), max_digits=12)),
                ("max_change_percent", models.DecimalField(decimal_places=2, default=Decimal("10.00"), max_digits=5)),
                ("keep_discount", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "rule",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="article_rules",
                        to="price_tools.repricerrule",
                    ),
                ),
            ],
            options={"ordering": ["article_id"]},
        ),
        migrations.AddConstraint(
            model_name="repricerarticlerule",
            constraint=models.UniqueConstraint(
                fields=("rule", "article_id"),
                name="unique_repricer_rule_article",
            ),
        ),
        migrations.AddIndex(
            model_name="repricerarticlerule",
            index=models.Index(fields=["rule", "is_enabled"], name="repricer_article_enabled"),
        ),
        migrations.RunPython(create_article_rules, restore_shared_rule_fields),
        migrations.RemoveField(model_name="repricerrule", name="article_ids"),
        migrations.RemoveField(model_name="repricerrule", name="keep_discount"),
        migrations.RemoveField(model_name="repricerrule", name="max_change_percent"),
        migrations.RemoveField(model_name="repricerrule", name="max_price"),
        migrations.RemoveField(model_name="repricerrule", name="min_price"),
        migrations.RemoveField(model_name="repricerrule", name="price_step"),
        migrations.RemoveField(model_name="repricerrule", name="rounding"),
        migrations.RemoveField(model_name="repricerrule", name="strategy"),
        migrations.RemoveField(model_name="repricerrule", name="target_margin"),
    ]
