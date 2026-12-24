"""Integration checks in a disposable Git repository; never push or publish."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import eligible
from policy import promote
from version import git, plan, prepare, title, verify


class ReleaseTests(unittest.TestCase):
    def test_latest(self):
        self.assertTrue(promote("1.10.0", "1.10.0", ["v1.9.0"]))
        self.assertFalse(promote("1.9.0", "1.10.0", []))
        self.assertFalse(promote("1.9.0", "1.9.0", ["v1.10.0"]))

    def test_lifecycle(self):
        source = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                self.lifecycle(source)
            finally:
                os.chdir(source)

    def lifecycle(self, source):
        root = Path.cwd()
        git("init", "-b", "main")
        git("config", "user.email", "ci@example.org")
        git("config", "user.name", "CI")
        for file in (
            "package.json",
            "pnpm-lock.yaml",
            "CHANGELOG.md",
            ".gitignore",
            ".changeset/config.json",
        ):
            dest = root / file
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes((source / file).read_bytes())

        def commit(msg):
            git("add", "-A")
            git("commit", "-m", msg)
            return git("rev-parse", "HEAD")

        initial = commit("baseline")
        self.assertIsNone(plan(root))
        (root / ".changeset/demo.md").write_text(
            '---\n"futu-service-mcp": patch\n---\n\nExample fix.\n'
        )
        base = commit("ordinary")
        self.assertEqual(eligible.candidates(initial, base), [])
        rec, body = prepare(root)
        self.assertIn("Example fix.", body)
        self.assertIn("## patch", body)
        self.assertEqual(rec["base"], base)
        old = rec["old"].split(".")
        self.assertEqual(rec["version"], ".".join(old[:2] + [str(int(old[2]) + 1)]))
        sha = commit("version")
        self.assertEqual(verify(sha, base), (rec, body))
        (root / "other").write_text("ordinary")
        tip = commit("after merge")
        self.assertEqual(eligible.candidates(initial, tip), [sha])
        pr = dict(
            number=12,
            merged=True,
            merge_commit_sha=sha,
            title=title(rec),
            head=dict(repo=dict(full_name=eligible.REPO), ref=eligible.BRANCH, sha=sha),
            base=dict(repo=dict(full_name=eligible.REPO), ref="main"),
            body=f"<!-- ci-toolkit:version-pr -->\nSource: {base}\n{body}",
        )
        fixture = {
            f"commits/{sha}/pulls?per_page=100": [pr],
            "pulls/12": pr,
            "git/commits/" + sha: dict(
                parents=[dict(sha=base)],
                tree=dict(sha=git("rev-parse", sha + "^{tree}")),
            ),
        }
        event = dict(
            repository=dict(full_name=eligible.REPO, default_branch="main"),
            created=False,
            deleted=False,
            forced=False,
            before=initial,
            after=tip,
        )
        with patch.object(eligible, "api", fixture.__getitem__):
            self.assertEqual(eligible.select(event), [sha])
            self.assertEqual(eligible.select(dict(event, forced=True)), [])
            self.assertEqual(
                eligible.select(dict(event, inputs=dict(pr="12", merge_sha=sha))), [sha]
            )
            with self.assertRaises(ValueError):
                eligible.check(tip, "12")
            pr["body"] = ""
            with self.assertRaises(ValueError):
                eligible.check(sha)
        with self.assertRaises(ValueError):
            verify("HEAD", base)


if __name__ == "__main__":
    unittest.main()
