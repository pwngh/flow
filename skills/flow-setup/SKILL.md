---
name: flow-setup
description: Configure Flow proof for a Git repository. Discover test, lint and build commands, confirm the team's PR proof bar, and install its project rules and proof CLI.
---

Work from the target Git repository. Read the existing `.flow/prove.json`, `AGENTS.md` and `CLAUDE.md` when present. Inspect CI workflows, `package.json` scripts and lockfile, Makefile targets, `Cargo.toml`, `build.sh` and equivalent files that exist. Identify the commands the project actually uses, including dependency preparation for a fresh checkout. Discover commands by reading the files.

Reuse decisions already supplied by the user or recorded in the project's Flow rules and policy. Ask the remaining questions together. Show which commands setup will run on the user's repository and let the user confirm any newly discovered checks.

1. What proves a change works in this repo? Show the proposed ordered commands and their working directory. Checks start at the repository root in a fresh checkout of HEAD.
2. Do you want PRs blocked if proof is missing? Record a required or advisory merge rule. Point projects that want enforcement to the receipt-mode GitHub Action and its required check.
3. Which models or reviewers do you use? Record the answer as guidance. “None” is a valid answer.

Use the confirmed checks as the entire input document for the setup helper. Each check has a unique name and an argv array. For example, a repository with a committed npm lockfile might use `{"checks":[{"name":"install","argv":["npm","ci"]},{"name":"test","argv":["npm","test"]}]}`. Preserve an existing repo script when it already handles environment setup, shell syntax or a subdirectory.

Locate `scripts/setup.py` relative to **this installed skill** and `scripts/flowd.py` relative to the installed **flow-prove** skill. In a project these skills typically sit together under `.agents/skills/` or `.claude/skills/`. For a Claude plugin use the corresponding skill resources shipped with that plugin. If only flow-setup was installed, install the companion with `npx skills add pwngh/flow --skill flow-prove` for the active agent. Use the installed scripts, separate from any similarly named script in the target project.

Pass the confirmed JSON on stdin to this command, substituting the actual paths and answers:

```sh
python3 -I -S "$SETUP_SKILL/scripts/setup.py" --repo . \
  --runner "$PROVE_SKILL/scripts/flowd.py" \
  --merge-bar "$MERGE_BAR" --reviewers "$REVIEWERS" < "$CONFIRMED_POLICY"
```

Use `required` or `advisory` for `MERGE_BAR`. The helper writes `.flow/prove.json` and maintains a delimited block in each project rules file. It preserves existing text and a shared CLAUDE.md → AGENTS.md symlink. A rerun with identical answers leaves those files intact.

Set `RUNNER` to the `runner` path in the helper's JSON response. Setup normally installs its Python runner as `$FLOW_HOME/bin/flowd` (default `~/.flow/bin/flowd`). If an existing native CLI owns that name, setup preserves it and tries `flowd-proof`. If both names are occupied, setup reports the bundled `scripts/flowd.py`. Use the matching command form for the entire rehearsal.

| Step | Installed runner | Bundled source fallback |
|---|---|---|
| Diagnose | `"$RUNNER" doctor --repo .` | `python3 -I -S "$RUNNER" doctor --repo .` |
| Prove | `"$RUNNER" prove --repo . --format markdown` | `python3 -I -S "$RUNNER" prove --repo . --format markdown` |
| Verify | `"$RUNNER" verify "$RECEIPT" --repo . --check-logs` | `python3 -I -S "$RUNNER" verify "$RECEIPT" --repo . --check-logs` |

Run doctor from the target repository first.

- **Ready:** Run prove now. Keep the complete PR block from stdout and the local receipt path from stderr. Use that path for `RECEIPT` and run verify. Report the commit, check outcomes and verified receipt path. Include a failed check or verification error in the result.
- **Pending commit:** The new policy differs from the one at HEAD, or the repository has no first commit. If the user has already authorized committing these setup edits, follow the project's usual commit process and preserve unrelated staged work. Rerun doctor against the new commit and take the ready path. Otherwise report `pending_commit`, show the policy diff, and give the exact doctor and prove commands to run after the user commits. A pending setup has no receipt for its new policy.
- **Error:** Report the failing doctor check and its proposed fix. Recheck after resolving it.

Show which project files changed and the exact runner invocation. Keep signing keys and private command output out of the setup report.
