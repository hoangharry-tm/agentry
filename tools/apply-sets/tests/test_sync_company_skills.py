import sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sync_company_skills as s


def w(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


class Drift(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        self.repo, self.co, self.bk = self.t / "repo", self.t / "company", self.t / "bk"
        w(self.repo, "a/SKILL.md", "a1"); w(self.repo, "b/SKILL.md", "b1")

    def run_(self, **kw):
        return s.sync("p", self.repo, self.co, backup_dir=self.bk, **kw)

    def test_first_deploy_overwrites_and_backs_up(self):
        w(self.co, "a/SKILL.md", "agent edit")
        r = self.run_()
        self.assertTrue(r["first"]); self.assertTrue(r["backup"]); self.assertEqual(r["drift"], [])
        self.assertEqual((self.co / "a/SKILL.md").read_text(), "a1")
        self.assertTrue((self.co / s.MANIFEST).exists())

    def test_no_change_is_noop(self):
        self.run_(); r = self.run_()
        self.assertEqual((r["drift"], r["synced"], r["first"]), ([], [], False))

    def test_repo_update_propagates(self):
        self.run_(); w(self.repo, "a/SKILL.md", "a2")
        r = self.run_()
        self.assertEqual(r["synced"], ["a"]); self.assertEqual((self.co / "a/SKILL.md").read_text(), "a2")

    def test_agent_edit_is_drift_and_kept(self):
        self.run_(); w(self.co, "a/SKILL.md", "agent"); w(self.co, "a/references/x.md", "new")
        w(self.repo, "b/SKILL.md", "b2")
        r = self.run_()
        self.assertEqual(sorted(k for _, k in r["drift"]), ["a/SKILL.md", "a/references/x.md"])
        self.assertEqual((self.co / "a/SKILL.md").read_text(), "agent")
        self.assertEqual((self.co / "b/SKILL.md").read_text(), "b2")   # other skills still sync
        self.assertTrue(self.run_()["drift"])                           # drift persists until resolved

    def test_force_overwrites_with_backup(self):
        self.run_(); w(self.co, "a/SKILL.md", "agent")
        r = self.run_(force=True)
        self.assertEqual(r["drift"], []); self.assertTrue(r["backup"])
        self.assertEqual((self.co / "a/SKILL.md").read_text(), "a1")

    def test_merged_agent_change_is_not_drift(self):
        self.run_(); w(self.co, "a/SKILL.md", "agent")
        w(self.repo, "a/SKILL.md", "agent")           # PR merged: repo now equals server
        r = self.run_()
        self.assertEqual(r["drift"], []); self.assertEqual(r["synced"], [])
        self.assertEqual(self.run_()["drift"], [])

    def test_repo_removed_skill_deleted_only_if_untouched(self):
        self.run_(); (self.repo / "b/SKILL.md").unlink(); (self.repo / "b").rmdir()
        r = self.run_(); self.assertEqual(r["synced"], ["b"]); self.assertFalse((self.co / "b").exists())

    def test_agent_created_skill_inside_company_is_drift(self):
        self.run_(); w(self.co, "newskill/SKILL.md", "x")
        self.assertEqual(self.run_()["drift"], [("newskill", "newskill/SKILL.md")])
        self.assertTrue((self.co / "newskill").exists())


if __name__ == "__main__":
    unittest.main()
