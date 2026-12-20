# Add opt-in swarm delivery

## Why

Our relay experiments found that fresh workers can reduce elapsed search time, but late cycles overfit known development panels, and a small handoff can cost more when a worker has to reconstruct it. Evidence collection and selection need explicit owners, native receipts, and a fast exact query path.

## What Changes

- Add an opt-in OpenSpec swarm operation for autoresearch and implementation with an independent verifier. Keep the standard schema, default apply flow, and project-pinned authority.
- Record lane ownership, frozen comparison inputs, candidates, failures, and independent review receipts. Support a sealed final evaluation for empirical research that needs one.
- Measure usage from unique native response records. Speed up stock read-only evidence queries while preserving exact fingerprints, including when bytes or file membership change.

## Capabilities

### Modified Capabilities

- `portable-workflow`: personal and project discovery of the opt-in swarm operation.
- `adaptive-development-workflow`: explicit ownership, independent acceptance and measurement for swarm work and safe reuse of static evidence queries.

## Impact

Canonical shared skills, renderer, opt-in project profile, managed personal routing, workflow evidence tools, and their tests. The active installed package is the base. Product rules, project-specific pins, hosted cache controls and paid authority are outside the change.
