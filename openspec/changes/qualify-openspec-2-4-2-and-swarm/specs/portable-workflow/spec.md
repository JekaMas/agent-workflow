## ADDED Requirements

### Requirement: Native compatibility includes the qualified OpenSpec patch

The shared native adapter SHALL qualify OpenSpec 2.4.2 and preserve previously qualified versions. It SHALL distinguish required instructions, exact task state, and strict structural validity.

#### Scenario: Project guidance reaches the native lifecycle

- **WHEN** a selected change is verified through the native adapter
- **THEN** the qualified CLI reads the project guidance and exact completion state
- **AND** invalid or missing project guidance cannot qualify
