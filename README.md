<div align="center">

<img src="doc/assets/flow.png" width="340" alt="Flow">

**Proof receipts for agent-written pull requests.**

[![ci](https://github.com/pwngh/flow/actions/workflows/ci.yml/badge.svg)](https://github.com/pwngh/flow/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[Verify a pull request](#verify-a-pull-request) · [Install in Claude Code or Codex](#install-in-claude-code-or-codex) · [Use the JavaScript API](#use-the-javascript-api) · [Build a typed workflow](#build-a-typed-workflow-with-flow-runtime) · [Record an agent session](#record-and-replay-an-agent-session)

</div>

Flow runs a repository's checks in a clean checkout and seals their results with HMAC. A reviewer or CI job can read the receipt from a PR description and verify **which commit passed, which checks ran, and whether any failed**.

## Verify a pull request

Run this from any directory with `npx`, Git and Python 3.10+ installed. You don't need a Node project or a checkout of the PR.

```sh
npx --yes github:pwngh/flow verify --repo https://github.com/pwngh/flow/pull/62
```

PR #62 predates Flow's proof policy. The command returns `{"status":"missing","head":"17758aa04879b813c9f67f7c782ac8aa36f63526"}`. For a signed example, open [PR #65](https://github.com/pwngh/flow/pull/65). Its receipt shows the packaged CLI and JavaScript tests, their duration and their exit code.

Use your own PR URL to verify your team's receipt. The verifier needs the signer's private key, either in `$FLOW_HOME/key` (default `~/.flow/key`) or as a base64-encoded 32-byte `FLOW_KEY` from your secret manager. Anyone with this key can issue receipts. For private PRs, supply a read-only `GH_TOKEN` or `GITHUB_TOKEN` with pull-request and contents access.

| Status | What the verifier found |
|---|---|
| `passed` | The authenticated receipt matches the head and its committed policy. Every check exited zero. |
| `failed` | The receipt matches, but one or more checks failed. |
| `stale` | The authenticated receipt names a different commit, returned as `receiptHead`. |
| `missing` | The PR description contains no Flow receipt marker. |
| `invalid` | The marker is malformed or duplicated, authentication failed, or the recorded results are inconsistent. |

In a script, read `status`. The URL command exits zero for any completed verdict, including `failed` and `missing`. A missing signing key for a submitted receipt, an inaccessible PR or unreadable policy is an operational error.

## Install in Claude Code or Codex

From the project where your agent works, install the two skills and choose your host.

```sh
npx skills add pwngh/flow
```

| Host | Set up the repo | Prove the current commit |
|---|---|---|
| Codex | `$flow-setup` | `$flow-prove` |
| Claude Code with standalone skills | `/flow-setup` | `/flow-prove` |
| Claude Code with the Flow plugin | `/flow:setup` | `/flow:prove` |

For the plugin commands, launch Claude in the target project with `claude --plugin-dir /absolute/path/to/flow`. Both hosts use the same skills and proof runner.

Setup asks which commands prove a change, what a missing receipt means for merging, and who reviews the work. It writes the commands to `.flow/prove.json`, adds project guidance to `AGENTS.md` and `CLAUDE.md`, and reports the installed terminal runner. Once the policy matches the committed head, setup runs `doctor`, produces a receipt and verifies it. Until the policy is committed, setup reports the pending change. [Setup skill](skills/flow-setup/SKILL.md) · [Prove skill](skills/flow-prove/SKILL.md)

## Produce a receipt for your commit

Commit `.flow/prove.json` in a trusted repository. List the commands that work from a fresh checkout, including any dependency preparation. Flow's [own policy](.flow/prove.json) runs `sh scripts/test-npx.sh`. From the checkout, run:

```sh
npx --yes github:pwngh/flow prove --format markdown
```

Flow runs each command against the committed source. Paste the full Markdown output into the PR description, including the final HTML comment, and replace it when the head changes. A completed run returns a receipt even when a check fails. Raw stdout and stderr stay in the private run directory. The first local proof can create the signing key in the private Flow home.

For regular terminal use, install once with `npm install --save-dev github:pwngh/flow`. Then use `npx flow doctor`, `npx flow prove --format markdown` or `npx flow verify /path/to/receipt.json --check-logs`. The last command checks the saved output against its signed digests. The skill also installs a standalone runner that needs Python and Git. [CLI reference](doc/man1/flowd.1)

## Use the JavaScript API

Install the proof client with `npm install github:pwngh/flow`. In a Node script, CI job or webhook handler, pass the GitHub PR URL. A webhook can supply `event.pull_request.html_url`.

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

A failed check returns its signed Markdown. An error that prevents Flow from producing a receipt rejects the promise.

### Require proof before merging

The GitHub Action's receipt mode verifies the PR against the protected base policy and posts the `flow/prove` check on its head. Configure the trusted signer, install the GitHub App, then require the check from that App in the repository's branch rules. The CLI can verify a receipt locally before the team enables the gate. [Set up the GitHub proof gate](doc/guides/proof-gate.md)

## What it will not do

A receipt covers the committed source, the policy and the commands that ran. Uncommitted edits and other CI jobs are outside that evidence. Run the local signer only on code you trust to execute as your OS user. For untrusted changes, use an isolated producer. GitHub enforces a merge rule only after the owner configures branch protection and the expected App. [Signer trust model](doc/guides/proof-gate.md#who-can-sign)

## Build a typed workflow with Flow Runtime

Write a `.flow` program when you need typed inputs, tool calls, approval steps and an execution trace. The `flowc` compiler produces JSON intermediate representation (IR). The C99 runtime, `libflowd`, executes it. The CLI includes stub tools for trying a workflow. A C, Python or TypeScript host supplies real tools. The Python host can also serve workflows over MCP or call tools from MCP servers. [Runtime walkthrough](doc/guides/using.md) · [Python host](bindings/python/README.md) · [TypeScript host](bindings/typescript/README.md) · [Browser playground](https://pwngh.github.io/flow/)

The PR proof runner reads `.flow/prove.json` directly. It runs and observes OS commands in Python, including when invoked through the native `flowd prove` command. A proof policy can run the compiler as one of its checks in a project that uses the language.

## Record and replay an agent session

Use the Python session tools to record a Claude Code session on synthetic data and evaluate a candidate model or system prompt using recorded tool results. This path takes a session file as input. To re-execute a compiled workflow using a recorded trace, use the runtime's `flowd rerun` command. [Session recording and replay](doc/guides/sessions.md)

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
