from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.generate_feature_owners import ASSET, OwnerGenerationError, collect_feature_owners, generate_feature_owners


class FeatureOwnerHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "desktop"
        self.root.mkdir()
        self.git("init", "-q")
        for key, value in {
            "user.name": "Maintainer",
            "user.email": "owner@example.invalid",
            "hqyl.ownerPrimaryEmail": "owner@example.invalid",
            "hqyl.ownerPrimaryId": "A1001",
            "hqyl.ownerOtherId": "A2002",
            "commit.gpgsign": "false",
        }.items():
            self.git("config", "--local", key, value)
        (self.root / "frontend/pages").mkdir(parents=True)
        (self.root / "README.md").write_text("fixture", encoding="utf-8")
        self.commit()

    def git(self, *args):
        result = subprocess.run(
            ["git", "-C", str(self.root), *args], capture_output=True,
            encoding="utf-8", errors="replace", check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.stdout.strip()

    def page(self, name, content="<h1>Feature</h1>"):
        (self.root / "frontend/pages" / name).write_text(content, encoding="utf-8")

    def commit(self, email="owner@example.invalid"):
        self.git("add", ".")
        self.git("commit", "-qm", "Fixture change", "--author", f"Feature author <{email}>")

    def test_first_author_survives_later_changes_and_different_committer(self):
        self.page("mine.html")
        self.commit()
        self.page("other.html")
        self.commit("colleague@example.invalid")
        self.page("mine.html", "<h1>Colleague's fix</h1>")
        self.commit("colleague@example.invalid")
        self.page("other.html", "<h1>Maintainer's fix</h1>")
        self.commit()
        self.assertEqual(collect_feature_owners(self.root)["owners"], {
            "mine.html": "A1001", "other.html": "A2002",
        })

    def test_committed_rename_retains_original_author(self):
        self.page("before.html")
        self.commit("colleague@example.invalid")
        self.git("mv", "frontend/pages/before.html", "frontend/pages/after.html")
        self.commit()
        self.assertEqual(collect_feature_owners(self.root)["owners"], {"after.html": "A2002"})

    def test_copied_template_starts_a_new_feature(self):
        self.page("template.html")
        self.commit()
        self.page("copied.html")
        self.commit("colleague@example.invalid")
        self.assertEqual(collect_feature_owners(self.root)["owners"], {
            "template.html": "A1001", "copied.html": "A2002",
        })

    def test_staged_rename_keeps_original_owner_before_commit(self):
        self.page("old.html")
        self.commit("colleague@example.invalid")
        self.git("mv", "frontend/pages/old.html", "frontend/pages/renamed.html")
        self.assertEqual(collect_feature_owners(self.root)["owners"], {"renamed.html": "A2002"})

    def test_new_local_page_uses_current_author_until_first_commit(self):
        self.page("new.html")
        self.assertEqual(collect_feature_owners(self.root)["owners"]["new.html"], "A1001")
        self.commit("colleague@example.invalid")
        self.assertEqual(collect_feature_owners(self.root)["owners"]["new.html"], "A2002")

    def test_email_aliases_are_case_insensitive(self):
        self.git("config", "--local", "--add", "hqyl.ownerPrimaryEmail", "Alias@example.invalid")
        self.page("alias.html")
        self.commit("ALIAS@example.invalid")
        self.assertEqual(collect_feature_owners(self.root)["owners"]["alias.html"], "A1001")

    def test_generated_asset_is_stable_and_contains_no_author_identity(self):
        self.page("mine.html")
        self.page("dashboard.html")
        self.page("settings.html")
        self.commit()
        first = generate_feature_owners(self.root)
        before = (self.root / ASSET).read_bytes()
        self.assertEqual(first["owners"], {"mine.html": "A1001"})
        self.assertNotIn(b"@example.invalid", before)
        self.assertNotIn(b"Feature author", before)
        self.assertEqual(first, generate_feature_owners(self.root))
        self.assertEqual(before, (self.root / ASSET).read_bytes())

    def test_missing_policy_does_not_replace_verified_asset(self):
        self.page("mine.html")
        generate_feature_owners(self.root)
        before = (self.root / ASSET).read_bytes()
        self.git("config", "--local", "--unset", "hqyl.ownerPrimaryEmail")
        with self.assertRaisesRegex(OwnerGenerationError, "Configure local Git"):
            generate_feature_owners(self.root)
        self.assertEqual(before, (self.root / ASSET).read_bytes())

    def test_parent_repository_cannot_supply_feature_authors(self):
        nested = self.root / "nested"
        nested.mkdir()
        with self.assertRaisesRegex(OwnerGenerationError, "standalone desktop"):
            collect_feature_owners(nested)

    def test_shallow_history_is_rejected_instead_of_guessing_first_author(self):
        self.page("mine.html")
        self.commit()
        clone = self.root.parent / "shallow"
        self.git("clone", "--quiet", "--depth=1", self.root.as_uri(), str(clone))
        with self.assertRaisesRegex(OwnerGenerationError, "Full Git history"):
            collect_feature_owners(clone)


if __name__ == "__main__":
    unittest.main()
