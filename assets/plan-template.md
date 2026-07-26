# <Plan Title>

## Goal Description

<Clear statement of the macro objective: what needs to be accomplished and why it matters>

## Final Deliverables

<The concrete artifacts and behaviors that must exist when the work is done — files, features,
docs, observable behaviors. This is the definition of "done".>

- <Deliverable 1>
- <Deliverable 2>

## Requirements

<Numbered, verifiable statements of the final state. Each must be checkable by a reviewer.
Group by kind; omit a category when it has no entries. Do NOT expand into per-criterion
positive/negative test pairs.>

### Functional

- R1: <...>
- R2: <...>

### Non-Functional

- R3: <performance, compatibility, style, ...>

### Constraints

- R4: <hard limits: mandated tech choices, compatibility promises, ...>

## Verification Strategy

<How the finished work as a whole will be verified: expected test levels, the exact check
commands that must pass (build, test, lint, typecheck), and integration checks with observable
expected results. Whole-plan verification only — no per-requirement test pairs.>

## Scope Boundaries

### Upper Bound (Maximum Acceptable Scope)

<The most comprehensive acceptable implementation — complete without over-engineering>

### Lower Bound (Minimum Acceptable Scope)

<The minimum that still satisfies every requirement>

### Allowed Choices

- Can use: <technologies, approaches, patterns that are allowed>
- Cannot use: <technologies, approaches, patterns that are prohibited>

## Milestones and Dependencies

1. <Milestone 1>: <description>
   - <workstream / step>
2. <Milestone 2>: <description> (depends on: <Milestone 1>)

<Relative dependencies only — no dates, no effort estimates>

## Feasibility Hints

> Reference only — one possible path, not a prescription.

- <path/to/relevant/code> — <why it matters>

## Open Decisions

- DEC-1: <topic> — <options and tradeoffs> — Status: `PENDING` (blocking) or `PENDING (nonblocking, user-approved)`

(Write "None" when nothing is pending.)

## Review Log

- Draft review (Chief Architect): <rounds, key agreements and disagreements, outcome: cleared | capped | skipped>
- Plan review (Chief Engineer): <rounds, key agreements and disagreements, outcome: cleared | capped | skipped>
- Launch gate: <GO/NO-GO history per iteration and reviewer>
- Overall status: `reviewed: converged` | `reviewed: partially_converged` | `unreviewed`

## Implementation Notes

- When writing the implementation, avoid leaking plan-only markers (requirement IDs such as
  "R1", "DEC-N") into code or comments where they carry no domain meaning; prefer descriptive,
  domain-appropriate names.

--- Original Draft Start ---

<verbatim content of source.md — the immutable human input>

--- Original Draft End ---
