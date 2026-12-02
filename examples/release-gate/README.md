# Release gate sample

A repository layout that runs Flow's release gate on its pull requests. Every session here is synthetic: a made-up HR assistant answering questions about made-up employees with a lookup tool.

| Path | What it is |
| --- | --- |
| `flow/sessions/` | 20 recorded sessions, sealed with the sample key |
| `flow/sample-key.b64` | The key that sealed them. Public, because these sessions are synthetic |
| `flow/caps.json` | Caps for one check: model calls, `max_tokens`, estimated input tokens |
| `flow/candidate.toml` | What a pull request proposes: a `model`, or a `system_prompt` file |
| `prompts/system.txt` | The system prompt the sessions were recorded with |
| `prompts/worse.txt` | A worse prompt, for a pull request that should fail |
| `.github/workflows/flow-release-gate.yml` | The workflow, from `actions/release-gate/workflow.yml` |
| `flow-release-gate.app.yml` | The settings of the GitHub App that posts the check |

How it works: on each pull request into the default branch, the default branch's copy of the workflow runs. It reads `flow/candidate.toml` and the prompt it names at the pull request's head commit, through the GitHub API, as data, and never checks out or runs anything from the pull request. It replays every session three times in each of three sets (current A, current B, the candidate) on the recorded tool results only, decides passed, failed or inconclusive, and posts the check `flow/release-gate` on the head commit with the app's token. The keys reach only that job, through a protected environment.

The sessions and their key are committed here only because they are synthetic. Anyone who can read or fork a repository can read what is committed in it, and a seal proves a file was not changed, not that it is private. Real sessions must not be committed: they belong in storage only the gate job can read, which the first version does not provide (it accepts synthetic sessions only).

## Setup

These steps change GitHub settings and create an app; do them yourself.

### 1. The GitHub App

1. Open Settings, Developer settings, GitHub Apps, New GitHub App, on your account or organization.
2. Fill it in from `flow-release-gate.app.yml`: a name that is yours, the homepage URL, webhook off (uncheck Active), and repository permissions Checks: read and write, Contents: read, Pull requests: read. No events. "Only on this account".
3. Create it. Note its client ID. Generate a private key and keep the downloaded `.pem` file.
4. Install the app on the repository (Install App, Only select repositories).

### 2. The protected environment

1. In the repository: Settings, Environments, New environment, named `flow-release-gate`.
2. Deployment branches and tags: Selected branches, add only the default branch (`main`).
3. Required reviewers: add yourself or a trusted maintainer, so each run waits for approval before it spends model calls. Required on a public repository, since anyone can open a pull request from a fork; on a private one, add them if your plan offers them.
4. Environment secrets:
   - `FLOW_GATE_APP_PRIVATE_KEY`: the whole `.pem` file.
   - `FLOW_KEY`: the content of `flow/sample-key.b64` for this sample (for real sessions, your install's key, base64).
   - `ANTHROPIC_API_KEY`: a model API key for the replays.
5. Environment variable `FLOW_GATE_APP_CLIENT_ID`: the app's client ID.

### 3. The workflow

1. Put this folder's contents at the root of the repository.
2. In `.github/workflows/flow-release-gate.yml`, replace `FLOW_COMMIT_SHA` with a full commit of `pwngh/flow`, and `main` if your default branch differs.

### 4. Branch protection

GitHub lists a check in the branch rule only after it has run once, so open a first pull request with an unchanged candidate (see "Trying it") and wait until it shows a successful `flow/release-gate` from the app before this step.

1. Settings, Branches (or Rules), a rule for `main`: require status checks to pass, and require branches to be up to date before merging. Then a pull request that is behind a change to the sessions, caps or workflow on `main` cannot merge until its branch is updated, and updating it runs the gate again.
2. Add the check `flow/release-gate` and set its source to the app you created, so no other workflow can satisfy it by posting the same name.

## Trying it

- A pull request that leaves `flow/candidate.toml` as it is should pass.
- A pull request that sets `system_prompt = "prompts/worse.txt"` should fail.
- Lowering `model_calls` in `flow/caps.json` on `main` to 5 makes every check inconclusive, which reports failure.
