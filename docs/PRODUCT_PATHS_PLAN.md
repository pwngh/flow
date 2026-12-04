# Receipts, Flow Runtime and session replay

The README and guides describe today's commands. The proposals below cover CLI installation, agent skills and optional uses for Flow Runtime and session replay. For the trusted worker, GitHub App checks and merge rules, see the [fleet verification plan](AGENT_FLEET_PLAN.md).

### 1. Make `flow` agree across installs

The npm package's `flow` command runs `doctor`, `prove` and `verify`. The Python distribution's `flow` command runs recording and replay commands. With both installed, the shell runs whichever comes first on `PATH`. The native `flowd` delegates its proof commands to the Python script shipped with the skills.

Add proof command dispatch to `bindings/python/flowd/cli.py` and include the existing standalone runner in the Python wheel and source distribution. Keep one source for proof execution and authentication. Add `flow-session` as the explicit name for the Python recording CLI. Preserve the existing pip-installed session commands and `python -I -m flowd` during migration. When the shell finds npm's `flow` first, direct session users to `flow-session`. Preserve native IR commands and the lightweight npm install. Update the Python packaging and `.github/workflows/release.yml`. Finish this migration before documenting `--require-pass` across installs in fleet slice 1.

**Test.** Install the npm tarball, native archive, Python wheel and source distribution outside the checkout. Run the same passing and failing receipts through each proof entry point. Compare verdicts, heads and exit codes. Test both PATH orders with npm and Python installed together, including `flow-session --help` and one existing replay command through Python. Keep a package-specific command in the README until the corresponding artifact passes.

### 2. Let the two skills handle the common cases

Update `skills/flow-prove/SKILL.md` to check for a GitHub PR URL before inspecting local files. Dispatch the URL to `verify --repo` and return its verdict and head. Keep local receipt generation and verification available. Make `--reviewers` optional in `skills/flow-setup/scripts/setup.py`. Omitting it should preserve existing reviewer guidance and let a new project configure proof without choosing a reviewer. Keep the explicit flag, including the answer `none`.

Align `commands/prove.md` and Codex display metadata with the skill. Verify the URL from an empty directory using an installed Claude Code skill, the Claude plugin alias and the installed Codex skill. Record each host's version and the command the skill ran. Rerun setup on new and previously configured repositories. Check a shared instructions symlink, private key handling and idempotency in `bindings/python/tests/test_skill_setup.py`. This slice can start independently of CLI packaging.

### 3. Pilot a typed decision only if a team needs one

At commit `29215ca`, 109 of the 117 tracked `.flow` files were test inputs and eight were examples. The bindings use compiled IR, and the WebAssembly playground compiles Flow source. Teams that maintain Flow programs can add `flowc --check-only path/to/program.flow` to their proof policy. The worker needs the compiler installed. The receipt records whether the program passed the compiler's checks.

Start with a merge rule a team needs, such as requiring a device test result for firmware changes. Try the rule in ordinary code first. If a typed policy helps the team maintain it, run a protected, tool-free program over authenticated inputs in the trusted worker from fleet slice 4. Keep receipt authentication and exact-commit checks in the host. A policy may restrict acceptance further. The host must reject stale or invalid evidence before evaluating it.

**Test.** Compile an incomplete match with `flowc` and check for diagnostic E160. Run a complete policy with `flowd` against accepting and denying cases. In a local test, a tool-free rule returned `false` for a mismatched head and exited zero. The adapter must map a false value or an evaluation error to a non-passing check. Keep this adapter optional unless the pilot demonstrates an advantage over the simpler rule.

### 4. Try recorded-session replay as an external check

For a team changing an agent's model or prompt, run `python -I -m flowd check` in the trusted external worker. Read the JSON report to distinguish a regression from an inconclusive run. Both return exit code 1. The worker must read the SHA from its checkout and pass that SHA to the replay report. Exercise a pass, a regression and a budget-limited inconclusive run. Only the pass qualifies. Keep the session captures private and publish the reason and receipt for the tested commit. Preserve the replay default in `actions/release-gate/action.yml` for existing callers. Expand this integration only if a team uses the result to decide a real PR.

### 5. Keep client support proportionate to use

External use of the VS Code grammar, Pages playground and runtime MCP tools is unknown. Check downstream imports, issues and operator feedback before retiring anything. Maintain the current editor, Pages URL and runtime MCP interfaces in the meantime. Offer receipt verification over MCP only if a client cannot use the existing skills or CLI. Consider a receipt viewer for the playground only if the public verification pilot in fleet slice 3 demonstrates demand.

If a client needs to move, open a migration PR. Give users a replacement command or URL and a compatibility window. Test an existing consumer. Update the docs, examples, CI checks and release artifacts in that PR. For each slice, run the affected README commands against the installed package. Check its help, types, skill instructions and operator settings.
