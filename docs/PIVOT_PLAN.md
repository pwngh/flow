# Flow delivery plan

Ship proof as a standalone workflow. A builder can adopt it inside an existing skill pack without changing how the team writes code, reviews changes, or opens PRs.

| Slice | Deliverable | Acceptance |
|---|---|---|
| 1 · Prove | `flowd prove`, `flowd verify` and the prove skill. Execute committed argv commands on the exact head, capture output privately and seal the evidence with the install key or `FLOW_KEY`. | A real check passes, a broken check fails, and a changed receipt, key, policy or head cannot produce a passing verification. |
| 2 · Setup | A one-line skills install and a three-question setup skill for Claude and Codex. Store the verification commands and the team's proof/review rules. | A clean project installs both skills, can re-run setup without duplicating rules, and produces its first receipt without compiling Flow. |
| 3 · Require proof in CI | Add receipt verification to the existing release-gate integration alongside its session-replay check. | The expected App posts on the current PR head, and protected policy rejects missing proof, stale heads, skipped required checks and invalid seals. |

The [product paths plan](PRODUCT_PATHS_PLAN.md) covers CLI installation, skills and optional runtime use. The [agent fleet plan](AGENT_FLEET_PLAN.md) covers the proposed worker, GitHub App checks and merge rules.

See the [engineering brief](TRANSFORMATION_BRIEF.md) for the evidence contract and CI trust boundary.

Campaign #13, **Which commit passed?**, extends Slice 1 with the JavaScript `flow.prReceipt({ repo })` entry point. The host application previews or posts the Markdown. Teams can independently enable the Slice 3 [required check](../doc/guides/proof-gate.md).

Campaign #05, **OnceOnly**, proposes reconciling an interrupted refund with its payment provider. A sealed check receipt cannot establish whether a remote processor applied a refund after its reply was lost. That proposal needs a separate owner and a provider-backed reconciliation contract before it can become a Flow work slice.
