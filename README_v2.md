# TPM Job Tracker — Setup & Usage

## Quick start (Windows PowerShell)

### 1. Install Python dependencies
```powershell
pip install requests beautifulsoup4 schedule playwright
playwright install chromium
```

### 2. Run the scraper (fetches jobs immediately, then daily at 8am)
```powershell
python scraper.py
```

### 3. Run the dashboard (in a second terminal)
```powershell
python tracker.py
```

### 4. Open your browser
```
http://localhost:5050
```

---

## Running both at once (background + foreground)
```powershell
Start-Process python -ArgumentList "scraper.py" -WindowStyle Minimized
python tracker.py
```

## Auto-start scraper on Windows boot (Task Scheduler)
```powershell
$action = New-ScheduledTaskAction -Execute "python" -Argument "C:\path\to\scraper.py"
$trigger = New-ScheduledTaskTrigger -Daily -At 8am
Register-ScheduledTask -Action $action -Trigger $trigger -TaskName "TPM Job Scraper" -RunLevel Highest
```

---

## Companies targeted
| Company   | Method         | URL |
|-----------|----------------|-----|
| Google    | JSON API       | careers.google.com |
| Amazon    | JSON API       | amazon.jobs |
| Microsoft | JSON API       | careers.microsoft.com |
| Meta      | Playwright/GraphQL | metacareers.com |
| Apple     | JSON API       | jobs.apple.com |
| NetApp    | Workday API    | netapp.wd1.myworkdayjobs.com |
| YC Jobs   | Algolia API    | ycombinator.com/jobs |

## Job titles searched
- Technical Program Manager
- Technical Project Manager
- TPM
- Senior TPM / Sr. Technical Program Manager

---

## Files
- `scraper.py` — scrapes all company career pages, stores in jobs.db
- `tracker.py` — web dashboard + REST API at localhost:5050
- `jobs.db`    — SQLite database (auto-created on first run)

## Troubleshooting
- **Meta scraper slow?** Normal — it launches a headless browser. Give it ~15s.
- **No results from a company?** Their API may have changed. Open an issue or re-prompt Claude to update that scraper function.
- **Port 5050 in use?** Change `PORT = 5050` in tracker.py to any free port.
