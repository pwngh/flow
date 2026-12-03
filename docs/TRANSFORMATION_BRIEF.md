# Engineering brief for Flow proof receipts

## Two local slices and one CI integration

The native `flowd run` path uses a stub host for general IR. Flow's Python session recorder already seals captured events with an install key, and the release gate already posts session-replay results on a GitHub PR head. A repository’s test subprocess is a different source of evidence. The prove command observes its exit status directly and commits to its output. [Delivery order](PIVOT_PLAN.md)

**Prove.** Ship the Python standard-library runner in the prove skill so the first invocation works on a machine with Python and Git. Delegate the native proof commands to the same runner. Read the registered check list from the head commit and execute it in a disposable snapshot. A receipt covers the commit, policy, ordered commands, results and output digests. Raw stdout and stderr stay private. The verifier authenticates the receipt with HMAC-SHA256, checks its subject against the current commit and verifies completion of the committed checks. A local signing key grants authority to every process with access to it.

**Setup.** Inspect repository manifests and build scripts. Let the team choose its actual verification commands, whether proof should be required, and which reviewers it uses. Store argv as data and update only Flow-managed rule sections. Recording a reviewer preference does not dispatch models. Native tarballs can carry the same proof runner alongside the C runtime.

**Receipt mode for the release gate.** Keep the existing recorded-session check working. A protected default-branch workflow must choose the required checks and verify that the producer observed them for the GitHub event's live PR head. A proposed head may modify its own proof policy. A shared key on an agent's laptop establishes only that a key holder signed the receipt. A merge-enforcing implementation needs a trusted observer that keeps the CI signing key away from the candidate process and authenticates the protected policy digest. The App should post a distinct required check and recheck the head before posting.

Test the CI integration with a valid PR, a failing check, altered receipts, a changed head after signing, and a fork that edits its policy or workflow. Use the expected App identity in branch protection. The verifier uses a dedicated shared key and consumes the receipt from the live PR body. Local integration tests cover these cases using a GitHub API fixture. A repository owner enables the required check with the [receipt gate setup guide](../doc/guides/proof-gate.md).
