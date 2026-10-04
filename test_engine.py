import unittest

from engine import reconcile, reconcile_parents


def n(title="a", notes="", done=False, due=None):
    return {"title": title, "notes": notes, "done": done, "due": due}


def pair(uid="u1", synced=None):
    return {"uid": uid, "synced": synced or n()}


class T(unittest.TestCase):
    def test_in_sync_is_noop(self):
        self.assertEqual(reconcile({"g1": n()}, {"u1": n()}, {"g1": pair()}), [])

    def test_one_side_changed(self):
        a = reconcile({"g1": n("new")}, {"u1": n()}, {"g1": pair()})
        self.assertEqual(a, [("update_c", "g1", "u1", n("new"))])
        a = reconcile({"g1": n()}, {"u1": n(done=True)}, {"g1": pair()})
        self.assertEqual(a, [("update_g", "g1", "u1", n(done=True))])

    def test_disjoint_changes_merge(self):
        a = reconcile({"g1": n("new")}, {"u1": n(due="2026-10-10")}, {"g1": pair()})
        m = n("new", due="2026-10-10")
        self.assertIn(("update_c", "g1", "u1", m), a)
        self.assertIn(("update_g", "g1", "u1", m), a)

    def test_conflict_google_wins(self):
        a = reconcile({"g1": n("G")}, {"u1": n("C")}, {"g1": pair()})
        self.assertEqual(a, [("update_c", "g1", "u1", n("G"))])

    def test_delete_propagates(self):
        self.assertEqual(reconcile({}, {"u1": n()}, {"g1": pair()}), [("delete_c", "g1", "u1")])
        self.assertEqual(reconcile({"g1": n()}, {}, {"g1": pair()}), [("delete_g", "g1", "u1")])
        self.assertEqual(reconcile({}, {}, {"g1": pair()}), [("forget", "g1")])

    def test_edit_beats_delete(self):
        a = reconcile({}, {"u1": n("edited")}, {"g1": pair()})
        self.assertEqual(a, [("create_g", "u1", n("edited"))])
        a = reconcile({"g1": n("edited")}, {}, {"g1": pair()})
        self.assertEqual(a, [("create_c", "g1", n("edited"))])

    def test_new_items_created_completed_skipped(self):
        a = reconcile({"g1": n("x"), "g2": n("old", done=True)}, {"u9": n("y")}, {})
        self.assertIn(("create_c", "g1", n("x")), a)
        self.assertIn(("create_g", "u9", n("y")), a)
        self.assertEqual(len(a), 2)

    def test_first_run_pairs_identical(self):
        a = reconcile({"g1": n("x")}, {"u1": n("x")}, {})
        self.assertEqual(a, [("rebase", "g1", "u1", n("x"))])


class Parents(unittest.TestCase):
    P = {"g1": {"uid": "u1", "synced": n()}, "g2": {"uid": "u2", "synced": n()}}

    def test_noop(self):
        self.assertEqual(reconcile_parents({"g2": "g1"}, {"g2": "g1"}, {**self.P, "g2": {**self.P["g2"], "parent": "g1"}}), [])

    def test_google_parent_goes_to_caldav(self):
        self.assertEqual(reconcile_parents({"g2": "g1"}, {}, self.P),
                         [("parent_c", "g2", "g1")])

    def test_caldav_parent_goes_to_google(self):
        self.assertEqual(reconcile_parents({}, {"g2": "g1"}, self.P), [("parent_g", "g2", "g1")])

    def test_unparent_propagates(self):
        P = {**self.P, "g2": {**self.P["g2"], "parent": "g1"}}
        self.assertEqual(reconcile_parents({"g2": "g1"}, {}, P), [("parent_g", "g2", None)])

    def test_unpaired_parent_ignored(self):
        self.assertEqual(reconcile_parents({"g2": "gX"}, {}, self.P), [])


if __name__ == "__main__":
    unittest.main()
