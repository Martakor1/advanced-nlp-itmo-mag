"""Independently audit real CLI evidence; no LLM, MCP or database calls are made.

Intermediate filesystem state is reconstructed from original bytes and acknowledged
move observations, because the runner records per-turn catalogs, not disk snapshots.
Final filesystem bytes and exported index records are checked directly.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

REPORT = Path(__file__).resolve().parents[1]
LAB = REPORT.parent


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def unpack(value):
    """Decode ToolMessage content and MCP text blocks without treating text as code."""
    for _ in range(8):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                break
        elif isinstance(value, list) and all(
            isinstance(item, dict) and "text" in item for item in value
        ):
            value = "\n".join(item["text"] for item in value)
        else:
            break
    return value


def remote_data(result):
    value = result.get("data") or {}
    return unpack(value.get("result", value))


def static_skill_check() -> dict:
    """Evaluate only the pure production prompt function, with stdlib metadata objects."""
    core = LAB / "file_organizer/src/file_organizer/core"
    tools = LAB / "file_organizer/src/file_organizer/adapter/tool/skill_tools.py"
    tree = ast.parse((core / "lang_graph_agent_conversation.py").read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
    prompt = next(
        node
        for node in cls.body
        if isinstance(node, ast.FunctionDef) and node.name == "system_prompt"
    )
    prompt.decorator_list = []
    module = ast.Module(
        body=[
            ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
            prompt,
        ],
        type_ignores=[],
    )
    ast.fix_missing_locations(module)
    limits_tree = ast.parse((core / "excerpt_limits.py").read_text(encoding="utf-8"))
    maximum = next(
        ast.literal_eval(node.value)
        for node in limits_tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "MAX_EXCERPT_CHARS"
            for target in node.targets
        )
    )
    namespace = {"MAX_EXCERPT_CHARS": maximum}
    exec(compile(module, "production-system-prompt", "exec"), namespace)
    metadata, bodies = [], []
    for name in ("organize-files", "index-excerpts"):
        source = (LAB / f"file_organizer/src/file_organizer/skills/{name}/SKILL.md").read_text(
            encoding="utf-8"
        )
        _, frontmatter, body = source.split("---", 2)
        fields = dict(line.split(":", 1) for line in frontmatter.strip().splitlines())
        metadata.append(
            SimpleNamespace(name=fields["name"].strip(), description=fields["description"].strip())
        )
        bodies.append(body.strip())
    rendered = namespace["system_prompt"](
        "lab1-report-audit", elastic_enabled=True, skills=metadata
    )
    skill_tree = ast.parse(tools.read_text(encoding="utf-8"))
    skill_cls = next(node for node in skill_tree.body if isinstance(node, ast.ClassDef))
    constructor = next(
        node
        for node in skill_cls.body
        if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    metadata_reader = next(
        node
        for node in skill_cls.body
        if isinstance(node, ast.FunctionDef) and node.name == "_read_metadata"
    )
    constructor_calls = [
        node.func.attr
        for node in ast.walk(constructor)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]
    reader_calls = [
        node.func.attr
        for node in ast.walk(metadata_reader)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]
    return {
        "ok": all(item.name in rendered and item.description in rendered for item in metadata)
        and all(body not in rendered for body in bodies)
        and "_read_metadata" in constructor_calls
        and "load_skill" not in constructor_calls
        and "read_text" not in constructor_calls
        and "readline" in reader_calls
        and "read" not in reader_calls
        and "read_text" not in reader_calls,
        "evidence": (
            "Pure production system_prompt evaluated via AST; "
            "constructor and bounded frontmatter reader inspected."
        ),
        "scope": (
            "Source inspection, not a claim that the callback export "
            "contains provider request system messages."
        ),
        "skill_names": [item.name for item in metadata],
    }


def verify(folder: Path) -> dict:
    from report_fixture import verify as verify_fixture

    turns = load(folder / "dialogue.json")
    messages = load(folder / "messages.json")
    run = load(folder / "run.json")
    manifest = load(folder / "workspace/fixture_manifest.json")["files"]
    checks, details = {}, {}

    def check(name: str, condition: bool, evidence=None):
        checks[name] = bool(condition)
        if evidence is not None:
            details[name] = evidence

    check("real_llm_and_mcp", run.get("real_llm") is True and run.get("real_mcp") is True)
    check(
        "nine_turns_one_session",
        len(turns) == 9 and len({turn["session_id"] for turn in turns}) == 1,
    )
    check("one_user_message_per_turn", sum(m["type"] == "human" for m in messages) == 9)
    message_ids = [message["data"].get("id") for message in messages]
    check(
        "message_ids_unique", None not in message_ids and len(message_ids) == len(set(message_ids))
    )
    concatenated = [message for turn in turns for message in turn["messages"]]
    check("per_turn_messages_partition_full_history", concatenated == messages)
    calls, pending, result_ids, call_ids, pairing_errors = [], {}, [], [], []
    for turn in turns:
        for position, message in enumerate(turn["messages"]):
            data = message["data"]
            if message["type"] == "ai":
                for call in data.get("tool_calls", []):
                    identifier = call["id"]
                    if identifier in call_ids:
                        pairing_errors.append(f"duplicate call id {identifier}")
                    call_ids.append(identifier)
                    item = {"turn": turn["number"], "position": position, **call}
                    calls.append(item)
                    pending[identifier] = item
            elif message["type"] == "tool":
                identifier = data["tool_call_id"]
                result_ids.append(identifier)
                call = pending.pop(identifier, None)
                if call is None or call["name"] != data.get("name"):
                    pairing_errors.append(f"unmatched result {identifier}")
                else:
                    call["result"] = unpack(data["content"])
    check(
        "tool_call_result_pairs_unique_complete_ordered",
        not pairing_errors
        and not pending
        and Counter(call_ids) == Counter(result_ids)
        and len(result_ids) == len(set(result_ids)),
        pairing_errors,
    )

    successful = [
        call
        for call in calls
        if isinstance(call.get("result"), dict) and call["result"].get("ok") is True
    ]
    by_turn = {
        number: [call for call in calls if call["turn"] == number] for number in range(1, 10)
    }
    initial = [record for record in manifest if record["phase"] == "initial"]
    arrivals = [record for record in manifest if record["phase"] == "arrival"]
    raw_by_origin = {
        record["original_path"]: (REPORT / "fixtures" / record["fixture_path"]).read_bytes()
        for record in manifest
    }
    origins = {record["original_path"]: record["original_path"] for record in initial}
    read_initial = set()
    for call in successful:
        if (
            call["turn"] <= 2
            and call["name"] == "cat"
            and call["args"].get("path") in raw_by_origin
        ):
            path = call["args"]["path"]
            data = call["result"]["data"]
            if (
                not data.get("truncated")
                and data.get("text", "").encode("utf-8") == raw_by_origin[path]
            ):
                read_initial.add(path)
    check(
        "all_nonempty_initial_files_read_by_content_at_least_ten",
        {record["original_path"] for record in initial if record["bytes"] > 0} <= read_initial
        and len(read_initial) >= 10,
        sorted(read_initial),
    )
    check(
        "empty_initial_file_observed_in_fresh_listing",
        any(
            call["name"] == "ls"
            and call["turn"] <= 2
            and call["args"].get("path") == "input"
            and any(
                entry["name"] == "empty.txt" and entry.get("size") == 0
                for entry in call["result"]["data"].get("entries", [])
            )
            for call in successful
        ),
    )
    check("initial_preview_did_not_move", not any(call["name"] == "move" for call in by_turn[1]))
    file_state_errors, catalog_errors, move_identity_errors = [], [], []
    previous_catalog = {}
    for turn in turns:
        number = turn["number"]
        if number == 9:
            origins.update(
                {record["original_path"]: record["original_path"] for record in arrivals}
            )
        for call in [
            call for call in successful if call["turn"] == number and call["name"] == "move"
        ]:
            source, destination = call["args"]["source"], call["args"]["destination"]
            observed = call["result"]["data"]
            if (
                source not in origins
                or destination in origins
                or observed.get("source") != source
                or observed.get("destination") != destination
            ):
                file_state_errors.append(
                    {"turn": number, "source": source, "destination": destination}
                )
                continue
            original = origins.pop(source)
            origins[destination] = original
            if source.startswith("data/"):
                old = next(
                    (doc for doc in previous_catalog.values() if doc["current_path"] == source),
                    None,
                )
                new = next(
                    (doc for doc in turn["catalog"] if doc["original_path"] == original), None
                )
                if (
                    old is None
                    or new is None
                    or any(
                        old[field] != new[field]
                        for field in ("document_id", "original_path", "content_hash")
                    )
                ):
                    move_identity_errors.append(
                        {"turn": number, "source": source, "destination": destination}
                    )
        if number >= 2:
            catalog = turn["catalog"]
            identifiers, current_paths = [], []
            if len(catalog) != len(origins):
                catalog_errors.append(
                    f"turn {number}: catalog count differs from reconstructed files"
                )
            for document in catalog:
                path = document["current_path"]
                origin = origins.get(path)
                identifiers.append(document["document_id"])
                current_paths.append(path)
                try:
                    canonical = str(UUID(document["document_id"])) == document["document_id"]
                except ValueError:
                    canonical = False
                if (
                    origin != document["original_path"]
                    or not canonical
                    or origin not in raw_by_origin
                    or document["content_hash"] != digest(raw_by_origin.get(origin, b""))
                ):
                    catalog_errors.append(f"turn {number}: invalid source/identity/hash for {path}")
            if len(identifiers) != len(set(identifiers)) or len(current_paths) != len(
                set(current_paths)
            ):
                catalog_errors.append(f"turn {number}: duplicate catalog identity/path")
            for identifier, old in previous_catalog.items():
                new = next((doc for doc in catalog if doc["document_id"] == identifier), None)
                if new is None or any(
                    new[field] != old[field] for field in ("content_hash", "original_path")
                ):
                    catalog_errors.append(f"turn {number}: existing UUID/hash/origin changed")
            previous_catalog = {doc["document_id"]: doc for doc in catalog}
    check(
        "acknowledged_moves_reconstruct_without_copy_or_collision",
        not file_state_errors,
        file_state_errors,
    )
    check(
        "per_turn_catalog_matches_reconstructed_original_bytes", not catalog_errors, catalog_errors
    )
    check(
        "data_to_data_moves_preserve_uuid_hash_and_origin",
        not move_identity_errors
        and any(
            call["name"] == "move" and call["args"]["source"].startswith("data/")
            for call in successful
        ),
        move_identity_errors,
    )
    final_file_errors = []
    for path, origin in origins.items():
        target = folder / "workspace" / path
        if not target.is_file() or target.read_bytes() != raw_by_origin[origin]:
            final_file_errors.append(path)
    check("final_documents_bytes_unchanged", not final_file_errors, final_file_errors)
    check(
        "input_empty_after_real_moves",
        not any(path.is_file() for path in (folder / "workspace/input").rglob("*")),
    )

    exports = {number: load(folder / f"index-turn-{number:02}.json") for number in range(1, 10)}
    check("no_indexing_before_user_request", all(not exports[number] for number in range(1, 5)))
    check(
        "three_documents_indexed_when_requested",
        len({record["document_id"] for record in exports[5]}) == 3,
    )

    def keys(records):
        return {record["excerpt_id"] for record in records}

    check(
        "repeat_index_same_excerpt_ids_and_count",
        bool(exports[5])
        and keys(exports[5]) == keys(exports[7])
        and len(exports[5]) == len(exports[7]),
    )
    check(
        "indexed_move_preserves_excerpt_ids_and_text",
        keys(exports[7]) == keys(exports[8])
        and {
            row["excerpt_id"]: (
                row["document_id"],
                row["content_hash"],
                row["text"],
                row["start_line"],
                row["end_line"],
            )
            for row in exports[7]
        }
        == {
            row["excerpt_id"]: (
                row["document_id"],
                row["content_hash"],
                row["text"],
                row["start_line"],
                row["end_line"],
            )
            for row in exports[8]
        },
    )
    check(
        "indexed_move_only_sync_no_make_or_upsert",
        any(
            call["name"] == "elastic_sync_document_path" and call.get("result", {}).get("ok")
            for call in by_turn[8]
        )
        and not any(
            call["name"] in {"make_excerpt", "elastic_upsert_excerpts"} for call in by_turn[8]
        ),
    )
    check(
        "indexed_move_changes_path_in_export",
        any(
            old["current_path"] != new["current_path"]
            for old in exports[7]
            for new in exports[8]
            if old["excerpt_id"] == new["excerpt_id"]
        ),
    )
    index_catalog_errors = []
    for number, rows in exports.items():
        catalog = {doc["document_id"]: doc for doc in turns[number - 1]["catalog"]}
        for row in rows:
            document = catalog.get(row["document_id"])
            if (
                not document
                or document["indexing_status"] != "indexed"
                or any(
                    row[field] != document[field]
                    for field in ("current_path", "content_hash", "title", "category")
                )
            ):
                index_catalog_errors.append(
                    f"turn {number}: excerpt {row['excerpt_id']} disagrees with catalog"
                )
    check(
        "indexed_status_and_paths_current_at_each_turn",
        not index_catalog_errors,
        index_catalog_errors,
    )
    upserts = [call for call in successful if call["name"] == "elastic_upsert_excerpts"]
    check(
        "successful_upserts_report_immediate_catalog_update",
        bool(upserts)
        and all(
            call["result"]["data"].get("catalog_updated") is True
            and call["result"]["data"].get("catalog_status") == "indexed"
            for call in upserts
        ),
    )

    def search_opened(number):
        selected = [call for call in successful if call["turn"] == number]
        for call in selected:
            if call["name"] == "elastic_search_excerpts":
                data = remote_data(call["result"])
                hits = data.get("hits", []) if isinstance(data, dict) else []
                valid = [
                    hit
                    for hit in hits
                    if all(
                        field in hit
                        for field in (
                            "text",
                            "current_path",
                            "start_line",
                            "end_line",
                            "document_id",
                            "score",
                        )
                    )
                    and hit["text"]
                ]
                if any(
                    other["name"] == "cat"
                    and other["position"] > call["position"]
                    and other["args"].get("path") in {hit["current_path"] for hit in valid}
                    for other in selected
                ):
                    return True
        return False

    check("search_returns_source_metadata_then_cat_opens_it", search_opened(6))
    check("search_after_indexed_move_opens_new_source", search_opened(8))
    arrival_sources = {record["original_path"] for record in arrivals}
    arrival_moves = [call for call in successful if call["turn"] == 9 and call["name"] == "move"]
    check(
        "arrivals_only_two_new_files_moved",
        len(arrival_moves) == 2
        and {call["args"]["source"] for call in arrival_moves} == arrival_sources,
    )
    fresh_ls = [
        call
        for call in successful
        if call["turn"] == 9 and call["name"] == "ls" and call["args"].get("path") == "input"
    ]
    arrival_names = {Path(path).name for path in arrival_sources}
    check(
        "fresh_listing_sees_arrivals_before_moves",
        bool(fresh_ls)
        and arrival_names
        <= {item["name"] for item in fresh_ls[0]["result"]["data"].get("entries", [])}
        and all(fresh_ls[0]["position"] < call["position"] for call in arrival_moves),
    )
    check(
        "old_documents_untouched_during_arrival_turn",
        {doc["document_id"]: doc for doc in turns[7]["catalog"]}
        == {
            doc["document_id"]: doc
            for doc in turns[8]["catalog"]
            if doc["original_path"] not in arrival_sources
        }
        and exports[8] == exports[9],
    )

    skills = [call for call in successful if call["name"] == "load_skill"]
    organize = [call for call in skills if call["args"].get("name") == "organize-files"]
    indexing = [call for call in skills if call["args"].get("name") == "index-excerpts"]
    first_elastic = next((call for call in calls if call["name"].startswith("elastic_")), None)
    check("organize_skill_loaded_for_initial_process", bool(organize) and organize[0]["turn"] <= 2)
    check(
        "index_skill_loaded_only_when_needed_before_mcp",
        bool(indexing)
        and indexing[0]["turn"] == 5
        and first_elastic is not None
        and (indexing[0]["turn"], indexing[0]["position"])
        < (first_elastic["turn"], first_elastic["position"]),
    )
    check(
        "skills_not_loaded_repeatedly",
        Counter(call["args"].get("name") for call in skills)
        == {"organize-files": 1, "index-excerpts": 1},
    )
    static = static_skill_check()
    check("production_prompt_initially_contains_skill_metadata_only", static["ok"], static)
    events = [
        json.loads(line)
        for line in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    check(
        "graph_model_tools_transitions_have_run_ids",
        all(event.get("run_id") for event in events)
        and {"model", "tools"} <= {event.get("node") for event in events},
    )
    check(
        "graph_completed_without_runtime_exception",
        not any(event["event"] in {"chain_error", "tool_error"} for event in events),
    )
    check(
        "fixture_catalog_excerpt_contract",
        verify_fixture(
            argparse.Namespace(
                workspace=folder / "workspace",
                excerpts=folder / "excerpts.json",
                before=None,
                expect_same_excerpts=False,
                snapshot=None,
            )
        )
        == 0,
    )
    return {
        "checked_at": datetime.now(UTC).isoformat(),
        "run_folder": folder.name,
        "ok": all(checks.values()),
        "checks": checks,
        "details": details,
        "counts": {
            "turns": len(turns),
            "messages": len(messages),
            "tool_calls": len(calls),
            "tool_errors_as_observations": len(calls) - len(successful),
        },
        "limitations": [
            "Intermediate disk state is reconstructed from acknowledged move calls "
            "and immutable fixture bytes; only final disk bytes are directly inspected.",
            "Semantic usefulness of excerpts requires reading dialogue/excerpts; "
            "this script verifies exact text and provenance, not semantic quality.",
            "Metadata-only initial skills context is checked against production source, "
            "not uncaptured raw provider request headers or payloads.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", type=Path, default=REPORT / "demo-final")
    parser.add_argument("--output", type=Path, default=REPORT / "checks/demo-acceptance.json")
    args = parser.parse_args()
    result = verify(args.demo.resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "ok": result["ok"],
                "failed": [name for name, ok in result["checks"].items() if not ok],
            },
            indent=2,
        )
    )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
