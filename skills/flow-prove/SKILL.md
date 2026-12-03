---
name: flow-prove
description: Run a repository's committed verification commands against its exact Git HEAD and return a sealed PR receipt. Use when proof of a commit or verification of an existing Flow receipt is requested.
---

Read `.flow/prove.json` at HEAD in the target Git repository. If the policy is missing, direct the user to the flow-setup skill. Review the configured argv and run checks in repositories trusted to execute code as the current user.

Resolve `scripts/flowd.py` relative to **this installed skill**. From the target repository run:

```sh
python3 -I -S "$PROVE_SKILL/scripts/flowd.py" prove --repo . --format markdown
```

The runner checks a fresh checkout of the committed source. Uncommitted edits and locally installed dependencies are outside the proof. If the user expects proof for pending changes, point out which changes are outside HEAD. Use the team's existing commit workflow.

The runner writes pasteable Markdown to stdout and the private receipt path to stderr. Preserve stdout verbatim, including the final HTML comment containing the sealed receipt. Check the human-readable commands for project-specific confidential arguments before sharing. If necessary, remove an argument from the visible table and refer to the committed policy entry. Keep the encoded receipt marker intact.

For a proof-only request, give the user the block as copyable Markdown source and report the local path separately. When already authorized to file or update a PR, put the raw block in its description, replacing any previous Flow proof block and preserving the surrounding text. A single marker is required. The verifier uses the sealed payload; the visible table is for readers. Record a failed run as failed. Diagnose it with the private stdout/stderr files. Run prove again if HEAD moves.

When given a receipt to verify, use `python3 -I -S "$PROVE_SKILL/scripts/flowd.py" verify "$RECEIPT" --repo .` with the original signing key. Add `--check-logs` when the private output files are available and the user wants their hashes verified. The CLI uses the user's private Flow key or a provided base64 `FLOW_KEY`. Never print a signing key or add it to project files.
