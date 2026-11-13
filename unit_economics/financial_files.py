"""Bounded local imports. Mapping is reviewed before any ledger mutation."""

import csv
import json
import re
from datetime import date, datetime
from io import BytesIO, StringIO
from zipfile import BadZipFile, ZipFile

from django.core.exceptions import ValidationError
from openpyxl import load_workbook

from .financial_reports import FIELDS


COLUMNS = {
    "rrdId": ("rrd_id", "Номер строки", "Номер строки отчета"),
    "rrDate": ("rr_dt", "Дата операции", "Дата отчета"),
    "nmId": ("nm_id", "Код номенклатуры", "Артикул WB"),
    "docTypeName": ("doc_type_name", "Тип документа"),
    "sellerOperName": ("supplier_oper_name", "Обоснование для оплаты"),
    "quantity": ("Количество", "Кол-во"),
    "saleDt": ("sale_dt", "Дата продажи"),
    "shkId": ("shk_id", "ШК"),
    "originalSaleDate": ("Дата исходной продажи",),
    "returnRestocked": ("Возврат на склад",),
    "currency": ("currency_name", "Валюта"),
    "forPay": ("ppvz_for_pay", "К перечислению Продавцу за реализованный Товар"),
    "retailAmount": ("retail_amount", "Вайлдберриз реализовал Товар (Пр)"),
    "deliveryService": ("delivery_rub", "Услуги по доставке товара покупателю"),
    "storageFee": ("storage_fee", "Стоимость хранения"),
    "paidAcceptance": ("paid_acceptance", "Платная приемка"),
    "penalty": ("Общая сумма штрафов",),
    "deduction": ("Удержания",),
    "additionalPayment": ("additional_payment", "Доплаты", "Доплаты за лояльность"),
}


def _key(value):
    return re.sub(r"[^\w]", "", str(value).lower().replace("ё", "е"))


def read_file(upload):
    if upload.size > 5_000_000:
        raise ValidationError("Размер файла должен быть не больше 5 МБ.")
    raw = upload.read()
    suffix = upload.name.lower().rsplit(".", 1)[-1]
    if suffix == "json":
        parsed = json.loads(raw.decode("utf-8-sig"))
        rows = parsed if isinstance(parsed, list) else parsed.get("rows")
    elif suffix == "csv":
        try:
            content = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            content = raw.decode("cp1251")
        try:
            dialect = csv.Sniffer().sniff(content[:16000], delimiters=";,\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(StringIO(content), dialect=dialect)
        if (
            not reader.fieldnames
            or len(set(reader.fieldnames)) != len(reader.fieldnames)
            or any(not name for name in reader.fieldnames)
        ):
            raise ValidationError(
                "Названия колонок CSV должны быть заполнены и уникальны."
            )
        rows = []
        for row in reader:
            if len(rows) >= 10000 or None in row:
                raise ValidationError(
                    "Некорректная структура CSV или больше 10000 строк."
                )
            rows.append(row)
    elif suffix == "xlsx":
        try:
            with ZipFile(BytesIO(raw)) as archive:
                if sum(info.file_size for info in archive.infolist()) > 30_000_000:
                    raise ValidationError("Слишком большой распакованный Excel.")
            workbook = load_workbook(BytesIO(raw), read_only=True, data_only=True)
            try:
                sheet = workbook.worksheets[0]
                if sheet.max_row and sheet.max_row > 10001:
                    raise ValidationError(
                        "В листе Excel больше 10000 строк данных. Удалите пустые строки вне таблицы или разделите файл."
                    )
                if sheet.max_column and sheet.max_column > 250:
                    raise ValidationError("В файле больше 250 колонок.")
                iterator = sheet.iter_rows(values_only=True)
                header = next(iterator, None)
                if not header:
                    raise ValidationError("Excel пуст.")
                names = [str(value or "").strip() for value in header]
                if len(set(names)) != len(names):
                    raise ValidationError(
                        "Названия колонок Excel должны быть уникальными."
                    )
                rows = []
                for values in iterator:
                    if not any(value is not None for value in values):
                        continue
                    if len(rows) >= 10000:
                        raise ValidationError("В файле больше 10000 строк.")
                    rows.append(
                        {
                            name: value.isoformat()
                            if isinstance(value, (date, datetime))
                            else value
                            for name, value in zip(names, values)
                        }
                    )
            finally:
                workbook.close()
        except (BadZipFile, KeyError) as exc:
            raise ValidationError("Некорректный XLSX.") from exc
    else:
        raise ValidationError(
            "Поддерживаются XLSX, CSV и JSON. Сохраните старый XLS в XLSX."
        )
    if (
        not isinstance(rows, list)
        or not rows
        or len(rows) > 10000
        or any(not isinstance(row, dict) for row in rows)
    ):
        raise ValidationError("Файл должен содержать 1–10000 строк.")
    if len({key for row in rows for key in row}) > 250:
        raise ValidationError("В файле больше 250 колонок.")
    return rows


def suggest_mapping(rows):
    columns = list(dict.fromkeys(key for row in rows for key in row))
    return {
        target: next(
            (
                column
                for column in columns
                if _key(column) in {_key(target), *(_key(alias) for alias in aliases)}
            ),
            "",
        )
        for target, aliases in COLUMNS.items()
    }


def map_rows(rows, mapping):
    if not isinstance(mapping, dict) or set(mapping) - set(COLUMNS):
        raise ValidationError("Некорректное соответствие колонок.")
    columns = {key for row in rows for key in row}
    selected = [value for value in mapping.values() if value]
    if any(value not in columns for value in selected) or len(selected) != len(
        set(selected)
    ):
        raise ValidationError("Каждой колонке назначьте одно поле.")
    if any(not mapping.get(key) for key in ("rrdId", "rrDate")):
        raise ValidationError("Укажите номер строки и дату операции.")
    money = {aliases[0] for aliases in FIELDS.values()}
    result = []
    for source in rows:
        row = {}
        for target, column in mapping.items():
            if not column:
                continue
            value = source.get(column)
            if target in money or target in ("rrdId", "nmId", "quantity", "shkId"):
                if isinstance(value, str):
                    value = (
                        value.strip()
                        .replace("\u00a0", "")
                        .replace(" ", "")
                        .replace(",", ".")
                    )
                if target in ("rrdId", "nmId", "shkId") and value not in (None, ""):
                    if (
                        isinstance(value, (int, float))
                        and abs(value) > 9007199254740991
                    ):
                        raise ValidationError(
                            "Большие идентификаторы сохраните в Excel как текст: числовая ячейка могла потерять точность."
                        )
                    from decimal import Decimal

                    amount = Decimal(str(value))
                    if not amount.is_finite() or amount != amount.to_integral_value():
                        raise ValidationError("Идентификатор должен быть целым числом.")
                    value = str(int(amount))
            if target in ("rrDate", "saleDt", "originalSaleDate") and isinstance(
                value, str
            ):
                value = value.strip()
                try:
                    value = datetime.strptime(value, "%d.%m.%Y").date().isoformat()
                except ValueError:
                    pass
            if target == "returnRestocked":
                value = (
                    str(value).strip().lower() in ("да", "true", "1")
                    if value not in (None, "")
                    else None
                )
            row[target] = value
        row["_source"] = source
        result.append(row)
    return result
