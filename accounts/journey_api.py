"""Bounded first-party usage signals. Client events are not payment evidence."""
from django.http import JsonResponse
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from common.frontend_api import parse_payload
from common.wb_transport import simulator_url
from workspaces.services import get_primary_workspace_membership
from accounts.models import ProductJourneyEvent

EVENTS=frozenset({'first_report_viewed','value_explained','action_previewed','action_verified','checkout_opened'})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def journey_event(request):
    name=parse_payload(request).get('event')
    if not isinstance(name, str) or name not in EVENTS:
        return JsonResponse({'code':'invalid_event','error':'Неизвестное событие'}, status=400)
    membership=get_primary_workspace_membership(request.user)
    if not request.user.is_active or not membership:
        return JsonResponse({'code':'workspace_required'}, status=403)
    ProductJourneyEvent.objects.get_or_create(user=request.user, workspace=membership.workspace,
        event=name, day=timezone.localdate(), defaults={'is_demo':bool(simulator_url())})
    return JsonResponse({'success':True})
