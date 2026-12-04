# Verification for fleets of PR-writing agents

The first customer is a team whose PRs depend on a result from outside GitHub Actions, such as a device lab or a private integration environment. A writing agent opens the PR. A trusted worker observes the required check. The team's existing merge system consumes the result for the commit it is about to admit. Teams already enforcing every relevant check on the exact merge candidate have little reason to duplicate those runs in Flow.

## Starting point

- **Shipped.** `flow.prReceipt({ repo })` runs committed commands in a clean checkout and returns sealed Markdown, including when a check fails. `flow.verifyPrReceipt({ repo: prUrl })` reads the live PR, checks its head and verifies its receipt with the signer's HMAC key. The CLI, installed package and skill share a Python proof runner. The C workflow runtime has a separate execution path for its IR.
- **Piloted on Flow PR #65.** The initial policy covers the packaged CLI and JavaScript receipt smoke test. A maintainer attached the first receipt to PR #65. Other CI jobs report their own results. This policy is small enough to run locally or in a trusted worker. [Flow's committed policy](../.flow/prove.json) · [First PR with a receipt](https://github.com/pwngh/flow/pull/65)
- **Available to configure.** The existing App gate checks that the protected base and PR head have the same policy and verifies the receipt. On December 4, 2026, the Flow repository had no proof environment, no required branch checks and no auto-merge. A green local HMAC verification establishes what a holder of that key signed. Public readers can currently see the PR table. [Gate setup and trust model](../doc/guides/proof-gate.md)
- **Proposed.** Every PR and rollout below is future work. Keep the developer interface to one call, whether it runs in CI, a webhook or a separate worker.

```js
import { flow } from '@pwngh/flow'
const { status, head } = await flow.verifyPrReceipt({ repo: prUrl })
```

### A pilot that can disprove the idea

Pick one repository, one external check and one team that already has to chase its result. Before changing merge rules, measure manual requests for evidence and time from head push to usable result. Pilot for two weeks or 30 eligible PR heads, whichever yields enough examples of pushes and retries. A suggested go/no-go bar is at least 90% of eligible heads receiving an authoritative result without a manual handoff, zero stale or unauthorized results accepted, and fewer manual requests per PR than at baseline. Record the actual sample size. A simulated fleet can exercise races. Report its numbers separately from team adoption.

## Ordered PRs

### 1. Make the existing verdict usable in shell automation

**Outcome.** A script can run `flow verify --require-pass --repo "$PR_URL"`. Exit 0 means authenticated pass, 1 means a completed non-passing verdict, and 2 means verification could not complete. JSON remains available for decisions. Existing JS calls and default PR-verification exit behavior keep their contracts. The receipt-file CLI retains its existing exit codes.

**Change.** Add the option to the PR modes in `skills/flow-prove/scripts/flowd.py`. Check forwarding in `bin/flow.js`, `flowd/src/main.c` and the Python CLI. Show the opt-in command and exit table in the README, `doc/man1/flowd.1` and the prove skill. The option applies the verifier's current trust rules. Requiring a protected base policy is the App gate's job.

**Proof.** Run an installed-package subprocess for passed, failed, missing, stale, tampered and unreachable cases. Assert stdout, stderr and exit codes with and without the flag. Exercise the local checkout and URL paths through their normal entry points. Extend `scripts/test-npx.sh`, `bindings/python/tests/test_prove.py` and `test_pr_source.py`.

### 2. Give the App's check a verifiable identity and evidence link

**Outcome.** A consumer can identify exactly which PR, revision, policy and receipt an App evaluated. The published result distinguishes a signed failing test from missing evidence and unavailable infrastructure.

**Change.** In `bindings/python/flowd/check/receipt.py`, scope each check to repository identity, PR number and head at creation. At completion publish a versioned decision with the protected policy digest, digest of the decoded receipt envelope, verdict, and safe failed check names/exit codes. Use GitHub's App ID and check ID as the publisher and result identity. Store a link to access-controlled diagnostics when available. Use one exact Git blob reader for head and base policy across the App and URL paths. Today the App uses the Contents API and the URL verifier walks Git objects. Only an authenticated pass receives a success conclusion. Use a failure or a pending retry for other outcomes. GitHub can admit skipped and neutral required checks, so exclude those conclusions from a denying gate. Document the required App permissions. [GitHub Check Runs API](https://docs.github.com/en/rest/checks/runs)

**Proof.** Extend `bindings/python/tests/check/test_proof_receipt.py` and `test_pr_source.py`. Cover symlink policy bytes, two PRs sharing a head, a body edit on the same head, a moved base policy, a fork and a pending retry after a green result. Authenticate before publishing any failed-check details. A generic gate failure cannot be reported as a test failure.

### 3. Let a clean machine verify an enrolled public PR by URL

**Outcome.** The existing one-line JS or CLI call can return an App-verified verdict with its source and a GitHub check link. A public reader needs no signing secret. Private readers need repository read access including checks. A trusted public App result is an online assertion by that App.

**Change.** Enroll the expected numeric App ID through maintainer-controlled base configuration. Read it independently of the PR body and candidate head. An explicit `FLOW_KEY` selects HMAC verification and a wrong key stays a failed authentication. For enrolled URLs with no explicit key, use the expected App. Local/offline and unenrolled HMAC verification retain their existing behavior. Match repo, PR, head, policy and actual receipt digest. Prefer the current attempt for that PR, including pending attempts. Reread current metadata before returning. A pending check or service outage produces an actionable unavailable result that cannot pass a gate. A caller supplying `proof` asks about those exact bytes. Preserve current verdict meanings and document additive provenance fields in `index.d.mts`.

**Proof.** Extend the transport and installed-consumer tests. From an empty home, verify a real enrolled public PR without credentials. Reject a matching check name from another App, another PR sharing the head, a replaced marker, a newer failing or pending attempt and a changed policy. Test private access separately. The README may claim keyless verification after the live public test passes.

### 4. Produce trustworthy results from an isolated worker

**Outcome.** One external integration check runs against the requested head. The worker can return an authenticated failed test as well as a pass. Timeout, cancellation or worker loss leaves the run unavailable.

**Change.** Build one reference adapter for the pilot's existing CI or lab worker. Select the policy, observer, external test harness and pass criteria from immutable, trusted configuration. For a required external check, pin the evaluator outside the candidate checkout or protect its contents independently. Candidate fixtures and project code are inputs to that evaluator. The current smoke receipt records execution of a repository-owned test script, whose assertions remain subject to review. Verify the immutable checkout SHA before execution. Run candidate commands in a disposable, bounded environment. Keep signing and App credentials in a separate trust domain. The trusted observer records the actual argv, exit, duration and stream digests and passes these observations through an authenticated channel to the signer. Start with the current receipt format and reuse the logic in `prove`, `observe` and `verify_receipt`. A collector that can only read a CI status can identify that status as CI evidence. It cannot assert transcript digests for commands it did not observe.

**Proof.** Test one genuine red and green external run. Fixtures change a result file, replace a repository-owned test entry point with an immediate successful exit, report their own pass, spawn a long-running child, and drop the connection. Replacing the entry point must leave the protected external evaluator in control of the decision. Only the observer's completed observations may be sealed. Verify worker teardown, secret isolation and private log access. Choose and document the specific isolation backend before enabling unattended signing.

### 5. Attach and refresh evidence automatically on every new head

**Outcome.** Opening a PR or pushing a new commit schedules verification using the customer's existing event system. Writing agents receive a check name, failed exit code and a run link they can use to repair the change. Maintainers stop copying Markdown by hand.

**Change.** Reuse the existing PR event and per-PR concurrency pattern in `actions/release-gate/receipt-workflow.yml`. A publisher with narrowly scoped write access owns one evidence location per PR. Use a versioned App-owned check output or artifact, linked from the PR, for managed publication. A host creating a PR can still include the full Markdown in its initial description. Select the authoritative source in protected enrollment configuration. In body mode the current body marker is authoritative. In managed mode the URL reader checks the App-owned envelope, retrievable with the same GitHub read access as the verdict, and reports its source. On migration, surface a stale or conflicting legacy body as a separate diagnostic and preserve human text. An explicit `proof` always asks about the exact supplied envelope. It cannot inherit a different managed result. Avoid read-modify-write of human prose where the host offers no atomic conditional update. Re-read head before publication and verification. Coalesce duplicate deliveries for the same identity and route retry/cancellation through the existing runner.

**Proof.** Push B while A is running. Finish A last, deliver B twice, and edit the human description during publication. The PR retains that edit and one authoritative result for B. A failed B stays failed. Retrying attachment after a lost response creates no duplicate visible evidence. Migrate a PR with a manual receipt for A to managed evidence for B. On a clean machine, the URL returns B with App provenance and identifies the outdated body. Explicit verification of A reports its own outcome. Run this against a disposable GitHub PR as well as event-order fixtures. Keep `pull_request_target` verification code pinned and privileged processes separate from candidate execution. [GitHub event semantics](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)

### 6. Pilot a required gate and measure the cost of each decision

**Outcome.** On an enrolled repository an agent can submit a PR and the platform can block or admit its head using the expected App. A maintainer can diagnose a held PR from the check link.

**Change.** Add an operator recipe to `doc/guides/proof-gate.md` and update the pinned workflow template. Record the pilot baseline from day one. Count eligible and automatically verified distinct heads, manual attachments, stale results rejected, time to verdict (median and p95), time spent waiting for a worker, retries and infrastructure failures. Use check runs and provider timestamps for the first report. Require no dashboard or orchestration service. Define who can change protected policy, rotate the key, approve an exceptional merge or roll back the rule. Reconcile commit attribution with the repository's merge method before protecting a branch that previously rewrote merge metadata.

**Proof and rollout.** Start advisory. Demonstrate live pass, failing check, tamper, missing receipt, allowed policy update and rollback on a disposable branch or repository. Exercise concurrent PRs, two PRs sharing one SHA, replacement of a body after success, an older green result during a retry, and the expected-App restriction. Native branch protection gates the commit, so both PRs may share that green check. If admission requires PR-specific evidence, the merge controller must also verify the current PR and receipt at admission and submit the expected head SHA. Body edits and the final merge are separate operations. Use immutable App-managed evidence for that rule. [GitHub required check behavior](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks) The owner can then enable required checks and branch freshness. Treat App installation, keys, branch rules and queue access as deployment decisions requiring owner authority. On Flow's personal-account repository, pilot the required check and branch freshness when configured. GitHub's native merge queue is offered on eligible organization repositories. [GitHub merge queue eligibility](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)

### 7. Verify combined changes for teams using a merge queue

**Outcome.** An eligible team's queue gets evidence about the combined commit it plans to merge. A pass for an individual PR describes that PR's head only.

**Change.** Add a distinct `merge_group: checks_requested` handler and subject type. Stage the exact merge-group head and approved base policy. Publish the required check on the group SHA. Keep PR and group receipts identifiable and separate. When GitHub rebuilds or removes a group, accept evidence only for the new active subject. Retain native CI for tests it already owns. Ordinary `pull_request` CI can test GitHub's synthetic merge ref, so record the actual checked-out SHA for every producer. [GitHub merge-group events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#merge_group)

**Proof.** On an eligible pilot, make each of two PRs pass alone and the combined candidate fail. The queue holds the group. Replace one commit, rebuild the group, and demonstrate a fresh passing result on its new SHA. Until this live test is possible, label merge-group support experimental.

## Alignment is a release criterion for every PR

| Surface | Evidence required in the same PR as the behavior |
|---|---|
| Shipped vs proposed | README quick start and command table describe released behavior. Move a roadmap item to shipped only with its merged PR, tested example and any required operator configuration. Keep `docs/PIVOT_PLAN.md` as the delivery index. |
| Interface | Compare CLI parser and `--help`, native/Python/Node forwarding, `index.mjs` and `index.d.mts`. Execute the README command from an installed package outside the source tree. Compile the documented JS/TS call when its types change. |
| Agent and contributor instructions | Update `skills/flow-prove/SKILL.md`, `skills/flow-setup/SKILL.md`, plugin commands, PR template or `CONTRIBUTING.md` when the corresponding human step changes. Remove manual attachment instructions for enrolled automated producers while retaining the manual path for other repos. |
| Runtime, operators and policy | Keep `doc/man1/flowd.1`, the gate guide, the shipped Action, workflow template, checked-in policy and actual repository settings consistent. Show whether a check is available, deployed or required. Match each test, trust and permission claim to concrete evidence. |
| Test and example drift | Reuse `sh scripts/test-npx.sh`, the focused Python proof and gate suites, and `mandoc -Tlint doc/man1/flowd.1`. Add a focused executable example when a public flag, verdict field or workflow changes. Test the packaged entry point. Inspect GitHub's current checks/settings before claiming enforcement. |

## Decisions to revisit after the pilot

- **Reusable work.** Deduplicate duplicate delivery and publication for the identical repo, subject, policy, trust scope and worker context. Cache ordinary dependencies. Any proposal to reuse a previous test result needs an explicit environment identity, suitable freshness rules and measurements of wasted runs. Receipt v1 has no portable runner/environment identity or expiry.
- **Independent offline verification.** If customers need third parties to authenticate receipts away from GitHub, design a versioned public-key or platform attestation format with a trusted issuer, key rotation and explicit compatibility. The online App check solves a different deployment need and can ship first.
- **Expansion.** Add a second lab or provider after the pilot shows adoption and operational value. Agents continue using their own PR clients, task allocation and merge tools. Flow provides the evidence those tools consume.
