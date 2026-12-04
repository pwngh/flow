# flowd (Python) — onboarding example

A canonical host implementation against `onboarding.flow`: a loan-onboarding
decision exercising all three non-pure effect levels —

- `fetch_credit` **deterministic** — an external lookup (here in-memory),
- `assess_risk` **model** — LLM underwriting served by `anthropic_provider`
  with no host code (it derives the structured-output schema from the IR and
  reports token usage into the trace), guarded by `secret_redactor` and backed
  by a deterministic offline fallback,
- `notify_applicant` **mutation** — the example prints the notification it would send.

It also shows `impl_version`, the context-manager lifecycle, and 3-way run
handling (value / `Suspension` / raised `FlowdError`).

## Run

From the repository root, follow the [Python source install](../README.md#install--test).
Then run the example in the same virtual environment.

```sh
cd bindings/python/examples
python onboarding.py
```

With `ANTHROPIC_API_KEY` unset, the example uses its local underwriting rule.
Set the variable in your environment to run the model step with Claude.

## Files

```
onboarding.flow      # the Flow source
onboarding.ir.json   # compiled IR (flowc onboarding.flow -o onboarding.ir.json)
onboarding.py        # the host: tool impls + anthropic_provider + secret_redactor
```
