#!/usr/bin/env python3
"""Assemble verified candidate metadata; never upload or publish artifacts."""

import argparse
import hashlib
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--allow-unvalidated", action="store_true")
    args = parser.parse_args()
    entries = {}
    versions = set()
    for path in sorted(args.directory.rglob("*.manifest.json")):
        entry = json.loads(path.read_text(encoding="utf-8"))
        if "target" not in entry or "native_validation" not in entry:
            continue  # Plugin manifests can share the artifact directory.
        target = entry["target"]
        if target in entries:
            raise ValueError(f"Duplicate target manifest: {target}")
        if not args.allow_unvalidated and entry["native_validation"] != "imports-and-doctor-passed":
            raise ValueError(f"Target not natively validated: {target}")
        archive = path.parent / entry["filename"]
        with archive.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        if checksum != entry["sha256"] or archive.stat().st_size != entry["compressed_bytes"]:
            raise ValueError(f"Artifact integrity mismatch: {archive.name}")
        versions.add(entry["version"])
        entries[target] = entry
    if len(versions) != 1 or not entries:
        raise ValueError("Expected a nonempty candidate with one package version")
    document = {
        "schema_version": 1,
        "version": versions.pop(),
        "publication": "candidate-not-published",
        "targets": entries,
    }
    output = args.output or args.directory / "manifest.json"
    output.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    output.with_name("SHA256SUMS").write_text(
        "".join(f"{item['sha256']}  {item['filename']}\n" for item in entries.values())
    )
    print(output)


if __name__ == "__main__":
    main()
