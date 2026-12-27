## ADDED Requirements

### Requirement: Verification reuse preserves executed inputs and the command result

The workflow SHALL bind reusable verification to the inputs observed during execution and the accepted command outcome. It SHALL preserve the real test observations while refusing stale, failed or unbound acceptance.

#### Scenario: Verification reuses only a complete matching command

- **WHEN** a current gate consumes earlier verification evidence
- **THEN** matching verified observations can be reused
- **AND** input drift, unknown completion or a failed command cannot become a pass

### Requirement: Held evidence stays distinct from approval metadata

A held PASS SHALL require observations distinct from the candidate, reservation and approval metadata, bound to the exact evaluator and review frame.

#### Scenario: Held evidence binds the exact reserved run

- **WHEN** the workflow records a held review
- **THEN** separately observed results can bind the exact reservation
- **AND** reused comparison or approval metadata cannot count as held observations

### Requirement: Campaign integration preserves reviewed verification

The optional campaign SHALL verify the reviewed snapshot before any selected local Git application. It SHALL preserve completed work through exact readback and keep indeterminate attempts visible.

#### Scenario: A verified campaign advances only its exact target

- **WHEN** a campaign verifies, reviews or resumes an integration
- **THEN** exact positive evidence permits the recorded target to advance once
- **AND** changed evidence cannot authorize a new target advance

### Requirement: Optional scheduling follows observed eligibility

The runner SHALL use its selected fixed batches or opt-in ready queue with equivalent review and verification. Ready dispatch requires matching eligibility for disjoint assignments and sufficient independent review capacity.

#### Scenario: Ready dispatch is guarded by its actual work

- **WHEN** a coordinator selects a dispatch route
- **THEN** an eligible ready lane can start before the fixed-batch barrier
- **AND** overlap or an unverified prediction keeps fixed dispatch available
