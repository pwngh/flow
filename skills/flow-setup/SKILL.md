---
name: flow-setup
description: Configure Flow proof for a Git repository. Discover test, lint and build commands, confirm the team's PR proof bar, and install its project rules and proof CLI.
---

Work from the target Git repository. Read the existing `.flow/prove.json`, `AGENTS.md` and `CLAUDE.md` when present. Inspect CI workflows, `package.json` scripts and lockfile, Makefile targets, `Cargo.toml`, `build.sh` and equivalent files that exist. Identify the commands the project actually uses, including dependency preparation for a fresh checkout. Discover commands by reading the files.

Ask these three questions together. Offer concrete choices from this repo and carry forward current settings as defaults.

1. What proves a change works in this repo? Show the proposed ordered commands and their working directory. Checks start at the repository root in a fresh checkout of HEAD.
2. Do you want PRs blocked if proof is missing? Record a required or advisory merge rule. This selection writes project guidance; GitHub branch protection is a separate setting.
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

Show the resulting diff, the executable path in the helper's JSON response, and the first prove command. With the default Flow home the CLI is normally `~/.flow/bin/flowd prove`. If the helper returns a different name, use that path; a previous Flow runtime may already own `flowd`. For an ordinary shell with no existing `flowd`, adding the reported bin directory at the **end** of PATH makes `flowd prove` available. Keep shell profiles intact. Proof uses committed policy and source, so include the setup edits in the team's usual commit before the first run.
