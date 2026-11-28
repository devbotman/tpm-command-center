# Spec: Apply direct (match board jobs to the company's own posting)

Status: APPROVED 2026-11-28 (v3) (board Apply links confirmed unavailable logged out; fixtures in qa/fixtures/direct_apply/). The Product Agent reviewed it (approve with changes, all applied). Signed off by the user 2026-11-28.

## Problem

The user applies on the company's own careers site by default. Jobs found on LinkedIn or BuiltIn should point to the company posting and carry its details. Today:
- `resolve_direct.py` (pipeline Step 6.6) only guesses Greenhouse, Lever and Ashby boards, and only for LinkedIn rows.
- On 2026-11-27, 2 of 99 LinkedIn and BuiltIn jobs in To review had a `direct_url`. BuiltIn had 0 of 86. In 2026-08, logged-out BuiltIn pages showed only "Login to easy apply" (ma_scraper.py notes).
- A match keeps only the URL and sometimes the salary.

## Goal

Every board job whose company posting can be found and verified shows "Apply on <Company> careers" as its main button. Its card shows the company's details, with the board's version kept alongside: one merged profile.

## Rules

R1. **Find the company posting.** This applies to Active and Kept rows from all board sources (LinkedIn, BuiltIn and other aggregators). Try these in order and stop at the first verified hit:
  1. ~~The board's outbound Apply link~~. Checked 2026-11-28 on 3 BuiltIn and 3 LinkedIn pages: logged out, neither board exposes the company URL (BuiltIn's Apply redirects to its login; LinkedIn hides it behind sign-in and only marks the job "offsite"). Dropped unless the user chooses the logged-in option below.
  2. The company's own ATS, searched by title: Greenhouse, Lever, Ashby (slug guessing as today) plus Workday, SmartRecruiters and the company's careers page where the company is in `custom_targets.json`. When a company isn't known, look up its careers page once (from the board's company page or the company's domain) and save it to custom_targets so later jobs from that company resolve instantly.
  3. No match. Record `direct_checked` with the date. Retry after `direct_retry_days` (7), since company postings often go up days after the board copy. A site that fails `direct_fail_cap` (3) times in a row is paused until the next run.

R2. **Verify before linking.** The title must match using `resolve_direct._title_matches` (core phrase, Jaccard, qualifier checks). The company must match: the ATS slug or domain maps to the row's company through `_known_slug` or custom_targets. The page must be a live job page. Unverified links are discarded, because a wrong "✓" is worse than no link.
  - **Company name rule** (2026-11-28): names match only when equal after dropping case, punctuation and suffixes (Inc, LLC, Corp, Technologies, Labs, ...), so "Meta" never matches "Meta Materials". Different spellings ("Verily Health" vs "Verily") match only through a custom_targets mapping (`_known_slug` / `_known_target`); a slug known from custom_targets counts as the company check.

R3. **Merge (one profile, both versions kept).**
  - Store `direct_url` and `direct_source` (for example `ashby`). The board URL stays in `url`.
  - **Untouched rows:** description, salary, location and work type come from the company posting where it has them. The board's versions are kept in `board_description`, `board_salary_raw` and `board_posted_date`.
  - **Touched rows** (lifecycle "Kept"): only `direct_url` and `direct_source` are set. Nothing else changes.
  - **Kept rows keep an unverified link** (product decision, 2026-11-28): an existing `direct_url` on a touched row is never cleared. If re-verification fails, the link stays, `direct_checked` is set (retried after `direct_retry_days`) and nothing else changes. Only untouched rows have unverified links discarded.
  - **Posting date:** use the company's date unless it would move the job to another tier (Active to Archive or Cold). In that case keep the board date and log it.

R4. **The company posting is already its own row** (for example scraped from Greenhouse). The two rows are merged following the dedup rules: a touched row wins, and the other's URL goes into `alt_urls`. If both rows are touched, both are kept and linked through `alt_urls`. This runs as a dry run by default, backs up jobs.db first, and prints counts. dedup.py carries over `direct_url`, `direct_source` and `alt_urls`.

R5. **Dashboard (phone and desktop together).** When `direct_url` is set:
  - The main button is "Apply on <Company> careers", and "View on LinkedIn/BuiltIn" is a secondary link.
  - The card says "Company posting ✓ · also on LinkedIn".
  - The details panel shows the company description first, with the board description collapsed below it.
  - This applies everywhere `direct_url||url` is used today: the card, the details panel and the table view.

R6. **Rescoring.** On an untouched row whose description changed, set `score_stale=1`. The old score stays until the scorer replaces it.

R7. **Market analysis** counts a merged job once per source, including the sources in `alt_urls`.

## Ship day

- Run a dry-run report over the 97 To review board rows with no company link, then apply.
- Re-verify the 2 existing links with R2 and set their `direct_source`.

## Measures

- **Coverage:** the share of To review board jobs with a verified `direct_url`. The target is over 60%; realistic only if most of these companies use a known ATS or are added to custom_targets.
- **Precision:** the audit samples 10 matches, and none may be wrong.
- `qa/audit_direct.py` (read-only) fails when any source with 5 or more jobs has 0% coverage.

## QA cases (DA-xx)

- The matcher using fixtures: a BuiltIn Apply link, a gated BuiltIn page, and a LinkedIn guest page.
- A false match on a different team's title is rejected.
- A touched row gets the link only.
- A merge where both rows are touched keeps both.
- The tier-shift guard on the posting date.
- The R4 dry run makes no changes and takes a backup on apply.
- The dashboard buttons and the collapsed board description.

## Settings

`job_search.direct_retry_days` (7) and `job_search.direct_fail_cap` (3).

## Out of scope

- Applying automatically.
- Searching Google or Bing (both CAPTCHA).
