"""Development wrapper; installed callers use agentdeck debug export."""

import argparse
import gzip
import json
from pathlib import Path
import re

from agentdeck.debug_viewer.export import export_debug, _export_inputs, bind_frames, project_record

ROOT = Path(__file__).resolve().parent


def demo_inputs():
    html = gzip.decompress((ROOT / "baseline/index.html.gz").read_bytes()).decode()

    def read(element):
        return json.loads(
            re.search(r'<script id="' + element + r'"[^>]*>(.*?)</script>', html, re.S)[1]
        )

    files, study = read("poc-files"), read("poc-study")
    study["labels"] = {"A": "Direto", "B": "Com justificativa"}
    return files, study


def build(records, output, *, demo=False):
    if not demo:
        return export_debug(records, output)
    if records:
        raise ValueError("Choose --demo or explicit Records, not both")
    files, study = demo_inputs()
    entries = json.loads(files.pop("matches/manifest.json"))["matches"]
    inputs = [(e["path"], files[e["path"]], study["sources"][e["path"]]["path"]) for e in entries]
    return _export_inputs(inputs, Path(output), study=study, entries=entries)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", nargs="*", type=Path)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.records, args.output, demo=args.demo)))
