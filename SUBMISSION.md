# Team submission · Are the 12 buses booked?

**Team** __________   **Members** __________

## How to reproduce the result

- Python 3.11+ (measured on 3.12.2), Poetry 2.4. Engine uses only the standard library; FastAPI, Uvicorn and Pydantic serve the optional UI. Setup: `cd backend && poetry install`.
- One command: `poetry run chief run <folder> -o out.jsonl` (any directory with `questions.jsonl`).
- No external model, service, network or cost. Runs fully offline.
- Outputs: `pilot.jsonl` (PASS, 605/605 groups, 20/20) and `rollout.jsonl` (PASS, 6005/6005 groups, 20/20).

## One decision in plain English

Leena Das (procurement lead) asks at 4:12 pm, question `x29e267e6f08b`: "Has anyone secured the buses with Kavya?"

- **Buses: not reserved.** No valid HOLD reached `pune.nights@copperleaf.example`. Arjun Mehta (buyer, task `x79d7179279ab`) is still responsible: Nisha's handoff `x052b1c580f99` is only proposed. His 3:30 pm promise is overdue; 48 minutes remain.
- **Price: the real increase is 10.00%, not 8%.** Signed agreement `xe0bab9171b00` plus signed Rider B `xf193cf1f065f` cost INR 52,80,000 a year today. Valid quote r2 `xd45d4a1e193d`, received in `x644f190f879f`, costs INR 58,08,000 (fleet + mandatory dispatch): +INR 5,28,000 = 1,000 bps. Year one adds INR 1,20,000 mobilisation once. GPS and the deposit are excluded.
- **Approval: not cleared.** Over the 6% limit (policy `xd08f8b22adbc`). The policy VP's latest sign-off is `hold` (`x89062471f7b3`); Finance cleared (`x31a1fa36f089`). Contact is not paused.
- **Next: `request_hold`.** Keep the existing reminder `x414554e45b39` (3:15 pm). A capacity-only HOLD draft is prepared for Arjun to send; it contains no price, limit or approval.

**Rejected record:** `x06aa4102b8aa`, an "exception" from a Vikram Shah. He is a namesake (`xcc1235e0f83d`) named only in the superseded policy, so his sign-off does not count. Also rejected: `x5b4e22c39057`, a HOLD sent to `desk@copperleaf.example` instead of the desk in the contract.

**Updates:** 4:24 Nisha accepts the handoff (reminder `replace`). 4:36 a cheaper valid quote arrives (4.09%). 4:43 both officers approve (`review_price`). 4:48 a valid HOLD `x1621e74b446a` is delivered: `closed`, state `late`, reminder `cancel`. 5:01 no change.

**Duplicates:** the feed contains `x29e267e6f08b` twice. The JSONL has one row. In the UI, "Replay this event" twice returns `duplicate: true` and still shows one visible reminder and 0 messages sent.

## Performance

Apple M4 Pro, Python 3.12.2. Baseline = the same engine with no (org, room) index: every question scans every record of every table. Entry = records indexed by (org, room) once at load. Total seconds and peak memory come from `/usr/bin/time -l` on the full `chief run` (load + answer + write). Peak memory is the maximum resident set size. "Time after one update" = re-answering one question after editing one mail record in memory (`chief bench`).

| People | Approach | Total seconds | Peak memory in MiB | Time after one update | Checker points |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1,000 | Baseline | 0.04 | 21.5 | 0.16 ms | 20/20 |
| 1,000 | Entry | 0.05 | 21.8 | 0.14 ms | 20/20 |
| 10,000 | Baseline | 0.72 | 51.1 | 0.68 ms | 20/20 |
| 10,000 | Entry | 0.18 | 50.7 | 0.14 ms | 20/20 |

After a change, only the changed room's records are filtered again for the asked question; nothing else is reloaded. What needs human judgement: whether to accept the price (Chief never signs or sends), and alternative transport after a missed window (`escalate`).
