# Competitor check: agent replay and release gates

Checked December 1, 2026, before milestone 1, from official docs, changelogs and READMEs read that day (listed at the end). Nothing was run.

## The question

Does any tool already record an agent's sessions, replay them on a new model or prompt with every tool call answered from the recorded result (no live tool), compare the new tool-call sequence with the recorded one, and fail a release on the result?

## Short answer

None of the sources read documents that whole workflow. Each part is documented somewhere:

- Recording sessions with tool calls: LangSmith, Langfuse, Braintrust and Phoenix.
- Failing CI on an evaluation: Langfuse's GitHub Action, and test exit codes in LangSmith, Phoenix and Promptfoo.
- Comparing tool-call sequences: LangSmith's trajectory match and Promptfoo's `trajectory:tool-sequence`.
- Replaying one recorded step on another model: LangSmith's and Phoenix's playgrounds; Laminar's debugger replays a recorded trace up to a chosen LLM call.

What the pages read do not show is a whole recorded session replayed on a candidate model with only recorded tool results, guaranteed to call no live tool. LangSmith's and Langfuse's experiment examples call the team's agent, and Braintrust's remote evals run the team's code.

## Tool by tool

"Not documented" means the pages read do not mention it, not that the product cannot do it.

| Tool | Documented | Not documented in the pages read |
| --- | --- | --- |
| LangSmith | Traces with tool calls; datasets from traces; one LLM run opened in the Playground with another model; trajectory match (strict, unordered, subset, superset) against a reference the examples hard-code; pytest assertions that fail CI; a gate example that exits non-zero below a threshold the user sets; an HTTP cache (`LANGSMITH_TEST_CACHE`, `cached_hosts`) that loads recorded responses on later runs | A reference trajectory built from a recorded trace; a whole session replayed with recorded tool results |
| Langfuse | Datasets from production traces; tool calls available to evaluators; a Playground that mocks tool responses for one prompt; `langfuse/experiment-action`, which fails the job when the script raises `RegressionError` and can comment on the pull request | Recorded tool results served in an experiment (the task "calls your agent with each dataset item"); a tool-sequence evaluator |
| Braintrust | Traces with tool calls; one prompt span re-run from a trace; datasets from logs; scorers for tool calls, order and call budgets; a GitHub Action that comments improvements and regressions on the pull request and can fail the build when an eval errors | Recorded tool outputs served during evals; a built-in fail on score regression |
| Arize Phoenix | Span replay of one LLM step in the Playground with another model; datasets from traces; tool selection and invocation evaluators; pytest, Vitest and Jest runs whose exit code is the CI gate | Replay of more than one step; whether tools run during replay; a comparison of a new tool-call sequence with the recorded one |
| Laminar | A debugger that "serves cached responses through that call (inclusive) and runs live past it", the cut being an LLM call | Whether tool calls are cached; a tool-sequence comparison; a CI gate |
| Promptfoo | Tool-sequence checks (`mode: exact`); tool callbacks mapped to local functions; `--fail-on-error` in CI | Tool results taken from a recording |
| Docker cagent | A cassette of the provider API, replayed offline in CI; a comparison of two recordings by their tool-call sequence | A new model run against the recording: replay serves the recorded model answers, and changed instructions mean re-recording |

AgentOps documents step-by-step execution graphs of a recording, with CI/CD checks marked "coming soon".

## What it means for Flow's plan

1. **The plan's core is not documented elsewhere, so the plan stands.** Fixture-only replay of whole sessions on a candidate, a call-by-call comparison and a gate remain a reasonable scope for Flow. This is a docs review, so it rules nothing out; re-check before the `v0.1.0` README.
2. **Tracing and evaluation are already well served.** Flow should not rebuild them. PLAN.md plugs into existing tools and plans OpenTelemetry export later.
3. **Partial substitutes exist.** A team can map tools to local callbacks (Promptfoo) or record HTTP responses (LangSmith's cache). Flow's difference to state in the README: fixtures come from captured sessions; tool results are captured at the model API, so tools that are not HTTP, like stdio MCP servers, are included; replay has no route to any tool; and a divergence is reported at the call where it happened.
4. **Name the mapping to known terms.** LangSmith's strict match is the sequence half of Flow's "matched"; Flow also requires every call to be served by a fixture.
5. **Langfuse's action is the gate users will compare with.** Its threshold lives in the user's script. Flow's verdict adds the paired calibration (current A against current B) and "inconclusive".

## Sources

- LangSmith: docs.langchain.com/langsmith/trajectory-evals, /pytest, /observability-studio, /define-target-function, /read-local-experiment-results, /changelog (newest entry November 23 to 30, 2026)
- Langfuse: langfuse.com/docs/evaluation/experiments/experiments-ci-cd, /datasets, /experiments-via-sdk; changelog entries 2025-03-28 (tool calling in the playground), 2026-05-25 (experiment CI/CD gates), 2026-07-10 (evaluator tool calls)
- Braintrust: docs.braintrust.dev/evaluate/compare-experiments, /evaluate/custom-code, /evaluate/remote-evals, /observe/examine-traces, /best-practices/agents
- Arize Phoenix: arize.com/docs/phoenix/prompt-engineering/overview-prompts/span-replay, /how-to-prompts/using-the-playground, /release-notes/06-2026/06-26-2026-eval-ci-pytest-vitest-jest
- Laminar: laminar.sh/docs/debugger/process
- Promptfoo: promptfoo.dev/docs/configuration/expected-outputs/deterministic, /providers/openai, /integrations/ci-cd
- Docker: docker.com/blog/deterministic-ai-testing-with-session-recording-in-cagent; pkg.go.dev/github.com/docker/docker-agent/pkg/replay
- AgentOps: github.com/AgentOps-AI/agentops README
