"""Verify every local endpoint, round-robin behaviour and the actual parser."""
import argparse
from contextlib import redirect_stdout
import csv
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import tempfile
import time

from .proxy_pool import ADDRESSES, DEFAULT_ORIGIN, DEFAULT_PORT, LOCAL, PEER, SEARCH, STORE


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def request(host, port, target, *, method="GET", headers=None):
    connection = HTTPConnection(host, port, timeout=10)
    try:
        connection.request(method, target, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.getheader(PEER), response.read()
    finally:
        connection.close()


def verify_wire(port, origin_port, directory):
    base = f"http://{LOCAL}:{origin_port}"
    url = SEARCH + "?query=fixture&page=1"
    output = []
    for ip in ADDRESSES:
        start = time.perf_counter()
        status, peer, body = request(ip, port, base + url, headers={"X-Forwarded-For": "192.0.2.1"})
        require(status == 200 and peer == ip, f"TCP source mismatch at {ip}")
        ids = [row["id"] for row in json.loads(body)["data"]["products"]]
        require(ids == [101, 102, 201, 202], "Unexpected search results")
        output.append([f"http://{ip}:{port}", peer, status, len(ids), round(1000 * (time.perf_counter()-start), 2)])
    seen = []
    for i in range(len(ADDRESSES)*2 + 1):
        status, peer, body = request(LOCAL, port, url if i % 2 == 0 else STORE + "9001")
        require(status == 200 and peer in ADDRESSES, "Rotation failed")
        if i % 2:
            require(b"<!doctype" in body, "Not a seller page")
        else:
            require(json.loads(body)["products"][0]["id"] == 101, "Search parsing failed")
        seen.append(peer)
    index = ADDRESSES.index(seen[0])
    require(all(ip == ADDRESSES[(index+i) % len(ADDRESSES)] for i, ip in enumerate(seen)),
            "Rotation interrupted. Run without other traffic.")
    for method, target, headers in [
        ("GET", "http://example.invalid"+url, {}), ("CONNECT", "example.invalid:443", {}),
        ("GET", "/control/state", {}), ("POST", SEARCH, {}),
        ("GET", SEARCH, {"Authorization": "blocked-placeholder"}),
        ("GET", SEARCH, {"Cookie": "blocked-placeholder"}),
    ]:
        status, peer, _ = request(LOCAL, port, target, method=method, headers=headers)
        require(status in (403, 405) and not peer, f"Unexpected routing of {target}")
    with (directory / "verified.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["proxy", "observed_tcp_peer", "http_status", "products", "elapsed_ms"])
        writer.writerows(output)
    (directory / "rotation.txt").write_text("\n".join(seen)+"\n", encoding="utf-8")
    return {"working_endpoints": len(output), "unique_local_tcp_peers": len(set(seen)),
            "rotation_requests": len(seen), "full_rounds": 2, "order_verified": True,
            "forbidden_routes_rejected": 6, "external_ips": 0, "scope": "local fixture only"}


def verify_application(port):
    """Dedicated process and fresh fixture DB. No access to an existing GlaDO environment."""
    import django
    with tempfile.TemporaryDirectory(prefix="glado-proxy-check-") as directory:
        db = Path(directory) / "check.sqlite3"
        base = f"http://{LOCAL}:{port}"
        os.environ.update({
            "DJANGO_SETTINGS_MODULE": "wb_simulator.settings",
            "USE_SQLITE_DATABASE": "True", "SQLITE_DATABASE_NAME": str(db),
            "WB_SIMULATOR_URL": base, "WB_SIMULATOR_PUBLIC_URL": base,
            "WB_SIMULATOR_ALLOWED_HOSTS": LOCAL, "WB_SIMULATOR_SMTP_CAPTURE": "",
            "USE_LOCMEM_CACHE": "True", "NO_PROXY": "*", "no_proxy": "*",
            "CELERY_BROKER_URL": "memory://", "CELERY_RESULT_BACKEND": "cache+memory://",
            "CELERY_TASK_ALWAYS_EAGER": "True", "DEBUG": "True",
            "CHROME_USER_DATA_DIR": "", "WB_BROWSER_PROFILE_DIR": "",
        })
        django.setup()
        from django.core.management import call_command
        from django.db import connections
        from datetime import timedelta
        from django.utils import timezone
        from accounts.models import ResourceReservation, Subscription, User
        from api_tokens.models import UserWBToken
        from wb_simulator.tokens import issue_token
        from common.wb_dom_access import parse_wb_dom_prices
        from search_tools.services import find_article_rank
        require(Path(connections["default"].settings_dict["NAME"]) == db, "Fixture DB required")
        try:
            with redirect_stdout(io.StringIO()):
                call_command("migrate", interactive=False, verbosity=0)
            # The proxy accepts public fixture reads only. Do not initialize
            # private seller APIs or send a credential across the network.
            user = User.objects.create_user(username="pool-test")
            Subscription.objects.create(user=user, plan="trial", is_active=True,
                                        end_date=timezone.now() + timedelta(days=14))
            token = UserWBToken.objects.create(
                user=user, token_name="Local fixture", wb_api_token=issue_token(9001),
                seller_id="9001", token_type="test", initial_sync_status="completed")
            rank = find_article_rank("футболка", "101", max_pages=1, billing_token=token)["rank"]
            require(rank == 1, "Unexpected article position")
            rows = parse_wb_dom_prices(seller_id="9001", billing_token=token, article_ids=["101", "102"])
            require(set(rows) == {"101", "102"} and rows["101"]["price"] == 1000, "Storefront mismatch")
            try:
                find_article_rank("футболка", "101", max_pages=1, billing_token=token)
            except ValueError as exc:
                require("Лимит публичных проверок" in str(exc), "Unexpected quota response")
            else:
                raise RuntimeError("The trial limit did not stop the third attempt")
            charged = ResourceReservation.objects.filter(
                owner=user, resource="parser_runs", state="committed").count()
            require(charged == 2, "Unexpected number of trial checks")
            return {"search_rank_101": rank, "chromium_articles": sorted(rows), "price_101": 1000,
                    "trial_checks": charged, "third_attempt": "blocked_by_quota"}
        finally:
            connections.close_all()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--origin-port", type=int, default=DEFAULT_ORIGIN)
    parser.add_argument("--output", type=Path, default=Path(".wb-sim/local-pool"))
    parser.add_argument("--parser", action="store_true", help="Run the real GlaDO clients against local fixtures")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    results = verify_wire(args.port, args.origin_port, args.output)
    print(json.dumps(results), flush=True)
    if args.parser:
        results["parser"] = verify_application(args.port)
        print(json.dumps(results["parser"]), flush=True)
    results["verified_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (args.output / "verification.json").write_text(json.dumps(results, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
