# Verification for teams running PR-writing agents

An agent opens a PR that needs a device lab test or a private integration test. A trusted worker runs the test and signs the result. Before merging, the team's merge tool checks which commit the receipt covers. Teams that already run all their required checks on the exact merge candidate can keep using those checks.

## What Flow does today

`flow.prReceipt({ repo })` runs the committed checks in a clean checkout. It returns a signed Markdown receipt even when a check fails. Given a PR URL, the verifier reads the current description and checks the receipt against the PR head using the signer's HMAC key. The CLI, JavaScript package and skill use the same Python proof runner. The C runtime executes compiled Flow programs separately.

```js
import { flow } from '@pwngh/flow'
const { status, head } = await flow.verifyPrReceipt({ repo: prUrl })
```

Flow's own receipt covers the packaged CLI and JavaScript receipt smoke test. A maintainer attached the first one to PR #65. The other CI jobs report their results separately. [Committed policy](../.flow/prove.json) · [Receipt on PR #65](https://github.com/pwngh/flow/pull/65)

The GitHub App checks the receipt and compares the PR's policy with the protected base policy. Anyone can read the table on a public PR. Authenticating the HMAC requires the signer's key. As of December 4, 2026, Flow's repository had no proof environment, required branch checks or auto-merge. [Gate setup and trust model](../doc/guides/proof-gate.md)

## Pilot

Choose one repository and one external check whose results the team has to request by hand. Count those requests per PR. Measure how long the team waits between a push and a usable result.

Run the pilot for two weeks or 30 eligible PR heads. Choose the period that gives the team enough pushes and retries to measure. Report how many heads it covered. Continue when the pilot meets all three criteria.

- At least 90% of eligible heads receive a trusted result without a manual handoff.
- The merge tool accepts zero stale or unauthorized results.
- Manual requests per PR fall below baseline.

Report simulated concurrency tests separately from results on the team's PRs.

The [product paths plan](PRODUCT_PATHS_PLAN.md) lists prerequisite CLI and skill changes and proposals for teams using the language or session tools.

## Proposed PRs

CI jobs, webhook handlers and external workers can all call `flow.verifyPrReceipt({ repo: prUrl })`.

### 1. Add `--require-pass` for shell scripts

With `flow verify --require-pass --repo "$PR_URL"`, a script can use the exit code to decide whether to continue.

| Exit | Meaning |
|---|---|
| 0 | Flow authenticated a passing receipt. |
| 1 | Flow returned a verdict other than `passed`. |
| 2 | Flow could not complete verification. |

Keep the JSON verdict. Add the flag to the PR verification modes in `skills/flow-prove/scripts/flowd.py`. Preserve the defaults for JavaScript, the CLI and receipt files. The App still checks the protected base policy.

Check argument forwarding in `bin/flow.js`, `flowd/src/main.c` and the Python CLI. Document the flag and exit codes in the README, `doc/man1/flowd.1` and the prove skill.

**Test.** Run the installed CLI against a local checkout and a PR URL. Check stdout, stderr and exit codes with and without the flag for passing, failing, missing, stale and tampered receipts, and for an unreachable source. Extend `scripts/test-npx.sh`, `bindings/python/tests/test_prove.py` and `bindings/python/tests/test_pr_source.py`.

### 2. Record what the GitHub App verified

When the App creates a check, record the repository, PR number and head SHA. When it completes the check, publish a versioned result with the protected policy digest, the digest of the decoded receipt envelope and the verdict. The GitHub App ID identifies the publisher. The check run ID identifies the result.

Publish failed check names and exit codes only after authenticating the receipt. Link to private diagnostics where available. Distinguish a test that ran and failed from a missing receipt or an unavailable worker. Return GitHub's success conclusion only for an authenticated pass. For other outcomes, report a failure or leave a retry pending. GitHub can accept skipped or neutral required checks. [GitHub Check Runs API](https://docs.github.com/en/rest/checks/runs)

Update `bindings/python/flowd/check/receipt.py` and document the App permissions. The App currently reads policies through GitHub's Contents API. Read the head and base policies with the URL verifier's Git blob reader. Both verifiers will then check the same committed bytes.

**Test.** Cover a symlinked policy, a fork, two PRs sharing a head, a description edit on the same head, a changed base policy and a pending retry after a pass. Extend `bindings/python/tests/check/test_proof_receipt.py` and `bindings/python/tests/test_pr_source.py`.

### 3. Verify a public PR by URL without a signing key

For enrolled public repositories, the existing URL call should return the trusted App's verdict and a link to its check. This requires a connection to GitHub. Private repositories also require permission to read the repository and its checks.

A maintainer pins the numeric App ID in the protected base configuration. If the caller sets `FLOW_KEY`, verify the HMAC. A wrong key fails authentication. Otherwise, use the expected App for enrolled PR URLs. Keep the current HMAC behavior for local checkouts and unenrolled repositories.

Match the repository, PR, head, policy and receipt digest against the current attempt from that App. Read the PR metadata again before returning. A pending retry or a service outage must report why verification is unavailable and block a pass. When the caller supplies `proof`, verify those exact bytes. Keep the existing verdict meanings and declare the new source and check link fields in `index.d.mts`.

**Test.** Verify a real enrolled public PR from an empty home directory without credentials. Test private access separately. The transport and installed-package tests must reject a check from another App with the same check name, another PR on the same SHA, a replaced receipt marker and a changed policy. A newer pending or failing check must supersede an older pass. Document verification without a signing key in the README after the public test passes.

### 4. Run an external check on an isolated worker

Connect one check in the pilot team's CI system or device lab. Pin the policy, observer, test program and pass criteria in trusted configuration. Keep the test program outside the PR checkout or protect it separately. The PR supplies the project code and fixtures. Flow's own smoke test lives in the repository, so reviewers still need to read changes to its assertions.

Before running a check, the worker verifies that the checkout matches the requested SHA. It runs the commands in a disposable environment with resource limits and no access to signing or App credentials. The observer records the arguments, exit code, duration and digests of stdout and stderr. It sends those observations to the signer over an authenticated connection. Reuse `prove`, `observe`, `verify_receipt` and the current receipt format. If a provider exposes only a CI status, report that status. Output digests require access to the output.

**Test.** Sign a passing run and a failing run. Simulate a PR that edits the result file, replaces its test script with `exit 0`, or reports its own pass. In each case the external test program decides the result. Spawn a long-running child, cancel a run, and drop the worker connection. The signer accepts only complete observations. A timeout, cancellation or lost worker leaves the result unavailable. Check that the worker cleans up child processes, protects credentials and restricts access to logs. Document the isolation backend before enabling unattended signing.

### 5. Publish a receipt when the PR head changes

Use the team's existing event system to schedule a check when a PR opens or its head changes. Reuse the per-PR concurrency settings in `actions/release-gate/receipt-workflow.yml`. Read the head again before publishing and verifying. Combine duplicate events for the same run and let the existing runner handle retries and cancellations. Pin the `pull_request_target` verification code and run privileged processes separately from PR code. [GitHub workflow events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)

Choose the receipt source in protected repository configuration. In body mode, the host can include the Markdown when it opens the PR, and the verifier reads the marker in the current description. In managed mode, a publisher with limited write access updates one App-owned check output or artifact per PR. The PR links to that versioned record. Anyone with permission to read the verdict must also be able to read its receipt. On failure, give the authoring agent the check name, exit code and run link.

When a repository switches to managed mode, report the App as the source. Flag an outdated or conflicting body marker separately. Preserve the author's text. If the host cannot condition a description update on the version it read, leave the description alone. When a caller passes `proof`, verify the exact receipt it supplied.

**Test.** Push commit B while A is running. Deliver B's event twice, finish A last, and edit the description while the publisher is working. The PR must retain the edit and show one current result for B, including when B fails. Retry publication after a lost response and check for duplicates. Switch a PR with a manual receipt for A to a managed receipt for B. From a clean machine, verify that the URL returns B, identifies the App and flags the old marker. Passing A's receipt explicitly must produce the verdict for that receipt. Run these cases with event fixtures and on a disposable GitHub PR.

### 6. Measure the gate before requiring it

Start with an advisory App check. Give maintainers a check link that explains why a PR is waiting. Update `doc/guides/proof-gate.md` and the pinned workflow template. Name the people authorized to install the App, manage keys and queue access, change protected policy, allow an exceptional merge or roll back the branch rule. If the team has rewritten merge metadata to correct attribution, check the author and committer its merge method records before enabling branch protection.

From the first day, count distinct eligible heads and how many received an automatic verdict. Count manual attachments, stale results rejected, retries and infrastructure failures. Use check runs and provider timestamps to report worker wait time and the median and 95th percentile time to a verdict. The first report needs no new service.

**Test.** On a disposable branch or repository, submit a passing receipt, a failed check, a tampered receipt and a missing receipt. Test an authorized policy update and rollback. Run concurrent PRs, including two with the same head SHA. Replace the body after a pass, then start a retry while the old pass is visible. Confirm that only the expected App can satisfy the rule.

GitHub attaches required checks to a commit. Two PRs sharing a SHA can share that check. Someone can edit a PR description between verification and merge. If the team requires evidence for a specific PR, its merge controller must verify that PR and its immutable App-managed receipt immediately before merging. It must also send the expected head SHA with the merge request. [GitHub required check behavior](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks)

After the trial, the owner can require the check and require branches to be up to date. Flow can pilot those rules on its personal-account repository. Testing GitHub's native merge queue requires an eligible organization repository. [GitHub merge queue eligibility](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)

### 7. Check the commit the merge queue will merge

Handle `merge_group: checks_requested` on eligible repositories. Check out the merge group's head, run the approved base policy and publish the required check on that SHA. Identify the merge group in the receipt so readers can distinguish it from a receipt for a single PR. When GitHub removes or rebuilds a group, accept receipts only for an active group at its current SHA. Keep the tests that native CI already runs. Record the SHA each producer checked out, since `pull_request` jobs can run on GitHub's synthetic merge ref. [GitHub merge-group events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#merge_group)

**Test.** In a live queue, submit two PRs that pass alone and fail together. Confirm the queue holds the group. Replace one commit, rebuild the group and verify that a fresh check passes on the new SHA. Mark merge-group support experimental until this test passes.

## What to check in each PR

Update the code, examples and instructions in the PR that changes the behavior.

| When a PR changes | What to check |
|---|---|
| A released feature | Update the README quick start and command table. Mark the feature as shipped in the roadmap once you can link its merged PR, run the example and list any setup the operator needs. Keep the links in `docs/PIVOT_PLAN.md` current. |
| A CLI option or JavaScript call | Compare the parser with `--help`. Check how the native, Python and Node entry points forward arguments. Check `index.mjs` against `index.d.mts`. Run the README example with the installed package outside the source tree. Type-check the example when its types change. |
| How a contributor attaches a receipt | Update the affected instructions in `skills/flow-prove/SKILL.md`, `skills/flow-setup/SKILL.md`, the plugin commands, the PR template and `CONTRIBUTING.md`. Tell contributors when the worker attaches the receipt. Keep the manual steps for repositories that need them. |
| How a repository verifies a receipt | Check `doc/man1/flowd.1` and the gate guide against the released Action, workflow template and committed policy. Check the live GitHub settings before saying a repository runs or requires a check. Verify which tests ran, who signed the result and which permissions the App uses. |
| A public flag, verdict field or workflow | Add an executable example. Run `sh scripts/test-npx.sh` against the packaged CLI, the relevant Python proof and gate tests, and `mandoc -Tlint doc/man1/flowd.1`. |

## After the pilot

- Combine repeat deliveries and publish one result when the repository, commit, policy, signer trust scope and worker environment match. Cache dependencies between runs. Before reusing an old result, measure how many reruns it would save and define how to identify the environment and when the result expires. Receipt v1 omits the runner identity, environment identity and expiration time.
- Ship online verification through the App first. If third parties need to verify receipts offline, design a versioned public-key signature or platform attestation. Specify the trusted issuer, key rotation and which receipt versions each verifier accepts.
- Add a second lab or provider once a team uses the first and the pilot shows fewer manual requests for evidence. Teams keep their existing tools for assigning work, opening PRs and merging commits. Those tools read Flow's verdict.
