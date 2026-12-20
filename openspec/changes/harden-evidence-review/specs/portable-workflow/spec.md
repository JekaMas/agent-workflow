## ADDED Requirements

### Requirement: Readiness composes native and evidence gates

The shared readiness entry SHALL check native strict artifacts, current task
completion, discovery and the complete graph before reporting a pass.

#### Scenario: Incomplete workflow inputs stop readiness

- **WHEN** an adopted change is checked for readiness
- **THEN** strict native and task checks and a valid discovery ledger precede complete clean-tree evidence execution
- **AND** a structural or discovery failure does not become a graph-backed readiness result

### Requirement: Reviewed managed upgrade preserves project-owned routing

A managed consumer SHALL be able to review and preserve a project-owned
profile and guide on update without accepting unrelated drift or changing
the recorded source.

#### Scenario: Existing local workflow files can be explicitly retained

- **WHEN** an updater reviews a managed profile and guide and replays that exact plan
- **THEN** their bytes survive the exact source and revision update
- **AND** stale plans, incompatible pins and unrelated managed edits fail before application
