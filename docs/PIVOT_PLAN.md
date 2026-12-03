# Flow delivery plan

Ship proof as a standalone workflow. A builder can adopt it inside an existing skill pack without changing how the team writes code, reviews changes, or opens PRs.

| Slice | Deliverable | Acceptance |
|---|---|---|
| 1 · Prove | `flowd prove`, `flowd verify` and the prove skill. Execute committed argv commands on the exact head, capture output privately and seal the evidence with the install key or `FLOW_KEY`. | A real check passes, a broken check fails, and a changed receipt, key, policy or head cannot produce a passing verification. |
| 2 · Setup | A one-line skills install and a three-question setup skill for Claude and Codex. Store the verification commands and the team's proof/review rules. | A clean project installs both skills, can re-run setup without duplicating rules, and produces its first receipt without compiling Flow. |
| 3 · Require proof in CI | Add receipt verification to the existing release-gate integration alongside its session-replay check. | The expected App posts on the current PR head, and protected policy rejects missing proof, stale heads, skipped required checks and untrusted signers. |

See the [engineering brief](TRANSFORMATION_BRIEF.md) for the evidence contract and CI trust boundary.
