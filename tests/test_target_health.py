"""Target health cases TH-01..TH-07 from qa/test_cases.md."""
from datetime import date, timedelta

import pytest

import target_health as th

TODAY = date(2026, 11, 27)


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(th, "REPORT_DIR", tmp_path / "digests")
    monkeypatch.setattr(th, "TARGETS_FILE", tmp_path / "custom_targets.json")


def test_TH_01_success_records_ok_and_clears_errors():
    t = {"consecutive_empty": 3, "last_error": "404", "paused_until": "2026-12-01"}
    th.record_attempt(t, 4, today=TODAY)
    assert t["last_ok"] == t["last_attempt"] == TODAY.isoformat()
    assert t["consecutive_empty"] == 0
    assert "last_error" not in t and "paused_until" not in t


def test_TH_02_empty_below_threshold_not_paused():
    t = {}
    for _ in range(th.PAUSE_AFTER - 1):
        th.record_attempt(t, 0, today=TODAY)
    assert t["consecutive_empty"] == th.PAUSE_AFTER - 1
    assert "paused_until" not in t
    assert th.is_paused(t, today=TODAY) is False
    assert t["last_error"] == "0 matching jobs"
    th.record_attempt({}, 0, error="HTTP 404", today=TODAY)  # custom error accepted


def test_TH_03_empty_at_threshold_pauses_for_pause_days():
    t = {}
    for _ in range(th.PAUSE_AFTER):
        th.record_attempt(t, 0, today=TODAY)
    until = TODAY + timedelta(days=th.PAUSE_DAYS)
    assert t["paused_until"] == until.isoformat()
    assert th.is_paused(t, today=TODAY) is True
    assert th.is_paused(t, today=until) is False


def test_TH_04_paused_target_recovers_on_success():
    t = {}
    for _ in range(th.PAUSE_AFTER):
        th.record_attempt(t, 0, today=TODAY)
    assert th.is_paused(t, today=TODAY)
    later = TODAY + timedelta(days=th.PAUSE_DAYS)
    th.record_attempt(t, 2, today=later)
    assert "paused_until" not in t
    assert t["consecutive_empty"] == 0
    assert th.is_paused(t, today=later) is False


def test_TH_05_classify_each_state():
    url = "https://example.invalid/careers"
    paused = {"career_url": url, "consecutive_empty": 5,
              "paused_until": (TODAY + timedelta(days=3)).isoformat()}
    assert th.classify({"name": "x"}, today=TODAY) == "no_url"
    assert th.classify(paused, today=TODAY) == "paused"
    assert th.classify({"career_url": url, "consecutive_empty": 2}, today=TODAY) == "failing"
    assert th.classify({"career_url": url, "last_ok": "2026-11-20"}, today=TODAY) == "healthy"
    assert th.classify({"career_url": url}, today=TODAY) == "never_tried"


def test_TH_06_report_counts_and_markdown_table():
    url = "https://example.invalid/c"
    targets = {
        "a": {"name": "HealthyCo", "career_url": url, "last_ok": "2026-11-26"},
        "b": {"name": "FailCo", "career_url": url, "consecutive_empty": 2,
              "last_error": "HTTP 500 | upstream | bad"},
        "c": {"name": "PausedCo", "career_url": url, "consecutive_empty": 5,
              "last_error": "DNS failure: no host",
              "paused_until": (TODAY + timedelta(days=4)).isoformat()},
        "d": {"name": "NewCo", "career_url": url},
        "e": {"name": "NoUrlCo"},
    }
    report = th.build_report(targets, today=TODAY)
    assert sum(report["counts"].values()) == len(targets)
    assert report["counts"] == {"healthy": 1, "failing": 1, "paused": 1,
                                "never_tried": 1, "no_url": 1}
    md = th.render_markdown(targets, report, today=TODAY)
    assert "PausedCo" in md and "FailCo" in md
    table_rows = [ln for ln in md.splitlines() if ln.startswith("|")]
    assert table_rows
    for ln in table_rows:
        assert ln.count("|") == 6, ln
    fail_row = next(ln for ln in table_rows if "FailCo" in ln)
    assert "HTTP 500 / upstream / bad" in fail_row
    path = th.write_report(targets, today=TODAY)  # goes to patched tmp REPORT_DIR
    assert path.parent == th.REPORT_DIR and path.exists()


@pytest.mark.parametrize("bad", ["not-a-date", "2026-13-45", "11/27/2026"])
def test_TH_07_malformed_paused_until_is_not_paused(bad):
    assert th.is_paused({"paused_until": bad}, today=TODAY) is False
    assert th.classify({"career_url": "https://x.invalid", "paused_until": bad}, today=TODAY) == "never_tried"
