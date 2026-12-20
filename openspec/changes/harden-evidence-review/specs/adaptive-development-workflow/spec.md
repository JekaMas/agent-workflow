## ADDED Requirements

### Requirement: Assertion bindings and test outcomes retain exact ownership

The shared evidence runner SHALL keep exact test boundaries and expose
stock source drift independently of test identity and custom projections.

#### Scenario: Source and event faults stay visible

- **WHEN** an owner inspects changed test bindings or reuses a captured unittest stream
- **THEN** stale digests, missing identities and delegated projections remain distinct
- **AND** incomplete or multiline headers cannot move a later result onto a previous test

### Requirement: Empirical comparisons retain scope and held evidence

Optional empirical comparisons SHALL isolate paired membership, unknown
outcomes, equivalent outputs and actual held evaluation artifacts.

#### Scenario: A comparison does not conflate different observations

- **WHEN** two arms are compared or a separately selected held result is presented
- **THEN** the receipt preserves the frozen inputs and recomputes paired counts or exact-output elapsed time
- **AND** missing or mismatched observations and unbound held evaluations cannot support the corresponding claim

### Requirement: Native usage supports exact selected turns

Native usage reporting SHALL attribute scoped observations to exact
selected threads and turns, deduplicate responses and preserve incomplete
coverage.

#### Scenario: A fork contains inherited and active use

- **WHEN** an owner selects exact native turns across retained journals
- **THEN** selected records determine response totals, settings and terminal evidence
- **AND** inherited records, unavailable counters and incomplete terminal outcomes do not become complete observed use
