"""Pure reconcile logic: no I/O, so it can be unit-tested.

A normalized task is a dict: {"title": str, "notes": str, "done": bool, "due": "YYYY-MM-DD" | None}.
Due is date-only because the Google Tasks API discards time-of-day.

Inputs:
  g      {google_id: norm}   live Google tasks (deleted ones omitted)
  c      {caldav_uid: norm}  live CalDAV todos
  pairs  {google_id: {"uid": str, "synced": norm}}  state from the last run

Output: a list of action tuples (see below). The executor applies them and
records the new pairing / "synced" baseline for each one.

  ("create_c", gid, norm)               new CalDAV todo for Google task gid (replaces any stale pair)
  ("create_g", uid, norm)               new Google task for CalDAV uid (replaces any stale pair)
  ("update_c", gid, uid, norm)
  ("update_g", gid, uid, norm)
  ("delete_c", gid, uid)
  ("delete_g", gid, uid)
  ("rebase",   gid, uid, norm)          both sides already equal; just refresh baseline
  ("forget",   gid)                     gone on both sides
"""

FIELDS = ("title", "notes", "done", "due")


def merge(base, g, c):
    """Field-wise three-way merge; on a true conflict Google wins."""
    out = {}
    for f in FIELDS:
        if g[f] == c[f]:
            out[f] = g[f]
        elif g[f] == base[f]:
            out[f] = c[f]
        else:
            out[f] = g[f]
    return out


def reconcile(g, c, pairs):
    actions = []
    paired_uids = {p["uid"] for p in pairs.values()}

    for gid, p in pairs.items():
        uid, base = p["uid"], p["synced"]
        gn, cn = g.get(gid), c.get(uid)
        if gn is None and cn is None:
            actions.append(("forget", gid))
        elif gn is None:
            # Deleted on Google. Propagate unless CalDAV edited it since.
            if cn == base:
                actions.append(("delete_c", gid, uid))
            else:
                actions.append(("create_g", uid, cn))
        elif cn is None:
            if gn == base:
                actions.append(("delete_g", gid, uid))
            else:
                actions.append(("create_c", gid, gn))
        else:
            merged = merge(base, gn, cn)
            if merged != gn:
                actions.append(("update_g", gid, uid, merged))
            if merged != cn:
                actions.append(("update_c", gid, uid, merged))
            if merged == gn and merged == cn and merged != base:
                actions.append(("rebase", gid, uid, merged))

    new_g = {k: v for k, v in g.items() if k not in pairs}
    new_c = {k: v for k, v in c.items() if k not in paired_uids}

    # First-run convenience: pair identical tasks instead of duplicating them.
    for gid, gn in list(new_g.items()):
        for uid, cn in list(new_c.items()):
            if gn == cn:
                actions.append(("rebase", gid, uid, gn))
                del new_g[gid], new_c[uid]
                break

    # Don't import the (possibly huge) completed history as new items.
    for gid, gn in new_g.items():
        if not gn["done"]:
            actions.append(("create_c", gid, gn))
    for uid, cn in new_c.items():
        if not cn["done"]:
            actions.append(("create_g", uid, cn))
    return actions


def reconcile_parents(g_par, c_par, pairs):
    """Parent links, run after the main actions have been applied (so every pair exists).

    g_par / c_par: {google_id: parent_google_id | None} as seen on each side
    (CalDAV parent UIDs already translated to Google ids). pairs[gid]["parent"]
    is the last synced parent. Unpaired parents count as None.

      ("parent_g", gid, parent_gid)   set on Google (None = top level)
      ("parent_c", gid, parent_gid)   set on CalDAV
      ("parent_base", gid, parent_gid)  both already agree; refresh baseline
    """
    def clean(p):
        return p if p in pairs else None

    actions = []
    for gid, pair in pairs.items():
        base = clean(pair.get("parent"))
        gp, cp = clean(g_par.get(gid)), clean(c_par.get(gid))
        merged = gp if gp == cp else cp if gp == base else gp
        if merged == gid:
            merged = None
        if merged != gp:
            actions.append(("parent_g", gid, merged))
        if merged != cp:
            actions.append(("parent_c", gid, merged))
        if merged == gp == cp and merged != pair.get("parent"):
            actions.append(("parent_base", gid, merged))
    return actions
