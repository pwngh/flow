# Flow release check: {{verdict}}

Tested commit `{{sha}}`. Candidate: {{candidate}}.

{{eligible}} eligible sessions; {{replayed}} replayed ({{unreplayable}} could not be) in three independent sets of 3 replays each: current A, current B, and the candidate. {{cohort}} completed in all three sets ({{coverage}} of the eligible sessions; under 90% is inconclusive).

| Sessions | current A | current B | candidate |
| --- | --- | --- | --- |
| Same calls and order every time (stable) | {{a_stable}} | {{b_stable}} | {{c_stable}} |
| Mixed across the 3 replays | {{a_mixed}} | {{b_mixed}} | {{c_mixed}} |
| Diverged in every replay | {{a_diverged}} | {{b_diverged}} | {{c_diverged}} |
| Any replay stopped | {{a_stopped}} | {{b_stopped}} | {{c_stopped}} |
| Tools called during replay | {{tools_called}} | {{tools_called}} | {{tools_called}} |

| | Sessions |
| --- | --- |
| Regressions, A to candidate (stable in A, mixed or diverged after) | {{score}} |
| Allowance, A to B (same definition) | {{allowance}} |
| Fail threshold: above both the allowance plus {{extra}} and {{factor}} times the allowance | {{threshold}} |

Verdict: **{{verdict}}** (`{{reason}}`). Inconclusive never passes. The margins are a rule of thumb, not a statistical test. The input-token cap is an estimate taken before each call. Every tool-call change counts, whatever its label.
