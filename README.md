# tasks-sync: Google Tasks <-> CalDAV (Radicale)

Setup
0. `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
1. Google Cloud console: create a project, enable the **Tasks API**, create an OAuth client of type **Desktop app**, save it as `credentials.json` here.
2. OAuth consent screen: set publishing status to **In production** (unverified is fine for personal use). In "Testing" the refresh token expires after ~7 days and cron will break.
3. `cp config.example.toml config.toml` and fill in the Radicale URL and credentials.
4. `.venv/bin/python sync.py --auth-manual` (works over SSH: open the printed URL on any device, approve, then paste back the `http://localhost:1/?code=...` URL from the address bar; the page failing to load is expected). On a machine with a browser, `--auth` is simpler.
5. `.venv/bin/python sync.py --dry-run -v`, then run for real.
6. Schedule: `*/5 * * * * cd /home/dan/tasks-sync && .venv/bin/python sync.py >> sync.log 2>&1`

Notes
- Synced fields: title, notes, completed, due **date**. Google's API drops due times, so iOS times are preserved locally but Gemini reminder times don't reach iOS.
- Conflicts are merged per field; if the same field changed on both sides, Google wins.
- Subtasks are synced (Google `parent` <-> CalDAV `RELATED-TO;RELTYPE=PARENT`), but not their ordering. Google allows only one nesting level; deeper iOS nesting is logged as a warning and left alone on the Google side.
- Recurrence, priority and alarms are not synced (the Google API doesn't expose them).
- Completed tasks that were never synced aren't imported. Mass deletions (> half of pairs) abort unless `--force`.
- Tests: `.venv/bin/python -m unittest test_engine`
