# flowd (Python) — onboarding example

The Python host runs `onboarding.flow`, which uses three tools for a loan
application.

- `fetch_credit` (deterministic) reads the applicant's credit report from an
  in-memory table.
- `assess_risk` (model) uses a local underwriting rule by default. Set
  `ANTHROPIC_API_KEY` to use Claude. The provider derives the response schema
  from the IR and records token usage in the trace.
- `notify_applicant` (mutation) prints the notification the applicant would receive.

The host sets `impl_version`, opens the runtime with a context manager and
registers `secret_redactor`. It handles a return value, a `Suspension` or a
`FlowdError`.

## Run

Install the Python binding first. [Source install](../README.md#install--test)
Then run the example from the repository root in the same virtual environment.

```sh
cd bindings/python/examples
python onboarding.py
```

## Files

```
onboarding.flow      # the Flow source
onboarding.ir.json   # compiled IR (flowc onboarding.flow -o onboarding.ir.json)
onboarding.py        # the host: tool impls + anthropic_provider + secret_redactor
```
