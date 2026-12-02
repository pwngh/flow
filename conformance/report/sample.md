# Flow release check: failed

Tested commit `0123456789abcdef0123456789abcdef01234567`. Candidate: model `claude-candidate-sample`.

200 eligible sessions; 198 replayed (2 could not be) in three independent sets of 3 replays each: current A, current B, and the candidate. 196 completed in all three sets (98% of the eligible sessions; under 90% is inconclusive).

| Sessions | current A | current B | candidate |
| --- | --- | --- | --- |
| Same calls and order every time (stable) | 181 | 179 | 167 |
| Mixed across the 3 replays | 11 | 13 | 21 |
| Diverged in every replay | 6 | 6 | 8 |
| Any replay stopped | 0 | 0 | 2 |
| Tools called during replay | 0 | 0 | 0 |

| | Sessions |
| --- | --- |
| Regressions, A to candidate (stable in A, mixed or diverged after) | 12 |
| Allowance, A to B (same definition) | 2 |
| Fail threshold: above both the allowance plus 3 and 1.5 times the allowance | 5 |

Verdict: **failed** (`regressions_above_threshold`). Inconclusive never passes. The margins are a rule of thumb, not a statistical test. The input-token cap is an estimate taken before each call. Every tool-call change counts, whatever its label.
