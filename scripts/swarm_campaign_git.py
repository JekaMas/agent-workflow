"""Isolate campaign Git work and apply only an exact local fast-forward."""

from contextlib import contextmanager
import fcntl
from pathlib import Path

if __package__:
    from . import swarm_flow as flow
else:
    import swarm_flow as flow


def _metadata(worktree):
    return Path(flow.git(worktree, "rev-parse", "--absolute-git-dir"))


@contextmanager
def _lock(worktree):
    with (_metadata(worktree) / "swarm-campaign.lock").open("a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield _metadata(worktree)


def _status(worktree):
    entries = flow.git(worktree, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                       "--no-renames", "--ignore-submodules=none").split("\0")
    return [(entry[:2], entry[3:]) for entry in entries if entry]


def _idle(worktree):
    metadata = _metadata(worktree)
    if any((metadata / name).exists() for name in (
        "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer"
    )):
        raise flow.FlowError(f"An incomplete Git operation remains in {worktree}")


def _clean(worktree):
    _idle(worktree)
    if _status(worktree):
        raise flow.FlowError(f"Worktree has changes; preserve them before continuing: {worktree}")


def require_clean_revision(worktree, revision, step):
    _guard_index(worktree)
    _clean(worktree)
    if flow.git(worktree, "rev-parse", "HEAD") != revision:
        raise flow.FlowError(f"{step} changed the exact Git revision: {worktree}")


def _scratch(root, common, base, requested, purpose):
    if requested.is_symlink():
        raise flow.FlowError(f"Scratch worktree cannot be a symbolic link: {requested}")
    path = requested.resolve()
    if any(path.is_relative_to(area) or area.is_relative_to(path) for area in (root, common)):
        raise flow.FlowError("Choose a separate scratch path outside the target and Git metadata")
    expected = {"repository": str(common), "base": base, "worktree": str(path), "purpose": purpose}
    # Git's shared worktree records can collide when concurrent adds use the same basename.
    with (common / "swarm-campaign-worktrees.lock").open("a+b") as registration:
        fcntl.flock(registration, fcntl.LOCK_EX)
        created = not path.exists()
        if created:
            flow.git(root, "worktree", "add", "--detach", "--", str(path), base)
        worker, actual_common = flow.checkout(path)
        if actual_common != common or flow.git(worker, "rev-parse", "--abbrev-ref", "HEAD") != "HEAD":
            raise flow.FlowError(f"Expected a detached scratch worktree in the same repository: {worker}")
        marker = _metadata(worker) / "swarm-campaign-worktree.json"
        if created:
            flow.record(marker, expected)
        if not marker.is_file() or flow.read(marker) != expected:
            raise flow.FlowError(f"Scratch worktree does not belong to this campaign step: {worker}")
    return worker


def open_worker(root, base, path):
    """Create or reopen the campaign-owned detached research checkout."""
    root, common = flow.checkout(Path(root))
    flow.commit(root, base)
    worker = _scratch(root, common, base, Path(path), "research")
    head = flow.git(worker, "rev-parse", "HEAD")
    if head != base:
        intent = _capture_intent(worker)
        if intent is None:
            raise flow.FlowError(f"Researcher moved the scratch HEAD outside coordinator capture: {worker}")
        _check_captured(worker, base, head, intent)
    return worker


def _capture_intent(worker):
    path = _metadata(worker) / "swarm-campaign-capture.json"
    return flow.read(path) if path.is_file() else None


def _unaliased(worktree, raw):
    logical, physical = flow.ownership_path(worktree, raw)
    path = worktree / logical
    if physical != path or any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(worktree)):
        raise flow.FlowError(f"Refusing an aliased research path: {raw}")
    if path.is_file() and path.stat().st_nlink != 1:
        raise flow.FlowError(f"Refusing a multiply linked research path: {raw}")
    return logical


def _guard_index(worktree):
    entries = flow.git(worktree, "ls-files", "-v", "-z").split("\0")
    if any(item and (item[0] == "S" or item[0].islower()) for item in entries):
        raise flow.FlowError("Research index hides changes with skip-worktree or assume-unchanged")


def _changed(worktree, before, after):
    return [name for name in flow.git(worktree, "diff", "--name-only", "-z", "--no-renames",
                                      before, after).split("\0") if name]


def _check_captured(worker, base, head, intent):
    _clean(worker)
    _guard_index(worker)
    if (intent["base"] != base
            or flow.git(worker, "rev-list", "--parents", "-n", "1", head).split() != [head, base]
            or flow.git(worker, "rev-parse", head + "^{tree}") != intent["tree"]
            or flow.git(worker, "show", "-s", "--format=%s", head) != intent["subject"]
            or sorted(_changed(worker, base, head)) != intent["paths"]):
        raise flow.FlowError(f"Research HEAD differs from the recorded capture: {worker}")


def capture_worker(root, worker, base, writes, job):
    """Commit the owned research delta, or reuse its exact prior capture."""
    worker = open_worker(root, base, worker)
    owners = [_unaliased(worker, path) for path in flow.paths(writes, "writes", empty=True)]
    subject = "Capture swarm research " + flow.text(job, "job")
    if "\n" in subject or "\r" in subject:
        raise flow.FlowError("Use one line for the research job")
    with _lock(worker) as metadata:
        _idle(worker)
        _guard_index(worker)
        head = flow.git(worker, "rev-parse", "HEAD")
        intent = _capture_intent(worker)
        if head != base:
            if intent is None or intent["subject"] != subject or intent["owners"] != writes:
                raise flow.FlowError("Research HEAD is not a capture for the declared assignment")
            _check_captured(worker, base, head, intent)
            return head
        if intent is not None:
            raise flow.FlowError(f"An interrupted research capture remains in {worker}")
        changes = _status(worker)
        if not changes:
            return None
        if any(code[0] != " " and code != "??" for code, _ in changes):
            raise flow.FlowError("The researcher must leave changes unstaged for coordinator capture")
        paths = sorted(raw for _, raw in changes)
        for raw in paths:
            changed = _unaliased(worker, raw)
            if not any(changed.is_relative_to(owner) for owner in owners):
                raise flow.FlowError(f"Research changed a path outside its assignment: {raw}")
        flow.git(worker, "--literal-pathspecs", "add", "-A", "--", *paths)
        index = flow.git(worker, "--literal-pathspecs", "ls-files", "--stage", "-z", "--", *paths)
        if any(entry.split(" ", 1)[0] in {"120000", "160000"} for entry in index.split("\0")):
            raise flow.FlowError("The captured delta cannot introduce a symbolic link or Git submodule")
        tree = flow.git(worker, "write-tree")
        intent = {"base": base, "tree": tree, "subject": subject, "paths": paths, "owners": writes}
        flow.record(metadata / "swarm-campaign-capture.json", intent)
        flow.git(worker, "commit", "-m", subject)
        head = flow.git(worker, "rev-parse", "HEAD")
        _check_captured(worker, base, head, intent)
        return head


def stage(root, base, revisions, path):
    """Integrate exact candidates in a separate worktree for combined checks."""
    root, common = flow.checkout(Path(root))
    flow.commit(root, base)
    revisions = flow.paths(revisions, "candidate revisions")
    for revision in revisions:
        flow.commit(root, revision)
        flow.git(root, "merge-base", "--is-ancestor", base, revision)
    integration = _scratch(root, common, base, Path(path), "integration")
    with _lock(integration) as metadata:
        _clean(integration)
        _guard_index(integration)
        plan = {"base": base, "candidates": revisions}
        plan_ref = flow.record(metadata / "swarm-campaign-stage.json", plan)
        outcome = metadata / "swarm-campaign-staged.json"
        head = flow.git(integration, "rev-parse", "HEAD")
        if outcome.is_file():
            if flow.read(outcome) != {"plan": plan_ref, "revision": head}:
                raise flow.FlowError("The integration HEAD differs from the recorded combined result")
        else:
            if head != base:
                raise flow.FlowError(f"An interrupted integration remains in {integration}")
            for revision in revisions:
                flow.git(integration, "merge", "--no-edit", "--no-overwrite-ignore", revision)
            _clean(integration)
            head = flow.git(integration, "rev-parse", "HEAD")
            flow.record(outcome, {"plan": plan_ref, "revision": head})
        for revision in revisions:
            flow.git(integration, "merge-base", "--is-ancestor", revision, head)
        return integration, head


def apply(root, base, staged, target_branch, *, already_applied=False):
    """Fast-forward the explicitly selected clean local target to a verified SHA."""
    root, _ = flow.checkout(Path(root))
    flow.commit(root, base)
    flow.commit(root, staged)
    branch = flow.text(target_branch, "target branch")
    expected = f"refs/heads/{branch}"
    with _lock(root):
        if flow.git(root, "symbolic-ref", "--quiet", "HEAD") != expected:
            raise flow.FlowError("The requested local target branch must be checked out")
        _clean(root)
        _guard_index(root)
        head = flow.git(root, "rev-parse", "HEAD")
        if head not in {base, staged}:
            raise flow.FlowError("The local target advanced from the recorded campaign base")
        if already_applied and head != staged:
            raise flow.FlowError("The local target moved after its recorded Git application")
        flow.git(root, "merge-base", "--is-ancestor", base, staged)
        if head != staged:
            flow.git(root, "merge", "--ff-only", "--no-overwrite-ignore", staged)
        if (flow.git(root, "symbolic-ref", "--quiet", "HEAD") != expected
                or flow.git(root, "rev-parse", "HEAD") != staged):
            raise flow.FlowError("The target did not reach the exact verified branch and revision")
        _clean(root)
    return staged
