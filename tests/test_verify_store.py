"""Tests for tools/verify_store.py: the real store passes, and each kind of
mistake the plugin would silently drop is reported.

    python3 -m unittest discover -s tests -v
"""

import copy
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import verify_store  # noqa: E402


class RepositoryStore(unittest.TestCase):
    def test_this_repository_is_a_valid_store(self):
        report = verify_store.verify(REPO)
        self.assertEqual(report.errors, [])
        self.assertTrue(report.checked, "the store lists no release")


class StoreCopy(unittest.TestCase):
    """A copy of the real store, cut down to its newest release, that a test can change.

    Only the newest release is kept, so the tests hold however many releases the store lists.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="unrealcanvas-store-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.index = json.loads((REPO / "index.json").read_text())
        self.entry = self.index["channels"]["release"][0]
        self.index["channels"]["release"] = [self.entry]
        shutil.copytree(REPO / self.entry["path"], self.root / self.entry["path"])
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


class BrokenStores(StoreCopy):
    """Each test breaks one thing and expects one complaint."""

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
        self.manifest["version"] = "v0.98.0"
        self.manifest["tag"] = "v0.98.0"
        errors = self.errors()
        expected = f"the index lists '{self.entry['version']}'"
        self.assertTrue(any(expected in error for error in errors), errors)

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


class OnlineStore(StoreCopy):
    """--online against a fake GitHub: the URLs an editor uses, and the API behind a token."""

    STORE = "https://raw.githubusercontent.com/EpicGames/UnrealCanvas/main"
    API = "https://api.github.com/repos/EpicGames/UnrealCanvas"

    def setUp(self):
        super().setUp()
        self.payloads = {}
        for platform, asset in self.manifest["platforms"].items():
            payload = f"zip for {platform}".encode()
            self.payloads[asset["zip"]] = payload
            asset["size"] = len(payload)
            asset["sha256"] = hashlib.sha256(payload).hexdigest()
        self.version = self.entry["version"]
        self.private = False
        self.served_indexes = []
        self.requests = []
        patches = (
            mock.patch.object(verify_store, "open_url", self.open_url),
            mock.patch.object(verify_store.time, "sleep", mock.Mock()),
            mock.patch.dict(os.environ, {}, clear=False),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("GITHUB_TOKEN", None)

    def open_url(self, url, token=None, accept=None):
        self.requests.append((url, token))
        index = self.served_indexes.pop(0) if self.served_indexes else self.index
        base = self.index["download_base"]
        if url == f"{self.STORE}/index.json" and not self.private:
            return io.BytesIO(json.dumps(index).encode())
        if url.startswith(f"{base}/{self.version}/") and not self.private:
            return io.BytesIO(self.payloads[url.rsplit("/", 1)[1]])
        if token == "secret" and url == f"{self.API}/contents/index.json?ref=main":
            return io.BytesIO(json.dumps(index).encode())
        if token == "secret" and url == f"{self.API}/releases/tags/{self.version}":
            assets = [{"name": name, "url": f"{self.API}/releases/assets/{name}"} for name in self.payloads]
            return io.BytesIO(json.dumps({"assets": assets}).encode())
        if token == "secret" and url.startswith(f"{self.API}/releases/assets/"):
            return io.BytesIO(self.payloads[url.rsplit("/", 1)[1]])
        raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

    def report(self):
        (self.root / "index.json").write_text(json.dumps(self.index))
        self.manifest_path.write_text(json.dumps(self.manifest))
        return verify_store.verify(self.root, online=True, store_url=self.STORE)

    def test_public_store_is_read_as_an_editor_reads_it(self):
        os.environ["GITHUB_TOKEN"] = "secret"
        report = self.report()
        self.assertEqual(report.errors, [])
        self.assertEqual([token for _, token in self.requests], [None] * 4)
        self.assertFalse([line for line in report.checked if "GitHub API" in line])

    def test_private_store_without_a_token_fails(self):
        self.private = True
        errors = self.report().errors
        self.assertEqual(len(errors), 4, errors)

    def test_private_store_is_read_through_the_api(self):
        self.private = True
        os.environ["GITHUB_TOKEN"] = "secret"
        report = self.report()
        self.assertEqual(report.errors, [])
        self.assertEqual(len([line for line in report.checked if "GitHub API" in line]), 4, report.checked)

    def test_private_release_missing_a_zip(self):
        self.private = True
        os.environ["GITHUB_TOKEN"] = "secret"
        del self.payloads["unrealcanvas-server-linux-x64.zip"]
        errors = self.report().errors
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("unrealcanvas-server-linux-x64.zip", errors[0])
        self.assertIn("cannot be downloaded", errors[0])

    def test_published_zip_bytes_are_hashed(self):
        self.payloads["unrealcanvas-server-linux-x64.zip"] = b"zip for linux-x65"
        errors = self.report().errors
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("sha256 is", errors[0])

    def test_stale_served_index_is_retried(self):
        stale = copy.deepcopy(self.index)
        stale["channels"]["release"] = []
        self.served_indexes = [stale]
        self.assertEqual(self.report().errors, [])
        verify_store.time.sleep.assert_called_once()

    def test_wrong_served_index_fails(self):
        stale = copy.deepcopy(self.index)
        stale["channels"]["release"] = []
        self.served_indexes = [stale] * (verify_store.INDEX_RETRIES + 1)
        errors = self.report().errors
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("differs from index.json", errors[0])


if __name__ == "__main__":
    unittest.main()
