# Receipts, Flow Runtime and session replay

The README and guides describe the commands available today. The code changes below are proposals. The [fleet verification plan](AGENT_FLEET_PLAN.md) covers evidence production, verification and merge rules. These slices address how users install Flow and where its other tools can contribute.

### 1. Make `flow` agree across installs

The npm package's `flow` command runs `doctor`, `prove` and `verify`. The Python distribution's `flow` command runs recording and replay commands. A shell can resolve either executable. The native `flowd` delegates its proof commands to the Python script shipped with the skills.

Add proof command dispatch to `bindings/python/flowd/cli.py` and include the existing standalone runner in the Python wheel and source distribution. Keep one source for proof execution and authentication. Add `flow-session` as the explicit name for the Python recording CLI. Preserve the existing pip-installed session commands and `python -I -m flowd` during migration. When npm resolves first, point session users to the explicit command. Preserve native IR commands and the lightweight npm install. Update the Python packaging and `.github/workflows/release.yml`. Do this before promising the fleet plan's slice 1 flag across installs.

**Test.** Install the npm tarball, native archive, Python wheel and source distribution outside the checkout. Run the same passing and failing receipts through each proof entry point. Compare verdicts, heads and exit codes. Test both PATH orders with npm and Python installed together, including `flow-session --help` and one existing replay command through Python. Keep a package-specific command in the README until the corresponding artifact passes.

### 2. Let the two skills handle the common cases

Update `skills/flow-prove/SKILL.md` to check for a GitHub PR URL before inspecting local files. Dispatch the URL to `verify --repo` and return its verdict and head. Keep local receipt generation and verification available. Make `--reviewers` optional in `skills/flow-setup/scripts/setup.py`. Omitting it should preserve existing reviewer guidance and let a new project configure proof without choosing a reviewer. Keep the explicit flag, including the answer `none`.

Align `commands/prove.md` and Codex display metadata with the skill. Verify the URL from an empty directory using an installed Claude Code skill, the Claude plugin alias and the installed Codex skill. Record host versions and observed dispatch. Rerun setup on new and previously configured repositories. Check a shared instructions symlink, private key handling and idempotency in `bindings/python/tests/test_skill_setup.py`. This slice can start independently of CLI packaging.

### 3. Pilot a typed decision only if a team needs one

At commit `29215ca`, 109 of the 117 tracked `.flow` files were test inputs and eight were examples. The bindings use compiled IR and the WebAssembly playground compiles source. These counts establish use in this repository. For a team that maintains Flow programs, `flowc --check-only path/to/program.flow` is already a useful proof check when the worker has the compiler installed. That receipt establishes whether compilation succeeded.

Before integrating the runtime into a worker, find a team with a concrete additional rule, such as requiring an external device result for firmware changes. Try the simplest rule in code first. If a typed policy helps the team maintain it, run a protected, tool-free program over authenticated inputs in the trusted worker from fleet slice 4. Keep receipt authentication and exact-commit checks in the host. A policy may restrict acceptance further. The host must reject stale or invalid evidence before evaluating it.

**Test.** Compile an incomplete match with `flowc` and check for diagnostic E160. Run a complete policy with `flowd` against accepting and denying cases. In a local test, a tool-free rule returned `false` for a mismatched head and exited zero. The adapter must map a false value or an evaluation error to a non-passing check. Keep this adapter optional unless the pilot demonstrates an advantage over the simpler rule.

### 4. Try recorded-session replay as an external check

For a team changing an agent's model or prompt, run `python -I -m flowd check` in the trusted external worker. Use its JSON report to distinguish a regression from an inconclusive run. Both currently exit 1. Have the worker establish the actual checked-out SHA before passing it to the replay report. Exercise a pass, a regression and a budget-limited inconclusive run. Only the pass qualifies. Keep the session captures private and publish the reason and receipt for the tested commit. Preserve the replay default in `actions/release-gate/action.yml` for existing callers. Expand this integration only if a team uses the result to decide a real PR.

### 5. Keep client support proportionate to use

External use of the VS Code grammar, Pages playground and runtime MCP tools is unknown. Check downstream imports, issues and operator feedback before retiring anything. Maintain the current editor, Pages URL and runtime MCP interfaces in the meantime. Offer receipt verification over MCP only if a client cannot use the existing skills or CLI. Consider a receipt viewer for the playground only if the public verification pilot in fleet slice 3 demonstrates demand.

Any justified move gets its own migration PR with a replacement command or URL, a compatibility window and a test of an existing consumer. Move the owning docs, examples, CI checks and release artifacts together. In each slice run the affected README commands and compare shipped help, types, skill instructions and operator settings against the actual install.
