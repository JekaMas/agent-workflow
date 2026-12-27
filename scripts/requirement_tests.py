#!/usr/bin/env python3
"""Validate, query and execute a change-owned requirement evidence DAG."""

from __future__ import annotations

import argparse
import ast
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Mapping
import copy
import datetime as dt
from functools import lru_cache
import hashlib
from importlib.machinery import all_suffixes
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

try:
    from scripts.process_runner import run_process
except ModuleNotFoundError:  # Direct `python scripts/requirement_tests.py` route.
    from process_runner import run_process


SCHEMA_VERSION = 2
REQUIREMENT = re.compile(r"^### Requirement: (.+?)\s*$")
SCENARIO = re.compile(r"^#### Scenario: (.+?)\s*$")
DELTA_SECTION = re.compile(r"^##\s+(ADDED|MODIFIED|REMOVED|RENAMED) Requirements\s*$", re.IGNORECASE)
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
POLICY_ENV = {
    "PATH", "GOWORK", "GOTOOLCHAIN", "GOFLAGS", "GOPROXY", "GONOPROXY",
    "CARGO_NET_OFFLINE", "RUSTUP_AUTO_INSTALL",
}
RUNNERS = {"go-test-json", "cargo-test", "python-unittest", "node-test-tap", "command"}


class MatrixError(ValueError):
    """A deterministic manifest/specification contract failure."""


def canonical_json(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def normalize_block(lines: list[str]) -> str:
    return "\n".join(line.rstrip() for line in lines).strip() + "\n"


def substitution_claim_gap(identity: str, substitution: Mapping[str, Any]) -> str:
    """Return the reported migration gap for an incompletely recorded substitution.

    A substituted boundary must name the replaced owner and at least one claim it
    may not support. A case may record its migration instead of the fields, which
    reports a gap and keeps readiness non-passing until the fields exist.
    """

    if substitution.get("classification") in {"NO_TEST_DOUBLE", "UNDECIDED"}:
        return ""
    allowed = substitution.get("allowed_proof")
    if allowed is not None and (not isinstance(allowed, str) or not allowed.strip()):
        raise MatrixError(f"case {identity} substitution.allowed_proof must be nonempty text")
    missing = []
    owner = substitution.get("owner_replaced")
    if not isinstance(owner, str) or not owner.strip():
        missing.append("owner_replaced")
    claims = substitution.get("forbidden_claims")
    if not isinstance(claims, list) or not claims or not all(
        isinstance(claim, str) and claim.strip() for claim in claims
    ):
        missing.append("forbidden_claims")
    if not missing:
        return ""
    pending = substitution.get("claims_pending")
    if isinstance(pending, str) and pending.strip():
        return f"{identity}: missing {', '.join(missing)} — {pending.strip()}"
    raise MatrixError(
        f"case {identity} must record substitution.owner_replaced and a non-empty forbidden_claims list "
        f"for {substitution.get('classification')}, or claims_pending with the migration reason"
    )


def parse_delta_specs(change_root: Path) -> dict[tuple[str, str], dict[str, Any]]:
    specs_root = change_root / "specs"
    if not specs_root.is_dir():
        raise MatrixError("change has no delta specs directory")
    parsed: dict[tuple[str, str], dict[str, Any]] = {}
    for path in sorted(specs_root.glob("**/spec.md")):
        capability = path.parent.relative_to(specs_root).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        active_section: str | None = None
        fenced = False
        eligible: list[bool] = []
        for line in lines:
            stripped = line.lstrip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                fenced = not fenced
                eligible.append(False)
                continue
            if not fenced:
                section = DELTA_SECTION.match(line)
                if section:
                    active_section = section.group(1).upper()
            eligible.append(not fenced and active_section in {"ADDED", "MODIFIED"})
        starts = [
            index for index, line in enumerate(lines)
            if eligible[index] and REQUIREMENT.match(line)
        ]
        for offset, start in enumerate(starts):
            end = starts[offset + 1] if offset + 1 < len(starts) else len(lines)
            for index in range(start + 1, end):
                if lines[index].startswith("## ") and not lines[index].startswith("### "):
                    end = index
                    break
            title = REQUIREMENT.match(lines[start]).group(1).strip()  # type: ignore[union-attr]
            key = (capability, title)
            if key in parsed:
                raise MatrixError(f"duplicate spec requirement: {capability}::{title}")
            block = normalize_block(lines[start:end])
            scenario_starts = [index for index in range(start, end) if eligible[index] and SCENARIO.match(lines[index])]
            scenarios = [SCENARIO.match(lines[index]).group(1).strip() for index in scenario_starts]
            if not scenarios:
                raise MatrixError(f"requirement has no scenarios: {capability}::{title}")
            scenario_fingerprints: dict[str, str] = {}
            for scenario_offset, scenario_start in enumerate(scenario_starts):
                scenario_end = (
                    scenario_starts[scenario_offset + 1]
                    if scenario_offset + 1 < len(scenario_starts)
                    else end
                )
                scenario_title = SCENARIO.match(lines[scenario_start]).group(1).strip()
                scenario_block = normalize_block(lines[scenario_start:scenario_end])
                scenario_fingerprints[scenario_title] = sha256_bytes(
                    (capability + "\n" + title + "\n" + scenario_block).encode()
                )
            parsed[key] = {
                "capability": capability,
                "title": title,
                "scenarios": scenarios,
                "scenario_fingerprints": scenario_fingerprints,
                "fingerprint": sha256_bytes((capability + "\n" + block).encode()),
                "path": path.relative_to(change_root.parent.parent.parent).as_posix(),
            }
    return parsed


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise MatrixError(f"cannot read verification manifest: {error}") from error
    if not isinstance(value, dict):
        raise MatrixError("verification manifest root must be an object")
    return value


def required_text(row: dict[str, Any], field: str, owner: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise MatrixError(f"{owner}.{field} must be nonempty text")
    if value != value.strip():
        raise MatrixError(f"{owner}.{field} must not contain surrounding whitespace")
    return value


def required_list(row: dict[str, Any], field: str, owner: str) -> list[Any]:
    value = row.get(field)
    if not isinstance(value, list) or not value:
        raise MatrixError(f"{owner}.{field} must be a nonempty list")
    return value


def unique_text_list(row: dict[str, Any], field: str, owner: str) -> list[str]:
    values = required_list(row, field, owner)
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise MatrixError(f"{owner}.{field} must contain nonempty text")
    if any(value != value.strip() for value in values):
        raise MatrixError(f"{owner}.{field} must not contain surrounding whitespace")
    normalized = list(values)
    if len(set(normalized)) != len(normalized):
        raise MatrixError(f"{owner}.{field} contains duplicate edges")
    return normalized


def unique_rows(rows: Any, kind: str) -> dict[str, dict[str, Any]]:
    if not isinstance(rows, list) or not rows:
        raise MatrixError(f"manifest {kind} must be a nonempty list")
    result: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise MatrixError(f"{kind}[{index}] must be an object")
        identity = required_text(row, "id", f"{kind}[{index}]")
        if identity in result:
            raise MatrixError(f"duplicate {kind} id: {identity}")
        result[identity] = row
    return result


def safe_relative(raw: str, owner: str) -> Path:
    path = Path(raw)
    if path.is_absolute() or ".." in path.parts:
        raise MatrixError(f"{owner} must be repository-relative")
    return path


def normalized_argv(row: dict[str, Any]) -> list[str]:
    argv = list(row.get("argv", []))
    if row.get("runner") == "go-test-json" and len(argv) >= 2 and argv[0:2] == ["go", "test"]:
        argv = [arg for arg in argv if arg != "-json"]
        argv.insert(2, "-json")
    return argv


def command_key(row: dict[str, Any]) -> bytes:
    fields = {
        "argv": normalized_argv(row),
        "cwd": row.get("cwd", "."),
        "env": row.get("env", {}),
        "timeout_seconds": row.get("timeout_seconds", 120),
        "authority": row.get("authority", "local"),
    }
    return canonical_json(fields)


@lru_cache(maxsize=1024)
def path_glob_regex(pattern: str) -> re.Pattern[str]:
    """Compile repository-relative glob syntax where * never crosses '/'."""

    result = "^"
    index = 0
    while index < len(pattern):
        character = pattern[index]
        if character == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                index += 2
                if index < len(pattern) and pattern[index] == "/":
                    result += "(?:[^/]+/)*"
                    index += 1
                else:
                    result += ".*"
                continue
            result += "[^/]*"
        elif character == "?":
            result += "[^/]"
        elif character == "[":
            closing = pattern.find("]", index + 1)
            if closing == -1:
                result += r"\["
            else:
                content = pattern[index + 1:closing]
                if content.startswith("!"):
                    content = "^" + content[1:]
                result += "[" + content + "]"
                index = closing
        else:
            result += re.escape(character)
        index += 1
    return re.compile(result + "$")


def path_glob_matches(path: str, pattern: str) -> bool:
    return bool(path_glob_regex(pattern).fullmatch(path))


@lru_cache(maxsize=64)
def python_test_names(source: str) -> frozenset[tuple[str, ...]]:
    """Collect functions and class methods without importing the declared test."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return frozenset()

    def names(body: list[ast.stmt], prefix: tuple[str, ...] = ()):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield (*prefix, node.name)
            elif isinstance(node, ast.ClassDef):
                yield from names(node.body, (*prefix, node.name))

    return frozenset(names(tree.body))


def unique_python_source(module: tuple[str, ...], source: Path, roots: tuple[Path, ...]) -> bool:
    """Reject competing modules and package boundaries without importing tests."""
    source = source.resolve()
    if any(root.is_file() for root in roots):
        # Declared archive import roots are outside this filesystem-only proof.
        return False
    suffixes = all_suffixes()
    for depth in range(1, len(module) + 1):
        locations = [root.joinpath(*module[:depth]) for root in roots]
        modules = {
            path.resolve() for location in locations for suffix in suffixes
            if (path := location.with_name(location.name + suffix)).is_file()
        }
        packages = {
            path.resolve() for location in locations for suffix in suffixes
            if (path := location / ("__init__" + suffix)).is_file()
        }
        if depth == len(module):
            return modules | packages == {source}
        if modules or len(packages) > 1 or any(
            not source.is_relative_to(package.parent) for package in packages
        ):
            return False
    return False


def source_owns_test(
    runner: str, test_id: str, source: str, source_path: Path | None = None,
    python_roots: tuple[Path, ...] = (Path("."),),
) -> bool:
    """Tie an implemented exact test identity to the file whose hash protects it."""

    if runner == "go-test-json" and "::" in test_id:
        name = test_id.rsplit("::", 1)[1].split("/", 1)[0]
        return bool(re.search(rf"(?m)^func\s+{re.escape(name)}\s*\(", source))
    if runner == "cargo-test":
        name = test_id.rsplit("::", 1)[-1]
        return bool(re.search(rf"(?m)^\s*(?:pub\s+)?fn\s+{re.escape(name)}\s*\(", source))
    if runner == "python-unittest" and test_id.startswith("unittest::"):
        parts = test_id.removeprefix("unittest::").split(".")
        if len(parts) < 2 or not all(part.isidentifier() for part in parts):
            return False
        names = python_test_names(source)
        if source_path is None:
            return False
        for import_root in python_roots:
            if not source_path.is_relative_to(import_root):
                continue
            module_file = source_path.relative_to(import_root)
            module = (module_file.parent if module_file.name == "__init__.py"
                      else module_file.with_suffix("")).parts
            if (module and tuple(parts[:len(module)]) == module
                    and tuple(parts[len(module):]) in names
                    and unique_python_source(module, source_path, python_roots)):
                return True
        return False
    if runner == "node-test-tap":
        return test_id.startswith("node::") and test_id.removeprefix("node::") in source
    return runner == "command"


def command_working_directory(root: Path, command: dict[str, Any]) -> Path:
    owner = f"command {command['id']} cwd"
    cwd = (root / safe_relative(str(command.get("cwd", ".")), owner)).resolve()
    if not cwd.is_relative_to(root) or not cwd.is_dir():
        raise MatrixError(f"{owner} is unavailable")
    return cwd


def declared_python_roots(root: Path, command: dict[str, Any]) -> tuple[Path, ...]:
    """Resolve roots from the command cwd and the effective PYTHONPATH."""
    cwd = command_working_directory(root, command)
    roots = [cwd]
    env = command.get("env", {})
    inherited = os.environ.get("PYTHONPATH", "")
    pythonpath = env.get("PYTHONPATH", inherited) if isinstance(env, dict) else inherited
    if isinstance(pythonpath, str) and pythonpath:
        roots.extend((cwd / part).resolve() for part in pythonpath.split(os.pathsep))
    return tuple(dict.fromkeys(roots))


def inspect_bindings(root: Path, change: str, manifest: Path | None = None) -> dict[str, Any]:
    """Census declaration and source mismatches without running tests or editing receipts."""
    root = root.resolve()
    if not change or Path(change).parts != (change,) or change == "..":
        raise MatrixError("change must name one OpenSpec change directory")
    changes = root / "openspec" / "changes"
    change_root = (changes / change).resolve()
    if not change_root.is_relative_to(changes):
        raise MatrixError("change directory leaves the repository change tree")
    manifest_path = (manifest or change_root / "verification.json").resolve()
    if not manifest_path.is_relative_to(change_root):
        raise MatrixError("verification manifest must stay inside the selected change")
    raw = load_json(manifest_path)
    cases = unique_rows(raw.get("cases"), "cases")
    commands = unique_rows(raw.get("commands"), "commands")
    counts = dict.fromkeys(("implemented", "planned", "blocked", "invalid"), 0)
    rows = {}

    @lru_cache(maxsize=None)
    def snapshot(path: Path) -> tuple[str | None, str | None, str]:
        try:
            if not path.is_file():
                return None, None, "not_regular_source" if path.exists() else "missing_source"
            content = path.read_bytes()
        except FileNotFoundError:
            return None, None, "missing_source"
        except OSError:
            return None, None, "unreadable_source"
        observed = sha256_bytes(content)
        try:
            return content.decode("utf-8"), observed, ""
        except UnicodeDecodeError:
            return None, observed, "invalid_source_encoding"

    for case_id, case in sorted(cases.items()):
        state = case.get("state")
        if state not in ("implemented", "planned", "blocked"):
            state = "invalid"
        counts[state] += 1
        issues: list[str] = []
        row = {"state": state, "test_id": case.get("test_id"),
               "source_path": case.get("source_path"), "issues": issues}
        rows[case_id] = row
        if state == "invalid":
            issues.append("invalid_case_state")
        if state != "implemented":
            continue

        projected = "source_projection_sha256" in case
        if projected:
            issues.append("requires_project_projection")
        try:
            relative = safe_relative(required_text(case, "source_path", case_id), case_id)
            source = (root / relative).resolve()
        except (ValueError, OSError, RuntimeError):
            issues.append("invalid_source_path")
            continue
        if not source.is_relative_to(root):
            issues.append("invalid_source_path")
            continue
        content, observed, read_issue = snapshot(source)
        if read_issue:
            issues.append(read_issue)
        if observed is None:
            continue
        if not projected:
            declared = case.get("source_sha256")
            row.update(declared_source_sha256=declared, observed_source_sha256=observed)
            if not isinstance(declared, str) or not re.fullmatch(r"[0-9a-f]{64}", declared):
                issues.append("invalid_source_fingerprint")
            elif declared != observed:
                issues.append("stale_source_fingerprint")
        command_id = case.get("command_id")
        command = commands.get(command_id, {}) if isinstance(command_id, str) else {}
        runner = command.get("runner")
        test_id = case.get("test_id")
        if not isinstance(runner, str) or runner not in RUNNERS or not isinstance(test_id, str):
            issues.append("invalid_test_binding")
            continue
        if content is not None:
            try:
                import_roots = declared_python_roots(root, command) if runner == "python-unittest" else ()
            except (ValueError, OSError, RuntimeError):
                issues.append("invalid_test_binding")
                continue
            if not source_owns_test(runner, test_id, content, source, import_roots):
                issues.append("missing_test_identity")
    issue_cases = sum(bool(row["issues"]) for row in rows.values())
    return {
        "status": "issues" if issue_cases else "passed",
        "scope": "Source bindings only. No test execution, review, or evidence reuse.",
        "change": change, "counts": counts, "issue_cases": issue_cases, "cases": rows,
    }


class EvidenceGraph:
    def __init__(self, root: Path, change: str, manifest_path: Path | None = None):
        self.root = root.resolve()
        self.change = change
        self.change_root = self.root / "openspec" / "changes" / change
        self.manifest_path = (manifest_path or self.change_root / "verification.json").resolve()
        if not self.manifest_path.is_relative_to(self.change_root.resolve()):
            raise MatrixError("verification manifest must stay inside the selected change")
        self.specs = parse_delta_specs(self.change_root)
        self.raw = load_json(self.manifest_path)
        self.requirements = unique_rows(self.raw.get("requirements"), "requirements")
        self.properties = unique_rows(self.raw.get("properties"), "properties")
        self.cases = unique_rows(self.raw.get("cases"), "cases")
        self.commands = unique_rows(self.raw.get("commands"), "commands")
        self.by_requirement: dict[str, set[str]] = defaultdict(set)
        self.by_scenario: dict[str, set[str]] = defaultdict(set)
        self.by_scenario_cases: dict[str, set[str]] = defaultdict(set)
        self.by_owner: dict[str, set[str]] = defaultdict(set)
        self.by_case_command: dict[str, set[str]] = defaultdict(set)
        self.by_test: dict[str, set[str]] = defaultdict(set)
        self.substitution_gaps: dict[str, str] = {}
        self.validate()

    def validate(self) -> None:
        if self.raw.get("schema_version") != SCHEMA_VERSION:
            raise MatrixError(f"schema_version must be {SCHEMA_VERSION}")
        if self.raw.get("change") != self.change:
            raise MatrixError("manifest change does not match selected change")

        mapped_specs: set[tuple[str, str]] = set()
        requirement_scenarios: dict[str, set[str]] = {}
        for identity, row in self.requirements.items():
            capability = required_text(row, "capability", f"requirement {identity}")
            title = required_text(row, "title", f"requirement {identity}")
            key = (capability, title)
            if key not in self.specs:
                raise MatrixError(f"requirement {identity} does not match a delta spec point")
            if key in mapped_specs:
                raise MatrixError(f"delta spec point mapped twice: {capability}::{title}")
            mapped_specs.add(key)
            expected = self.specs[key]
            if row.get("fingerprint") != expected["fingerprint"]:
                raise MatrixError(f"stale specification fingerprint: {identity}")
            requirement_scenarios[identity] = set(expected["scenarios"])
        missing = sorted(set(self.specs) - mapped_specs)
        if missing:
            raise MatrixError("unmapped delta requirements: " + ", ".join(f"{c}::{t}" for c, t in missing))

        scenario_coverage: dict[str, set[str]] = defaultdict(set)
        for identity, row in self.properties.items():
            requirement_id = required_text(row, "requirement_id", f"property {identity}")
            if requirement_id not in self.requirements:
                raise MatrixError(f"property {identity} has unknown requirement: {requirement_id}")
            required_text(row, "statement", f"property {identity}")
            owner = required_text(row, "owner", f"property {identity}")
            required_text(row, "oracle", f"property {identity}")
            scenarios = unique_text_list(row, "scenarios", f"property {identity}")
            for scenario in scenarios:
                if not isinstance(scenario, str) or scenario not in requirement_scenarios[requirement_id]:
                    raise MatrixError(f"property {identity} has unknown scenario: {scenario!r}")
                scenario_coverage[requirement_id].add(scenario)
                self.by_scenario[f"{requirement_id}::{scenario}"].add(identity)
            globs = unique_text_list(row, "source_globs", f"property {identity}")
            for pattern in globs:
                if not isinstance(pattern, str) or not pattern.strip():
                    raise MatrixError(f"property {identity} has invalid source glob")
                safe_relative(pattern, f"property {identity} source glob")
            self.by_requirement[requirement_id].add(identity)
            self.by_owner[owner].add(identity)
        for requirement_id, scenarios in requirement_scenarios.items():
            missing_scenarios = sorted(scenarios - scenario_coverage[requirement_id])
            if missing_scenarios:
                raise MatrixError(
                    f"requirement {requirement_id} has uncovered scenarios: {', '.join(missing_scenarios)}"
                )

        seen_case_key: set[tuple[str, ...]] = set()
        cases_by_property: dict[str, list[dict[str, Any]]] = defaultdict(list)
        scenario_case_polarities: dict[tuple[str, str], set[str]] = defaultdict(set)
        scenario_tests_by_polarity: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        tests_to_properties: dict[str, set[str]] = defaultdict(set)
        tests_to_scenarios: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for identity, row in self.cases.items():
            property_id = required_text(row, "property_id", f"case {identity}")
            if property_id not in self.properties:
                raise MatrixError(f"case {identity} has unknown property: {property_id}")
            polarity = row.get("polarity")
            if polarity not in {"positive", "negative"}:
                raise MatrixError(f"case {identity} polarity must be positive or negative")
            observable = required_text(row, "observable", f"case {identity}")
            scenario = required_text(row, "scenario", f"case {identity}")
            property_scenarios = set(self.properties[property_id]["scenarios"])
            if scenario not in property_scenarios:
                raise MatrixError(f"case {identity} has unknown property scenario: {scenario!r}")
            requirement_id = self.properties[property_id]["requirement_id"]
            requirement = self.requirements[requirement_id]
            spec = self.specs[(requirement["capability"], requirement["title"])]
            if row.get("scenario_fingerprint") != spec["scenario_fingerprints"][scenario]:
                raise MatrixError(f"stale scenario fingerprint: {identity}")
            scenario_case_polarities[(property_id, scenario)].add(polarity)
            self.by_scenario_cases[f"{requirement_id}::{scenario}"].add(identity)
            test_id = required_text(row, "test_id", f"case {identity}")
            command_id = required_text(row, "command_id", f"case {identity}")
            if command_id not in self.commands:
                raise MatrixError(f"case {identity} has unknown command: {command_id}")
            state = row.get("state")
            if state not in {"implemented", "planned", "blocked"}:
                raise MatrixError(f"case {identity} state must be implemented, planned or blocked")
            source_path = safe_relative(
                required_text(row, "source_path", f"case {identity}"),
                f"case {identity} source path",
            )
            setup = required_text(row, "setup", f"case {identity}")
            red_expectation = required_text(row, "red_expectation", f"case {identity}")
            green_expectation = required_text(row, "green_expectation", f"case {identity}")
            generic_setup = f"Execute the exact {scenario} scenario at "
            if setup.startswith(generic_setup):
                raise MatrixError(f"case {identity} setup must name a concrete fixture or boundary")
            if red_expectation == f"The case fails if {scenario} violates: {observable}":
                raise MatrixError(f"case {identity} red_expectation is a templated observable restatement")
            if green_expectation == f"The case passes only when {observable}":
                raise MatrixError(f"case {identity} green_expectation is a templated observable restatement")
            invalidation_dependencies = unique_text_list(
                row, "invalidation_dependencies", f"case {identity}"
            )
            for dependency in invalidation_dependencies:
                safe_relative(dependency, f"case {identity} invalidation dependency")
            source_sha256 = row.get("source_sha256")
            if state == "implemented":
                if not isinstance(source_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
                    raise MatrixError(f"implemented case {identity} requires a SHA-256 source fingerprint")
                absolute_source = (self.root / source_path).resolve()
                if not absolute_source.is_relative_to(self.root):
                    raise MatrixError(f"implemented case {identity} source leaves the repository: {source_path}")
                if not absolute_source.is_file():
                    raise MatrixError(f"implemented case {identity} source is unavailable: {source_path}")
                source_bytes = absolute_source.read_bytes()
                if sha256_bytes(source_bytes) != source_sha256:
                    raise MatrixError(f"stale test source fingerprint: {identity}")
                command = self.commands[command_id]
                runner = command.get("runner")
                try:
                    import_roots = declared_python_roots(self.root, command) if runner == "python-unittest" else ()
                    owns_test = source_owns_test(
                        str(runner), test_id, source_bytes.decode("utf-8"),
                        absolute_source, import_roots,
                    )
                except UnicodeDecodeError:
                    raise MatrixError(f"case {identity} source is not UTF-8: {source_path}") from None
                if runner in RUNNERS and not owns_test:
                    raise MatrixError(
                        f"case {identity} source_path does not own exact test identity {test_id}"
                    )
            elif source_sha256 is not None and (
                not isinstance(source_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", source_sha256)
            ):
                raise MatrixError(f"case {identity} source_sha256 must be a SHA-256 fingerprint")
            substitution = row.get("substitution")
            if not isinstance(substitution, dict) or substitution.get("classification") not in {
                "NO_TEST_DOUBLE", "APPROVED_TEST_DOUBLE", "EXTERNAL_BOUNDARY", "UNDECIDED"
            }:
                raise MatrixError(f"case {identity} must disclose its substitution classification")
            if state == "implemented" and substitution.get("classification") == "UNDECIDED":
                raise MatrixError(f"implemented case {identity} cannot have an undecided substitution boundary")
            gap = substitution_claim_gap(identity, substitution)
            if gap:
                self.substitution_gaps[identity] = gap
            key = (property_id, scenario, polarity, observable, test_id)
            if key in seen_case_key:
                raise MatrixError(f"duplicate case edge for property {property_id}: {identity}")
            seen_case_key.add(key)
            cases_by_property[property_id].append(row)
            tests_to_properties[test_id].add(property_id)
            tests_to_scenarios[test_id].add((property_id, scenario))
            scenario_tests_by_polarity[(property_id, scenario, polarity)].add(test_id)
            self.by_test[test_id].add(identity)
            self.by_case_command[command_id].add(identity)
        for property_id in self.properties:
            polarities = {row["polarity"] for row in cases_by_property[property_id]}
            if polarities != {"positive", "negative"}:
                raise MatrixError(f"property {property_id} requires positive and negative cases")
            for scenario in self.properties[property_id]["scenarios"]:
                if scenario_case_polarities[(property_id, scenario)] != {"positive", "negative"}:
                    raise MatrixError(
                        f"property {property_id} scenario {scenario!r} requires positive and negative cases"
                    )
                positive_tests = scenario_tests_by_polarity[(property_id, scenario, "positive")]
                negative_tests = scenario_tests_by_polarity[(property_id, scenario, "negative")]
                if positive_tests & negative_tests:
                    raise MatrixError(
                        f"property {property_id} scenario {scenario!r} must use independent "
                        "positive and negative test identities"
                    )
        for test_id, property_ids in tests_to_properties.items():
            if len(property_ids) > 1:
                for row in self.cases.values():
                    if row["test_id"] == test_id and not str(row.get("distinct_reason", "")).strip():
                        raise MatrixError(
                            f"shared test {test_id} requires distinct_reason on every property edge"
                        )
        for test_id, scenario_edges in tests_to_scenarios.items():
            if len(scenario_edges) > 1:
                for row in self.cases.values():
                    if row["test_id"] != test_id:
                        continue
                    reason = str(row.get("distinct_reason", "")).strip()
                    if not reason or row["scenario"] not in reason:
                        raise MatrixError(
                            f"multi-scenario test {test_id} requires a scenario-specific "
                            f"distinct_reason naming {row['scenario']!r}"
                        )

        seen_commands: dict[bytes, str] = {}
        for identity, row in self.commands.items():
            runner = row.get("runner")
            if runner not in RUNNERS:
                raise MatrixError(f"command {identity} has unsupported runner")
            argv = required_list(row, "argv", f"command {identity}")
            if any(not isinstance(arg, str) or not arg for arg in argv):
                raise MatrixError(f"command {identity} argv must contain nonempty strings")
            command_working_directory(self.root, row)
            env = row.get("env", {})
            if not isinstance(env, dict) or any(
                not isinstance(key, str) or not ENV_NAME.match(key) or not isinstance(value, str)
                for key, value in env.items()
            ):
                raise MatrixError(f"command {identity} env must contain text names and values")
            forbidden_env = sorted(POLICY_ENV & set(env))
            if forbidden_env:
                raise MatrixError(
                    f"command {identity} env may not override execution policy: "
                    + ", ".join(forbidden_env)
                )
            timeout = row.get("timeout_seconds", 120)
            if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
                raise MatrixError(f"command {identity} timeout must be finite and positive")
            if row.get("authority", "local") not in {"local", "protected"}:
                raise MatrixError(f"command {identity} authority must be local or protected")
            if runner == "go-test-json" and (len(argv) < 2 or argv[1] != "test"):
                raise MatrixError(f"command {identity} go runner must invoke go test")
            if runner == "cargo-test" and (len(argv) < 2 or argv[1] != "test"):
                raise MatrixError(f"command {identity} cargo runner must invoke cargo test")
            if runner == "cargo-test":
                required_text(row, "test_namespace", f"command {identity}")
            if runner == "python-unittest" and "unittest" not in argv:
                raise MatrixError(f"command {identity} python runner must invoke unittest")
            if runner == "command":
                markers = unique_text_list(row, "expected_markers", f"command {identity}")
                if any(not isinstance(marker, str) or not marker for marker in markers):
                    raise MatrixError(f"command {identity} markers must be nonempty text")
            key = command_key(row)
            if key in seen_commands:
                raise MatrixError(
                    f"duplicate command definition: {identity} must reuse {seen_commands[key]}"
                )
            seen_commands[key] = identity
            if identity not in self.by_case_command:
                raise MatrixError(f"unreferenced command: {identity}")

        for identity, row in self.cases.items():
            command = self.commands[row["command_id"]]
            if command["runner"] == "command" and row["test_id"] not in command["expected_markers"]:
                raise MatrixError(
                    f"case {identity} test_id is not an expected marker of {row['command_id']}"
                )
            if (
                command["runner"] == "command"
                and row["state"] == "implemented"
                and row.get("evidence_kind", "behavioral") != "structural"
            ):
                raise MatrixError(
                    f"case {identity} behavioral evidence requires a typed test observer, not command markers"
                )

    def select(
        self,
        *,
        requirement_ids: list[str] | None = None,
        property_ids: list[str] | None = None,
        scenarios: list[str] | None = None,
        owners: list[str] | None = None,
        case_ids: list[str] | None = None,
        command_ids: list[str] | None = None,
        test_ids: list[str] | None = None,
        changed_paths: list[str] | None = None,
        all_cases: bool = False,
    ) -> dict[str, list[str]]:
        selected_properties: set[str] = set()
        selected_cases: set[str] = set()
        broad_properties: set[str] = set()
        if all_cases:
            broad_properties.update(self.properties)
        for identity in requirement_ids or []:
            if identity not in self.requirements:
                raise MatrixError(f"unknown requirement selector: {identity}")
            broad_properties.update(self.by_requirement[identity])
        for identity in property_ids or []:
            if identity not in self.properties:
                raise MatrixError(f"unknown property selector: {identity}")
            broad_properties.add(identity)
        for selector in scenarios or []:
            if selector not in self.by_scenario:
                raise MatrixError(f"unknown scenario selector: {selector}")
            selected_cases.update(self.by_scenario_cases[selector])
        for owner in owners or []:
            if owner not in self.by_owner:
                raise MatrixError(f"unknown owner selector: {owner}")
            broad_properties.update(self.by_owner[owner])
        for identity in case_ids or []:
            if identity not in self.cases:
                raise MatrixError(f"unknown case selector: {identity}")
            selected_cases.add(identity)
        for identity in command_ids or []:
            if identity not in self.commands:
                raise MatrixError(f"unknown command selector: {identity}")
            selected_cases.update(self.by_case_command[identity])
        for identity in test_ids or []:
            if identity not in self.by_test:
                raise MatrixError(f"unknown test selector: {identity}")
            selected_cases.update(self.by_test[identity])
        for raw_path in changed_paths or []:
            path = safe_relative(raw_path, "changed path").as_posix()
            matched = False
            for identity, row in self.properties.items():
                if any(path_glob_matches(path, pattern) for pattern in row["source_globs"]):
                    broad_properties.add(identity)
                    matched = True
            for identity, row in self.cases.items():
                if any(path_glob_matches(path, pattern) for pattern in row["invalidation_dependencies"]):
                    selected_cases.add(identity)
                    matched = True
            if not matched:
                raise MatrixError(f"changed path has no evidence mapping: {path}")
        selected_cases.update(
            identity for identity, row in self.cases.items()
            if row["property_id"] in broad_properties
        )
        selected_properties.update(broad_properties)
        selected_properties.update(self.cases[identity]["property_id"] for identity in selected_cases)
        if not selected_cases:
            raise MatrixError("selection resolved no evidence cases")
        selected_case_ids = sorted(selected_cases)
        selected_command_ids = sorted({
            self.cases[identity]["command_id"] for identity in selected_case_ids
        })
        requirement_set = sorted({self.properties[identity]["requirement_id"] for identity in selected_properties})
        return {
            "requirements": requirement_set,
            "properties": sorted(selected_properties),
            "cases": selected_case_ids,
            "commands": selected_command_ids,
        }

    def summary(self, selection: dict[str, list[str]] | None = None) -> dict[str, Any]:
        selected = selection or self.select(all_cases=True)
        try:
            manifest = self.manifest_path.relative_to(self.root).as_posix()
        except ValueError:
            manifest = str(self.manifest_path)
        return {
            "change": self.change,
            "manifest": manifest,
            "manifest_sha256": sha256_bytes(self.manifest_path.read_bytes()),
            "substitution_gaps": [self.substitution_gaps[identity] for identity in sorted(self.substitution_gaps)],
            "specifications": {
                identity: self.requirements[identity]["fingerprint"]
                for identity in selected["requirements"]
            },
            "selection": selected,
        }

    def describe(
        self,
        selection: dict[str, list[str]],
        evidence_paths: list[Path] | None = None,
        requested_selectors: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        fingerprint = case_evidence_fingerprint
        query = None
        # Consumers can supply different dependency inventories, projections, or
        # receipt admission. Use their existing entry points, without assuming
        # the stock watch set is sufficient for their contracts.
        if (dependency_snapshot is _DEFAULT_DEPENDENCY_SNAPSHOT
                and fingerprint is _DEFAULT_CASE_FINGERPRINT
                and load_observed_statuses is _DEFAULT_LOAD_STATUSES
                and path_glob_matches is _DEFAULT_PATH_GLOB_MATCHES):
            query = _DependencyQuery(self.root)
            fingerprint = query.fingerprint
            statuses = _load_observed_statuses(self, evidence_paths or [], fingerprint)
        else:
            statuses = load_observed_statuses(self, evidence_paths or [])
        description = {
            **self.summary(selection),
            "requested_selectors": requested_selectors or {},
            "nodes": {
                "requirements": {identity: self.requirements[identity] for identity in selection["requirements"]},
                "properties": {identity: self.properties[identity] for identity in selection["properties"]},
                "cases": {
                    identity: {
                        **self.cases[identity],
                        "latest_observed_status": statuses.get(identity, "not_loaded"),
                        "current_evidence_fingerprint": fingerprint(self, identity),
                    }
                    for identity in selection["cases"]
                },
                "commands": {identity: self.commands[identity] for identity in selection["commands"]},
            },
        }
        if query is not None:
            query.verify()
        return description


EXECUTION_POLICY = dict(
    OPENSPEC_TELEMETRY="0",
    OPENSPEC_NO_UPDATE_CHECK="1",
    DO_NOT_TRACK="1",
    GOWORK="off",
    GOTOOLCHAIN="auto",
    GOFLAGS="-mod=readonly",
    GOPROXY="off",
    GONOPROXY="none",
    CARGO_NET_OFFLINE="true",
    RUSTUP_AUTO_INSTALL="0",
)


def effective_environment(command):
    return {**os.environ, **command.get("env", {}), **EXECUTION_POLICY}


@lru_cache(maxsize=64)
def executable_bytes(path, identity):
    return sha256_bytes(path.read_bytes())


def execution_inputs(root, command):
    cwd = (root / command.get("cwd", ".")).resolve()
    env = effective_environment(command)
    target = normalized_argv(command)[0]
    if "/" in target:
        candidate = cwd / target
    else:
        search = os.pathsep.join(str(cwd / item) for item in os.get_exec_path(env))
        found = shutil.which(target, path=search)
        candidate = Path(found) if found else None
    executable = None
    if candidate is not None and candidate.is_file():
        candidate = candidate.resolve()
        info = candidate.stat()
        executable = {"path": str(candidate), "sha256": executable_bytes(
            candidate, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))}
    observers = (Path(__file__).resolve(), Path(__file__).resolve().with_name("process_runner.py"))
    return {"env_sha256": sha256_bytes(json.dumps(env, sort_keys=True).encode()), "executable": executable,
            "observer_sha256": {path.name: executable_bytes(path, path.stat().st_ctime_ns)
                                for path in observers}}


def dependency_candidates(root, pattern, files):
    if not re.search(r"[*?\[]", pattern):
        return [pattern] if (root / pattern).is_file() else []
    glob = pattern + "/*" if pattern.split("/")[-1] == "**" else pattern
    physical = {path.relative_to(root).as_posix() for path in root.glob(glob)
                if path.is_file() and ".git" not in path.relative_to(root).parts}
    matcher = path_glob_regex(pattern)
    return sorted(physical | {path for path in files if matcher.fullmatch(path)})


def repository_files(root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if result.returncode == 0:
        return sorted(item.decode(errors="surrogateescape") for item in result.stdout.split(b"\0") if item)
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(root).parts
    )


def dependency_snapshot(root: Path, patterns: list[str]) -> dict[str, list[dict[str, str]]]:
    files = repository_files(root)
    snapshot: dict[str, list[dict[str, str]]] = {}
    for pattern in patterns:
        matches: list[dict[str, str]] = []
        for relative in dependency_candidates(root, pattern, files):
            if not path_glob_matches(relative, pattern):
                continue
            absolute = (root / relative).resolve()
            if not absolute.is_relative_to(root) or not absolute.is_file():
                continue
            matches.append({"path": relative, "sha256": sha256_bytes(absolute.read_bytes())})
        snapshot[pattern] = matches
    return snapshot


def case_evidence_fingerprint(graph: EvidenceGraph, case_id: str) -> str:
    return _case_evidence_fingerprint(graph, case_id, dependency_snapshot)


def _case_evidence_fingerprint(
    graph: EvidenceGraph,
    case_id: str,
    snapshot: Callable[[Path, list[str]], dict[str, list[dict[str, str]]]],
    execution=execution_inputs,
) -> str:
    case = graph.cases[case_id]
    property_row = graph.properties[case["property_id"]]
    requirement = graph.requirements[property_row["requirement_id"]]
    command = graph.commands[case["command_id"]]
    value = {
        "requirement_fingerprint": requirement["fingerprint"],
        "property": property_row,
        "case": case,
        "execution": json.loads(command_key(command)),
        "runner": command["runner"],
        "test_namespace": command.get("test_namespace"),
        "dependencies": snapshot(graph.root, sorted(set(case["invalidation_dependencies"]) | {case["source_path"]})),
        "effective_execution": execution(graph.root, command),
    }
    return sha256_bytes(canonical_json(value))


def load_observed_statuses(graph: EvidenceGraph, paths: list[Path]) -> dict[str, str]:
    return _load_observed_statuses(graph, paths, case_evidence_fingerprint)


def _load_observed_statuses(
    graph: EvidenceGraph, paths: list[Path], fingerprint: Callable[[EvidenceGraph, str], str],
    *, for_reuse: bool = False,
) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for raw_path in paths:
        path = raw_path if raw_path.is_absolute() else graph.root / raw_path
        path = path.resolve()
        if not path.is_relative_to(graph.root) or not path.is_file():
            raise MatrixError(f"evidence result is unavailable or outside repository: {raw_path}")
        report = load_json(path)
        if report.get("change") != graph.change:
            raise MatrixError(f"evidence result belongs to another change: {raw_path}")
        failed = {command["id"] for command in report.get("commands", [])
                  if command.get("status") != "exited" or command.get("exit_code") != 0}
        for case_id, row in report.get("cases", {}).items():
            if case_id not in graph.cases or not isinstance(row, dict):
                continue
            if row.get("evidence_fingerprint") == fingerprint(graph, case_id):
                status = str(row.get("status", "unknown"))
                if status == "passed" and graph.cases[case_id]["command_id"] in failed:
                    status = "command_failed"
                if status == "passed" and for_reuse and not row.get("verified_execution"):
                    status = "unbound_execution"
                statuses[case_id] = status
            else:
                statuses[case_id] = "stale"
    return statuses


_DEFAULT_DEPENDENCY_SNAPSHOT = dependency_snapshot
_DEFAULT_CASE_FINGERPRINT = case_evidence_fingerprint
_DEFAULT_LOAD_STATUSES = load_observed_statuses
_DEFAULT_PATH_GLOB_MATCHES = path_glob_matches


class _DependencyQuery:
    """Share bytes within one static description and recheck before returning it."""

    def __init__(self, root: Path):
        self.root = root
        self.files: list[str] | None = None
        self.matches: dict[str, list[tuple[str, Path, str]]] = {}
        self.digests: dict[Path, str] = {}
        self.executions = {}

    def _project(
        self, pattern: str, files: list[str], digests: dict[Path, str],
    ) -> list[tuple[str, Path, str]]:
        files = dependency_candidates(self.root, pattern, files)
        if not files:
            return []
        prefix = re.split(r"[*?\[]", pattern, maxsplit=1)[0]
        matcher = path_glob_regex(pattern)
        result = []
        for i in range(bisect_left(files, prefix), len(files)):
            relative = files[i]
            if not relative.startswith(prefix):
                break
            if not matcher.fullmatch(relative):
                continue
            physical = (self.root / relative).resolve()
            if not physical.is_relative_to(self.root) or not physical.is_file():
                continue
            if physical not in digests:
                digests[physical] = sha256_bytes(physical.read_bytes())
            result.append((relative, physical, digests[physical]))
        return result

    def _snapshot(self, root: Path, patterns: list[str]) -> dict[str, list[dict[str, str]]]:
        if root != self.root:
            raise MatrixError("evidence query root changed")
        if patterns and self.files is None:
            self.files = repository_files(self.root)
        snapshot = {}
        for pattern in patterns:
            if pattern not in self.matches:
                self.matches[pattern] = self._project(pattern, self.files or [], self.digests)
            snapshot[pattern] = [{"path": relative, "sha256": digest}
                                 for relative, _, digest in self.matches[pattern]]
        return snapshot

    def fingerprint(self, graph: EvidenceGraph, case_id: str) -> str:
        def execution(root, command):
            key = command_key(command)
            if key not in self.executions:
                self.executions[key] = (command, execution_inputs(root, command))
            return self.executions[key][1]
        return _case_evidence_fingerprint(graph, case_id, self._snapshot, execution)

    def verify(self) -> None:
        if any(execution_inputs(self.root, row) != observed for row, observed in self.executions.values()):
            raise MatrixError("Effective command inputs changed during evidence collection")
        if not self.matches:
            return
        files = repository_files(self.root)
        digests: dict[Path, str] = {}
        for pattern, matches in self.matches.items():
            if self._project(pattern, files, digests) != matches:
                raise MatrixError(f"evidence dependencies changed during query: {pattern}")


def parse_go_events(raw: str) -> dict[str, str]:
    observed: dict[str, str] = {}
    priority = {"pass": 0, "skip": 1, "fail": 2}
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        package, test, action = event.get("Package"), event.get("Test"), event.get("Action")
        if isinstance(package, str) and isinstance(test, str) and action in priority:
            identity = f"{package}::{test}"
            observed[identity] = max(observed.get(identity, "pass"), action, key=priority.get)
    return observed


def parse_cargo_events(raw: str, namespace: str) -> dict[str, str]:
    observed: dict[str, str] = {}
    priority = {"pass": 0, "skip": 1, "fail": 2}
    status = {"ok": "pass", "FAILED": "fail", "ignored": "skip"}
    for line in raw.splitlines():
        match = re.match(r"^test (.+?) \.\.\. (ok|FAILED|ignored)$", line.strip())
        if match:
            identity = f"{namespace}::{match.group(1)}"
            outcome = status[match.group(2)]
            observed[identity] = max(observed.get(identity, "pass"), outcome, key=priority.get)
    return observed


def parse_unittest_events(raw: str) -> dict[str, str]:
    raw = raw.replace("\r\n", "\n")
    observed: dict[str, str] = {}
    priority = {"pass": 0, "skip": 1, "fail": 2}
    outcome_status = {
        "ok": "pass",
        "FAIL": "fail",
        "ERROR": "fail",
        "expected failure": "skip",
        "unexpected success": "fail",
    }
    start = re.compile(
        r"^(\S+) \(([^\r\n)]+)\)(?: \.\.\. ?(.*))?$", re.MULTILINE
    )
    outcome_line = re.compile(r"ok|FAIL|ERROR|expected failure|unexpected success|skipped(?: .*)?")
    # Even an incomplete or malformed header ends the preceding test's output.
    boundaries = [match.start() for match in re.finditer(r"^\S+ \(", raw, re.MULTILINE)]
    for offset, end in zip(boundaries, [*boundaries[1:], len(raw)]):
        match = start.match(raw, offset)
        if match is None:
            continue
        following = raw[match.end():end]
        inline = match.group(3)
        if inline is None:
            # Every identity line is a boundary, including unfinished tests.
            # Only its own following shortDescription can carry its outcome.
            description, _, following = following.removeprefix("\n").partition("\n")
            described = re.fullmatch(r".* \.\.\. ?(.*)", description)
            if described is None:
                continue
            inline = described.group(1)
        # A terminal attached to the actual header or shortDescription has
        # precedence over stray output. Conflicting bare events are adverse.
        owned = outcome_line.fullmatch(inline)
        outcomes = [owned.group()] if owned else [
            line for line in following.splitlines() if outcome_line.fullmatch(line)
        ]
        if not outcomes:
            continue
        method, qualified = match.group(1), match.group(2)
        if not qualified.endswith("." + method):
            qualified = qualified + "." + method
        outcome = max(
            ("skip" if value.startswith("skipped") else outcome_status[value] for value in outcomes),
            key=priority.get,
        )
        identity = f"unittest::{qualified}"
        observed[identity] = max(observed.get(identity, "pass"), outcome, key=priority.get)
    return observed


def reparse_unittest_report(graph: EvidenceGraph, source: Path) -> dict[str, Any]:
    """Recover missing observations from unchanged captures, without executing tests.

    The original report and streams remain immutable. Current case fingerprints,
    complete successful command captures and existing observations must agree.
    The normal evidence consumer still validates the declared command and scope.
    """
    source = source.resolve()
    original_bytes = source.read_bytes()
    original = json.loads(original_bytes)
    if original.get("schema_version") != SCHEMA_VERSION or original.get("status") != "incomplete":
        raise MatrixError("Reparse requires a current incomplete report, not an adverse result")
    if not original.get("cases") or not original.get("commands"):
        raise MatrixError("Reparse requires actual retained commands and cases")
    result = copy.deepcopy(original)
    for case_id, row in result["cases"].items():
        if (case_id not in graph.cases or row.get("test_id") != graph.cases[case_id]["test_id"]
                or row.get("evidence_fingerprint") != case_evidence_fingerprint(graph, case_id)):
            raise MatrixError("Retained case or its consumed inputs changed")
    for command in result["commands"]:
        declared = graph.commands.get(command.get("id"), {})
        if declared.get("runner") != "python-unittest":
            raise MatrixError("Only captured unittest observations can be reparsed")
        if (command.get("status") != "exited" or not isinstance(command.get("exit_code"), int)
                or isinstance(command.get("exit_code"), bool) or command["exit_code"] != 0):
            raise MatrixError("Preserve an unsuccessful command instead of recovering a pass")
        streams = []
        for stream in ("stdout", "stderr"):
            locator = Path(command.get(stream + "_artifact", ""))
            companion = source.parent / locator.name
            path = companion if companion.is_file() else locator
            raw = path.read_bytes()
            preview = command.get(stream)
            truncated = command.get(stream + "_truncated")
            checksum, size = command.get(stream + "_sha256"), command.get(stream + "_bytes")
            if (not isinstance(preview, str) or not isinstance(truncated, bool)
                    or checksum is not None and checksum != sha256_bytes(raw)
                    or size is not None and (not isinstance(size, int) or isinstance(size, bool) or size != len(raw))
                    or truncated and (checksum is None or size is None)
                    or (raw[:65536] if truncated else raw).decode("utf-8", errors="replace") != preview):
                raise MatrixError("Retained output does not match its original complete capture")
            streams.append(raw.decode("utf-8", errors="replace"))
        observed = parse_unittest_events("\n".join(streams))
        previous = command.get("observed_tests")
        if not isinstance(previous, dict) or any(observed.get(key) != value for key, value in previous.items()):
            raise MatrixError("Preserve conflicting earlier observations")
        command["observed_tests"] = observed
        for case_id, row in result["cases"].items():
            if graph.cases[case_id]["command_id"] != command["id"]:
                continue
            outcome = observed.get(row["test_id"], "missing")
            status = "passed" if outcome == "pass" else outcome
            if row.get("status") == "missing":
                row["status"] = status
                row["verified_execution"] = status == "passed" and command.get("inputs_verified") is True
            elif row.get("status") != status:
                raise MatrixError("Reparse cannot replace an existing different case result")
    states = {row["status"] for row in result["cases"].values()}
    result["status"] = ("passed" if states == {"passed"} else
                        "failed" if states & {"fail", "command_failed"} else "incomplete")
    parser = Path(__file__).resolve()
    result["observation_recovery"] = {
        "kind": "retained_unittest_output_reparse", "executed_commands": False,
        "original_receipt": {"path": str(source), "bytes": len(original_bytes),
                             "sha256": sha256_bytes(original_bytes)},
        "parser": {"path": str(parser), "sha256": sha256_bytes(parser.read_bytes())},
    }
    return result


def parse_node_tap_events(raw: str) -> dict[str, str]:
    observed: dict[str, str] = {}
    priority = {"pass": 0, "skip": 1, "fail": 2}
    for line in raw.splitlines():
        match = re.match(r"^\s*(ok|not ok)\s+\d+\s+-\s+(.+?)(?:\s+#\s+(SKIP|TODO).*)?$", line)
        if not match:
            continue
        result, name, directive = match.groups()
        outcome = "skip" if directive else ("pass" if result == "ok" else "fail")
        identity = f"node::{name.strip()}"
        observed[identity] = max(observed.get(identity, "pass"), outcome, key=priority.get)
    return observed


def git_state(root: Path) -> dict[str, Any]:
    def command(*args: str) -> tuple[bool, str]:
        result = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, timeout=10, check=False
        )
        return result.returncode == 0, result.stdout.strip()
    head_ok, head = command("rev-parse", "HEAD")
    status_ok, status = command("status", "--porcelain")
    if not head_ok or not status_ok:
        return {"status": "unknown", "head": None, "dirty": None}
    return {"status": "known", "head": head, "dirty": bool(status)}


def run_selection(
    graph: EvidenceGraph,
    selection: dict[str, list[str]],
    output: Path,
    *,
    allow_protected: bool = False,
    require_clean: bool = False,
    requested_selectors: dict[str, Any] | None = None,
    reuse_evidence: list[Path] | None = None,
) -> dict[str, Any]:
    if output.exists():
        raise MatrixError(f"refusing to overwrite evidence: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    provenance = git_state(graph.root)
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        **graph.summary(selection),
        "requested_selectors": requested_selectors or {},
        "git": provenance,
        "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "status": "passed",
        "commands": [],
        "cases": {},
    }
    selected_by_command: dict[str, list[str]] = defaultdict(list)
    snapshot = _DependencyQuery(graph.root)
    fingerprints = {key: snapshot.fingerprint(graph, key) for key in selection["cases"]}

    def case_result(case_id: str, status: str) -> dict[str, Any]:
        case = graph.cases[case_id]
        return {
            "status": status,
            "test_id": case["test_id"],
            "property_id": case["property_id"],
            "polarity": case["polarity"],
            "scenario": case["scenario"],
            "scenario_fingerprint": case["scenario_fingerprint"],
            "setup": case["setup"],
            "observable": case["observable"],
            "red_expectation": case["red_expectation"],
            "green_expectation": case["green_expectation"],
            "invalidation_dependencies": case["invalidation_dependencies"],
            "source_path": case["source_path"],
            "source_sha256": case.get("source_sha256"),
            "evidence_fingerprint": fingerprints[case_id],
        }

    if require_clean and (provenance.get("status") != "known" or provenance.get("dirty") is not False):
        for case_id in selection["cases"]:
            report["cases"][case_id] = case_result(case_id, "provenance_blocked")
        report["status"] = "incomplete"
        report["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return report

    blocked = sorted(set(selection["cases"]) & set(graph.substitution_gaps))
    if require_clean and blocked:
        for case_id in selection["cases"]:
            report["cases"][case_id] = case_result(
                case_id, "substitution_gap" if case_id in graph.substitution_gaps else "blocked_by_sibling_gap"
            )
        report["substitution_gaps"] = [graph.substitution_gaps[case_id] for case_id in blocked]
        report["status"] = "incomplete"
        report["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return report

    for case_id in selection["cases"]:
        case = graph.cases[case_id]
        if case["state"] != "implemented":
            report["cases"][case_id] = case_result(case_id, case["state"])
            report["status"] = "incomplete"
            continue
        command = graph.commands[case["command_id"]]
        if command.get("authority", "local") == "protected" and not allow_protected:
            report["cases"][case_id] = case_result(case_id, "authority_blocked")
            report["status"] = "incomplete"
            continue
        selected_by_command[case["command_id"]].append(case_id)

    reusable = _load_observed_statuses(graph, reuse_evidence or [], snapshot.fingerprint, for_reuse=True)
    for command_id, required in sorted(selected_by_command.items()):
        if all(reusable.get(key) == "passed" for key in required):
            for key in required:
                report["cases"][key] = case_result(key, "passed") | {
                    "verified_execution": True, "reused_from": [str(path) for path in reuse_evidence or []]}
            continue
        row = graph.commands[command_id]
        argv = normalized_argv(row)
        cwd = (graph.root / row.get("cwd", ".")).resolve()
        env = effective_environment(row)
        process = run_process(
            argv,
            cwd,
            env,
            float(row.get("timeout_seconds", 120)),
            output.with_name(f"{output.name}.{command_id}"),
        )
        process_status = str(process["status"])
        exit_code = process["exit_code"]
        stdout = str(process["stdout"])
        stderr = str(process["stderr"])
        stdout_bytes = Path(str(process["stdout_artifact"])).read_bytes()
        stderr_bytes = Path(str(process["stderr_artifact"])).read_bytes()
        stdout_complete = stdout_bytes.decode("utf-8", errors="replace")
        stderr_complete = stderr_bytes.decode("utf-8", errors="replace")
        combined = stdout_complete + "\n" + stderr_complete
        if row["runner"] == "go-test-json":
            observed = parse_go_events(stdout_complete)
        elif row["runner"] == "cargo-test":
            observed = parse_cargo_events(combined, row["test_namespace"])
        elif row["runner"] == "python-unittest":
            observed = parse_unittest_events(combined)
        elif row["runner"] == "node-test-tap":
            observed = parse_node_tap_events(combined)
        else:
            lines = set(combined.splitlines())
            observed = {marker: "pass" for marker in row.get("expected_markers", []) if marker in lines}
        command_result = {
            "id": command_id,
            "argv": argv,
            "cwd": str(cwd),
            "status": process_status,
            "exit_code": exit_code,
            "duration_seconds": process["duration_seconds"],
            "runner_source": process.get("runner_source"),
            "observed_tests": observed,
            "effective_execution": snapshot.executions[command_key(row)][1],
            "stdout_sha256": sha256_bytes(stdout_bytes),
            "stderr_sha256": sha256_bytes(stderr_bytes),
            "stdout": stdout,
            "stderr": stderr,
            "stdout_artifact": process["stdout_artifact"],
            "stderr_artifact": process["stderr_artifact"],
            "stdout_truncated": process["stdout_truncated"],
            "stderr_truncated": process["stderr_truncated"],
        }
        report["commands"].append(command_result)
        if process_status == "exited" and exit_code != 0:
            report["status"] = "failed"
        for case_id in selected_by_command[command_id]:
            expected = graph.cases[case_id]["test_id"]
            observed_status = observed.get(expected, "missing")
            if process_status != "exited":
                status = process_status
            elif observed_status != "missing":
                status = "passed" if observed_status == "pass" else observed_status
            elif exit_code != 0:
                status = "command_failed"
            else:
                status = "missing"
            report["cases"][case_id] = case_result(case_id, status) | {
                "verified_execution": status == "passed" and exit_code == 0}
            if status != "passed":
                next_status = "failed" if status in {"fail", "command_failed"} else "incomplete"
                if report["status"] != "failed":
                    report["status"] = next_status
    report["git_finished"] = git_state(graph.root) if require_clean else provenance
    try:
        snapshot.verify()
        if sha256_bytes(graph.manifest_path.read_bytes()) != report["manifest_sha256"]:
            raise MatrixError("The requirement manifest changed during execution")
        if parse_delta_specs(graph.change_root) != graph.specs:
            raise MatrixError("The parsed requirements changed during execution")
        if require_clean and report["git_finished"] != provenance:
            raise MatrixError("The clean Git checkout changed during verification")
    except (OSError, MatrixError) as error:
        report["input_drift"] = str(error)
        if report["status"] == "passed":
            report["status"] = "incomplete"
        for row in report["cases"].values():
            if row["status"] == "passed":
                row.update(status="input_drift", verified_execution=False)
    else:
        for command in report["commands"]:
            command["inputs_verified"] = True
    report["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def split_values(values: list[str] | None) -> list[str]:
    return [item.strip() for value in values or [] for item in value.split(",") if item.strip()]


def add_selection(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--requirements", action="append")
    parser.add_argument("--properties", action="append")
    parser.add_argument("--scenarios", action="append")
    parser.add_argument("--owners", action="append")
    parser.add_argument("--cases", action="append")
    parser.add_argument("--commands", action="append")
    parser.add_argument("--tests", action="append")
    parser.add_argument("--changed-paths", action="append")
    parser.add_argument("--all", action="store_true")


def requested_selection(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "requirements": split_values(args.requirements),
        "properties": split_values(args.properties),
        "scenarios": split_values(args.scenarios),
        "owners": split_values(args.owners),
        "cases": split_values(args.cases),
        "commands": split_values(args.commands),
        "tests": split_values(args.tests),
        "changed_paths": split_values(args.changed_paths),
        "all": bool(args.all),
    }


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--root", type=Path, default=Path.cwd())
    result.add_argument("--change", required=True)
    result.add_argument("--manifest", type=Path)
    subparsers = result.add_subparsers(dest="operation", required=True)
    subparsers.add_parser("fingerprints")
    subparsers.add_parser("validate")
    subparsers.add_parser("inspect-bindings", help="Census stock source bindings without running tests")
    query = subparsers.add_parser("query")
    add_selection(query)
    query.add_argument("--evidence", action="append", type=Path)
    run = subparsers.add_parser("run")
    add_selection(run)
    run.add_argument("--output", required=True, type=Path)
    run.add_argument("--allow-protected", action="store_true")
    run.add_argument("--require-clean", action="store_true")
    run.add_argument("--evidence", action="append", type=Path)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    root = args.root.resolve()
    change_root = root / "openspec" / "changes" / args.change
    try:
        if args.operation == "fingerprints":
            specs = parse_delta_specs(change_root)
            sources: dict[str, str | None] = {}
            default_manifest = change_root / "verification.json"
            if default_manifest.is_file():
                raw = load_json(default_manifest)
                for case in raw.get("cases", []):
                    if not isinstance(case, dict) or not isinstance(case.get("source_path"), str):
                        continue
                    source = safe_relative(case["source_path"], "case source path")
                    absolute = root / source
                    sources[source.as_posix()] = sha256_bytes(absolute.read_bytes()) if absolute.is_file() else None
            print(json.dumps({
                "specifications": {
                    f"{capability}::{title}": row for (capability, title), row in specs.items()
                },
                "test_sources": sources,
            }, indent=2, sort_keys=True))
            return 0
        manifest = args.manifest
        if manifest is not None and not manifest.is_absolute():
            manifest = root / manifest
        if args.operation == "inspect-bindings":
            report = inspect_bindings(root, args.change, manifest)
            print(json.dumps(report, indent=2, sort_keys=True))
            return 1 if report["issue_cases"] else 0
        if manifest is None and not (change_root / "verification.json").is_file():
            if args.operation == "validate" and not parse_delta_specs(change_root):
                print(json.dumps({
                    "status": "not_required",
                    "change": args.change,
                    "reason": "no ADDED or MODIFIED behavioral requirements",
                }, indent=2, sort_keys=True))
                return 0
        graph = EvidenceGraph(root, args.change, manifest)
        if args.operation == "validate":
            print(json.dumps({"status": "passed", **graph.summary()}, indent=2, sort_keys=True))
            return 0
        requested = requested_selection(args)
        selection = graph.select(
            requirement_ids=split_values(args.requirements),
            property_ids=split_values(args.properties),
            scenarios=split_values(args.scenarios),
            owners=split_values(args.owners),
            case_ids=split_values(args.cases),
            command_ids=split_values(args.commands),
            test_ids=split_values(args.tests),
            changed_paths=split_values(args.changed_paths),
            all_cases=args.all,
        )
        if args.operation == "query":
            print(json.dumps({
                "status": "passed",
                **graph.describe(selection, args.evidence, requested),
            }, indent=2, sort_keys=True))
            return 0
        output = (args.output if args.output.is_absolute() else root / args.output).resolve()
        if not output.is_relative_to(root):
            raise MatrixError("evidence output must stay inside repository")
        report = run_selection(
            graph,
            selection,
            output,
            allow_protected=args.allow_protected,
            require_clean=args.require_clean,
            requested_selectors=requested,
            reuse_evidence=args.evidence,
        )
        print(json.dumps({
            "status": report["status"],
            "artifact": str(output),
            "git": report["git"],
            "requested_selectors": report["requested_selectors"],
        }, sort_keys=True))
        return 0 if report["status"] == "passed" else 1
    except MatrixError as error:
        print(json.dumps({"status": "invalid", "reason": str(error)}, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
