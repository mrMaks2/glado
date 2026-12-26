import decimal

import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("unit_economics", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="productcost",
            name="logistics_cost",
            field=models.DecimalField(
                decimal_places=2,
                default=decimal.Decimal("0.00"),
                max_digits=12,
                validators=[django.core.validators.MinValueValidator(decimal.Decimal("0.00"))],
                verbose_name="Логистика на выкуп",
            ),
        ),
        migrations.AddField(
            model_name="productcost",
            name="paid_acceptance_cost",
            field=models.DecimalField(
                decimal_places=2,
                default=decimal.Decimal("0.00"),
                max_digits=12,
                validators=[django.core.validators.MinValueValidator(decimal.Decimal("0.00"))],
                verbose_name="Платная приёмка на выкуп",
            ),
        ),
        migrations.AddField(
            model_name="productcost",
            name="penalty_cost",
            field=models.DecimalField(
                decimal_places=2,
                default=decimal.Decimal("0.00"),
                max_digits=12,
                validators=[django.core.validators.MinValueValidator(decimal.Decimal("0.00"))],
                verbose_name="Штрафы на выкуп",
            ),
        ),
        migrations.AddField(
            model_name="productcost",
            name="storage_cost",
            field=models.DecimalField(
                decimal_places=2,
                default=decimal.Decimal("0.00"),
                max_digits=12,
                validators=[django.core.validators.MinValueValidator(decimal.Decimal("0.00"))],
                verbose_name="Хранение на выкуп",
            ),
        ),
        migrations.AddField(
            model_name="productcost",
            name="wb_commission_rate",
            field=models.DecimalField(
                decimal_places=2,
                default=decimal.Decimal("0.00"),
                max_digits=5,
                validators=[
                    django.core.validators.MinValueValidator(decimal.Decimal("0.00")),
                    django.core.validators.MaxValueValidator(decimal.Decimal("100.00")),
                ],
                verbose_name="Комиссия WB, %",
            ),
        ),
    ]
