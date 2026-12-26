from threading import Lock

from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated

from common.wb_api import WBAPIError
from .client import SandboxError
from .services import synchronize
from .scenarios import Exercises, results


# The local profile runs in a single process. Serialize read-check-create to
# prevent two tabs from sending the same batch to WB.
_busy = Lock()


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def sandbox_api(request):
    action = request.data.get("action") if isinstance(request.data, dict) else None
    if action not in ("refresh", "seed", "orders", "price", "reply"):
        return JsonResponse({"success": False, "error": "Выберите действие."}, status=400)
    if not _busy.acquire(blocking=False):
        return JsonResponse({"success": False, "error": "Уже идёт синхронизация. Обновите через минуту."}, status=409)
    try:
        token = request.user.wb_tokens.filter(token_type="test", deleted_at__isnull=True, is_active=True).first()
        if not token:
            raise SandboxError("Подключите тестовый токен WB при запуске сервера.", 400)
        if action in ("orders", "price", "reply"):
            if request.data.get("confirmed") is not True:
                raise SandboxError("Подтвердите действие в песочнице.", 400)
            exercises = Exercises(token, log=lambda _: None)
            {"orders": exercises.orders, "price": exercises.price, "reply": exercises.reply}[action]()
        items = synchronize(request.user, seed=action == "seed")
        checks = results(token)
        public = {key: checks[key] for key in ("orders", "warehouse", "stock", "statuses", "changed",
                                               "restored", "answered", "checked_at") if key in checks}
        response = JsonResponse({"success": True, "items": items, "checks": public, "checked_at": timezone.now()})
        response["Cache-Control"] = "private, no-store"
        return response
    except SandboxError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=exc.status)
    except (ValidationError, WBAPIError):
        return JsonResponse({"success": False, "error": "Не удалось обновить каталог из песочницы WB."}, status=502)
    finally:
        _busy.release()


class PreviewOnly:
    """Reject automation or apply requests before any task can be queued."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        from common.frontend_api import parse_payload

        name = request.resolver_match.url_name
        if request.method != "POST" or name not in ("repricer_run", "feedback_run", "repricer_rules", "feedback_rules"):
            return None
        data = parse_payload(request) if request.content_type == "application/json" else {}
        if isinstance(data, dict) and request.content_type == "application/json":
            if name.endswith("_run") and data.get("dry_run") is True:
                return None
            if name.endswith("_rules") and data.get("is_enabled", False) is False:
                return None
        return JsonResponse({"success": False, "error": "В песочнице доступен только предпросмотр."}, status=403)
