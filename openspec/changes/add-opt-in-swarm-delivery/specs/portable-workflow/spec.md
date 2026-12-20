## ADDED Requirements

### Requirement: Opt-in OpenSpec swarm entry points

The shared package SHALL offer an explicitly selected swarm operation through both repository client adapters and a separately named managed personal skill. It SHALL preserve ordinary OpenSpec artifacts, the default apply route, consumer pins, and the authority rules of the selected project.

#### Scenario: Rendered opt-in and default routes

- **WHEN** a consumer adopts or updates this package
- **THEN** the profile receives the canonical Codex and Claude swarm adapters unless it disables them
- **AND** invoking the swarm remains an explicit action
- **AND** existing schema and default apply rules are preserved
- **AND** an invalid selection or unmanaged personal skill conflict fails visibly
