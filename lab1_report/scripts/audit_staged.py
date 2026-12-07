"""Check staged submission paths and known environment secrets without printing values."""

import gzip
import hashlib
import json
import subprocess
from pathlib import Path

from dotenv import dotenv_values

LAB = Path(__file__).resolve().parents[2]


def run() -> int:
    paths = (
        subprocess.check_output(["git", "ls-files", "--cached", "-z"], cwd=LAB)
        .decode("utf-8")
        .split("\0")
    )
    paths = [path for path in paths if path]
    secrets = {
        value.encode("utf-8")
        for path in (LAB / ".env", LAB / "file_organizer/.env", LAB / "elastic-mcp/.env")
        for key, value in dotenv_values(path, interpolate=False).items()
        if value
        and len(value) >= 8
        and any(part in key for part in ("KEY", "SECRET", "PASSWORD", "AUTHORIZATION", "TOKEN"))
    }
    forbidden, leaks, byte_mismatches = [], [], []
    blobs = {}
    total = 0
    for path in paths:
        parts = Path(path).parts
        name = Path(path).name
        if (
            path.startswith("workspace/")
            or ".venv" in parts
            or "__pycache__" in parts
            or any(part.startswith(".tmp-") for part in parts)
            or (name.startswith(".env") and not name.endswith(".example"))
        ):
            forbidden.append(path)
        raw = subprocess.check_output(["git", "show", f":{path}"], cwd=LAB)
        blobs[path] = raw
        total += len(raw)
        decoded = gzip.decompress(raw) if path.endswith(".gz") else raw
        if any(secret in decoded for secret in secrets):
            leaks.append(path)
    expected_bytes = []
    manifest_path = "lab1_report/fixtures/manifest.json"
    catalog_path = "lab1_report/demo-final/workspace/catalog.json"
    if manifest_path in blobs:
        expected_bytes.extend(
            ("lab1_report/fixtures/" + record["fixture_path"], record["content_hash"])
            for record in json.loads(blobs[manifest_path])["files"]
        )
    if catalog_path in blobs:
        expected_bytes.extend(
            ("lab1_report/demo-final/workspace/" + record["current_path"], record["content_hash"])
            for record in json.loads(blobs[catalog_path])
        )
    for path, digest in expected_bytes:
        if path not in blobs or hashlib.sha256(blobs[path]).hexdigest() != digest:
            byte_mismatches.append(path)
    result = {
        "ok": bool(paths) and not forbidden and not leaks and not byte_mismatches,
        "staged_files": len(paths),
        "staged_bytes": total,
        "forbidden_paths": forbidden,
        "known_secret_matches": leaks,
        "document_byte_mismatches": byte_mismatches,
        "scope": "Exact values of configured environment secrets; not a general DLP guarantee.",
    }
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(run())
