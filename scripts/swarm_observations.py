#!/usr/bin/env python3
"""Read native response usage from explicit Codex journals."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys


FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
          "output_tokens", "reasoning_output_tokens")
TERMINAL_EVENTS = {"task_complete": "complete", "turn_aborted": "aborted"}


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


def usage_totals(records):
    totals, coverage = Counter(), Counter()
    for _, usage in records:
        totals.update(usage)
        coverage.update(usage.keys())
    return dict(totals), {name: len(records) - coverage[name] for name in FIELDS}


class SelectedTurns:
    def __init__(self, pairs):
        self.responses = {}
        for pair in pairs:
            if (not isinstance(pair, (tuple, list)) or len(pair) != 2
                    or any(not isinstance(value, str) or not value.strip() for value in pair)):
                raise ValueError("Each selection needs a thread ID and a turn ID")
            self.responses.setdefault(tuple(pair), set())
        self.turn_ids = {turn for _, turn in self.responses}
        self.owners = defaultdict(set)
        self.contexts = defaultdict(set)
        self.terminals = defaultdict(set)

    def observe(self, event_type, payload):
        turn = payload.get("turn_id")
        if turn not in self.turn_ids:
            return
        thread = payload.get("thread_id")
        if thread:
            self.owners[turn].add(thread)
        identity = (thread, turn)
        if event_type == "turn_context" and payload.get("model") and payload.get("effort"):
            self.contexts[identity].add((payload["model"], payload["effort"]))
        if event_type == "event_msg" and (terminal := TERMINAL_EVENTS.get(payload.get("type"))):
            self.terminals[identity].add(terminal)

    def attributed(self, events, identity):
        thread, turn = identity
        if self.owners[turn] == {thread}:
            return events[identity] | events[None, turn]
        return events[identity]

    def report(self, records):
        rows = []
        appearances = Counter(response for responses in self.responses.values() for response in responses)
        for identity, responses in self.responses.items():
            totals, missing = usage_totals([records[response] for response in sorted(responses)])
            models = self.attributed(self.contexts, identity)
            terminals = self.attributed(self.terminals, identity)
            if not totals:
                status = "unmeasured"
            elif terminals != {"complete"} or any(missing.values()):
                status = "partial"
            else:
                status = "observed"
            thread, turn = identity
            rows.append({"thread_id": thread, "turn_id": turn, "status": status,
                         "terminal_events": sorted(terminals), "model_efforts": sorted(models),
                         "tokens": totals, "response_observations": len(responses),
                         "unknown_response_counts": missing,
                         "shared_response_observations": sum(appearances[item] > 1 for item in responses)})
        return rows


def summarize(paths, *, selected_turns=()):
    responses = {}
    turns = set()
    contexts = set()
    streams = []
    duplicates = 0
    selection = SelectedTurns(selected_turns) if selected_turns else None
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
                if selection is not None:
                    selection.observe(event["type"], payload)
                elif event["type"] == "turn_context":
                    if payload.get("model") and payload.get("effort"):
                        contexts.add((payload["model"], payload["effort"]))
                if event["type"] != "token_usage_record":
                    continue
                if selection is not None and (payload.get("thread_id"), payload.get("turn_id")) not in selection.responses:
                    continue
                source["records"] += 1
                identity, usage = native_usage(payload, path)
                native_response = identity[2]
                observed = (payload.get("model"), usage)
                if selection is not None:
                    selection.responses[identity[:2]].add(native_response)
                if native_response in responses:
                    if responses[native_response] != observed:
                        raise ValueError(f"Conflicting usage for one native response: {native_response}")
                    duplicates += 1
                    continue
                responses[native_response] = observed
                turns.add(identity[:2])
        streams.append(source | {"sha256": digest.hexdigest()})
    totals, missing = usage_totals(responses.values())
    unmeasured = [row["path"] for row in streams if not row["records"]]
    selected = {}
    partial = bool(unmeasured)
    if selection is not None:
        rows = selection.report(responses)
        turns = {identity for identity, records in selection.responses.items() if records}
        contexts = {model for row in rows for model in row["model_efforts"]}
        partial = any(row["status"] != "observed" for row in rows)
        selected["selected_turns"] = rows
    if not totals:
        status = "unmeasured"
    elif partial or any(missing.values()) or any(row["incomplete_tail_bytes"] for row in streams):
        status = "partial"
    else:
        status = "observed"
    return {"status": status, "response_observations": len(responses), "duplicate_records": duplicates,
            "turns": len(turns), "tokens": totals, "unknown_response_counts": missing,
            "unmeasured_streams": unmeasured, "model_efforts": sorted(contexts), "streams": streams,
            "scope": "Unique recorded response usage. Dispatch latency, provider billing and unrecorded usage are unknown.",
            **selected}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("logs", nargs="+", type=Path)
    cli.add_argument("--turn", action="append", nargs=2, metavar=("THREAD_ID", "TURN_ID"), default=[],
                     help="Select one exact turn. Repeat to compare turns without including inherited observations.")
    args = cli.parse_args(argv)
    try:
        print(json.dumps(summarize(args.logs, selected_turns=args.turn), indent=2))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(json.dumps({"status": "invalid", "reason": str(error)}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
