# Opt-in OpenSpec swarm delivery

Use the managed personal `$sdd-swarm` skill for an explicitly selected task.
Adoption or an intentional pin update adds `$openspec-swarm` for Codex and
`/opsx:swarm` for Claude. Invoke them explicitly. The native schema and
ordinary apply operation remain the default. A profile can set
`"swarm_mode": false` to omit these routes. The regular update previews
removal of existing managed swarm adapters and refuses to remove edited
or aliased files.

Start with the exact repository, worktree, selected pin, change, and native
OpenSpec status and apply instructions. That project owns its normal commands
and product evidence. With an older project pin, use its supported apply and
verification commands alongside authorized coordination, or deliberately
prepare and validate a pin update.

## Roles and execution

| Role | Responsibility |
| --- | --- |
| Coordinator | Resolve user intent, current source, permission and measurable outcome. Assign independent lanes and handle genuine scope decisions and requested delivery. |
| Research worker | Explore a separate hypothesis or design. Return versioned runnable artifacts, comparable results, and first failures with their original receipts. |
| Implementer | Own the selected change and its test/consumer proof. Assign one retained independent verifier and handle repair. Assign exact paths when work can be split without interference. |
| Independent verifier | Inspect the actual candidate, exact evidence and requested scope. Record acceptance, defects, blocked observations and uncertainty. Stay through material repairs. |

Coordination and implementation can share an owner. The independent verifier
must differ from the implementer. Use authorized current-task collaboration.
Selection of the skill, a manifest or a result does not establish paid, external
execution, cross-chat, or publication authority.

For **autoresearch**, record the comparator, sources, evaluator, case set,
authority and stop conditions. Use a fresh serial control when claiming a
swarm advantage, and compare actual usage and time to the same eligible
outcome. Try independent approaches first where useful. Retain complementary
candidates when appropriate. A proved ceiling can justify moving to an
independent evaluation when no required iteration or secondary objective
remains. Use a separate final holdout when the empirical design selects one.
Keep its answers and private evaluator state outside worker handoffs.

Run a cycle by assigning hypotheses, implementing runnable candidates, judging
them against the frozen comparator, and retaining the results and reasons for
selection. Combine candidates only after measuring each effect, then evaluate
the combination on the same comparison cases. Carry the strongest eligible
candidate and unresolved alternatives into the next cycle. Record every
completed non-improving cycle against the declared patience rule. On expiry,
inspect metric sensitivity, data coverage and disagreement before closing or
changing the research design. A new design gets its own comparison record.

For **autoimplementation**, start from the native change contract and current
tasks. Give workers useful bounded ownership, share current evidence and
respect shared writers. Select and repair a candidate against the actual
product path. Run the smallest invalidated checks during repair; then verify
the stable required selection and normal delivery. The independent verifier
inspects the actual code and evidence before the implementer closes tasks.
Keep failures, unknowns and scope limits through revalidation.
Use fresh workers when a lane needs a new approach. Keep the same independent
verifier for repair and revalidation of the selected change.

## Efficient evidence

- A handoff identifies the change, exact contract, source and candidate
  revisions, owned lane, paired result and guards, unresolved failures, and
  locators to complete approved inputs and outputs. Keep the complete
  source history searchable. Preserve author identity and source versions.
- Prefer a readable current-state packet with a full historical archive.
  Retain disconfirming evidence and failed attempts. Measure time to an
  accepted outcome alongside input, cached and output tokens; compact
  text alone does not establish a latency or quality gain.
- Bind reusable gate evidence to exact requirement, scenario, command,
  evaluator, code, dependency and input identities. Use the pinned project
  runner for test selection and receipt reuse. Batch stock read-only
  fingerprint queries. Query reuse does not persist across command execution
  or replace custom dependency owners.
- Deduplicate recorded native responses by identity across fork and resume.
  Record unknowns for incomplete usage, timing or provenance. A turn
  aggregate cannot establish per-request latency or billing. Local evidence
  caching, provider prefix reuse and serving-engine KV residency are distinct.
- Report models, effort and service tiers as observed, subscription use
  separately from paid charges, and incomplete coverage explicitly. Include
  failed attempts and verification in the campaign spend record.

## Mechanical records

Use the pinned package's `scripts/swarm_flow.py` and
`scripts/swarm_observations.py` for the normal command interfaces. The plan
names the actual collaboration roles and bound comparison inputs:

```json
{
  "change": "improve-example",
  "base_revision": "<full Git commit>",
  "frame": {"name": "paired-inputs-v1", "files": ["openspec/changes/improve-example/verification.json"]},
  "implementer": "implementation-owner",
  "verifier": "independent-reviewer",
  "lanes": [
    {"id": "research", "owner": "research-owner", "writes": []},
    {"id": "code", "owner": "implementation-owner", "worktree": ".", "writes": ["src/metric.py", "tests/test_metric.py"]}
  ],
  "final_holdout": false
}
```

Keep the run directory private and use fresh paths. Retain the packet path
and digest returned by freeze. Declare portable write paths. Their scopes
are compared case-insensitively after Unicode normalization, including paths
that do not yet exist. Preserve the original manifest and the run's saved
plan and reservation anchors.

```sh
python3 -B .agents/workflow/scripts/swarm_flow.py plan --root . --manifest "$manifest" --run-dir "$run"
python3 -B .agents/workflow/scripts/swarm_flow.py freeze --run-dir "$run" --candidate "$commit" --evidence "$result"
python3 -B .agents/workflow/scripts/swarm_flow.py decide --run-dir "$run" --packet "$packet" --review "$review"
python3 -B .agents/workflow/scripts/swarm_observations.py "$native_rollout"
```

For a plan with `final_holdout: true`, use `reserve-holdout --run-dir "$run"
--packet "$packet"` before opening the held evaluation. The review names
the `verifier`, `packet_sha256`, `verdict` and a `receipt` with `path` and
`sha256`. A held PASS also supplies `holdout_evaluation` naming
`packet_sha256`, `reservation_sha256`, and `evaluator` and `result` file
references. Bind the evaluator in `frame.files` without exposing held
answers. The result JSON names the exact packet, reservation and evaluator
SHA-256 and links separately observed `observations` by path and digest.
See [evidence integrity](evidence-integrity.md) for scoped empirical and
native-usage comparisons. Authenticate the verdict through the actual independent reviewer
and retain that response. Packet consistency alone does not establish
reviewer authorship or delivery authority.

## Successive generations

The coordinator reads the current evidence, gives each researcher one testable
hypothesis with a falsifier, and chooses exact resources and owners. A named
hypothesis should distinguish a new mechanism or source from a repeated run.
Keep the current-generation instructions compact and retain the full source
and failed runs where authorized readers can inspect them.

Derive hypotheses from observed failures, disagreement between candidates, or
the strongest remaining gap in the ordinary consumer. Before running, record
the prior result and case references, the proposed cause and change, the
predicted movement on observable outcomes, and a result that would disprove
the explanation. Freeze the incumbent, matched cases and units, evaluator,
known and unknown labels, held inputs when used, and scoped promotion rule.
Identify the expected gain, allowed losses by consumer, responsible owner and
what the next generation can learn from a positive, negative or inconclusive
result. Prefer the smallest comparison that can change a decision. Reuse
compatible observations and distinguish reused references from fresh evidence.

Treat model combinations, judges and fine-tuning as hypotheses with their own
comparators. Measure a composition against its strongest applicable component
and remove the proposed addition in an ablation when that separates its effect
from the rest of the route. Keep tuning inputs separate from the observations
used for selection claims. For classification, use the [paired tradeoff
receipt](evidence-integrity.md#tradeoffs-and-preservation-of-correct-decisions)
and the actual consumer's declared priorities. Do not infer a zero-loss guard
from a list of measured losses. Promote an independently verified gain at its
verified scope while other hypotheses are still under investigation.

Use `scripts/swarm_generations.py plan --root REPO --run-dir NEW --manifest FILE`.
The manifest names `name`, `base_revision`, a `tracks` object with optional
per-track `patience`, and hypotheses with `id`, `track`, `owner`, `objective`,
`writes`, `effects` and `resources`. Declare named reusable files in the
top-level `resources` object by path and SHA-256. For a later generation bind
the preceding completed `result.json` in `previous` by path and SHA-256.

Use `reconcile --run-dir RUN --results FILE`, where each result names its
hypothesis ID, `status`, and a path-and-SHA receipt. The statuses are
`positive`, `no_gain`, `blocked`, and `failed`. A positive also needs the
exact independently accepted `swarm_flow` decision. Use the active host's
authorized collaboration to dispatch the planned assignments. The tool records
partial results, exact and stale reuse, next actions and integration candidates.

Stage every revision in `merge_queue` on an isolated integration branch from
the recorded baseline. Compatible paths can still interact through dependent
behavior, so run the ordinary combined checks and reuse unaffected receipts.
Candidates in `combined_review` need a newly evaluated and independently
reviewed combined candidate. A carried candidate with a changed integration
baseline needs a current binding. Promote the verified branch through the
project's normal merge route. A queue or receipt grants no new authority.

Use the `tracks` actions to decide whether another generation has a useful
prospect. A declared patience threshold counts completed no-gain generations
per track. An incomplete or failed execution has its own repair or data action.
After `diagnose`, identify the changed mechanism, new evidence or material
resource before authorizing another research cycle. Record why the target is
met, which distinct hypotheses can still alter the selection, or the specific
missing signal that prevents another discriminating comparison. A count of
completed rounds alone does not establish a quality ceiling.

### Run the complete campaign

Use `scripts/swarm_campaign.py --root REPO --config CONFIG --run-dir PRIVATE_RUN`
to execute the coordinator loop. Use a private directory outside the target
checkout and its Git metadata. Run the same invocation to resume an exact
campaign. A started host attempt without a terminal remains visible for
inspection. Completed exact jobs are read back without another call.

A campaign configuration has `schema_version: 1`, an exact `goal` and
`change`, names for `coordinator` and a distinct `reviewer`, a
`researchers` allowlist and an explicit `parallelism`. It includes
`host_argv` and the project's exact combined `verify_argv` commands as
JSON argv arrays. Bind adapter scripts and settings such as a roles file in
`host_inputs`, and optional named reusable sources in `resources`, by their
path and SHA-256. `timeout_seconds` and `generation_limit` are optional named
limits. An optional `merge_branch` must be the checked-out clean local
target. If it is omitted, the command stops at an independently reviewed
integration checkout for the caller to handle. The runner never pushes.

For the built-in Codex host, use this argv form:

```text
["python3", "-B", "/absolute/shared/scripts/swarm_codex_host.py",
 "--codex", "/absolute/codex", "--roles", "/absolute/roles.json"]
```

The roles file maps each of `coordinator`, `researcher`, `reviewer` and
`integration` to an object with optional `model` and `reasoning_effort`.
The adapter uses that Codex installation's current authentication and normal
configuration. Research gets a writable isolated worktree. The coordinator
and reviewers use read-only native runs. The adapter retains the complete
native request, stream, terminal and answer without an artificial context or
generation cap.

A configured host receives two final positional arguments for a job request
and a reply file. Each completed reply echoes its exact `role` and `job`.
A governing stop is an exact echoed `policy_halt` result or host exit 77.
Its first evidence remains visible and queued work is not dispatched after
the stop. An optional `host_evidence` array binds exact nested files under
the private attempt directory.

The coordinator proposes hypotheses, then receives the reconciled generation.
When carried positives overlap, a new joint hypothesis can declare
`combines` with their exact revisions. The joint scope must cover the old
candidates and the new review binds their previous decisions. The campaign
stages in a disposable checkout, then verifies and independently reviews that
exact checkout before advancing the selected target. After a track reaches
its declared patience and reports `diagnose`, the runner requires a changed
objective and a bound resource with new bytes for that track before dispatch
can continue. The workflow broadens no declared permissions or spending authority.

See the [Codex non-interactive interface](https://learn.chatgpt.com/docs/non-interactive-mode)
for native CLI configuration and output.

### Dispatch eligibility

Fixed batching is the default. To request ready dispatch, declare
`scheduling` with `mode: "ready"`, `review_slots`, and `assessments`.
The assessment map keys are digests from
`swarm_schedule.schedule_frame_sha256(jobs)` for the generation's exact
normalized hypothesis map. Each value contains the same `plan_sha256`,
`fixed_lower_seconds` and `ready_upper_seconds`. Put the underlying
timing data and method in the campaign's bound resources or host inputs.
The bounds are predictions for accepted equivalent work.

Ready dispatch requires width two, more than one batch, two available
independent-review slots, disjoint writes and effects, and a ready upper
bound below the fixed lower bound. Omitted, stale and unfavorable
assessments use fixed batches. The campaign records the selected mode
and reason in each generation's `schedule.json`, while using the same
evidence, review and integration gates for both modes.
