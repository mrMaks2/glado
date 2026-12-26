from django.db import migrations


def historical_user_display_name(user, user_id):
    """Build a name without calling methods absent from historical models."""
    full_name = " ".join(
        part.strip()
        for part in (
            getattr(user, "first_name", "") or "",
            getattr(user, "last_name", "") or "",
        )
        if part.strip()
    )
    return (
        full_name
        or getattr(user, "email", "")
        or getattr(user, "username", "")
        or f"Пользователь {user_id}"
    )[:180]


def backfill_catalog(apps, schema_editor):
    UserWBToken = apps.get_model("api_tokens", "UserWBToken")
    Organization = apps.get_model("workspaces", "Organization")
    Workspace = apps.get_model("workspaces", "Workspace")
    Membership = apps.get_model("workspaces", "Membership")
    MarketplaceCabinet = apps.get_model("catalog", "MarketplaceCabinet")
    Product = apps.get_model("catalog", "Product")
    CabinetProduct = apps.get_model("catalog", "CabinetProduct")
    SyncState = apps.get_model("catalog", "SyncState")
    Statics = apps.get_model("statistics_app", "Statics")

    status_map = {"pending": "pending", "running": "syncing", "completed": "ready", "failed": "error"}
    for token in UserWBToken.objects.select_related("user").iterator():
        membership = Membership.objects.filter(user_id=token.user_id, is_active=True).order_by("id").first()
        if membership:
            workspace = Workspace.objects.get(pk=membership.workspace_id)
        else:
            organization = Organization.objects.create(
                owner_id=token.user_id,
                name=historical_user_display_name(token.user, token.user_id),
            )
            workspace = Workspace.objects.create(
                organization_id=organization.id,
                name="Основное пространство",
                slug=f"user-{token.user_id}",
                timezone="Europe/Moscow",
                is_active=True,
            )
            Membership.objects.create(workspace_id=workspace.id, user_id=token.user_id, role="owner", is_active=True)

        cabinet, _ = MarketplaceCabinet.objects.update_or_create(
            token_id=token.id,
            defaults={
                "workspace_id": workspace.id,
                "name": token.token_name,
                "seller_id": token.seller_id,
                "marketplace": "wildberries",
                "status": status_map.get(token.initial_sync_status, "pending"),
                "is_active": token.is_active and token.deleted_at is None,
                "last_synced_at": token.articles_synced_at,
            },
        )
        for raw_article in token.articul_numbers or []:
            article_id = str(raw_article).strip()
            if not article_id:
                continue
            latest = (
                Statics.objects.filter(user_id=token.user_id, token_id=token.id, article_number_WB=article_id)
                .order_by("-date")
                .first()
            )
            product, _ = Product.objects.update_or_create(
                marketplace="wildberries",
                external_id=article_id,
                defaults={"title": latest.product_name if latest else ""},
            )
            CabinetProduct.objects.update_or_create(
                cabinet_id=cabinet.id,
                product_id=product.id,
                defaults={"vendor_code": latest.article_number_seller if latest else "", "is_active": True},
            )
        SyncState.objects.update_or_create(
            cabinet_id=cabinet.id,
            entity_type="products",
            defaults={
                "status": "success" if token.initial_sync_status == "completed" else status_map.get(token.initial_sync_status, "pending"),
                "last_attempt_at": token.updated_at,
                "last_success_at": token.articles_synced_at,
                "retryable": True,
                "metadata": {"products_count": len(token.articul_numbers or [])},
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0002_initial"),
        ("statistics_app", "0003_statics_comments"),
    ]

    operations = [migrations.RunPython(backfill_catalog, migrations.RunPython.noop)]
