"""Export local Langfuse observations without credentials in the artifact.

Run from lab1. Metadata-only is the default for historical/private collections.
Use --include-io only for the synthetic report collection.
"""

import argparse
import gzip
import json
import os
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx
from dotenv import dotenv_values

LAB = Path(__file__).resolve().parents[2]


def decode(value):
    for _ in range(3):
        if not isinstance(value, str):
            break
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            break
    return value


def tool_status(value):
    value = decode(value)
    if isinstance(value, dict) and "content" in value:
        value = decode(value["content"])
    if isinstance(value, dict) and isinstance(value.get("ok"), bool):
        return {"ok": value["ok"], "error_code": (value.get("error") or {}).get("code")}
    return None


def export(args):
    values = {**dotenv_values(LAB / "file_organizer/.env", interpolate=False), **os.environ}
    public = values.get("LANGFUSE_PUBLIC_KEY")
    secret = values.get("LANGFUSE_SECRET_KEY")
    if not public or not secret:
        raise SystemExit(
            "Set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in the agent environment."
        )
    base = args.base_url or values.get("LANGFUSE_BASE_URL", "http://127.0.0.1:3000")
    secrets = {
        value
        for path in (LAB / ".env", LAB / "file_organizer/.env", LAB / "elastic-mcp/.env")
        for key, value in dotenv_values(path, interpolate=False).items()
        if value
        and len(value) >= 8
        and any(part in key for part in ("KEY", "SECRET", "PASSWORD", "AUTHORIZATION", "TOKEN"))
    }
    params = {
        "limit": 1000,
        "fields": "core,basic,time,io,model,metadata,usage,trace_context",
    }
    if args.trace_id:
        params["traceId"] = args.trace_id
    if args.session_id:
        params["sessionId"] = args.session_id
    if not args.trace_id and not args.session_id:
        raise SystemExit(
            "Choose --trace-id or --session-id; unrestricted corpus export is disabled."
        )
    observations = []
    with httpx.Client(base_url=base, auth=(public, secret), trust_env=False, timeout=30) as client:
        while True:
            response = client.get("/api/public/v2/observations", params=params)
            response.raise_for_status()
            page = response.json()
            observations.extend(page.get("data", []))
            cursor = page.get("meta", {}).get("cursor")
            if not cursor:
                break
            params["cursor"] = cursor
    observations.sort(key=lambda item: (item.get("startTime", ""), item.get("id", "")))
    safe = []
    keys = (
        "id",
        "traceId",
        "sessionId",
        "parentObservationId",
        "name",
        "type",
        "startTime",
        "endTime",
        "level",
        "model",
        "usageDetails",
        "costDetails",
    )
    for observation in observations:
        item = {key: observation[key] for key in keys if key in observation}
        status = tool_status(observation.get("output"))
        if status is not None:
            item["tool_result_status"] = status
        if observation.get("statusMessage"):
            # Exceptions may embed user content. Keep the exception class only.
            message = observation["statusMessage"]
            item["exception_class"] = message.split(":", 1)[0].split("\n", 1)[0][:80]
        if args.include_io:
            item["input"] = decode(observation.get("input"))
            item["output"] = decode(observation.get("output"))
        safe.append(item)
    payload = {
        "provenance": (
            "Local Langfuse public API; existing persisted observations, not reconstructed runs"
        ),
        "exported_at": datetime.now(UTC).isoformat(),
        "trace_id": args.trace_id,
        "session_id": args.session_id,
        "io_included": args.include_io,
        "observation_count": len(safe),
        "counts_by_name": dict(sorted(Counter(item.get("name") for item in safe).items())),
        "observations": safe,
    }
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    for value in sorted(secrets, key=len, reverse=True):
        serialized = serialized.replace(value, "[REDACTED_SECRET]")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    raw = (serialized + "\n").encode("utf-8")
    if args.output.suffix == ".gz":
        args.output.write_bytes(gzip.compress(raw, mtime=0))
    else:
        args.output.write_bytes(raw)
    print(
        json.dumps(
            {"output": str(args.output), "observations": len(safe), "io_included": args.include_io}
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-id")
    parser.add_argument("--session-id")
    parser.add_argument("--base-url")
    parser.add_argument("--include-io", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    export(parser.parse_args())
