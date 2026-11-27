# Product review criteria

The [Product Agent](../.claude/agents/product-agent.md) checks every one of these items on each review. Use the next free ID for a new item, and never reuse an old one.

| ID | Criterion | Pass when |
|---|---|---|
| PR-01 | **No loss of user work** | No job the user changed (status, notes, generated documents) can be deleted, hidden or overwritten by an automatic rule. |
| PR-02 | **Irreversible actions are opt-in** | Anything that deletes or rewrites data runs as a dry run by default, takes a backup first, and states its counts before it acts. |
| PR-03 | **Signals are honest** | Scores, counts and badges reflect real data. Nothing is a placeholder shown as a real value, and every count matches the list it labels. |
| PR-04 | **The default view is actionable** | The default list shows things worth a decision today, and the default sort puts the best of those first. |
| PR-05 | **Hidden isn't lost** | Anything hidden by default can still be reached in one click or tap, with its count visible. |
| PR-06 | **Compute goes to what matters** | LLM and scraping time is spent on jobs that can still be acted on. |
| PR-07 | **Existing data on ship day** | The spec says what happens to current rows when it ships (backfills, defaults), and the result is what the user expects. |
| PR-08 | **Desktop and phone parity** | Every UI change works at phone width and ships to both at the same time. |
| PR-09 | **Settings, not constants** | Thresholds the user may want to tune live in `profile.yml` with sensible defaults. |
| PR-10 | **Fits the rest of the system** | Dedup, market analysis, the scorer, health reports and other threads' features still work. Shared files are coordinated. |
| PR-11 | **Testable** | Each rule maps to QA cases in `qa/test_cases.md` that the QA agent can run without network access or real data. |
| PR-12 | **Measurable** | The spec states how the user will see that it worked. |
| PR-13 | **Privacy** | No personal data, secrets or job history is published, logged externally or sent to a third party without the user opting in. |
| PR-14 | **Plain language** | UI text is short and specific, and says what happened and what the user can do. |
