<div align="center">

<img src="doc/assets/flow.png" width="340" alt="Flow">

**Proof receipts for agent-written pull requests.**

[![ci](https://github.com/pwngh/flow/actions/workflows/ci.yml/badge.svg)](https://github.com/pwngh/flow/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[Verify a pull request](#verify-a-pull-request) · [Install in Claude Code or Codex](#install-in-claude-code-or-codex) · [Use the JavaScript API](#use-the-javascript-api) · [Build a typed workflow](#build-a-typed-workflow-with-flow-runtime) · [Record an agent session](#record-and-replay-an-agent-session)

</div>

Flow runs your repository's checks in a clean checkout of the PR head and seals the results with HMAC. A reviewer or CI job can verify the receipt in the PR description to see which commit Flow tested and how each check exited.

## Verify a pull request

With `npx`, Git and Python 3.10+ installed, you can verify a PR by URL from any directory.

```sh
npx --yes github:pwngh/flow verify --repo https://github.com/pwngh/flow/pull/62
```

PR #62 predates Flow's proof policy, so the command returns `{"status":"missing","head":"17758aa04879b813c9f67f7c782ac8aa36f63526"}`. The signed receipt on [PR #65](https://github.com/pwngh/flow/pull/65) shows the command that tested the packaged CLI and JavaScript API, how long it ran and its exit code.

Verification requires the same 32-byte key the signer used. To share the key with CI, set `FLOW_KEY` to its base64 encoding through your secret manager. If the variable is unset, Flow reads `$FLOW_HOME/key`, which defaults to `~/.flow/key`. Anyone with the key can sign receipts. For private PRs, supply a read-only `GH_TOKEN` or `GITHUB_TOKEN` with pull-request and contents access.

| Status | What the verifier found |
|---|---|
| `passed` | The authenticated receipt matches the head and its committed policy. Every check exited zero. |
| `failed` | The receipt matches, but one or more checks failed. |
| `stale` | The authenticated receipt names a different commit, returned as `receiptHead`. |
| `missing` | The PR description contains no Flow receipt marker. |
| `invalid` | The marker is malformed or duplicated, authentication failed, or the recorded results are inconsistent. |

Scripts should read `status`. The URL command exits zero for every completed verdict, including `failed` and `missing`. It exits with an error if it can't access the PR, read the required policy or find a key for a signed receipt.

## Install in Claude Code or Codex

Run the installer in your project and choose your agent.

```sh
npx skills add pwngh/flow
```

| Host | Set up the repo | Prove the current commit |
|---|---|---|
| Codex | `$flow-setup` | `$flow-prove` |
| Claude Code with standalone skills | `/flow-setup` | `/flow-prove` |
| Claude Code with the Flow plugin | `/flow:setup` | `/flow:prove` |

For the plugin commands, launch Claude in the target project with `claude --plugin-dir /absolute/path/to/flow`. Both hosts use the same skills and proof runner.

Setup asks which checks to run, whether to require proof before merging and who reviews changes. It saves the commands in `.flow/prove.json`, adds the team's rules to `AGENTS.md` and `CLAUDE.md`, and prints the runner path. It runs `doctor`, then produces and verifies a receipt if the policy matches `HEAD`. If the policy still needs a commit, setup shows the pending change. [Setup skill](skills/flow-setup/SKILL.md) · [Prove skill](skills/flow-prove/SKILL.md)

## Produce a receipt for your commit

In a repository you trust, commit the checks to `.flow/prove.json`. Include any commands needed to install dependencies in a fresh checkout. Flow's [own policy](.flow/prove.json) runs `sh scripts/test-npx.sh`. To produce the receipt, run this in your checkout.

```sh
npx --yes github:pwngh/flow prove --format markdown
```

Paste the full Markdown output into the PR description. Keep the final HTML comment, which contains the signed receipt. Replace the block after you push a new commit. The receipt lists each check's exit code, including failures. Flow keeps raw stdout and stderr in the private run directory and creates a local key on first use if needed.

For regular terminal use, install once with `npm install --save-dev github:pwngh/flow`. Then use `npx flow doctor`, `npx flow prove --format markdown` or `npx flow verify /path/to/receipt.json --check-logs`. The last command checks the saved output against its signed digests. The setup skill also installs a standalone runner that needs Python and Git. [CLI reference](doc/man1/flowd.1)

## Use the JavaScript API

Install the proof client with `npm install github:pwngh/flow`. Pass the PR URL in a Node script or CI job. In a GitHub webhook handler, use `event.pull_request.html_url`.

```js
import { flow } from '@pwngh/flow'
const { status, head } = await flow.verifyPrReceipt({ repo: 'https://github.com/pwngh/flow/pull/62' })
```

If you already have the PR description and its head checked out, use the same method with `{ proof: pullRequest.body }`. Flow reads the current checkout by default. Pass `{ repo, proof }` for a checkout elsewhere. Shell callers can also use `flowd verify --pr-body --repo . < pr-body.md`.

To create the receipt in an application's PR handler, set `repo` to the checkout path. Your application supplies `prBody` and `previewPullRequest`.

```js
const proof = await flow.prReceipt({ repo })
return previewPullRequest({ body: prBody, proof })
```

`prReceipt` resolves with the signed Markdown even if a check fails. It rejects if Flow can't produce a receipt.

### Require proof before merging

The GitHub Action's receipt mode verifies the PR against the protected base policy and posts the `flow/prove` check on its head. Configure the trusted signer, install the GitHub App and require its check in your branch rules. You can verify receipts locally before enabling the gate. [Set up the GitHub proof gate](doc/guides/proof-gate.md)

## What it will not do

A receipt covers the checks Flow ran on the committed source. Uncommitted edits and other CI jobs fall outside that receipt. Local checks run as your OS user. Use the local signer for trusted code and an isolated producer for untrusted changes. GitHub enforces the gate once the repository owner requires the check from the expected App. [Signer trust model](doc/guides/proof-gate.md#who-can-sign)

## Build a typed workflow with Flow Runtime

Write a `.flow` program when you need typed inputs, tool calls, approval steps and an execution trace. `flowc` compiles the program to a JSON intermediate representation (IR) that the C99 runtime `libflowd` executes. The CLI includes stub tools for testing workflows. A C, Python or TypeScript host supplies real tools. The Python host can also serve workflows over MCP or call tools from MCP servers. [Runtime walkthrough](doc/guides/using.md) · [Python host](bindings/python/README.md) · [TypeScript host](bindings/typescript/README.md) · [Browser playground](https://pwngh.github.io/flow/)

For PR receipts, the Python proof runner reads `.flow/prove.json` and executes its commands. The native `flowd prove` command calls this runner. If your project uses the Flow language, you can include `flowc` in a proof check.

## Record and replay an agent session

Record a Claude Code session on synthetic data with the Python session tools. Replay the session file to evaluate another model or system prompt against the recorded tool results. To rerun a compiled workflow from a runtime trace, use `flowd rerun`. [Session recording and replay](doc/guides/sessions.md)

The Python distribution `pwngh-flow` and the root npm package both define an executable named `flow`. For receipts, use the GitHub-qualified `npx` command above or the terminal runner reported by the proof skill. For session commands, use `python -I -m flowd` in the environment where you installed the Python binding.

## Project guides

| Task | Start here |
|---|---|
| Build or embed the compiler and runtime | [Build guide](doc/guides/building.md), [language reference](doc/man5/flow.5), [C API](doc/man3/libflowd.3) |
| Run a workflow example or edit a `.flow` file | [Examples](examples/README.md), [VS Code extension](vscode-flow/README.md) |
| Inspect traces and reproduce an execution | [Runtime guide](doc/guides/using.md), [reproducibility](doc/guides/reproducibility.md) |
| Contribute, troubleshoot or make a release | [Contributing](CONTRIBUTING.md), [troubleshooting](doc/guides/troubleshooting.md), [release process](doc/guides/releasing.md), [changelog](CHANGELOG.md) |
| See proposed CLI, skill, runtime and fleet work | [Product paths plan](docs/PRODUCT_PATHS_PLAN.md), [agent fleet plan](docs/AGENT_FLEET_PLAN.md) |

## License

MIT. See [LICENSE](LICENSE).
