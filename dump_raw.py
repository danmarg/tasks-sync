#!/usr/bin/env python3
"""Print the raw API JSON of every task (incl. hidden/completed) to see which fields the API exposes."""
import json

from sync import google_service

svc = google_service()
for tl in svc.tasklists().list(maxResults=100).execute()["items"]:
    print(f"== {tl['title']}")
    r = svc.tasks().list(tasklist=tl["id"], maxResults=100, showCompleted=True, showHidden=True,
                         showDeleted=False).execute()
    for t in r.get("items", []):
        print(json.dumps(t, indent=1))
