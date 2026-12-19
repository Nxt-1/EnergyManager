# EnergyManager project instructions

The active application is `energymanager/`. Use this root file for agent instructions across the project.

## Selective documentation discovery

1. Search the relevant symbols and the [architecture routing table](energymanager/docs/ARCHITECTURE.md#documentation-routing) first. Before changing behavior, identify the owning specification and read its applicable sections.
2. Read [WORK_STATE.md](energymanager/docs/WORK_STATE.md) for active authorization, ownership and blockers. Follow the [work state maintenance procedure](energymanager/docs/RUNBOOK.md#maintaining-work-state) when starting, updating or closing work. For authorized future work, use the applicable proposal and workpage if present.
3. Follow conditional links when a change affects another contract. Expand scope when source inspection shows an indirect effect. Reuse already loaded context and check actual Git/files when resuming.
4. Open only the relevant [runbook](energymanager/docs/RUNBOOK.md) procedure, decision or evidence. Use historical material to answer specific questions. User decisions control over proposals and historical records.

Each requirement has one authoritative home. Replace superseded text, update implemented contracts with behavior, and review affected examples/formulas/links. Move accepted future work to specifications when implemented and verified. Retire completed proposals/workpages after preserving unique requirements, rationale and evidence. A contract-preserving refactor requires no specification change. Use the [documentation validator](energymanager/docs/RUNBOOK.md#documentation-validation).

## Authorization and collaboration

- Application changes require explicit user authorization. Questions, screenshots, design agreement, backlog items and historical checkpoints permit discussion and read-only investigation. Requested docs changes can proceed. Preserve unrelated staged and working changes.
- Authorization to implement does not authorize choosing unspecified functional behavior. Resolve uncertainty using authoritative specifications and confirmed user decisions first. When material uncertainty remains regarding requirements, business rules, user-visible behavior or scope, ask focused questions and await clarification before implementing the affected behavior.
- Resolve routine technical implementation decisions independently. Do not request clarification where the choice has no material effect on the agreed behavior. Never silently resolve conflicting user requirements.
- Architecture discussions agree scope and criteria. Use a fresh implementation chat for an authorized implementation task and retain it through related fixes/release. Follow the [task-chat procedure](energymanager/docs/RUNBOOK.md#task-specific-implementation-chats) for requested creation, registration, coordination and completion. Archive only verified completed chats.
- Registered architecture/implementation pairs may coordinate directly within scope. Record durable answers and return changed policy, requirements or scope to the user.

## Implementation and delivery

- For solver changes, follow the [solver change procedure](energymanager/docs/RUNBOOK.md#solver-changes) from research through user review and qualification, including small changes to candidate generation.
- Before delivered-code work load `C:/Users/Arne/.codex/skills/code3/SKILL.md`. Follow its scope exclusions and mixed-task rules. If missing, find skill metadata `name: code3`. If unavailable, ask for its location and continue useful read-only work. Use the repository's required checks.
- Verify offline with labelled deterministic fixtures and fake/local endpoints. Live HA/databases, hardware, real notifications and installation deployment require separate explicit authorization. Distinguish synthetic checks, benchmarks and live-unverified behavior.
- A small, isolated fix may be developed directly on a clean main matching the published baseline. Use separate branches in Codex-managed worktrees for large releases, parallel work or a checkout with unrelated changes. Use external development storage and follow the [workspace procedure](energymanager/docs/RUNBOOK.md#local-development-workspace-and-completion-based-cleanup) for drafts, resumable checkpoints and preview-first cleanup. Protect active/paused work and unique evidence. Deleting original installation backups or user-supplied data requires explicit approval.
- Use the [verification sequence](energymanager/docs/RUNBOOK.md#verification-sequence-and-stopping-rules), subject to the external dependency rules below. Review acceptance before expensive gates, compare unrelated failures with main early and bound browser waits. Reconcile shared records rather than overwriting with stale copies.
- For an authorized ready release, reconcile published main and verify the integrated revision locally. Integrate in release order. For small fixes, prefer a single push to main so mandatory CI runs once and publishes automatically on success. Publication confers no installation authority. Documentation-only changes require no application version bump or image release.
- Update scoped docs with implementation. Record known verification results and pending dependencies in the external checkpoint and final reply. Keep work resumable. Do not buy credits, switch to paid APIs, create automations as usage-limit workarounds or promise automatic resumption.

## External workflows and dependencies

- Do not actively wait for CI, remote builds, release workflows or other chats. Do not use polling, sleep loops or repeated status checks.
- Complete applicable local verification, initiate authorized remote workflows, record the commit, workflow links and pending status, then return control to the user.
- When blocked by another task or chat, record the dependency and end the turn. Resume when the user requests continuation or provides new information.
- Check external results once when needed upon resumption. Pending verification is not successful verification. Preserve all required release gates and dependency ordering.
- Continue independent useful work within the authorized scope when available, but do not invent additional work to occupy waiting time.
- These rules take precedence over runbook procedures requiring active waiting. The user may report remote failures for subsequent investigation.
