#!/usr/bin/env python3
"""Read native response usage from explicit Codex journals."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys


FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
          "output_tokens", "reasoning_output_tokens")


def native_usage(payload, path):
    identity = tuple(payload[key] for key in ("thread_id", "turn_id", "response_id"))
    if any(not isinstance(item, str) or not item for item in identity):
        raise ValueError(f"Missing native response identity in {path}")
    usage = {name: payload["usage"][name] for name in FIELDS if payload["usage"].get(name) is not None}
    if any(type(count) is not int or count < 0 for count in usage.values()):
        raise ValueError(f"Invalid native usage in {path}")
    if {"cached_input_tokens", "input_tokens"} <= usage.keys() and (
            usage["cached_input_tokens"] > usage["input_tokens"]):
        raise ValueError(f"Cached input exceeds input in {path}")
    return identity, usage


def summarize(paths):
    responses = {}
    turns = set()
    contexts = set()
    streams = []
    duplicates = 0
    for path in paths:
        source = {"path": str(path), "incomplete_tail_bytes": 0, "records": 0}
        digest = sha256()
        with path.open("rb") as stream:
            for line in stream:
                digest.update(line)
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    if not line.endswith(b"\n"):
                        source["incomplete_tail_bytes"] = len(line)
                        continue
                    raise ValueError(f"Malformed native journal record in {path}") from None
                payload = event.get("payload", {})
                if event["type"] == "turn_context":
                    if payload.get("model") and payload.get("effort"):
                        contexts.add((payload["model"], payload["effort"]))
                if event["type"] != "token_usage_record":
                    continue
                source["records"] += 1
                identity, usage = native_usage(payload, path)
                native_response = identity[2]
                observed = (payload.get("model"), usage)
                if native_response in responses:
                    if responses[native_response] != observed:
                        raise ValueError("Conflicting usage for one native response")
                    duplicates += 1
                    continue
                responses[native_response] = observed
                turns.add(identity[:2])
        streams.append(source | {"sha256": digest.hexdigest()})
    totals, coverage = Counter(), Counter()
    for _, usage in responses.values():
        totals.update(usage)
        coverage.update(usage.keys())
    unmeasured = [row["path"] for row in streams if not row["records"]]
    missing = {name: len(responses) - coverage[name] for name in FIELDS}
    if not totals:
        status = "unmeasured"
    elif unmeasured or any(missing.values()) or any(row["incomplete_tail_bytes"] for row in streams):
        status = "partial"
    else:
        status = "observed"
    return {"status": status, "response_observations": len(responses), "duplicate_records": duplicates,
            "turns": len(turns), "tokens": dict(totals), "unknown_response_counts": missing,
            "unmeasured_streams": unmeasured, "model_efforts": sorted(contexts), "streams": streams,
            "scope": "Unique recorded response usage. Dispatch latency, provider billing and unrecorded usage are unknown."}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("logs", nargs="+", type=Path)
    args = cli.parse_args(argv)
    try:
        print(json.dumps(summarize(args.logs), indent=2))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(json.dumps({"status": "invalid", "reason": str(error)}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
