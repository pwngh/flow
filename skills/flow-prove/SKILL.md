---
name: flow-prove
description: Run a repository's committed verification commands against its exact Git HEAD and return a sealed PR receipt. Use when proof of a commit or verification of an existing Flow receipt is requested.
---

Read `.flow/prove.json` at HEAD in the target Git repository. If the policy is missing, direct the user to the flow-setup skill. Review the configured argv and run checks in repositories trusted to execute code as the current user.

Resolve `scripts/flowd.py` relative to **this installed skill**. From the target repository run:

```sh
python3 -I -S "$PROVE_SKILL/scripts/flowd.py" prove --repo .
```

The runner checks a fresh checkout of the committed source. Uncommitted edits and locally installed dependencies are outside the proof. If the user expects proof for pending changes, point out which changes are outside HEAD. Use the team's existing commit workflow.

Return the runner's status, exact head, receipt location and PR summary. Only a passing result belongs in a PR as passing proof. For failed checks, use the local stdout/stderr evidence to identify the failing command. Keep logs private unless the user asks to share them. If HEAD moves, run prove again for the new commit.

When given a receipt to verify, use `python3 -I -S "$PROVE_SKILL/scripts/flowd.py" verify "$RECEIPT" --repo .` with the original signing key. Add `--check-logs` when the private output files are available and the user wants their hashes verified. The CLI uses the user's private Flow key or a provided base64 `FLOW_KEY`. Never print a signing key or add it to project files.
