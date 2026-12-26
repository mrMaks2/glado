"""Explicitly imported only by the isolated smoke-test worker."""

from glado_project.celery import app
from monitoring.broker import observe_wb_response


@app.task(name="common.monitoring_smoke_success")
def success():
    observe_wb_response(
        "https://content-api.wildberries.ru/content/v2/get/cards/list", 200
    )
    return "ok"


@app.task(name="common.monitoring_smoke_failure")
def failure():
    raise RuntimeError("Intentional isolated monitoring smoke failure")
