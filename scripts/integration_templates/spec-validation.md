Before writing in sync or archive, run native strict validation of the exact
selected change (`openspec validate <change> --type change --strict --json --no-interactive`).
A warning about discarded content or another strict failure stops writes.
Reuse an exact strict receipt when the change, source and native tool match.

For each newly introduced capability, supply a meaningful `## Purpose` before
synchronization; native archive can otherwise insert a placeholder that fails
strict main-spec validation. After sync/archive, run
`openspec validate <capability> --type spec --strict --json --no-interactive`
for every affected main spec, preserving the selected store/root. Inspect its
requirements, links and scenarios. A successful archive command alone is not
valid synchronization; repair any resulting spec defect and revalidate.
A blocking sync result stops archive. Preserve the cause and the unwritten
or unresolved work in the change evidence.
