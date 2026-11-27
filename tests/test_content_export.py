"""Tests for content_export.py. Run: python -m pytest tests/ -q  (or python tests/test_content_export.py)"""
import json, sqlite3, sys, tempfile, unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import content_export as ce

TODAY = date(2026, 11, 27)

JOBS = [
    # company, title, location, url, found, status, work_type, role, smin, smax, est, score, desc, notes
    ("Amazon", "Sr TPM, AWS", "Boston, MA", "https://amazon.jobs/x/1?ref=abc&token=SECRET", "2026-11-25", "new", "Hybrid", "TPM", 150000, 210000, 0, 9, "AI and cloud infrastructure. Contact jane.doe@amazon.com", "private note"),
    ("Google", "Staff TPM", "Remote, US", "https://careers.google.com/j/2", "2026-11-24", "applied", "", "TPM", 180000, 260000, 0, 8, "Machine learning platform, security", "applied via referral"),
    ("Nvidia", "PM, GPUs", "Santa Clara, CA", "https://nvidia.wd5.myworkdayjobs.com/3", "2026-11-23", "new", "On-site", "PM", 0, 0, 0, 7, "hardware and data center", None),
    ("Amazon", "Sr TPM, AWS", "Seattle, WA", "https://amazon.jobs/x/4", "2026-11-22", "new", "Hybrid", "TPM", 140000, 190000, 0, 6, "aws", None),  # dup title -> dedup
    ("Old Co", "TPM", "Boston, MA", "https://old.example/5", "2026-10-01", "new", "", "TPM", 1, 999999, 0, 10, "", None),  # outside window
    ("Gone Co", "TPM", "Boston, MA", "https://gone.example/6", "2026-11-26", "expired", "", "TPM", 1, 999999, 0, 10, "", None),  # expired
    ("Est Co", "TPM", "Austin, TX", "https://est.example/7", "2026-11-26", "new", "", "TPM", 100000, 300000, 1, 5, "", None),  # estimated salary
]


def make_db(path):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE jobs (id INTEGER PRIMARY KEY, company TEXT, title TEXT, location TEXT, url TEXT,
        found_date TEXT, status TEXT, work_type TEXT, role_type TEXT, salary_min INT, salary_max INT,
        salary_estimated INT, score INT, description TEXT, notes TEXT, direct_url TEXT, level TEXT)""")
    con.execute("CREATE TABLE recruiters (name TEXT, email TEXT)")
    con.execute("INSERT INTO recruiters VALUES ('Rita Recruiter', 'rita@secretco.com')")
    con.executemany("INSERT INTO jobs (company,title,location,url,found_date,status,work_type,role_type,salary_min,"
                    "salary_max,salary_estimated,score,description,notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", JOBS)
    con.commit(); con.close()


class ContentExportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.db = cls.tmp / "jobs.db"
        make_db(cls.db)
        cls.out = ce.export(cls.db, cls.tmp / "feed", days=7, top=10, png=False, today=TODAY)
        cls.all_text = "\n".join(p.read_text(encoding="utf-8") for p in cls.out.rglob("*") if p.is_file())

    def test_outputs_exist(self):
        for name in ["stats.json", "top_jobs.csv", "post_free_market_pulse.md", "post_paid_top_jobs.md",
                     "charts/salary_bands.svg", "charts/top_skills.svg", "charts/work_type.svg", "charts/top_companies.svg"]:
            self.assertTrue((self.out / name).exists(), name)

    def test_window_and_expired_excluded(self):
        stats = json.loads((self.out / "stats.json").read_text())
        self.assertEqual(stats["total_jobs"], 5)
        self.assertNotIn("Old Co", self.all_text)
        self.assertNotIn("Gone Co", self.all_text)

    def test_salary_ignores_missing_and_estimated(self):
        s = json.loads((self.out / "stats.json").read_text())["salary"]
        self.assertEqual(s["posted_count"], 3)          # 210k, 260k, 190k
        self.assertEqual(s["median_max"], 210000)
        self.assertEqual(s["by_role"]["TPM"]["count"], 3)

    def test_keywords_whole_word(self):
        kw = dict(json.loads((self.out / "stats.json").read_text())["keywords"])
        self.assertEqual(kw.get("ai"), 1)               # "AI" yes; "Santa Clara"/"Contact" no
        self.assertEqual(kw.get("aws"), 2)

    def test_dedup_top_jobs(self):
        rows = (self.out / "top_jobs.csv").read_text().splitlines()[1:]
        self.assertEqual(sum("Sr TPM, AWS" in r for r in rows), 1)
        self.assertTrue(rows[0].startswith("Amazon"))   # highest score first

    def test_privacy_no_secrets(self):
        for bad in ["SECRET", "token=", "ref=abc", "jane.doe@amazon.com", "rita", "Rita Recruiter",
                    "private note", "applied via referral", "applied"]:
            self.assertNotIn(bad, self.all_text, bad)
        self.assertIsNone(ce.EMAIL_RE.search(self.all_text))

    def test_clean_url(self):
        self.assertEqual(ce.clean_url("https://a.com/p?x=1#f"), "https://a.com/p")
        self.assertEqual(ce.clean_url("javascript:alert(1)"), "")
        self.assertEqual(ce.clean_url(None), "")

    def test_thin_sample_warns(self):
        stats = json.loads((self.out / "stats.json").read_text())
        self.assertTrue(any("Only 5 jobs" in w for w in stats["warnings"]))

    def test_placeholders_kept(self):
        self.assertIn("{{AUTHOR_LINE}}", self.all_text)


if __name__ == "__main__":
    unittest.main()
