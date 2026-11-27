# Spec: Job lifecycle (active, archive, cold)

Status: APPROVED 2026-11-27 (v5). Age = posting date (first found), 48-hour freshness, Prune button removed, Cold jobs dropped.
Owner: the user · Reviewed by: Product Agent (`.claude/agents/product-agent.md`)
Last updated: 2026-11-27

## Problem

Nothing in the platform checks a job's age. The dashboard, counts, top picks and the scorer all read every job still marked "To review", however old it is. In the 2026-11-27 snapshot, 1,952 of 1,990 "To review" jobs were first found more than 30 days ago. 1,526 of those are unscored, so the scorer burns most of its time on postings that have almost certainly closed. Old jobs crowd the list and hide the new ones.

## Goal

The "To review" list shows only postings that are plausibly still open. Older postings are kept, out of the way, for market analysis and for spotting reposts. Anything the user has acted on is never hidden by age or deleted.

## Definitions

| Term | Meaning |
|---|---|
| **Age** | Days since the job was posted: the ATS `posted_date` when it's a valid date earlier than `found_date`, otherwise `found_date` (the day the platform first saw it). Seeing a job again never makes it younger. |
| **Fresh** | Age under `fresh_hours` (default 48), with an age we can trust: either the board gave a posting date, or the same source was also scraped in the `fresh_hours` before the job was first found. Applications should go out inside this window. |
| **Touched** | The user has acted on the job: its status is anything other than `new` or `expired` (`applied`, `interview`, `offer`, `rejected`, or any future status); OR it has notes; OR it has a `status_changed_date`; OR a resume, cover letter, interview prep or deep eval is linked to it by `job_id`. |
| **System status** | `new` (the default) and `expired` (set automatically by the liveness checker). Neither one counts as the user touching the job. |

## Rules

Tiers are worked out from the data each time they're needed. No job is moved, copied or rewritten to change tier, so the rule can be retuned without touching the data.

| Tier | Condition | Dashboard | Scoring and description fetch | Market analysis and dedup |
|---|---|---|---|---|
| **Kept** | Touched, at any age | Always shown, in its status tab | Can be rescored on request | Yes |
| **Active** | Not touched, age ≤ `active_days` (default **30**) | Shown in "To review" | Yes | Yes |
| **Archive (warm)** | Not touched, and either `active_days` < age ≤ `archive_days` (default **360**) or status is `expired` (at any age up to `archive_days`) | Hidden by default. Shown in an "Archive" view with an "Archived" badge | **Never** | Yes |
| **Cold** | Not touched, age > `archive_days` | Deleted by the pipeline's purge step (R6) | Never | No |

R1. **Never delete a touched job.** No rule, script or cleanup may delete or archive it. This holds even if its status is later set back to `new`, because `status_changed_date` stays set.

R2. **Age uses the posting date, not last seen.** This changed on 2026-11-27, replacing the "last seen" decision. The user's example: after a 20-day break, a job first found 21 days ago should show as 21 days old, not as new. Each scrape still records `last_seen`, which liveness and repost detection use, but it never changes a job's age or tier.

R3. **Expired is not touched.** Seeing an expired job again doesn't revive it, because it's old by definition. When the liveness checker sets a job to `expired`, it doesn't protect it. An expired job goes straight to Archive, whatever its age.

R4. **Reposts resurface.** A scraped job counts as a repost when its URL is new but its company and normalized title (the same key dedup.py uses) match an earlier job in any tier, Kept included.
- It's inserted as a new Active job with `reposted_from` set to the newest earlier match and `repost_count` set to the earlier match's count plus 1.
- The card shows "Reposted, first seen <date>, <n> times".
- If any earlier match was touched, its status is shown on the card too, for example "You rejected this in Sep". Its status isn't copied across.

R5. **Archived jobs are never scored.** The scorer and description fetcher only pick Active jobs. Scores an archived job already has are kept.

R6. **Untouched jobs go after 360 days.** The user decided this on 2026-11-27. On every run, the pipeline step `lifecycle.purge_cold_jobs()` permanently deletes untouched jobs whose age is over `archive_days`. Touched jobs are never deleted. When there is something to delete, it first takes a backup of `jobs.db` (`jobs.backup_purge_<date>.db`), and it logs how many rows it deleted. `python lifecycle.py --purge` runs it on demand, as a dry run unless `--apply` is given. Repost detection only needs to look back a few months, so nothing it needs is lost.

R7. **The thresholds are settings.** `job_search.active_days` (30) and `job_search.archive_days` (360) are set in `profile.yml`. They replace the earlier draft's `stale_days` key, which is read as `active_days` if it's still there.

R8. **Dedup must not undo the archive.** dedup.py becomes tier-aware:
- A new URL that matches an Archive, Cold or Kept job is linked through `reposted_from` and never deleted.
- Within Active jobs only, dedup keeps the newest row.
- Only untouched `new` rows can ever be deleted, and `expired` no longer counts as "actioned".

R9. **Remove the Prune button.** The dashboard's "Prune unreviewed jobs older than 30 days" button (`bulkDeleteOld`) hard-deletes the jobs the archive is meant to keep, with no backup. It is removed, and the Archive tab replaces it.

R10. **Every scraper updates `last_seen`.** Each insert path sets `last_seen` when it meets a URL that's already stored. These are `scraper.py`, `custom_targets.py`, `job_boards.py`, `linkedin_scraper.py`, `ma_scraper.py`, `dork_scraper.py`, and the manual add in `server.py`. The paths that currently swallow IntegrityError get an update-on-conflict instead.

R11. **The liveness checker only checks Active jobs.** `scraper.check_stale_jobs` stops spending requests on hidden jobs.

R12. **Freshness drives the To review list.** The user's rule is to apply within 48 hours.
- A fresh job gets a green badge: "● Fresh, posted today" when the board gave the date, or "● Fresh, first seen today" otherwise. Fresh jobs sort first by default.
- Older Active jobs say "Posted N days ago, likely late".
- After a catch-up run (no scrape of that source in the previous 48 hours) or on a newly added board, a job with no posting date says "Posting date unknown, first seen today" and is not counted as fresh, because it may have been up for weeks.
- A "● Fresh (48h)" filter shows only fresh jobs still in To review. The jobs summary line leads with the fresh count, and the count matches the filter.
- Greenhouse `first_published` and Lever `createdAt` are saved as the posting date. Other formats ("3d", "November 25, 2026") are converted to dates. A posting date later than first found is ignored.
- A `scrape_log` table records which source was scraped on which day, since `last_seen` is overwritten each run.
- The scorer works on the newest postings first, so fresh jobs get a Fit score inside the window.

## Dashboard

- The "To review" tab shows only Active jobs. Counts match the list.
- A new **Archive** tab sits beside "Closed" and shows Archive-tier jobs with a count. Cards there have an "Archived" badge and the date the job was last seen.
- The top picks and inbox lists only use Active jobs.
- "Everything" means Kept plus Active. Its count is that number, so it matches its list. Archive has its own tab.
- The 90-day "Show older jobs" toggle from the earlier draft is removed.
- A repost badge shows on Active jobs that have `reposted_from` set.
- The phone and desktop use the same page. Both ship together.

## API

- `GET /api/jobs` hides Archive and Cold jobs by default. `?tier=archive` returns only Archive jobs, and `?tier=all` returns all tiers. Touched jobs are always included unless `status` filters them out.
- `GET /api/stats` adds `archived`, `cold`, `active_days` and `archive_days`. The `new` count in `by_status` is Active only.

## Data changes

- Add these columns: `last_seen TEXT`, `reposted_from INTEGER` and `repost_count INTEGER DEFAULT 0`.
- Backfill `last_seen` as `found_date`.
- Nothing is deleted.
- The earlier 90-day draft code (`include_stale`, `NOT_STALE_SQL`, `showStale`) and QA cases ST-01 to ST-07 are replaced with tier code and new cases LC-xx.

## QA cases to add (LC-xx)

- Each tier's boundary: 30 and 31 days, 360 and 361 days.
- A touched job set back to `new` stays Kept (R1).
- An expired job goes to Archive (R3).
- A repost links to the earlier job and survives dedup (R4, R8).
- Each insert path updates `last_seen` (R10).
- Scorer, describe and liveness only pick Active jobs.
- Counts match lists, including Everything and Archive.
- The purge deletes only untouched jobs over 360 days, takes a backup first, and makes no backup when there is nothing to delete.
- Freshness: posted vs first seen vs unknown (catch-up run, new board), date normalization, and the stats count matching the filter (LC-23 to LC-31).

## Out of scope

- Learning per-company repost cadence.

## Decisions (2026-11-27)

1. Age is measured from the posting date, or first found when there isn't one. This replaces the earlier "last seen" choice: the user decided on 2026-11-27 that a job seen again after a break is still old. Fresh means under 48 hours.
2. Untouched jobs older than 360 days are dropped (R6).
3. The Prune button is removed (R9).
4. "Touched" is status, notes, status change, or a linked resume, cover letter, interview prep or deep eval. Opening a job doesn't count.

## Success measures

On ship day, To review drops to jobs first found in the last 30 days. Same-title copies seen within 14 days count as one posting, not as reposts. Starting point from the 2026-11-27 snapshot (the PC now has about 320 more fresh jobs):
- "To review" goes from 1,990 to 38 plus the fresh jobs.
- Archive holds 1,977 jobs: 1,952 new and 25 expired.
- Kept holds 19 jobs: 17 applied and 2 rejected.
- No touched job is affected.
- The unscored backlog drops from about 1,700 to the fresh unscored jobs only.

Ongoing checks:

- The "To review" list has no untouched job posted (or first found) more than 30 days ago.
- Every job marked fresh was posted, or first seen on a regularly scraped board, in the last 48 hours.
- The scorer's backlog only contains Active jobs.
- Touched jobs: 0 are ever hidden by age or deleted.
- Reposts are flagged, not counted as brand-new jobs.
