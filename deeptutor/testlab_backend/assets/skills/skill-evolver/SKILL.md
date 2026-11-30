---
name: skill-evolver
description: Capture verified working procedures and draft improvements to the current Agent's own skills. Use when the user asks to remember a workflow, turn experience into a reusable skill, improve an existing skill, or inspect pending skill candidates. Changes require offline evaluation and administrator approval before they affect production.
---

# Skill evolver

Help the current Agent turn verified experience into reviewable skill
candidates. You may operate only on the current Agent's skills supplied by the
`skill_evolver` tools. Never select another Agent or provide a filesystem root.

## When to use

- The user asks to remember a procedure, save a skill, or optimize a skill.
- A task required non-obvious investigation, user correction, or several failed
  attempts before reaching a verified result.
- The user asks to inspect this Agent's skill-learning proposals.

Do not create a skill for a one-off answer, unsupported guess, or one-line fact.
Keep a single fact in the platform memory when appropriate.

## Use the controlled tools

- `mcp__skill_evolver__capture_experience` preserves the current execution for
  the platform extraction worker.
- `mcp__skill_evolver__read_source_skill` reads a skill in this Agent's current
  scope before proposing an edit.
- `mcp__skill_evolver__stage_skill_proposal` writes only to the assigned
  candidate area. It never promotes or modifies a live skill.
- `mcp__skill_evolver__list_my_candidates` lists this Agent's own proposals.

Before editing an existing skill, retrieve its current content and choose
`update` instead of creating a duplicate. A useful candidate records the
procedure, the failure it avoids, a passing check, and any ruled-out dead end.
Preserve relevant scripts, references, and assets; do not rewrite only prose
while leaving broken supporting files.

## Preconditions for a candidate

A candidate must have:

1. a reusable, multi-step procedure;
2. a named failure pattern or user correction;
3. a passing check, clean command exit, passing test, or explicit confirmation;
4. at least one ruled-out dead end when the procedure was discovered through
   non-trivial debugging.

If the evidence is insufficient, report what remains to verify instead of
claiming the workflow was validated. Never record credential values; record
only the approved credential source or environment variable name.

The candidate remains outside the live Skill catalog. Only the platform's
isolated baseline/candidate evaluation can qualify it for administrator review.
You cannot mark it passed or adopt it yourself.
