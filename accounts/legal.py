"""Versioned contract bundle shared by signup, checkout and public prerender."""
import hashlib
import json
from copy import deepcopy
from pathlib import Path

VERSION = "2026-12-20.1"
ROOT = Path(__file__).with_name("legal_documents")
DOCUMENTS = {
    "agreement": ("user-agreement.html", "Пользовательское соглашение", "/polzovatelskoe-soglashenie/"),
    "privacy": ("privacy-policy.html", "Политика конфиденциальности", "/politika-konfidencialnosti/"),
    "payment": ("payment-policy.html", "Оплата и возврат", "/politika-oplati-i-vozvrata/"),
    "processing": ("data-processing.html", "Поручение обработки данных", "/poruchenie-obrabotki-dannyh/"),
}


def contract_bundle():
    documents = {}
    for key, (filename, title, url) in DOCUMENTS.items():
        html = (ROOT / filename).read_text(encoding="utf-8").replace("\r\n", "\n")
        documents[key] = {"title": title, "url": url, "html": html,
                          "sha256": hashlib.sha256(html.encode()).hexdigest()}
    bundle = {"version": VERSION, "operator": json.loads((ROOT / "operator.json").read_text(encoding="utf-8")),
              "documents": documents}
    encoded = json.dumps(bundle, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    bundle["digest"] = hashlib.sha256(encoded).hexdigest()
    return bundle


def public_manifest():
    bundle = contract_bundle()
    for document in bundle["documents"].values():
        document.pop("html")
    return bundle


def validate_acceptance(data):
    from django.core.exceptions import ValidationError

    bundle = public_manifest()
    if data.get("legal_version") != bundle["version"] or data.get("legal_digest") != bundle["digest"]:
        raise ValidationError("Условия обновились. Откройте актуальные документы и подтвердите их заново.")
    if data.get("business_use") not in (True, "true", "1", "on"):
        raise ValidationError("Подтвердите предпринимательскую цель и полномочия пользователя.")
    if data.get("user_agreement") not in (True, "true", "1", "on"):
        raise ValidationError("Подтвердите принятие действующих условий.")


def acceptance_snapshot(request, *, plan=None):
    from django.utils import timezone
    from .plans import CATALOG_VERSION

    snapshot = contract_bundle()
    snapshot["acceptance"] = {
        "at": timezone.now().isoformat(),
        "actor_id": getattr(request.user, "pk", None),
        "business_use": True,
        "ip": request.META.get("REMOTE_ADDR") or None,
        "user_agent": (request.META.get("HTTP_USER_AGENT") or "")[:1000],
    }
    if plan is not None:
        snapshot["catalog_version"] = CATALOG_VERSION
        snapshot["plan"] = deepcopy(plan)
        if isinstance(snapshot["plan"].get("features"), set):
            snapshot["plan"]["features"] = sorted(snapshot["plan"]["features"])
    return snapshot


def legal_launch_ready():
    from django.conf import settings

    processors = public_manifest()["operator"].get("processors", [])
    roles = {role for item in processors if item.get("country") == "RU" and item.get("name")
             and item.get("location") for role in item.get("roles", [])}
    required_roles = {"hosting", "email", "backup"}
    if settings.SENTRY_DSN and settings.ERROR_REPORTING_VERIFIED:
        required_roles.add("error_reporting")
    return bool(
        settings.LEGAL_OPERATOR_VERIFIED and settings.PD_OPERATOR_NOTICE_VERIFIED
        and settings.DATA_LOCALIZATION_VERIFIED and settings.DATA_RETENTION_VERIFIED
        and required_roles.issubset(roles)
    )


def registration_available():
    from django.conf import settings
    from common.wb_transport import simulator_url

    # Simulator is forbidden by the production configuration audit.
    return bool(settings.REGISTRATION_ENABLED and (settings.DEBUG or simulator_url() or legal_launch_ready()))
