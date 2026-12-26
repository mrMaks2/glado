"""One WB warehouse export per cabinet. Each action has its own Basic quota."""
import hashlib
import time
from uuid import UUID, uuid4

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils import timezone

from common.wb_api import (
    WBAPIError, WAREHOUSE_REPORT_URL, inspect_wb_token_permissions,
    validate_glado_wb_token, wb_request,
)
from common.wb_transport import simulator_url, wb_access

PARAMS = {
    "locale": "ru", "groupByNm": "true", "groupBySa": "true",
    "groupBySubject": "true", "groupByBrand": "true",
    "groupBySize": "true", "groupByBarcode": "true",
}
INTERVAL = 900
TTL = 7200
NO_DETAIL = "Без разбивки WB"


class ReportError(ValueError):
    """Only public, credential-free messages may reach the task result."""


class ReportPending(Exception):
    """Release the worker until the next permitted check."""


def _positive_id(value):
    if not isinstance(value, (str, int)) or not str(value).isdecimal() or int(value) <= 0:
        raise ReportError("В отчёте WB отсутствует артикул. Проверьте выгрузку.")
    return int(value)


def normalize(rows, article_ids):
    if not isinstance(rows, list):
        raise ReportError("Получен неизвестный формат остатков WB.")
    allowed = set(map(int, article_ids))
    output = []
    for item in rows:
        if not isinstance(item, dict):
            raise ReportError("Некорректная строка отчёта WB.")
        nm = _positive_id(item.get("nmId") or item.get("nmID"))
        if nm not in allowed:
            continue
        warehouses = item.get("warehouses")
        if not isinstance(warehouses, list):
            raise ReportError("В отчёте WB отсутствует разбивка остатков.")
        total, places = None, {}
        for warehouse in warehouses:
            if not isinstance(warehouse, dict):
                raise ReportError("Не удалось прочитать склад WB.")
            raw_name = warehouse.get("warehouseName")
            name = " ".join(raw_name.split()) if isinstance(raw_name, str) else ""
            amount = warehouse.get("quantity")
            if not name or type(amount) is not int or amount < 0:
                raise ReportError("В отчёте WB нет названия склада или количества.")
            label = name.casefold().replace("ё", "е")
            if label.startswith(("в пути", "to the client", "from the client", "in transit")):
                continue
            if label.startswith(("всего", "итого", "total in warehouse")):
                if total is not None and total != amount:
                    raise ReportError("Итоги WB различаются. Сверьте остатки в кабинете.")
                total = amount
                continue
            places[name] = places.get(name, 0) + amount
        # The total is a control value, never another warehouse. WB may
        # aggregate some regions or omit the detailed split altogether.
        if total is not None:
            detail = sum(places.values())
            if detail > total:
                raise ReportError("Сумма по складам выше итога WB. Проверьте разбивку в отчёте.")
            if detail < total or not places:
                places[NO_DETAIL] = total - detail
        for name, quantity in places.items():
            output.append({
                "nmId": nm, "warehouseName": name, "quantity": quantity, "quantityFull": quantity,
                "supplierArticle": item.get("vendorCode") or "",
                "barcode": item.get("barcode") or "", "techSize": item.get("techSize") or "",
                "subject": item.get("subjectName") or "", "category": item.get("subjectName") or "",
                "brand": item.get("brand") or "",
            })
    if not output:
        raise ReportError("WB не вернул остатков по рабочему каталогу. Отсутствие данных не означает нулевой запас.")
    return output


def _get(token, path="", **kwargs):
    try:
        return wb_request("GET", WAREHOUSE_REPORT_URL + path, token, use_cache=False,
                          max_retries=1, slot_wait=0, **kwargs)
    except WBAPIError as exc:
        if exc.status_code == 429:
            wait = (exc.payload or {}).get("retry_after") if isinstance(exc.payload, dict) else None
            delay = int(wait) if str(wait).isdecimal() else INTERVAL
            raise ReportPending(max(5, min(TTL, delay + 1))) from None
        message = {
            401: "WB отклонил токен. Проверьте срок действия в кабинете.",
            402: "WB ограничил доступ к отчёту по условиям оплаты.",
            403: "WB не разрешил отчёт. Проверьте категорию «Аналитика» и доступ к методу.",
            404: "Задание WB не найдено или удалено. Сформируйте отчёт заново.",
        }.get(exc.status_code, "WB не отдал отчёт об остатках. Попробуйте позже.")
        raise ReportError(message) from None


def _data(response):
    if not isinstance(response, dict) or not isinstance(response.get("data"), dict):
        raise ReportError("WB вернул некорректное состояние задания.")
    return response["data"]


def load_report(token, cabinet, article_ids, *, on_download=None):
    if not token:
        raise ReportError("Требуется действующий Базовый токен WB.")
    if not wb_access():
        raise ReportError("Чтение WB сейчас отключено. Для закупки можно ввести запас вручную.")
    sim = simulator_url()
    try:
        info = inspect_wb_token_permissions(token) if sim else validate_glado_wb_token(token, require_full_access=False)
    except ValidationError:
        raise ReportError("Проверьте тип и срок действия Базового токена WB.") from None
    if "Аналитика" not in info["categories"]:
        raise ReportError("Для остатков нужна категория «Аналитика» с правом чтения.")
    if not article_ids:
        raise ReportError("В рабочем каталоге нет артикулов. Проверьте право чтения «Контента» и загрузку карточек.")
    scope = hashlib.sha256(f"{sim}:{cabinet}:{token}:{sorted(map(str, article_ids))}".encode()).hexdigest()
    key = "wb:warehouse:v1:" + scope
    lock, owner = key + ":lock", uuid4().hex
    if not cache.add(lock, owner, timeout=180):
        raise ReportPending(10)
    try:
        state = cache.get(key)
        if not state:
            report = _data(_get(token, params=PARAMS))
            try:
                task_id = str(UUID(str(report.get("taskId"))))
            except ValueError:
                raise ReportError("WB не вернул идентификатор отчёта.") from None
            state = {"id": task_id, "created": time.time()}
            cache.set(key, state, timeout=TTL)
            if not sim:
                raise ReportPending(8)
        if "rows" in state:
            return state["rows"]
        path = "/tasks/" + state["id"]
        if not state.get("ready"):
            try:
                status = _data(_get(token, path + "/status"))
            except ReportError:
                cache.delete(key)
                raise
            if status.get("id") and str(status["id"]).lower() != state["id"]:
                cache.delete(key)
                raise ReportError("Получен статус другого задания WB.")
            stage = str(status.get("status", "")).lower()
            if stage in {"new", "processing"}:
                if time.time() - state["created"] + INTERVAL >= TTL:
                    cache.delete(key)
                    raise ReportError("WB не успел подготовить отчёт. Сформируйте его заново.")
                raise ReportPending(INTERVAL + 1)
            if stage != "done":
                cache.delete(key)
                raise ReportError("Задание WB отменено, устарело или недоступно. Запросите новый отчёт.")
            state["ready"] = True
            cache.set(key, state, timeout=TTL)
        try:
            rows = normalize(_get(token, path + "/download", expected=(200, 204)) or [], article_ids)
        except ReportError:
            cache.delete(key)
            raise
        acquired = timezone.now()
        rows[0]["received_at"] = acquired.isoformat()
        cache.set(key, {"rows": rows}, timeout=INTERVAL)
        if on_download:
            on_download(rows, acquired)
        return rows
    finally:
        if cache.get(lock) == owner:
            cache.delete(lock)
