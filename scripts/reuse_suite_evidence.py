#!/usr/bin/env python3
"""Complete package modules once using exact same-run observations."""

import argparse
import json
from pathlib import Path
import sys
import unittest

if __package__:
    from . import requirement_tests as evidence
else:
    import requirement_tests as evidence


def identities(suite):
    if isinstance(suite, unittest.TestCase):
        yield "unittest::" + suite.id()
    else:
        for child in suite:
            yield from identities(child)


def verified_modules(graph, report, expected):
    if (report.get("status") != "passed" or report.get("change") != graph.change
            or report.get("git_finished") != evidence.git_state(graph.root)
            or report["git_finished"].get("dirty") is not False):
        return set()
    snapshot = evidence._DependencyQuery(graph.root)
    reusable = set()
    for command in report["commands"]:
        spec = graph.commands[command["id"]]
        argv = evidence.normalized_argv(spec)
        if (spec["runner"] != "python-unittest" or spec.get("cwd", ".") != "."
                or spec.get("env") or spec.get("authority", "local") != "local"
                or argv != command.get("argv") or "-m" not in argv
                or not command.get("inputs_verified") or command["exit_code"] != 0
                or command["status"] != "exited"):
            continue
        module_arg = argv.index("-m") + 1
        if argv[module_arg] != "unittest" or any(arg not in {"-B", "-u"} for arg in argv[1:module_arg - 1]):
            continue
        modules = [arg for arg in argv[module_arg + 1:] if arg != "-v"]
        if (len(modules) != 1 or modules[0] not in expected
                or command["effective_execution"] != evidence.execution_inputs(graph.root, spec)):
            continue
        module = modules[0]
        bound = graph.by_case_command[command["id"]]
        retained = report.get("cases", {})
        if not bound or any(
            key not in retained or retained[key].get("status") != "passed"
            or retained[key].get("verified_execution") is not True
            or retained[key].get("evidence_fingerprint") != snapshot.fingerprint(graph, key)
            for key in bound
        ):
            continue
        if not all(command["observed_tests"].get(test) == "pass" for test in expected[module]):
            continue
        for stream in ("stdout", "stderr"):
            path = Path(command[stream + "_artifact"])
            if not path.is_file() or evidence.sha256_bytes(path.read_bytes()) != command[stream + "_sha256"]:
                break
        else:
            reusable.add(module)
    snapshot.verify()
    return reusable if report["git_finished"] == evidence.git_state(graph.root) else set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--change", required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--module", action="append", required=True)
    parser.add_argument("--run-missing", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    sys.path.insert(0, str(root))
    modules = list(dict.fromkeys(args.module))
    suites = {module: unittest.defaultTestLoader.loadTestsFromName(module) for module in modules}
    expected = {module: set(identities(suite)) for module, suite in suites.items()}
    if any(not names or any(not test.startswith(f"unittest::{module}.") for test in names)
           for module, names in expected.items()):
        parser.error("every required module must load its exact unittest identities")
    try:
        reused = verified_modules(evidence.EvidenceGraph(root, args.change), evidence.load_json(args.evidence), expected)
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(str(error))
    pending = [module for module in modules if module not in reused]
    if pending and not args.run_missing:
        parser.error("current complete passing evidence is unavailable for " + ", ".join(pending))
    print(json.dumps({"reused_modules": sorted(reused), "executed_modules": pending}), flush=True)
    if not pending:
        return 0
    tests = unittest.TestSuite(suites[module] for module in pending)
    result = unittest.TextTestRunner(verbosity=2).run(tests)
    return 0 if result.wasSuccessful() and result.testsRun and not result.skipped else 1


if __name__ == "__main__":
    sys.exit(main())
