---
name: feature-stages
description: >-
  Guides the feature implementation cycle and routes requests through the
  six-stage contract. Use only for routing, unknown state, contract and gate
  questions. Do not conciliate, generate tasks, implement code or audit. Use
  operational skills for those actions.
---

# Feature stages

Use the complete cycle for product work with an agreed specification. Read only the contract and artifacts needed for the current transition; do not
implement without closed conciliation and a valid principal task list. Do not
rewrite the baseline to fit code. This skill writes no feature artifact: it only routes.

## Choose the proportional path

For a small correction, run:

```bash
python3 <skills-root>/feature-stages/scripts/expres.py <repo> [--base REF]
```

The express lane permits one production file and at most 20 production lines,
with no excluded route, new CA or public-interface change. Tests do not count.
If the result is `no cabe`, or the two human confirmations are unavailable,
open a normal stage. Record accepted express changes in `EXPRES.md` with the
command, its exit and the human confirmation; `doctor.py` rejects an
incomplete row, an accumulation and a change over an open stage's file.
See [express-lane.md](references/express-lane.md).

## Read the contract before acting

```bash
python3 <skills-root>/feature-stages/scripts/next_step.py <feature-root> [--stage NN-slug] [--json]
python3 <skills-root>/feature-stages/scripts/preflight.py <feature-root> [--fase <skill>] [--json]
python3 <skills-root>/feature-stages/scripts/doctor.py <feature-root>
python3 <skills-root>/feature-stages/scripts/tasks.py pending <stage> [--json]
```

`preflight.py` lists what the phase must read and what it must not, with a
reason for each omission: no silent cut (P11, P14). Without
`**Presupuesto de contexto:**` in the conciliation it only reports; with it,
`--check` fails when the read exceeds the budget. The recommended budget per
phase is in [stage-contract.md](references/stage-contract.md).

`tasks.py pending <stage>` answers which task IDs are still unchecked across
`TAREAS.md` and its deltas without re-reading the lists, and flags a
`**Estado:**` that declares `implementada`/`auditada` while a task is still
unchecked. It projects the checkbox and decides nothing; the pending gaps of
the contract are still `validate_stage.py`'s `ERROR:` lines.

`next_step.py` is read-only and returns exactly one public state:
`trabajando`, `verificando`, `declarada-cerrada` or `necesita-decision`, plus
the next skill and blockers. `declarada-cerrada` means the index and the audit
declare the stage closed; it does **not** mean the artifact contract passes —
run `validate_stage.py` for that. `doctor.py` reports structural
contradictions. Never guess the next skill or replace `necesita-decision` with
a default.

For audit work, also use:

```bash
python3 <skills-root>/feature-stages/scripts/snapshot.py <repo> --exclude <feature-root> --exclude .yerro/approvals.yml
python3 <skills-root>/feature-stages/scripts/validate_stage.py <stage> --repo <repo>
```

`snapshot.py` and `diff_scope.py` read one policy for what is not the audited
tree —stage documents, `.yerro/`, the agent tooling that travels with the repo
(`.agents/`, `skills-lock.json`), local secrets, Finder noise and Python
bytecode— from `scripts/audited_tree.py` (B-52). Updating the skill does not
reopen the stage; `.claude/` and `.cursor/` do count as code.

## Gates

A stage is ready to implement only with closed conciliation, stable CA IDs,
closed or justified dependencies, a principal `TAREAS.md`, and bidirectional
traceability. Each criterion has a decision origin; each task has `Test-first:`,
a reproducible `Test:` command that invokes a runner, and a `Sensibilidad:` that
shows the test could fail. See
[decision-traceability.md](references/decision-traceability.md) and
[evidence.md](references/evidence.md).

A stage is done only when every principal CA is `cumple`, required evidence and
checks pass, the closing pass declares `**Veredicto (calidad):** aceptable`
(conformance alone does not close), each `E-NN` row shows a demonstrated
`Sensibilidad` (a ledger that only proves the test passed does not close), the
audited snapshot is current, risk was not lowered, and there is no blocking
deviation. Snapshot, risk and delta-budget rules live in
[stage-contract.md](references/stage-contract.md).

## Routing

| Intent | Skill or command |
|---|---|
| New feature or split a spec | `identify-feature-stages` |
| Decisions, scope or questions | `conciliate-stage` |
| Closed conciliation | `generate-stage-tasks` |
| Approved task list | `implement-stage` |
| Implemented or close request | `audit-stage` |
| Unknown state | `next_step.py` |

Preserve the six phases and their boundaries. Domain-specific rules stay out of
this package. Templates are in [templates.md](templates.md); maintenance rules
are in [skill-maintenance.md](references/skill-maintenance.md).

## When in doubt

Do not guess product intent, scope, evidence level, risk, owner or a closed
decision. Reply visibly with **Contexto**, **Pregunta** and **Propuesta** before
asking for a choice. AskQuestion is only the option picker. See
[decision-and-questions.md](references/decision-and-questions.md).

## After compaction

Context does not survive compaction. Re-read the state from `README.md`,
`TAREAS.md` and `git log`; do not remember it. Run
`next_step.py <feature-root> --reconcile` before acting: it prints the pending
tasks and the commits that touch the stage, so you do not re-execute work that
is already done.
