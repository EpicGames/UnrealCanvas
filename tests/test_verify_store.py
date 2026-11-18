"""Tests for tools/verify_store.py: the real store passes, and each kind of
mistake the plugin would silently drop is reported.

    python3 -m unittest discover -s tests -v
"""

import copy
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import verify_store  # noqa: E402


class RepositoryStore(unittest.TestCase):
    def test_this_repository_is_a_valid_store(self):
        report = verify_store.verify(REPO)
        self.assertEqual(report.errors, [])
        self.assertTrue(report.checked, "the store lists no release")


class BrokenStores(unittest.TestCase):
    """Each test copies the real store, breaks one thing and expects one complaint."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="unrealcanvas-store-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        shutil.copy(REPO / "index.json", self.root / "index.json")
        shutil.copytree(REPO / "release", self.root / "release")
        self.index = json.loads((self.root / "index.json").read_text())
        self.entry = self.index["channels"]["release"][0]
        self.manifest_path = self.root / self.entry["manifest"]
        self.manifest = json.loads(self.manifest_path.read_text())

    def errors(self, **kwargs):
        (self.root / "index.json").write_text(json.dumps(self.index))
        self.manifest_path.write_text(json.dumps(self.manifest))
        return verify_store.verify(self.root, **kwargs).errors

    def assert_one_error(self, fragment, **kwargs):
        errors = self.errors(**kwargs)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(fragment, errors[0])

    def test_untouched_copy_passes(self):
        self.assertEqual(self.errors(), [])

    def test_wrong_schema(self):
        self.index["schema"] = 2
        self.assert_one_error("schema")

    def test_download_base_must_be_https(self):
        self.index["download_base"] = "http://github.com/EpicGames/UnrealCanvas/releases/download"
        self.assert_one_error("download_base")

    def test_download_base_takes_no_query(self):
        self.index["download_base"] += "?ref=main"
        self.assert_one_error("download_base")

    def test_download_base_takes_no_trailing_slash(self):
        self.index["download_base"] += "/"
        self.assert_one_error("download_base")

    def test_only_the_release_channel_is_published(self):
        self.index["channels"]["dev"] = [copy.deepcopy(self.entry)]
        self.assert_one_error("release channel only")

    def test_version_must_be_a_release_version(self):
        self.entry["version"] = "v0.24.0-3-g0123456789"
        errors = self.errors()
        self.assertTrue(any("not v<major>.<minor>.<patch>" in error for error in errors), errors)

    def test_path_must_follow_the_version(self):
        self.entry["path"] = "release/v0.23.0/"
        self.assert_one_error("path must be")

    def test_manifest_path_cannot_leave_the_release_folder(self):
        self.entry["manifest"] = "release/v0.24.0/../../index.json"
        self.assert_one_error("manifest must be")

    def test_commit_date_is_required(self):
        del self.entry["commit_date"]
        self.assert_one_error("commit_date")

    def test_unknown_platform(self):
        self.entry["platforms"].append("windows-arm64")
        self.assert_one_error("unknown platform")

    def test_releases_are_listed_newest_first(self):
        older = copy.deepcopy(self.entry)
        older["version"] = "v0.23.0"
        older["path"] = "release/v0.23.0/"
        older["manifest"] = "release/v0.23.0/" + verify_store.MANIFEST_NAME
        older["server_version"] = "0.23.0"
        older["commit_date"] = "2026-10-30T12:00:00-07:00"
        self.index["channels"]["release"].insert(0, older)
        errors = self.errors()
        self.assertTrue(any("newest first" in error for error in errors), errors)

    def test_manifest_version_must_match_the_index(self):
        self.manifest["version"] = "v0.25.0"
        self.manifest["tag"] = "v0.25.0"
        errors = self.errors()
        self.assertTrue(any("the index lists 'v0.24.0'" in error for error in errors), errors)

    def test_zip_name_is_fixed(self):
        self.manifest["platforms"]["linux-x64"]["zip"] = "../other.zip"
        self.assert_one_error("zip must be")

    def test_sha256_shape(self):
        self.manifest["platforms"]["linux-x64"]["sha256"] = "ABC123"
        self.assert_one_error("sha256")

    def test_release_folder_must_be_listed(self):
        (self.root / "release" / "v0.99.0").mkdir()
        self.assert_one_error("not listed in index.json")

    def test_zip_bytes_are_hashed(self):
        assets = self.root / "assets"
        assets.mkdir()
        for platform, asset in self.manifest["platforms"].items():
            payload = f"zip for {platform}".encode()
            (assets / asset["zip"]).write_bytes(payload)
            asset["size"] = len(payload)
            asset["sha256"] = hashlib.sha256(payload).hexdigest()
        self.assertEqual(self.errors(assets_dir=assets), [])

        (assets / self.manifest["platforms"]["linux-x64"]["zip"]).write_bytes(b"zip for linux-x65")
        self.assert_one_error("sha256 is", assets_dir=assets)

    def test_missing_zips(self):
        errors = self.errors(assets_dir=self.root / "nowhere")
        self.assertEqual(len(errors), len(self.manifest["platforms"]), errors)
        for error in errors:
            self.assertIn("cannot be read", error)


if __name__ == "__main__":
    unittest.main()
