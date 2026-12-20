## ADDED Requirements

### Requirement: Evidence-bound swarm delivery

A swarm plan SHALL preserve the OpenSpec change, frozen comparison frame, declared write owners and independent verifier. A candidate review SHALL bind its exact revision and retained evidence. The workflow SHALL preserve failed and blocked reviews, and SHALL NOT treat a plan, result file or experimental score as authorization or release acceptance.

#### Scenario: Plan and independent candidate review

- **WHEN** disjoint research or implementation lanes return results to the declared implementer
- **THEN** the candidate packet identifies the exact code and comparison evidence the distinct verifier examines
- **AND** overlapping writes, a changed input, reused sealed holdout, or a review for a different packet cannot supply acceptance

### Requirement: Observed native swarm usage

The swarm observer SHALL count each unique retained native response once and report incomplete or unmeasured evidence explicitly. It SHALL distinguish reported cached tokens, observed output and unknown runtime facts, including usage when a source records only a cumulative session total.

#### Scenario: Native response replay and missing observation

- **WHEN** journals include duplicate responses from resumed or copied sessions, conflicting usage, or interrupted streams
- **THEN** matching observations are counted once, conflicts fail visibly, and missing usage does not become an observed zero
- **AND** the observer makes no dispatch-latency or billing claim from a response snapshot

### Requirement: Static evidence query reuse

A stock read-only evidence query MAY reuse identical inventory and dependency hashes for its own evaluation. It SHALL preserve existing fingerprint and receipt semantics, guard the observed content and membership at completion, and keep custom consumer owners and execution-time validation on their supported paths.

#### Scenario: Exact query parity and invalidation

- **WHEN** a stock query repeats overlapping dependencies or the same receipt identity
- **THEN** the query returns the same fingerprints as uncached evaluation on unchanged inputs
- **AND** relevant content, membership, or path replacement invalidates the reusable query result
- **AND** a custom dependency owner or test-running operation stays on its own supported path
