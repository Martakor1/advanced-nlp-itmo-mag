"""Prepare isolated submission data and verify real organization/indexing results.

This utility uses only the standard library. It never simulates an agent run,
generates a catalog, or manufactures successful indexing results.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from uuid import UUID

REPORT = Path(__file__).resolve().parents[1]
FIXTURES = REPORT / "fixtures"
STATUSES = {"not_indexed", "pending_sync", "indexed", "error"}


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def fixture_records() -> list[dict]:
    records = []
    for phase, base in (
        ("initial", FIXTURES / "initial" / "input"),
        ("arrival", FIXTURES / "arrivals"),
    ):
        for path in sorted(base.rglob("*")):
            if path.is_file():
                raw = path.read_bytes()
                raw.decode("utf-8")
                if len(raw) > 20 * 1024:
                    raise ValueError(f"Fixture exceeds 20 KiB: {path.name}")
                records.append(
                    {
                        "phase": phase,
                        "original_path": "input/" + path.relative_to(base).as_posix(),
                        "fixture_path": path.relative_to(FIXTURES).as_posix(),
                        "bytes": len(raw),
                        "content_hash": sha256(raw),
                    }
                )
    return records


def safe_path(root: Path, relative: str, prefix: str = "data") -> Path:
    parts = relative.split("/")
    if (
        len(parts) < 2
        or parts[0] != prefix
        or "\\" in relative
        or ":" in relative
        or any(part in {"", ".", ".."} for part in parts)
        or PurePosixPath(relative).is_absolute()
    ):
        raise ValueError(f"Invalid relative {prefix}/ path: {relative!r}")
    resolved = root.joinpath(*parts).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("Resolved path leaves the workspace")
    return resolved


def prepare(workspace: Path) -> None:
    workspace = workspace.resolve()
    if workspace.exists() and any(workspace.iterdir()):
        raise ValueError("Preparation requires a new or empty workspace; nothing was overwritten")
    records = fixture_records()
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "data").mkdir()
    shutil.copytree(FIXTURES / "initial" / "input", workspace / "input")
    save_json(workspace / "fixture_manifest.json", {"files": records, "arrivals_added": False})
    print(
        json.dumps(
            {
                "workspace": str(workspace),
                "initial_files": sum(r["phase"] == "initial" for r in records),
                "arrivals_available": sum(r["phase"] == "arrival" for r in records),
            }
        )
    )


def arrive(workspace: Path) -> None:
    workspace = workspace.resolve()
    manifest_path = workspace / "fixture_manifest.json"
    manifest = load_json(manifest_path)
    if manifest["arrivals_added"]:
        raise ValueError("Arrivals were already added; refusing to copy them a second time")
    targets = [
        (record, safe_path(workspace, record["original_path"], "input"))
        for record in manifest["files"]
        if record["phase"] == "arrival"
    ]
    if any(target.exists() for _, target in targets):
        raise ValueError("An arrival destination already exists; nothing was copied")
    for record, target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = (FIXTURES / record["fixture_path"]).read_bytes()
        if sha256(raw) != record["content_hash"]:
            raise ValueError("Fixture bytes no longer match the manifest")
        with target.open("xb") as stream:
            stream.write(raw)
    manifest["arrivals_added"] = True
    save_json(manifest_path, manifest)
    print(json.dumps({"added": [record["original_path"] for record, _ in targets]}))


def excerpt_records(path: Path) -> list[dict]:
    """Accept a JSON array, {excerpts: [...]}, or a full Elasticsearch search export."""
    value = load_json(path)
    if isinstance(value, dict):
        value = value.get("excerpts", value.get("hits", {}).get("hits", []))
    if not isinstance(value, list):
        raise ValueError("Excerpt export must contain an array of records")
    return [item.get("_source", item) for item in value]


def verify(args: argparse.Namespace) -> int:
    workspace = args.workspace.resolve()
    manifest = load_json(workspace / "fixture_manifest.json")
    expected = [
        r for r in manifest["files"] if r["phase"] == "initial" or manifest["arrivals_added"]
    ]
    catalog = load_json(workspace / "catalog.json")
    if not isinstance(catalog, list):
        raise ValueError("catalog.json must be a JSON array")
    errors: list[str] = []

    def check(condition: bool, message: str) -> None:
        if not condition:
            errors.append(message)

    expected_by_origin = {r["original_path"]: r for r in expected}
    by_id, by_origin, paths = {}, {}, set()
    required = {
        "document_id",
        "original_path",
        "current_path",
        "title",
        "category",
        "content_hash",
        "indexing_status",
    }
    for number, document in enumerate(catalog, 1):
        try:
            check(required <= document.keys(), f"Catalog record {number}: missing required fields")
            identifier, origin, relative = (
                document["document_id"],
                document["original_path"],
                document["current_path"],
            )
            check(str(UUID(identifier)) == identifier, f"Noncanonical UUID: {identifier}")
            check(identifier not in by_id, f"Duplicate document_id: {identifier}")
            check(origin not in by_origin, f"Duplicate original_path: {origin}")
            check(relative not in paths, f"Duplicate current_path: {relative}")
            check(document["indexing_status"] in STATUSES, f"Invalid indexing_status: {relative}")
            check(
                bool(document["title"].strip()) and bool(document["category"].strip()),
                f"Empty title/category: {relative}",
            )
            target = safe_path(workspace, relative)
            raw = target.read_bytes()
            text = raw.decode("utf-8")
            check(len(raw) <= 20 * 1024, f"File exceeds 20 KiB: {relative}")
            check(sha256(raw) == document["content_hash"], f"Catalog hash mismatch: {relative}")
            check(origin in expected_by_origin, f"Unexpected document origin: {origin}")
            if origin in expected_by_origin:
                check(
                    sha256(raw) == expected_by_origin[origin]["content_hash"],
                    f"Original content changed: {origin}",
                )
            check(
                not safe_path(workspace, origin, "input").exists(),
                f"Source still exists after move: {origin}",
            )
            if not text:
                check(document["indexing_status"] != "indexed", "Empty file marked indexed")
                check(
                    bool(document.get("note", "").strip()), "Empty file needs an explanatory note"
                )
            by_id[identifier], by_origin[origin] = document, document
            paths.add(relative)
        except (KeyError, TypeError, ValueError, OSError) as exc:
            errors.append(f"Catalog record {number}: {exc}")
    check(
        set(by_origin) == set(expected_by_origin),
        "Catalog does not cover exactly the expected fixture documents",
    )
    check(
        len({PurePosixPath(p).parts[1] for p in paths if len(PurePosixPath(p).parts) >= 3}) >= 3,
        "Expected at least three thematic data/ folders",
    )
    check(
        not any(p.is_file() for p in (workspace / "input").rglob("*")),
        "Unorganized files remain in input",
    )
    data_hashes = Counter(
        sha256(p.read_bytes()) for p in (workspace / "data").rglob("*") if p.is_file()
    )
    for record in expected:
        check(
            data_hashes[record["content_hash"]] == 1,
            f"Expected one unchanged copy of {record['original_path']}",
        )

    excerpts = excerpt_records(args.excerpts) if args.excerpts else []
    excerpt_ids, indexed_ids, excerpt_snapshot = set(), set(), []
    for number, excerpt in enumerate(excerpts, 1):
        try:
            fields = {
                "excerpt_id",
                "document_id",
                "current_path",
                "title",
                "category",
                "text",
                "start_line",
                "end_line",
                "content_hash",
                "indexed_at",
            }
            check(fields <= excerpt.keys(), f"Excerpt {number}: missing required fields")
            identifier, doc_id = excerpt["excerpt_id"], excerpt["document_id"]
            check(identifier not in excerpt_ids, f"Duplicate excerpt_id: {identifier}")
            excerpt_ids.add(identifier)
            document = by_id[doc_id]
            for field in ("current_path", "title", "category", "content_hash"):
                check(
                    excerpt[field] == document[field],
                    f"Excerpt/catalog {field} mismatch: {identifier}",
                )
            check(
                document["indexing_status"] == "indexed",
                f"Indexed document catalog status is stale: {doc_id}",
            )
            raw = safe_path(workspace, excerpt["current_path"]).read_bytes()
            lines = raw.decode("utf-8").splitlines(keepends=True)
            start, end = excerpt["start_line"], excerpt["end_line"]
            check(
                type(start) is int and type(end) is int and 1 <= start <= end <= len(lines),
                f"Invalid source line range: {identifier}",
            )
            check(
                excerpt["text"] == "".join(lines[start - 1 : end]),
                f"Excerpt differs from exact source lines: {identifier}",
            )
            check(0 < len(excerpt["text"]) <= 4000, f"Invalid excerpt text size: {identifier}")
            key = [doc_id, excerpt["content_hash"], start, end]
            check(
                identifier == sha256(json.dumps(key).encode()),
                f"Unstable excerpt key: {identifier}",
            )
            timestamp = datetime.fromisoformat(excerpt["indexed_at"].replace("Z", "+00:00"))
            check(timestamp.tzinfo is not None, f"indexed_at needs a timezone: {identifier}")
            indexed_ids.add(doc_id)
            excerpt_snapshot.append(
                {
                    key: excerpt[key]
                    for key in (
                        "excerpt_id",
                        "document_id",
                        "content_hash",
                        "current_path",
                        "start_line",
                        "end_line",
                    )
                }
            )
        except (KeyError, TypeError, ValueError, OSError) as exc:
            errors.append(f"Excerpt {number}: {exc}")
    if args.excerpts:
        check(
            len(indexed_ids) >= 3,
            "Expected nonempty indexed excerpts from at least three documents",
        )
        check(
            {d["document_id"] for d in catalog if d.get("indexing_status") == "indexed"}
            <= indexed_ids,
            "Export is missing excerpts for documents marked indexed",
        )

    if args.before:
        before = load_json(args.before)
        for document in before["documents"]:
            current = by_id.get(document["document_id"])
            check(current is not None, f"Stable document_id disappeared: {document['document_id']}")
            if current:
                for field in ("content_hash", "original_path"):
                    check(
                        current[field] == document[field],
                        f"Document {field} changed: {document['document_id']}",
                    )
        if args.expect_same_excerpts:
            check(
                excerpt_ids == {e["excerpt_id"] for e in before["excerpts"]},
                "Excerpt identities changed after repeated indexing or path synchronization",
            )

    result = {
        "checked_at": datetime.now(UTC).isoformat(),
        "ok": not errors,
        "arrivals_added": manifest["arrivals_added"],
        "expected_documents": len(expected),
        "catalog_documents": len(catalog),
        "indexed_documents": len(indexed_ids),
        "excerpt_count": len(excerpts),
        "errors": errors,
        "documents": catalog,
        "excerpts": excerpt_snapshot,
    }
    if args.snapshot:
        save_json(args.snapshot, result)
    print(
        json.dumps(
            {key: value for key, value in result.items() if key not in {"documents", "excerpts"}},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if not errors else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "arrive", "verify"):
        command = commands.add_parser(name)
        command.add_argument("--workspace", type=Path, required=True)
        if name == "verify":
            command.add_argument(
                "--excerpts", type=Path, help="Full JSON export of the isolated demo index"
            )
            command.add_argument(
                "--before", type=Path, help="Earlier verification snapshot for ID/hash comparisons"
            )
            command.add_argument("--expect-same-excerpts", action="store_true")
            command.add_argument(
                "--snapshot", type=Path, help="Save machine-readable verification evidence"
            )
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.workspace)
        elif args.command == "arrive":
            arrive(args.workspace)
        else:
            return verify(args)
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        parser.exit(2, f"Error: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
