"""Milestones from persisted integration state, never from a browser claim."""
from django.db.models.signals import post_save
from django.dispatch import receiver
from api_tokens.models import UserWBToken
from workspaces.models import AutomationRun
from accounts.journey import record_server_event


@receiver(post_save, sender=UserWBToken, dispatch_uid='journey_token_milestones')
def token_milestone(sender, instance, created, raw=False, **kwargs):
    if raw or not instance.pk:
        return
    if created and instance.seller_id:
        record_server_event(instance.user, 'cabinet_connected')
    if instance.initial_sync_status == 'completed':
        record_server_event(instance.user, 'sync_ready')


@receiver(post_save, sender=AutomationRun, dispatch_uid='journey_confirmed_action')
def action_milestone(sender, instance, raw=False, **kwargs):
    if raw or instance.status != 'applied' or instance.policy.automation_type not in {'repricer','autobidder'}:
        return
    actor=instance.actor or instance.policy.workspace.organization.owner
    if actor:
        record_server_event(actor,'verified_action',workspace=instance.policy.workspace)
