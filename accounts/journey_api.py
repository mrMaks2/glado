"""Bounded first-party usage signals. Client events are not payment evidence."""
from django.http import JsonResponse
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from common.frontend_api import parse_payload
from common.wb_transport import simulator_url
from workspaces.services import get_primary_workspace_membership
from accounts.models import ProductJourneyEvent
from accounts.journey import CLIENT_EVENTS, PUBLIC_EVENTS, visit_hash
import math
import re

EVENTS=CLIENT_EVENTS


def _rate_count(key, timeout):
    """Return a bounded cache counter, or None when the cache is unavailable.

    Analytics must never turn a cache outage into a 500.  The event itself is
    already deduplicated by the database, and the caller can keep the primary
    request useful while the optional rate limiter is unavailable.
    """
    from django.core.cache import cache

    try:
        added = cache.add(key, 1, timeout=timeout)
        if added is True:
            return 1
        count = cache.incr(key)
        if isinstance(count, int) and not isinstance(count, bool):
            return count
        # django-redis with IGNORE_EXCEPTIONS may return None for an outage.
        return None
    except Exception:
        return None


@api_view(['POST'])
@permission_classes([AllowAny])
def journey_event(request):
    payload=parse_payload(request)
    name=payload.get('event')
    if not isinstance(name, str) or name not in EVENTS:
        return JsonResponse({'code':'invalid_event','error':'Неизвестное событие'}, status=400)
    if set(payload) != {'event'}:
        return JsonResponse({'code':'invalid_payload'}, status=400)
    visitor=visit_hash(request)
    if not visitor:
        return JsonResponse({'success':True,'recorded':False})
    if not request.user.is_authenticated:
        if name not in PUBLIC_EVENTS:
            return JsonResponse({'code':'authentication_required'},status=403)
        from django.utils.crypto import salted_hmac
        address=salted_hmac('journey-rate',request.META.get('REMOTE_ADDR',''),algorithm='sha256').hexdigest()
        key='journey-public-rate:'+address
        from django.core.cache import cache
        count = _rate_count(key, 60)
        if count is not None and count > 30:
            return JsonResponse({'code':'rate_limited'},status=429)
        ProductJourneyEvent.objects.get_or_create(user=None,visit_hash=visitor,event=name,day=timezone.localdate(),defaults={'source':'client','is_demo':bool(simulator_url())})
        return JsonResponse({'success':True,'recorded':True})
    if request.user.is_staff or request.user.is_superuser:
        return JsonResponse({"success":True,"recorded":False})
    membership=get_primary_workspace_membership(request.user)
    if not request.user.is_active or not membership:
        return JsonResponse({'code':'workspace_required'}, status=403)
    ProductJourneyEvent.objects.get_or_create(user=request.user, workspace=membership.workspace,
        event=name, day=timezone.localdate(), defaults={'is_demo':bool(simulator_url()),'source':'client','visit_hash':''})
    return JsonResponse({'success':True})


@api_view(['POST'])
@permission_classes([AllowAny])
def web_vital(request):
    if not visit_hash(request):
        return JsonResponse({'success':True,'recorded':False})
    payload=parse_payload(request)
    if set(payload) != {'sample_id','metric','value','device'}:
        return JsonResponse({'code':'invalid_payload'},status=400)
    metric=payload['metric']; value=payload['value']; sample=payload['sample_id']
    if (not isinstance(metric,str) or not isinstance(payload['device'],str)
        or metric not in {'LCP','CLS','INP'} or payload['device'] not in {'mobile','desktop'}
        or not isinstance(sample,str) or not re.fullmatch(r'[A-Za-z0-9-]{8,96}',sample)
        or isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value)
        or not 0 <= value <= (1000 if metric=='CLS' else 600000)):
        return JsonResponse({'code':'invalid_metric'},status=400)
    # Bounded per consenting visit, no URL, IP, user or report content stored.
    key='vitals-rate:'+visit_hash(request)
    count = _rate_count(key, 60)
    if count is not None and count > 30:
        return JsonResponse({'code':'rate_limited'},status=429)
    from accounts.models import WebVitalSample
    WebVitalSample.objects.update_or_create(sample_id=sample,metric=metric,defaults={'value':value,'device':payload['device'],'day':timezone.localdate()})
    return JsonResponse({'success':True,'recorded':True})
