"""Export canonical legal documents and manifest; --check rejects frontend drift."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from accounts.legal import contract_bundle, public_manifest, DOCUMENTS

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--frontend", type=Path, default=Path(__file__).resolve().parents[2] / "glado-frontend")
parser.add_argument("--check", action="store_true")
args = parser.parse_args()
bundle = contract_bundle()
outputs = {args.frontend / "src/legal" / DOCUMENTS[key][0]: document["html"]
           for key, document in bundle["documents"].items()}
outputs[args.frontend / "src/data/legal-manifest.json"] = json.dumps(public_manifest(), ensure_ascii=False, indent=2) + "\n"
for path, content in outputs.items():
    if args.check:
        if not path.is_file() or path.read_text(encoding="utf-8").replace("\r\n", "\n") != content:
            raise SystemExit(f"Legal bundle drift: {path.name}; run scripts/sync_legal_documents.py")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
print("Legal bundle matches" if args.check else "Legal bundle exported")
