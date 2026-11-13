from rest_framework.views import exception_handler


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None
    request = context.get("request")
    detail = response.data.get("detail") if isinstance(response.data, dict) else response.data
    response.data = {
        "success": False,
        "error": str(detail or "Ошибка запроса"),
        "code": getattr(exc, "default_code", "api_error"),
        "request_id": getattr(request, "request_id", ""),
        "details": response.data,
    }
    return response

