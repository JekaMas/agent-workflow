# Evidence integrity in an OpenSpec change

| Gap a review can miss | Why it survives | Shared workflow correction |
| --- | --- | --- |
| A current goal supersedes part of the active spec | The structural parser sees declarations and scenario text; it does not interpret which decision has authority. | Bind current decisions, affected requirement and task IDs and the actual project profile in the existing review frame. Independently reconcile the active contract against those sources before changing them. Carry forward stronger historical claims in their original scope. |
| An extra heading would lose policy on archive | Parsed requirement fingerprints and loose validation can omit text. A passed graph alone does not catch it. | Run native strict in the actual selected root before sync or archive writes. Combined readiness runs strict, guidance and task closure, discovery and executable graph checks in order. |
| Raw totals are presented as product or quality completion | Task checkboxes, output IDs, executed tests and quality observations have different denominators. | State each denominator and scope separately. Use the project's actual functional and consumer evidence for product claims. Preserve synthetic controls and historical inventories in their own scope. |
| Source drift hides additional missing or renamed tests | A normal validation can stop at the first stale edge, and a name can exist in another class or module. | Run the stock source binding census. It exposes simultaneous stale and vanished edges, leaves existing receipts untouched and identifies project projections for their owners. Refresh a declared binding only with traceable before and after sources, then qualify the affected case. |
| A later native status overwrites an earlier test failure | Multiline headers, incomplete events, mixed stderr and CRLF are legitimate capture shapes. | Keep exact ownership of observed test headers and terminals. Reparse retained raw captures without rerunning the suite when the inputs and capture are sufficient. A parser change does not convert unobserved tests into passes. |
| A clean new checkout lacks retained fixtures or a local guide | A Git pin is source identity, with private evidence and project-owned configuration separately controlled. | Declare actual consumed local dependencies. Use the reviewed managed update plan for local profiles and guides. It preserves the selected bytes and refuses unrelated drift or a stale plan. A private overlay still needs its exact project restoration source. |
| Quality, timings, or usage are combined across different frames | A hash proves file identity. It cannot prove comparable populations, equivalent outputs, or terminal coverage. | Use paired comparison receipts where observations permit. Keep known and unknown labels, abstentions, boundaries, cache state, failures and actual selected turns visible. A held evaluation is tied to its reservation; the reviewer checks evaluator independence and evidence meaning. |

For an exact stock source census use:

```sh
python3 -B .agents/workflow/scripts/requirement_tests.py --root . --change CHANGE inspect-bindings
```

It inspects available declared edges even when ordinary validation would stop.
A nonzero result identifies the affected evidence. Continue with the project
adapter for its custom projections. Do not recreate earlier receipts from
current hashes. Record changed code, cases, commands, assertions, and external
inputs before deciding what to repeat.

## Evidence in a paired claim

`scripts/comparison_receipt.py FRAME BASELINE CANDIDATE` verifies mechanically
paired observations. Freeze the frame before selection. It has
`schema_version: 1`, `mode` (`classification` or `equivalent-runtime`),
`operation`, `population`, `partition`, `evaluator_sha256`,
`reference_sha256`, and nonempty `cases` with unique `id` fields. Classification
cases also contain a Boolean or null `reference`. Runtime frames include
`start`, `finish`, and `cache_state`. Bind the actual evaluator and reference
locators in the review packet.

Each arm supplies `revision`, `configuration_sha256`, `frame_sha256` of the
exact frame bytes, and `observations`. Classification uses `decision` with
`positive`, `negative`, or `abstain`. A known positive with an abstention
contributes to FN and is also reported separately. A positive prediction with
a null reference is unadjudicated. Decision coverage counts non-abstaining
decisions across frozen eligible cases. Missing records produce an incomplete
comparison. Runtime supplies `outcome`, `elapsed_seconds`, and
`output_sha256`; only completed observations with identical accepted output
bytes are eligible for the exact runtime comparison. Failed attempts remain
visible and do not produce a time-to-success delta.

Use the resulting receipt alongside raw frame and arm files in the existing
swarm packet. Source truth, admissible reference quality, causal interpretation,
thresholds and authorization remain independent review decisions. Projects can
choose whether a separate holdout is useful. These checks create no mandatory
final set, sample size, or external reviewer for ordinary engineering.

For native usage use `scripts/swarm_observations.py JOURNAL --turn THREAD_ID TURN_ID`.
Repeat `--turn` for exact campaign turns. Retain separate response, token,
terminal and paid-cost coverage. Subscription consumption and paid charges
cannot be derived from token counts alone.

## Tradeoffs and preservation of correct decisions

For scoped binary classifications, `comparison_receipt.py ... --tradeoff POLICY`
accepts policy version 1 with a positive `false_positive_cost_range`,
`min_coverage` and `max_coverage_drop`. Optional `min_precision` and `min_recall`
apply to the adjudicated outcomes. Optional `min_tp_retention` measures how
many specific incumbent true positives survive.

At each endpoint, benefit is avoided FN minus weighted added FP. With fixed
reference membership, recovered TP and avoided FN are the same event. The
receipt also shows lost true positives and gained and removed false positives
separately. For unadjudicated decision changes the conservative bound charges
each additional positive as a possible false alarm and each removed positive
as a possible missed finding. This changes eligibility without claiming those
unknown cases have known labels.

Select plausible relative costs and the coverage and retention guards in the
evaluation frame before examining a new candidate. Weights travel with the
operation and its downstream effect. A retrospective sensitivity analysis can
compare already exposed candidates while leaving operating authority and
follow-up evidence explicit. Do not retune the range in order to accept a
preferred output. See [cost-sensitive decision thresholds](https://scikit-learn.org/stable/auto_examples/model_selection/plot_cost_sensitive_learning.html).

When the operation prioritizes finding real positives, use its best supported
result at the verified scope. More false positives may be acceptable when the
true-positive gain outweighs their cost across the declared range. Preserve
the counts and identities of recovered and lost positives and added and removed
false positives. A lost incumbent true positive is a measured loss. It becomes
a veto only through a protection the operation actually declares, such as an
explicit retention floor or a protected class of outcomes. Distinguish the cost
of a false suggestion in a review queue from the cost of a false assertion in
a released result. The same detector can qualify for one operation while the
other continues to require stronger evidence.

For example, moving from 20 TP and 4 FP to 24 TP and 6 FP gives four avoided
misses and two extra false alarms. At a cost of 0.25–1 per false alarm, the
observed benefit is 3.5–2 per evaluation. If one earlier TP was lost, record it
alongside the five newly found positives and check any declared protection.
Report coverage and outcomes with unknown references separately. Small
matched comparisons can support scoped adoption after independent verification
of the actual consumer. A wider quality claim needs evidence for that scope.

## Reuse of executed checks

Pass earlier receipts to the requirement runner with `run --evidence RECEIPT`.
Reuse binds the exact selected cases, successful command, effective execution
inputs and consumed files. Declare the exact paths or bounded globs a test consumes. Both literal
and glob dependencies include matching ignored files inside the repository.
Effective inherited environment values are represented by a single digest.
Receipts retain exact observations when a command fails or its input changes,
and those outcomes cannot become proof of a successful command. A clean
acceptance gate checks Git state at both ends.

Run the affected evidence gate with `make check-evidence CHANGE=CHANGE`.
It consumes matching complete module observations before running missing suites.
Keep the full `make check` package qualification when its inputs change and
retain its independent greens when a change affects only evidence handling.
