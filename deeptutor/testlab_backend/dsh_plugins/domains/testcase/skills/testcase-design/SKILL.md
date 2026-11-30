# Test-case design and explicit save

This resource is packaged as the runtime skill `testcase-design`; the plugin's TypeScript prompt module owns its runtime body.

1. Gather the requirement, actor, preconditions and expected outcomes.
2. Prefer a regular step-based case; BDD requires both a feature and a scenario.
3. Keep design drafts separate from persisted cases.
4. Create or update a single case only when explicitly asked to save it.
5. Read an existing case before update, reuse its version, and replace steps and tags as whole lists.
6. Never move directories or conceal unresolved Provider outcomes.
