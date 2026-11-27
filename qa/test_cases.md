# QA test cases

These are the cases the [QA agent](../.claude/agents/qa-agent.md) follows. Every case needs a matching pytest test in `tests/` with the case ID in its name. Cases are grouped by area. When you add a case, give it the next free ID and never reuse an old one.

## Scorer (`scorer.py`)

| ID | Case | Expected |
|---|---|---|
| SC-01 | Ollama raises an exception for every call. Two unscored `new` jobs are in the DB. | `score_new_jobs` returns `[]`. Both jobs still have `score IS NULL`. No digest file is written. |
| SC-02 | The model returns valid JSON for job A but leaves out job B, even on retry. | Job A is saved with its fit/want scores. Job B keeps `score IS NULL`. |
| SC-03 | The model leaves out job B on the batch call, then returns it on the one-job retry. | Both jobs are saved with real scores. Ollama was called more than once. |
| SC-04 | `parse_scores` gets ids as strings (`"12"`), scores as floats or strings (`"8"`, `7.6`), and out-of-range values (`15`, `0`). | Ids become ints. Scores become ints clamped to 1-10. |
| SC-05 | `parse_scores` gets an entry missing `want_score`, an entry with a non-numeric id, prose around the JSON, or no JSON at all. | Bad entries are dropped. Valid ones are kept. No exception is raised. |
| SC-06 | `parse_scores` gets an id that wasn't in the batch (`valid_ids` passed). | That id is dropped. |
| SC-07 | Jobs are sent to the model. | No single Ollama call holds more than `BATCH_SIZE` jobs, and each call passes `options["num_ctx"]`. |
| SC-08 | A job with no description gets scored. | Its digest entry has `title_only: True` and its `fit_reason` mentions "title only". |
| SC-09 | A job in Seattle gets want_score 9 from the model. | Saved `want_score` is 6, capped by the location rule. `score = min(fit, want)`. |
| SC-10 | Description pre-fetch runs (`fetch_descriptions=True`). | `describe.fetch_descriptions_for_jobs` is called with `ids=` set to exactly the batch's jobs that lack descriptions. |

## Placeholder reset (`scripts/reset_fake_scores.py`)

| ID | Case | Expected |
|---|---|---|
| RS-01 | The DB has: a `new` job with score 5 and fit NULL, a `new` job with score 5 and fit 5, an `applied` job with score 5 and fit NULL, and a `new` job with score 8 and fit NULL. | A dry run changes nothing. With `--apply`, only the first job is reset to NULL, and a `jobs.backup_*.db` file is created next to the DB. |
| RS-02 | A digest JSON lists job X with reason "Score unavailable". Job X is `new` with score 5, fit 5, and want 5. | Job X is reset by `--apply`. |

## Target health (`target_health.py`)

| ID | Case | Expected |
|---|---|---|
| TH-01 | `record_attempt` with jobs_found > 0. | `last_ok` and `last_attempt` are today. `consecutive_empty` is 0. `last_error` and `paused_until` are removed. |
| TH-02 | `record_attempt` with 0 jobs, called `PAUSE_AFTER - 1` times. | `consecutive_empty` equals `PAUSE_AFTER - 1`. Not paused. `last_error` is set ("0 matching jobs" by default). |
| TH-03 | `record_attempt` with 0 jobs, called `PAUSE_AFTER` times. | `paused_until` is today + `PAUSE_DAYS`. `is_paused` is True today and False on `paused_until`. |
| TH-04 | A paused target later scrapes successfully. | Pause is cleared and `consecutive_empty` is 0. |
| TH-05 | `classify` for: no `career_url`; paused; empty streak > 0; `last_ok` set; never tried. | `no_url`, `paused`, `failing`, `healthy`, `never_tried`. |
| TH-06 | `build_report` and `render_markdown` run on a mix of targets, including a `last_error` containing `|`. | Counts add up to the number of targets. The markdown lists paused and failing companies, and the `|` doesn't break the table. |
| TH-07 | `paused_until` holds a malformed date. | `is_paused` returns False and doesn't raise. |

## Describe (`describe.py`)

| ID | Case | Expected |
|---|---|---|
| DS-01 | `fetch_descriptions_for_jobs(ids=[A])`. The DB also has a newer job B with no description. `fetch_description` is monkeypatched. | Only job A is fetched and updated. Job B is untouched. |
