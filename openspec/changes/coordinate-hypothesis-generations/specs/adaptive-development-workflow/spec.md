## ADDED Requirements

### Requirement: Research generations retain exact assignments and integration decisions

The coordinator SHALL preserve immutable generation inputs, assignment
ownership and the exact reviewed evidence of candidates queued for integration.
It SHALL retain separately the reasons to continue, diagnose or wait.

#### Scenario: A generation carries forward independently supported work

- **WHEN** the owner reconciles observations for a frozen hypothesis generation
- **THEN** exact resource identities and complete evaluation states drive continuation and integration
- **AND** incompatible candidates need a combined check and partial or failed attempts do not advance no-gain patience
- **AND** stale comparison inputs or unbound review cannot promote a candidate

### Requirement: Classification tradeoffs expose costs and preserved successes

A paired classification policy SHALL report net benefit across an explicit
false-positive cost range, paired gains and losses, and eligible decisions.
Unadjudicated changes SHALL remain uncertain.

#### Scenario: A measured change meets its scoped benefit and retention guards

- **WHEN** a scoped candidate and incumbent classify the exact same cases
- **THEN** the selected rule derives the endpoint benefits and applicable coverage and retention checks
- **AND** lost incumbent true positives and unknown labels cannot disappear in the aggregate comparison
