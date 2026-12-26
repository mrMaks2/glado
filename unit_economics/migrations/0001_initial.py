# Generated manually for GlaDO local tools.

import decimal

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("accounts", "0008_alter_user_options_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="ProductCost",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("article_number", models.CharField(max_length=100, verbose_name="Артикул WB")),
                ("cost_price", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=12, verbose_name="Себестоимость")),
                ("packaging_cost", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=12, verbose_name="Упаковка")),
                ("other_cost", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=12, verbose_name="Прочие расходы")),
                ("tax_rate", models.DecimalField(decimal_places=2, default=decimal.Decimal("6.00"), max_digits=5, verbose_name="Налог, %")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="product_costs", to="accounts.user")),
            ],
            options={
                "verbose_name": "Себестоимость товара",
                "verbose_name_plural": "Себестоимость товаров",
                "unique_together": {("user", "article_number")},
            },
        ),
        migrations.AddIndex(
            model_name="productcost",
            index=models.Index(fields=["user", "article_number"], name="unit_econom_user_id_87d78b_idx"),
        ),
    ]
