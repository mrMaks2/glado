"""Export the backend catalogue for public prerender; --check rejects drift."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from accounts.plans import CATALOG_VERSION, public_plan_catalog

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--frontend", type=Path, default=Path(__file__).resolve().parents[2] / "glado-frontend")
parser.add_argument("--check", action="store_true")
args = parser.parse_args()
target = args.frontend / "src/data/plans.json"
content = json.dumps({"version": CATALOG_VERSION, "plans": public_plan_catalog()}, ensure_ascii=False, indent=2) + "\n"
if args.check:
    if not target.is_file() or json.loads(target.read_text(encoding="utf-8")) != json.loads(content):
        raise SystemExit("Catalogue drift: run python scripts/sync_plan_catalog.py")
    print("Public catalogue matches backend")
else:
    target.write_text(content, encoding="utf-8")
    print("Public catalogue exported")
