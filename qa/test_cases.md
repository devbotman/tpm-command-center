# QA test cases

These are the cases the [QA agent](qa-agent.md) follows. Every case needs a matching pytest test in `tests/` with the case ID in its name. Cases are grouped by area. When you add a case, give it the next free ID and never reuse an old one.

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

## LLM provider (`llm.py`, `scorer.py`, `scripts/compare_llm_providers.py`)

| ID | Case | Expected |
|---|---|---|
| LP-01 | Provider setting: nothing set; `.env` says `TPM_LLM_PROVIDER=claude`; env var says `ollama`; unknown value. | `ollama`, `claude`, `ollama` (env var wins), `ollama`. API key quotes are stripped. Default Claude model is `claude-haiku-5-5`. |
| LP-02 | `TPM_LLM_PROVIDER=claude`, Claude returns valid scores for two jobs. | Both jobs saved. Ollama is never called. Calls use `claude-haiku-5-5`, `effort: low`, no `temperature`, at most `BATCH_SIZE` jobs each. |
| LP-03 | Claude raises on every call, fallback on (default). | The batch is scored by Ollama instead and saved. |
| LP-04 | Claude raises on every call, `TPM_LLM_FALLBACK=0`. | Nothing saved, no digest written, Ollama never called. |
| LP-05 | Claude selected but no `ANTHROPIC_API_KEY`. | `llm.complete` returns `ok=False` with an error naming the key. No exception. |
| LP-06 | Claude answers with `stop_reason: refusal`. | Counted as a failed call (`ok=False`, `error="refusal"`). |
| LP-07 | Cost math. | Haiku 5.5: 3,000 in + 600 out = $0.0006. Sonnet 5.5: 1M in = $2. Ollama models cost $0. |
| LP-08 | `compare_llm_providers.py` runs Ollama vs Claude on 3 of 5 jobs. | `jobs.db` is byte-for-byte unchanged. JSON and Markdown reports are written with stats per provider and agreement numbers. |
| LP-09 | Dashboard saves provider/model/fallback; bad provider, unknown Claude model, or odd Ollama name. | Saved to `llm_settings.json` and read back. Bad values raise `ValueError`. An env var still overrides and is listed in `locked_by_env`. |
| LP-10 | `save_api_key` with a valid key, then an invalid one. | Only the `ANTHROPIC_API_KEY` line in `.env` changes. Settings show `api_key_set` and the last 4 characters, never the key. The invalid key is refused and `.env` is left alone. |
| LP-11 | `/api/llm/key` from a phone (192.168.x) and from 127.0.0.1; `/api/llm/settings` from the phone. | Phone gets 403 and nothing is written. Localhost saves the key. Settings never include the key. The phone can still switch provider. Bad provider gets 400. |
| LP-12 | Claude scoring with structured output. | The request carries a JSON schema that requires both reasons. A `{"scores": [...]}` reply is parsed and saved, including `want_reason` and salary estimates. |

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

## Dashboard UI (`dashboard.html`)

Static checks, no browser or server needed. For design changes, also run the [originality reviewer](../.claude/agents/design-originality-reviewer.md).

| ID | Case | Expected |
|---|---|---|
| UI-01 | Every `getElementById('x')` in the page script. | An element with `id="x"` exists in the page (a missing one throws on click). |
| UI-02 | The API base URL. | It comes from `location.origin`. `localhost:5050` appears only as the file:// fallback. |
| UI-03 | Phone layout. | Viewport meta, the 820px media query, a hamburger that toggles `nav-open`, a scrim, and `go()` closes the menu. |
| UI-04 | External resources. | No external scripts and no `/cdn-cgi/`. Links and loads go only to Google Fonts, google.com search, or localhost. |
| UI-05 | Personal data. | No email addresses other than example.com, and no owner name. |
| UI-06 | Jobs status bar. | Tabs for new, applied, interview, offer, rejected and all, each with a `cnt-<status>` count. |
| UI-07 | Inline `onclick`/`onchange`/`oninput` handlers. | Every function they call is defined in the page script. |
| UI-08 | Score display. | Fit and Want are shown separately. 0 or blank means unscored. There is no percentage match badge. |
| UI-09 | Page script. | `node --check` parses it (skipped if node isn't installed). |
| UI-10 | Wording from the third-party site used as a style reference (Nov 2026). | None of the blocklisted phrases appears on the page. |
| UI-11 | The browser window is resized anywhere from phone to wide desktop. | Grid children can shrink (`min-width:0`). Multi-column grids drop to fewer columns at 1180px and to one at 1000px, so no card is pushed past the right edge. |

## Job description brief (`jd_summary.py`, `POST /api/jobs/<id>/summary`)

| ID | Case | Expected |
|---|---|---|
| JD-01 | `clean_description` gets a LinkedIn-style blob: nav text, sign-in prompts, legal text, `<br/>` bullets, and a repeated company blurb. | Page chrome and HTML are gone. Real sentences and bullets are kept, one per line. The repeated blurb appears once. |
| JD-02 | `parse_summary` gets valid JSON wrapped in prose, with 7 responsibilities and `nice_to_haves` as a string. | Parsed. Responsibilities are capped at 5. A string list value becomes a one-item list. |
| JD-03 | `parse_summary` gets empty text, no JSON, invalid JSON, a JSON array, or an object with no summary or bullets. | Returns `None` and doesn't raise. |
| JD-04 | `summarize_job` runs with a fake chat function. | The prompt names the title and company and contains only the cleaned text (no "User Agreement" or "Join now"). |
| JD-05 | The description has less than 120 characters of real text. | Returns `None` without calling the LLM. |

## Stale jobs (retired)

ST-01 to ST-07 covered a 90-day draft that never shipped. The job lifecycle spec (`docs/specs/job_lifecycle.md`) replaces it with LC-xx cases. Don't reuse the ST IDs.

## Job lifecycle (`lifecycle.py`, `dedup.py`, `scorer.py`, `describe.py`, `server.py`, `scraper.py`, the insert paths, `dashboard.html`)

The spec is `docs/specs/job_lifecycle.md` (v4). "Age" means the posting date: `posted_date` when it's a valid YYYY-MM-DD earlier than `found_date`, otherwise `found_date`. `last_seen` never changes a job's age. Defaults: `ACTIVE_DAYS=30`, `ARCHIVE_DAYS=360`. Compute all dates from `date.today()`.

| ID | Case | Expected |
|---|---|---|
| LC-01 | `tier_of` and `tier_where` on untouched `new` jobs aged 0, 30, 31, 360 and 361 days. | active, active, archive, archive, cold. The SQL tiers agree with `tier_of` for every row. |
| LC-02 | A job aged 400 days that is touched in each way: status applied, notes set, `status_changed_date` set with status back to `new`, linked from `resumes.job_id`. | Every one is `kept`. None is in the cold tier, and `purge_cold_jobs` doesn't delete any of them. |
| LC-03 | An untouched `expired` job aged 5 days, and one aged 400 days. | archive and cold. |
| LC-04 | `touch_seen` on an archived `new` job (by url), and on an `expired` job (by `job_pk`). | `last_seen` is today for both. Both stay archived: tier and status don't change. |
| LC-05 | `ensure_columns` on a DB without `last_seen`, `reposted_from` or `repost_count`. | The columns are added and `last_seen` is backfilled from `found_date`. Running it again changes nothing. |
| LC-06 | `purge_cold_jobs`: a dry run, then `apply=True`, on a DB with 2 cold untouched jobs, 1 cold touched job and 1 active job. Also run apply on a DB with nothing cold. | The dry run deletes nothing and returns 2. Apply deletes exactly the 2 and writes one `jobs.backup_purge_*.db`. With nothing cold, there is no backup and it returns 0. |
| LC-07 | Dedup: same company and title, one archived `new` job (60 days) and one active `new` job (today, different URL). | Nothing is deleted. The active job gets `reposted_from` set to the archived job's id and `repost_count` 1. A second dedup run changes nothing. |
| LC-08 | Dedup: an `applied` job (200 days) and an active repost. | Both are kept, and the repost links to the applied job. |
| LC-09 | Dedup: two active `new` duplicates and one archived one. | Only the lower-ranked active duplicate is deleted. The archived row is kept, and the survivor links to it. |
| LC-10 | `score_new_jobs` with an active unscored job and an archived unscored job (fake Ollama). | Only the active job reaches the model. The archived job keeps `score IS NULL`. |
| LC-11 | `fetch_descriptions_for_jobs()` with no ids, and with `scored_only=True`. Jobs: an active one, an archived one, and a kept one with a score (all without descriptions). `fetch_description` is monkeypatched. | The default fetches only the active job. `scored_only` fetches only the scored kept or active job, never the archived one. |
| LC-12 | `GET /api/jobs` (Flask test client): default, `?tier=archive` and `?tier=all`, on active, archived, kept-old and cold rows. | Default returns active and kept. Archive returns only archived. All returns all four. |
| LC-13 | `GET /api/stats` on the same data. | `archived` and `cold` are correct. `by_status` only counts kept and active rows, so `cnt-all` matches the default list. |
| LC-14 | `GET /api/inbox` with an archived job scored 9 and an active job scored 8. | `needs_review` only holds the active one. |
| LC-15 | `GET /api/jobs` for a repost whose earlier job was `rejected`. | The row has `repost_prev_found` and `repost_prev_status` `"rejected"`. |
| LC-16 | Insert paths re-seeing an existing URL: `custom_targets.save_jobs`, `job_boards.upsert_job`, `dork_scraper.upsert`, `scraper.save_jobs`, `ma_scraper` save, and `linkedin_scraper` save. Monkeypatch each module's `DB_PATH` to a temp DB, and skip any module that can't be imported without Playwright, saying why. | `last_seen` becomes today and no duplicate row is inserted. |
| LC-17 | `dashboard.html` static checks. | There's no `bulkDeleteOld` and no "Prune" button. There's an `archive` stage tab with `cnt-archive`. `loadApps` sends `tier=archive` for that tab. Repost badge text "Reposted, first seen" is present. `node --check` passes on the page script if node is installed. |
| LC-18 | `GET /api/jobs?status=applied` and `/api/stats`, with an `applied` job whose `salary_max` is under `SALARY_FLOOR` plus an untouched active job under the floor. | The applied job is listed and counted. The untouched under-floor job is hidden, and it's left out of `by_status` too. |
| LC-19 | Dedup: an `applied` job last seen 3 days ago and an active untouched copy (different URL, same company and title) found today. | The active copy is deleted, nothing is linked, and the applied job is untouched: every field it had before is unchanged (columns that `ensure_columns` adds during dedup, such as `date_checked`, are left out of the comparison and stay empty). |
| LC-20 | Dedup: an untouched `expired` job (archived) last seen 5 days before an active posting was found today, versus an archived `new` job last seen 40 days before. | 5 days: no repost link. 40 days: linked with `repost_count` 1. The archived rows are never deleted. |
| LC-21 | `POST /api/jobs` with a URL already stored as an archived job. | 409 "Already saved.". `last_seen` is today, and the job is still archived. |
| LC-22 | `scout_agent.get_new_jobs` and the `resolve_direct` row query (monkeypatch `DB_PATH`). | Archived jobs are never returned. Skip with a reason if a module can't be imported. |
| LC-23 | `posting_date` and `age_date_sql`: posted_date `2026-11-01` with found_date `2026-11-10`; posted_date later than found_date; posted_date `"3 days ago"`; posted_date empty. | Uses posted_date only in the first case, otherwise found_date. The SQL tier agrees with `tier_of` in each case. |
| LC-24 | A job first found 21 days ago whose `last_seen` is today. | Its tier is active and its age is 21 days, not 0. `GET /api/jobs` returns `age_days` 21 and `fresh` false. |
| LC-25 | Jobs aged 0, 1 and 2 days. | `fresh` is true for 0 and 1 and false for 2 (FRESH_HOURS=48). `/api/stats` `fresh` counts 2, and `fresh_hours` is 48. |
| LC-26 | `dashboard.html` static checks. | A `fresh-btn` toggle calls the defined `toggleFresh`. The default `sortStack` starts with `fresh`. Badge text: "● Fresh, ${verb} ${ago}" with verb `posted` when `date_basis` is `posted`, else `first seen`, and ago today / yesterday / N days ago; "No posting date on the listing, first seen ..." when `date_checked` is set, otherwise "Posting date not checked yet, first seen ...", keyed off `date_basis === 'unknown'`; "Posted\|First seen N days ago, likely late". `freshHours` is set from stats `fresh_hours` and used in the text. The Fresh filter keeps only `j.fresh && status === 'new'`. Table age uses `age_days`. `node --check` passes. |
| LC-27 | Catch-up run: source `catchup` last scraped 20 days ago (`touch_seen` re-sees that job today), three jobs found today with no `posted_date`, and a different source scraped yesterday (FRESH_HOURS=48). | Each of today's jobs: `freshness` gives `date_basis` `unknown`, `fresh` false, `age_days` 0, and `/api/jobs` agrees. `/api/stats` `fresh` is 0. |
| LC-28 | Daily-scraped sources: source A's only record of yesterday's scrape is `scrape_log` (written by `touch_seen(today=yesterday)`, then `last_seen` overwritten today); source B has a job found yesterday. A new job from each, found today. | `scrape_log` holds (A, yesterday) and (A, today). Both new jobs are `first_seen` and fresh in `freshness` and `/api/jobs`; `/api/stats` `fresh` counts them. B's job found yesterday (no B scrape in the 2 days before it) is `unknown`. |
| LC-29 | `normalize_date` table with ref `2026-11-27`: ISO date and timestamps, epoch ms (int and string), epoch seconds, "November 25, 2026", "Nov 25, 2026", "11/25/2026", today / Just now / 5h / 30m, yesterday, 3d, 2w, 1mo, "N days ago", "Posted 3 Days Ago", "2 months ago", "30+ days ago", and junk (empty, None, "N/A", "Recently", "2026-13-45", "TBD"). Also the default ref, and `ensure_columns` on a DB without `last_seen` holding "November 25, 2026", "3d", an ISO date and junk. | Each gives the expected YYYY-MM-DD (relative forms resolved against ref); junk gives "". Default ref is today. The migration rewrites posted_date to 2026-11-25, 2026-11-24 (relative to found_date), unchanged, and leaves the junk value as it was (lossless: an unreadable value is never blanked). |
| LC-30 | `posted_date` vs `found_date` on a source scraped daily and on new boards: posted 10 days before found today; posted yesterday on a board never scraped before; posted_date later than found_date (found 3 days ago, posted today; found today, posted in 2 days on a new board). | Earlier ATS date drives age with basis `posted` (age 10 not fresh; age 1 fresh even on a new board). A later posted_date is ignored: age from found_date, basis `first_seen` (daily source) or `unknown` (new board), and never `posted`. `/api/jobs` `age_days`, `date_basis`, `fresh` and `posted_on` agree. |
| LC-31 | `/api/stats` vs `/api/jobs` (default view) with: fresh first-seen, fresh posted, unknown, posted-late, applied, under-floor fresh, and a status-`new` fresh job kept by a note. | `/api/stats` `fresh` equals the number of `/api/jobs` default rows with `fresh` true and status `new` (what the dashboard Fresh filter shows). The under-floor job is in neither. |

## Posting dates (`describe.py`, `lifecycle.py`, `job_boards.py`, `linkedin_scraper.py`, `scripts/restore_posted_dates.py`, `qa/audit_dates.py`)

On 2026-11-27 every job in the real `jobs.db` had an empty `posted_date`: scrapers dropped it, and Amazon's was cut to 10 characters so the lifecycle migration blanked it. Tests live in `tests/test_posted_dates.py`. `describe.fetch_page` is always monkeypatched (no network). The live-data checks D-01 to D-04 are run separately with `python qa/audit_dates.py` (see `qa/qa-agent.md`).

| ID | Case | Expected |
|---|---|---|
| PD-01 | `extract_posted_date` on a LinkedIn guest job page whose JSON-LD has `datePosted` `2026-11-20T15:04:11.000Z`, plus a `posted-time-ago` span ("1 day ago") and a later `<time datetime>`. Also a JSON-LD block that isn't strict JSON, and `datePosted` nested in an `@graph` list. | `2026-11-20`: JSON-LD wins over the other hints. The non-strict block and the `@graph` case still give their `datePosted`. |
| PD-02 | `extract_posted_date` with ref `2026-11-27` on visible text: the user's BuiltIn Boston page showing "Posted 7 Days Ago", and "Posted on Nov 20, 2026", "Reposted 2 weeks ago", "Posted a week ago", "Posted Today", "Posted Yesterday", "Posted: 11/20/2026". | 2026-11-20, 2026-11-20, 2026-11-13, 2026-11-20, 2026-11-27, 2026-11-26, 2026-11-20. |
| PD-03 | `extract_posted_date`: a `<time datetime="2026-11-18T09:00:00-05:00">` tag; `<meta itemprop="datePosted" content=...>`; `content=` before `itemprop=`; a LinkedIn `posted-time-ago` span "3 days ago"; itemprop and a `<time>` on the same page; a page with no date ("40 hours/week", "3 days in office", "Posted by the recruiting team"); empty and None HTML. | 2026-11-18, 2026-11-19, 2026-11-17, 2026-11-24; itemprop wins over `<time>`; "" for the no-date page, empty and None. |
| PD-04 | `normalize_date` on Amazon values cut at 10 characters: "August 31,", "June 17, 2", "Nov 20, 20", "May 5, 202", "December 1" and "November 27," (ref 2026-11-27), "December 15," (ref 2027-01-05), "February 29," and "Feb 29, 2" (ref 2028-03-05), "February 29," (ref 2026-11-27); full "November 20, 2026" and "Posted on Nov 20, 2026"; relative "a week ago", "an hour ago", "a minute ago", "a day ago", "a month ago", "one week ago", "Reposted 2 weeks ago", "Reposted a week ago", "Posted 7 Days Ago"; junk "a few weeks", "June". | The year is inferred as the latest one that puts the date on or before ref: 2026-08-31, 2026-06-17, 2026-11-20, 2026-05-05, 2025-12-01, 2026-11-27, 2026-12-15, 2028-02-29, 2028-02-29, 2024-02-29. 2026-11-20 for both full forms. Relative: 2026-11-20, ref, ref, 2026-11-26, 2026-10-28, 2026-11-20, 2026-11-13, 2026-11-20, 2026-11-20. Junk gives "". |
| PD-05 | `fetch_posted_dates()` with `fetch_page` monkeypatched, on: an Active new job, an archived job, a Kept job (status applied), a Kept job (notes), an Active job that already has an ISO `posted_date`, an Active job whose page has no date, an Active job with an empty description, an Active job with `date_checked` today, an Active job with non-ISO `posted_date` "Recently", and an `expired` job. Run it again the same day, then with `today` set to tomorrow. Also a page that fails to load (`fetch_page` returns None), and the `ids` filter. | Only the four eligible Active new jobs are fetched; it returns the number that got a date. Each job whose page loaded has `date_checked` today; `posted_date` is set where the page has one. Archived, Kept, already-dated, already-checked and expired rows are unchanged. The empty description is filled from the page; a stored description is not overwritten. The same-day rerun fetches nothing. Tomorrow, only jobs still without a date are retried. A failed fetch does not set `date_checked`, so the next run retries it. `ids` limits the run to those jobs. |
| PD-06 | `fetch_posted_dates()` on two Active jobs whose page (read today) says "Posted 7 Days Ago": one found today, one found 3 days ago. | Both get `posted_date` = today minus 7 days. Relative page text is resolved against the day the page is read, not `found_date` (the user's example: read 2026-11-27, posted 2026-11-20). |
| PD-07 | Freshness after `fetch_posted_dates()`: two jobs found today on a board never scraped before (`date_basis` `unknown`); one page has JSON-LD `datePosted` yesterday, the other says "Posted 7 Days Ago". | `freshness` gives `date_basis` `posted` for both: age 1 and fresh, age 7 and not fresh. `GET /api/jobs` agrees (`date_basis`, `fresh`, `age_days`, `posted_on`) and returns `date_checked`. |
| PD-08 | `job_boards.upsert_job` (imported like LC-16): a stored LinkedIn job re-seen under another URL form of the same numeric id: `/jobs/view/4470504346/` vs `/jobs/view/staff-tpm-at-suno-4470504346`, both directions, the slug form stored with a trailing slash, and the slug form with tracking params. Then a different id. Also new inserts with `posted_date` "2026-11-20T10:00:00Z", "1 week ago", "" and "Recently". | Same id: returns False, no new row, `last_seen` today. A different id is inserted. `posted_date` is stored as 2026-11-20, today minus 7, NULL and NULL. |
| PD-09 | `linkedin_scraper._parse_card` with BeautifulSoup fixtures (a stub `playwright.sync_api` stands in if Playwright is missing; skip if bs4 is missing): a card with `.artdeco-entity-lockup__subtitle span` and `<time datetime="2026-11-20">1 week ago</time>`; a guest card with `h4.base-search-card__subtitle` and "3 days ago" text; a `<time>` with only text "2 weeks ago" and `.job-card-container__company-name`; a card with no date. Then `save_jobs` with a stored slug URL and the same id in `/jobs/view/<id>/` form, plus a new job. | Company Suno, `posted_date` 2026-11-20, canonical url and `job_id`. Fallback company and `posted_date` today minus 3 / minus 14; "" with no date. `save_jobs` inserts no duplicate for the same id, fills `posted_date` and `last_seen` on the stored row, and stores the new job's `posted_date`. |
| PD-10 | `scripts/restore_posted_dates.restore(backup, db, apply, verbose)`: backup has "August 31,", "June 17, 2", "Nov 20, 2026", "junk", "December 1" and a row deleted since; the DB has "", NULL, "2026-11-21", "", "" for them. Dry run, then apply, then apply again. | Dry run: nothing changes in either DB and no file is written; `restorable` is 3. Apply restores 2026-08-31, 2026-06-17 and 2025-12-01 (year from found_date); the row with a value now and the junk row are unchanged. It writes one `jobs.backup_restore_*.db` next to the DB holding the pre-apply state. A second apply finds nothing and writes no backup. |
| PD-11 | `qa/audit_dates.audit(db, today, verbose)` on a good DB (Active jobs with ISO dates, one checked with no date, one found today, a Kept job without a date; every undated Active job's page was checked), then on bad DBs: an unchecked Active job found yesterday with `posted_date` NULL, and with "" (D-01); five checked Active jobs from one source with no date, and four (D-02); a stored "August 31," (D-03). | Good DB: `[]`, and the file is unchanged (read-only). Each bad DB fails exactly its check: D-01 for both NULL and "", D-02 naming the source at 5 jobs but not at 4, D-03. |
| PD-11b | `audit` on the good DB plus one To review job first seen today, with no posting date and `date_checked` empty (the user's card "Posting date unknown, first seen today"); then plus one job whose company is NULL, "", "Unknown" or " unknown ". | D-01 fails for the unchecked job found today (jobs from today are not exempt). D-04 fails for each unknown company, and only D-04. |
| PD-13 | `extract_company` on a LinkedIn guest page (JSON-LD `hiringOrganization` Suno), a logged-out LinkedIn page titled "Staff Technical Program Manager at Suno · Boston, MA \| LinkedIn Jobs", a "Staff TPM - WHOOP - LinkedIn" title, the BuiltIn page, a page with no company, and "". Then `fetch_posted_dates` over an "Unknown" job with no location, a job at Acme, and an "Unknown" job that already has a date. | (Suno, ""), (Suno, Boston, MA), (WHOOP, ""), and ("", "") for the rest. The Unknown jobs become Suno and the empty location becomes Boston, MA; Acme stays Acme; the dated Unknown job is still read for its company and keeps its date. |
| PD-14 | `is_block_page` on Cloudflare's "Just a moment..." page, "Attention Required! \| Cloudflare", "Too Many Requests", the BuiltIn and LinkedIn job pages, "" and None. `fetch_page` when requests gets a 429 and Playwright gets the Cloudflare page, then the real page. `fetch_posted_dates` over five jobs on a host whose pages don't load plus one good job. (Job 8802, Compass on BuiltIn: the bot-check page was stored as "checked, no date".) | Block pages are detected; job pages, "" and None are not. `fetch_page` returns None for a block page and the real HTML otherwise. After three failures in a row the host is skipped for the run: only 3 of its pages are requested, none of its jobs is marked checked, and the good job still gets its date. |
| PD-15 | `greenhouse_posted_date` (the board API is mocked) for boards.greenhouse.io and job-boards.greenhouse.io links, a 404, and a non-Greenhouse link. `fetch_posted_dates` on a Greenhouse job. | `first_published` date, else `updated_at`; "" for a 404; no request for a non-Greenhouse link. The job gets the API date and is marked checked without loading its (redirecting) page. |
| PD-12 | `ensure_columns` on a DB with `posted_date` but no lifecycle columns, holding "August 31," and "June 17, 2" (found 2026-11-20), "Posted on Nov 20, 2026", "a week ago" (found 2026-11-27), an ISO date, "junk", "Recently", NULL and "". Run it twice. Also a DB with no `posted_date` column. | Lossless migration: 2026-08-31, 2026-06-17, 2026-11-20, 2026-11-20, ISO unchanged; "junk", "Recently", NULL and "" stay exactly as they were. `posted_date`, `date_checked` and `last_seen` exist; the second run changes nothing. Without `posted_date`, both `posted_date` and `date_checked` are added. |
