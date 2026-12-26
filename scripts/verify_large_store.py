"""Read-only checks on the local --serve --scale profile (no calls to live WB)."""
from contextlib import closing
from datetime import date, timedelta
import argparse
import json
from pathlib import Path
import sqlite3

import requests


ROOT = Path(__file__).resolve().parents[1] / ".wb-sim" / "scale-1500"


def database(name):
    return closing(sqlite3.connect((ROOT / name).as_uri() + "?mode=ro", uri=True))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--annual", action="store_true", help="Also compute all 1500 SKU cost histories")
    args = parser.parse_args()
    with database("simulator.sqlite3") as db:
        state = json.loads(db.execute("SELECT value FROM state WHERE id=1").fetchone()[0])
        cabinet = state["cabinets"]["9001"]
        assert cabinet.get("scale") and len(cabinet["feedbacks"]) == 4500
        assert len(cabinet["products"]) == 1500 and len(cabinet["adverts"]) == 30
    with database("glado.sqlite3") as db:
        row = db.execute("""
            SELECT COUNT(*), COUNT(DISTINCT article_number_WB), COUNT(DISTINCT date),
                   MIN(date), MAX(date), SUM(total_num_orders), SUM(buyouts_num),
                   SUM(total_sum_orders), SUM(adv_expenses) FROM statistics_app_statics
        """).fetchone()
        print("rows, articles, days, dates, orders, buyouts, order value, advertising", row)
        assert row[:3] == (547500, 1500, 365)
    port = int(json.loads((ROOT / "run.json").read_text("utf8"))["frontend"].split(":")[-1])
    session = requests.Session()
    session.trust_env = False

    def request(path, payload=None):
        response = session.request("POST" if payload is not None else "GET",
                                   f"http://127.0.0.1:{port}/api/frontend/" + path,
                                   json=payload, timeout=100, allow_redirects=False)
        print(path, response.status_code, len(response.content), "bytes", round(response.elapsed.total_seconds(), 2), "s")
        if response.status_code != 200:
            print(response.json().get("error") if "json" in response.headers.get("Content-Type","") else "Non-JSON response")
            response.raise_for_status()
        return response.json()

    auth = request("auth/login/", {"username": "wb-sim", "password": "Glado-Simulator-123!"})
    session.headers["Authorization"] = "Bearer " + auth["auth"]["access"]
    token = request("bootstrap/")["options"]["tokens"][0]["id"]
    campaigns = request("tools/autobidder/campaigns/?token_id=" + str(token))
    assert len(campaigns["campaigns"]) == 30
    for article in ("310000", "311499"):
        item = request("product-cards/search/", {"cabinet": token, "article": article})
        assert str(item["product_card"]["nmID"]) == article
    period = {"date_start": row[3], "date_end": row[4]}
    for page, article in ((1, "310000"), (3650, "311499")):
        scope = {"scope": "all"} if page == 1 else {"token": str(token)}
        result = request("statistics/", {**scope, **period, "page": page})["result"]
        data = result["stats_data"]
        print("page", data["page"])
        assert data["page"]["total"] == row[0] and result["articles_count"] == 1500
        assert data["page"]["number"] == page and sum(map(len, data["daily_stats"].values())) == 150
        assert article in data["daily_stats"][row[3] if page == 1 else row[4]]
        metrics = data["totals"]["all"]
        for key, value in zip(("orders_count", "buyouts_count", "orders_sum", "ad_cost"), row[5:]):
            assert float(metrics[key]) == value, (key, metrics[key], value)
    end = date.fromisoformat(row[4])
    result = request("statistics/", {"token": str(token), "date_start": row[4], "date_end": row[4],
                                      "date_start_2": (end - timedelta(days=1)).isoformat(), "page": 4})["result"]
    first, second = [next(iter(result[key]["daily_stats"].values())) for key in ("stats_data", "stats_data_2")]
    assert len(first) == 150 and first.keys() == second.keys()
    summary = request("tools/unit-economics/summary/", {"token_id": token, "articles": "310000,310001,310002",
                                                        "date_from": row[3], "date_to": row[4]})
    profit = [float(entry["profit"]) for entry in summary["rows"]]
    print("profit", profit)
    assert min(profit) < 0 < max(profit)
    if args.annual:
        annual = request("tools/unit-economics/summary/", {"token_id": token, "date_from": row[3], "date_to": row[4]})
        assert len(annual["rows"]) == row[1]
        assert int(annual["summary"]["orders"]) == row[5]
        assert int(annual["summary"]["buyouts_num"]) == row[6]
        values = [float(entry["profit"]) for entry in annual["rows"]]
        print("profitable, unprofitable", sum(v > 0 for v in values), sum(v < 0 for v in values))
    print("LARGE STORE PASSED")


if __name__ == "__main__":
    main()
