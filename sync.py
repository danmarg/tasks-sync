#!/usr/bin/env python3
"""Two-way sync between Google Tasks and a CalDAV (Radicale) VTODO collection."""
import argparse
import fcntl
import json
import logging
import os
import sys
import tomllib
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import caldav
import icalendar
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from engine import reconcile, reconcile_parents

HERE = Path(__file__).resolve().parent
SCOPES = ["https://www.googleapis.com/auth/tasks"]
log = logging.getLogger("tasks-sync")


# ---------- Google ----------

def _manual_flow():
    """Headless auth: print a URL, the user opens it on any device and pastes back the
    (failed-to-load) http://localhost/?code=... URL it redirects to."""
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")  # redirect is plain-http localhost
    flow = InstalledAppFlow.from_client_secrets_file(str(HERE / "credentials.json"), SCOPES,
                                                     redirect_uri="http://localhost:1/")
    url, _ = flow.authorization_url(access_type="offline", prompt="consent")
    print("Open this URL in a browser on any device and approve access:\n\n" + url + "\n")
    print("Your browser will then fail to load http://localhost:1/?code=... -- that's expected.")
    flow.fetch_token(authorization_response=input("Paste the full URL from the address bar: ").strip())
    return flow.credentials


def google_service(interactive=False, manual=False):
    token_path = HERE / "token.json"
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    elif not creds or not creds.valid:
        if not interactive:
            sys.exit("No valid Google token; run `sync.py --auth` interactively first.")
        if manual:
            creds = _manual_flow()
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(HERE / "credentials.json"), SCOPES)
            creds = flow.run_local_server(port=0)
    token_path.write_text(creds.to_json())
    os.chmod(token_path, 0o600)
    return build("tasks", "v1", credentials=creds, cache_discovery=False)


def g_norm(t):
    return {
        "title": (t.get("title") or "").strip(),
        "notes": (t.get("notes") or "").strip(),
        "done": t.get("status") == "completed",
        "due": (t.get("due") or "")[:10] or None,  # API only keeps the date
    }


def g_body(n):
    body = {"title": n["title"], "notes": n["notes"] or None,
            "status": "completed" if n["done"] else "needsAction",
            "due": f"{n['due']}T00:00:00.000Z" if n["due"] else None}
    if not n["done"]:
        body["completed"] = None
    return body


def g_fetch(svc, list_id):
    out, parents, token = {}, {}, None
    while True:
        r = svc.tasks().list(tasklist=list_id, maxResults=100, pageToken=token, showCompleted=True,
                             showHidden=True, showDeleted=True).execute()
        for t in r.get("items", []):
            if not t.get("deleted"):
                out[t["id"]] = g_norm(t)
                parents[t["id"]] = t.get("parent")
        token = r.get("nextPageToken")
        if not token:
            return out, parents


# ---------- CalDAV ----------

def _as_date(v):
    v = getattr(v, "dt", v)
    return v.date() if isinstance(v, datetime) else v


def c_norm(comp):
    due = comp.get("DUE")
    return {
        "title": str(comp.get("SUMMARY", "")).strip(),
        "notes": str(comp.get("DESCRIPTION", "")).strip(),
        "done": str(comp.get("STATUS", "")).upper() == "COMPLETED",
        "due": _as_date(due).isoformat() if due else None,
    }


def c_apply(comp, n):
    """Edit a VTODO in place so unrelated (e.g. X-APPLE-*) properties survive."""
    def setp(name, value):
        comp.pop(name, None)
        if value is not None:
            comp.add(name, value)

    setp("SUMMARY", n["title"])
    setp("DESCRIPTION", n["notes"] or None)
    if n["done"]:
        setp("STATUS", "COMPLETED")
        setp("PERCENT-COMPLETE", 100)
        if "COMPLETED" not in comp:
            comp.add("COMPLETED", datetime.now(timezone.utc))
    else:
        setp("STATUS", "NEEDS-ACTION")
        setp("PERCENT-COMPLETE", None)
        setp("COMPLETED", None)
    # Leave DUE alone if the date matches: it may carry a time-of-day Google can't store.
    cur = _as_date(comp["DUE"]).isoformat() if "DUE" in comp else None
    if cur != n["due"]:
        setp("DUE", date.fromisoformat(n["due"]) if n["due"] else None)
    setp("LAST-MODIFIED", datetime.now(timezone.utc))


def c_parent_uid(comp):
    rel = comp.get("RELATED-TO")
    for r in (rel if isinstance(rel, list) else [rel] if rel is not None else []):
        if getattr(r, "params", {}).get("RELTYPE", "PARENT").upper() == "PARENT":
            return str(r)
    return None


def c_set_parent(comp, parent_uid):
    rel = comp.pop("RELATED-TO", None)
    keep = [r for r in (rel if isinstance(rel, list) else [rel] if rel is not None else [])
            if getattr(r, "params", {}).get("RELTYPE", "PARENT").upper() != "PARENT"]
    for r in keep:
        comp.add("RELATED-TO", str(r), parameters={"RELTYPE": r.params["RELTYPE"]})
    if parent_uid:
        comp.add("RELATED-TO", parent_uid, parameters={"RELTYPE": "PARENT"})
    comp.pop("LAST-MODIFIED", None)
    comp.add("LAST-MODIFIED", datetime.now(timezone.utc))


def c_new_ical(n):
    cal = icalendar.Calendar()
    cal.add("PRODID", "-//tasks-sync//EN")
    cal.add("VERSION", "2.0")
    todo = icalendar.Todo()
    todo.add("UID", str(uuid.uuid4()))
    todo.add("DTSTAMP", datetime.now(timezone.utc))
    todo.add("CREATED", datetime.now(timezone.utc))
    c_apply(todo, n)
    cal.add_component(todo)
    return cal.to_ical().decode()


def c_fetch(cal):
    out, objs, parents = {}, {}, {}
    for obj in cal.todos(include_completed=True):
        parsed = icalendar.Calendar.from_ical(obj.data)
        for comp in parsed.walk("VTODO"):
            uid = str(comp["UID"])
            out[uid], objs[uid], parents[uid] = c_norm(comp), obj, c_parent_uid(comp)
            break
    return out, objs, parents


def c_get_calendar(principal, name, create=True):
    for cal in principal.calendars():
        if cal.get_display_name() == name:
            return cal
    if not create:
        return None
    log.info("creating CalDAV todo list %r", name)
    return principal.make_calendar(name=name, supported_calendar_component_set=["VTODO"])


# ---------- orchestration ----------

def sync_list(svc, cal, glist_id, pairs, dry, force):
    g, g_par = g_fetch(svc, glist_id)
    c, objs, c_par = c_fetch(cal) if cal else ({}, {}, {})
    actions = reconcile(g, c, pairs)

    deletes = sum(a[0].startswith("delete") for a in actions)
    if deletes > max(5, len(pairs) // 2) and not force:
        raise RuntimeError(f"refusing {deletes} deletions out of {len(pairs)} pairs (use --force)")

    for a in actions:
        kind = a[0]
        log.info("%s%s %s", "[dry] " if dry else "", kind, a[1:] if kind != "forget" else a[1])
        if dry:
            continue
        if kind == "forget":
            pairs.pop(a[1])
        elif kind == "create_c":
            ical = c_new_ical(a[2])
            uid = str(icalendar.Calendar.from_ical(ical).walk("VTODO")[0]["UID"])
            objs[uid] = cal.save_todo(ical)
            pairs[a[1]] = {"uid": uid, "synced": a[2]}
        elif kind == "create_g":
            r = svc.tasks().insert(tasklist=glist_id, body=g_body(a[2])).execute()
            for gid, p in list(pairs.items()):
                if p["uid"] == a[1]:
                    del pairs[gid]
            if a[2]["done"]:  # insert ignores completion for some clients; make it explicit
                svc.tasks().patch(tasklist=glist_id, task=r["id"], body=g_body(a[2])).execute()
            pairs[r["id"]] = {"uid": a[1], "synced": a[2]}
        elif kind == "update_g":
            svc.tasks().patch(tasklist=glist_id, task=a[1], body=g_body(a[3])).execute()
            pairs[a[1]]["synced"] = a[3]
        elif kind == "update_c":
            obj = objs[a[2]]
            parsed = icalendar.Calendar.from_ical(obj.data)
            c_apply(parsed.walk("VTODO")[0], a[3])
            obj.data = parsed.to_ical().decode()
            obj.save()
            pairs[a[1]]["synced"] = a[3]
        elif kind == "delete_c":
            objs[a[2]].delete()
            pairs.pop(a[1])
        elif kind == "delete_g":
            svc.tasks().delete(tasklist=glist_id, task=a[1]).execute()
            pairs.pop(a[1])
        elif kind == "rebase":
            pairs[a[1]] = {"uid": a[2], "synced": a[3], "parent": pairs.get(a[1], {}).get("parent")}
    return len(actions) + sync_parents(svc, glist_id, g_par, c_par, objs, pairs, dry)


def sync_parents(svc, glist_id, g_par, c_par, objs, pairs, dry):
    uid_to_gid = {p["uid"]: gid for gid, p in pairs.items()}
    c_par_g = {uid_to_gid[u]: uid_to_gid.get(pu) for u, pu in c_par.items() if u in uid_to_gid}
    # tasks created on the CalDAV side this run exist on Google with no parent yet
    actions = reconcile_parents(g_par, c_par_g, pairs)
    for a in actions:
        kind, gid, parent = a
        if kind != "parent_base":
            log.info("%s%s %s -> %s", "[dry] " if dry else "", kind, gid, parent)
        if dry:
            continue
        try:
            if kind == "parent_g":
                # Google allows one nesting level only; failures surface as HttpError.
                kw = {"parent": parent} if parent else {}
                svc.tasks().move(tasklist=glist_id, task=gid, **kw).execute()
            elif kind == "parent_c":
                obj = objs[pairs[gid]["uid"]]
                parsed = icalendar.Calendar.from_ical(obj.data)
                c_set_parent(parsed.walk("VTODO")[0], pairs[parent]["uid"] if parent else None)
                obj.data = parsed.to_ical().decode()
                obj.save()
            pairs[gid]["parent"] = parent
        except Exception as e:
            log.warning("could not apply %s for %s: %s", kind, gid, e)
    return sum(a[0] != "parent_base" for a in actions)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--auth", action="store_true", help="run interactive Google OAuth and exit")
    ap.add_argument("--auth-manual", action="store_true",
                    help="headless auth: print a URL, paste the redirect URL back")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="allow mass deletions")
    ap.add_argument("--config", default=str(HERE / "config.toml"))
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    if args.auth or args.auth_manual:
        google_service(interactive=True, manual=args.auth_manual)
        print("Authorized; token.json written.")
        return

    lock = open(HERE / ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("another sync is already running")

    cfg = tomllib.loads(Path(args.config).read_text())
    state_path = HERE / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}

    svc = google_service()
    client = caldav.DAVClient(url=cfg["caldav"]["url"], username=cfg["caldav"]["username"],
                              password=cfg["caldav"]["password"])
    principal = client.principal()
    glists = {gl["title"]: gl["id"] for gl in svc.tasklists().list(maxResults=100).execute()["items"]}

    mappings = cfg.get("lists") or [{"google": t, "caldav": t} for t in glists]
    rc = 0
    for m in mappings:
        gid = glists.get(m["google"])
        if not gid:
            log.error("Google list %r not found", m["google"])
            rc = 1
            continue
        pairs = state.setdefault(gid, {})
        try:
            cal = c_get_calendar(principal, m["caldav"], create=not args.dry_run)
            n = sync_list(svc, cal, gid, pairs, args.dry_run, args.force)
            log.info("%s: %d change(s)", m["google"], n)
        except Exception:
            log.exception("sync of %r failed; state for it left as before", m["google"])
            rc = 1
        finally:
            if not args.dry_run:
                tmp = state_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(state, indent=1))
                os.replace(tmp, state_path)
    sys.exit(rc)


if __name__ == "__main__":
    main()
