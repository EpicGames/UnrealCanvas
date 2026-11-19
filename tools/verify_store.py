#!/usr/bin/env python3
"""Check that this repository is a release store the Unreal Canvas plugin accepts.

The plugin reads three things: index.json, one manifest per release, and the
release's zips. It drops any entry that breaks the rules below, silently, so a
mistake here shows up as a release that never appears in the editor. This
script applies the same rules and says what is wrong.

    python3 tools/verify_store.py                       # the files in this checkout
    python3 tools/verify_store.py --assets-dir DIR      # also hash zips in DIR
    python3 tools/verify_store.py --online              # also download and hash the published zips

--online fetches what an editor fetches, anonymously. While the repository is
private those URLs answer 404; with GITHUB_TOKEN set, the same files are then
read through the GitHub API, and the report says so.

Standard library only. Exit status 0 when everything checked is valid, 1 otherwise.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

INDEX_SCHEMA = 1
MANIFEST_SCHEMA = 1
MANIFEST_NAME = "merlin-release.json"
SERVER_NAME = "unrealcanvas-server"
PLATFORMS = ("windows-x64", "macos-arm64", "linux-x64")
DEFAULT_STORE_URL = "https://raw.githubusercontent.com/EpicGames/UnrealCanvas/main"

# The plugin builds every URL from parts that match these, and refuses the rest.
PLAIN_HTTPS_URL = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._~/-]+")
RELEASE_VERSION = re.compile(r"v([0-9]+\.[0-9]+\.[0-9]+)")
SHA256 = re.compile(r"[0-9a-f]{64}")

# This store publishes releases only. The plugin knows these channels too, and
# would list their entries, so they must stay empty here.
OTHER_CHANNELS = ("dev", "preview", "pr", "branch")

# Where a GitHub-hosted store keeps the index and the zips. Only these shapes can be
# read through the API when the anonymous URL is refused.
GITHUB_RAW_URL = re.compile(r"https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)")
GITHUB_DOWNLOAD_BASE = re.compile(r"https://github\.com/([^/]+)/([^/]+)/releases/download")
GITHUB_API = "https://api.github.com"
PRIVATE_NOTE = "read through the GitHub API with a token; the URL an editor uses is refused, as for a private repository"

# raw.githubusercontent.com serves a file for a few minutes after it changes.
INDEX_RETRIES = 6
INDEX_RETRY_SECONDS = 60

_CHUNK = 1 << 20


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.checked: list[str] = []

    def error(self, where: str, message: str) -> None:
        self.errors.append(f"{where}: {message}")

    def ok(self, message: str) -> None:
        self.checked.append(message)


def load_json(path: Path, report: Report):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        report.error(str(path), "file not found")
    except (OSError, ValueError) as exc:
        report.error(str(path), f"not readable as JSON ({exc})")
    return None


def parse_date(text) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def check_index(index, report: Report) -> list[dict]:
    """Validate index.json. Returns the release entries that passed."""
    where = "index.json"
    if not isinstance(index, dict):
        report.error(where, "top level is not an object")
        return []
    if index.get("schema") != INDEX_SCHEMA:
        report.error(where, f"schema is {index.get('schema')!r}; the plugin reads schema {INDEX_SCHEMA}")
        return []

    base = index.get("download_base")
    if not isinstance(base, str) or not PLAIN_HTTPS_URL.fullmatch(base) or base.endswith("/"):
        report.error(where, "download_base must be a plain https:// URL with no trailing slash, query or fragment")

    channels = index.get("channels")
    if not isinstance(channels, dict):
        report.error(where, "channels is missing or not an object")
        return []
    for name in OTHER_CHANNELS:
        if channels.get(name):
            report.error(where, f"channel '{name}' has entries; this store publishes the release channel only")

    releases = channels.get("release")
    if not isinstance(releases, list):
        report.error(where, "channels.release is missing or not a list")
        return []

    valid: list[dict] = []
    seen: set[str] = set()
    previous_date: datetime | None = None
    for position, entry in enumerate(releases):
        label = f"index.json release[{position}]"
        if not isinstance(entry, dict):
            report.error(label, "entry is not an object")
            continue
        version = entry.get("version")
        match = RELEASE_VERSION.fullmatch(version) if isinstance(version, str) else None
        if not match:
            report.error(label, f"version {version!r} is not v<major>.<minor>.<patch>")
            continue
        label = f"index.json {version}"
        before = len(report.errors)

        if version in seen:
            report.error(label, "listed more than once")
        seen.add(version)

        expected_path = f"release/{version}/"
        if entry.get("path") != expected_path:
            report.error(label, f"path must be {expected_path!r}, found {entry.get('path')!r}")
        if entry.get("manifest") != expected_path + MANIFEST_NAME:
            report.error(label, f"manifest must be {expected_path + MANIFEST_NAME!r}, found {entry.get('manifest')!r}")
        if entry.get("build_channel") != "stable":
            report.error(label, "build_channel must be 'stable'")
        if entry.get("server_version") != match.group(1):
            report.error(label, f"server_version must be {match.group(1)!r}, found {entry.get('server_version')!r}")

        platforms = entry.get("platforms")
        if not isinstance(platforms, list) or not platforms:
            report.error(label, "platforms is missing or empty")
        else:
            for platform in platforms:
                if platform not in PLATFORMS:
                    report.error(label, f"unknown platform {platform!r}")
            if len(set(platforms)) != len(platforms):
                report.error(label, "platforms has duplicates")

        # Latest is picked by commit_date, so an entry without one can never be offered.
        commit_date = parse_date(entry.get("commit_date"))
        if commit_date is None or commit_date.tzinfo is None:
            report.error(label, "commit_date must be an ISO 8601 date with a time zone")
        else:
            if previous_date is not None and commit_date > previous_date:
                report.error(label, "releases must be listed newest first by commit_date")
            previous_date = commit_date
        if "released_at" in entry and parse_date(entry["released_at"]) is None:
            report.error(label, "released_at is not an ISO 8601 date")

        if len(report.errors) == before:
            valid.append(entry)
    return valid


def check_manifest(entry: dict, manifest, report: Report) -> dict[str, dict]:
    """Validate one release's manifest against its index entry. Returns platform -> asset."""
    version = entry["version"]
    where = f"{entry['manifest']}"
    if not isinstance(manifest, dict):
        report.error(where, "top level is not an object")
        return {}
    if manifest.get("schema") != MANIFEST_SCHEMA:
        report.error(where, f"schema is {manifest.get('schema')!r}; the plugin reads schema {MANIFEST_SCHEMA}")
        return {}
    # The version names the install folder; the plugin refuses a manifest that
    # disagrees with the entry that listed it.
    if manifest.get("version") != version:
        report.error(where, f"version is {manifest.get('version')!r}, the index lists {version!r}")
    if manifest.get("tag", version) != version:
        report.error(where, f"tag is {manifest.get('tag')!r}, expected {version!r}")
    if manifest.get("server_version") != entry["server_version"]:
        report.error(where, f"server_version is {manifest.get('server_version')!r}, the index lists {entry['server_version']!r}")

    platforms = manifest.get("platforms")
    if not isinstance(platforms, dict):
        report.error(where, "platforms is missing or not an object")
        return {}
    if set(platforms) != set(entry["platforms"]):
        report.error(where, f"platforms {sorted(platforms)} differ from the index entry's {sorted(entry['platforms'])}")

    assets: dict[str, dict] = {}
    for platform, asset in platforms.items():
        label = f"{where} {platform}"
        if not isinstance(asset, dict):
            report.error(label, "not an object")
            continue
        expected_zip = f"{SERVER_NAME}-{platform}.zip"
        if asset.get("zip") != expected_zip:
            report.error(label, f"zip must be {expected_zip!r}, found {asset.get('zip')!r}")
            continue
        sha256 = asset.get("sha256")
        if not isinstance(sha256, str) or not SHA256.fullmatch(sha256):
            report.error(label, "sha256 must be 64 lowercase hex digits")
            continue
        size = asset.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            report.error(label, "size must be a positive integer")
            continue
        assets[platform] = asset
    return assets


def check_orphans(root: Path, index, report: Report) -> None:
    """Report release folders the index does not name. An entry that is named but
    invalid has already been reported, so it does not count as missing here."""
    try:
        listed = {entry.get("version") for entry in index["channels"]["release"] if isinstance(entry, dict)}
    except (KeyError, TypeError):
        return
    release_dir = root / "release"
    if not release_dir.is_dir():
        return
    for child in sorted(release_dir.iterdir()):
        if child.is_dir() and child.name not in listed:
            report.error(f"release/{child.name}/", "not listed in index.json, so the plugin never offers it")


def hash_stream(stream) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: stream.read(_CHUNK), b""):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def check_bytes(label: str, asset: dict, sha256: str, size: int, report: Report) -> None:
    if size != asset["size"]:
        report.error(label, f"is {size} bytes, the manifest says {asset['size']}")
    elif sha256 != asset["sha256"]:
        report.error(label, f"sha256 is {sha256}, the manifest says {asset['sha256']}")
    else:
        report.ok(f"{label} matches its manifest ({size} bytes)")


def check_local_assets(assets_dir: Path, version: str, assets: dict[str, dict], report: Report) -> None:
    for platform, asset in sorted(assets.items()):
        path = assets_dir / asset["zip"]
        label = f"{version} {path}"
        try:
            with open(path, "rb") as handle:
                sha256, size = hash_stream(handle)
        except OSError as exc:
            report.error(label, f"cannot be read ({exc.strerror or exc})")
            continue
        check_bytes(label, asset, sha256, size, report)


class _DropTokenOnRedirect(urllib.request.HTTPRedirectHandler):
    """A release asset redirects to a signed storage URL, which must not be sent the token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).hostname != urllib.parse.urlsplit(req.full_url).hostname:
            new.remove_header("Authorization")
        return new


def open_url(url: str, token: str | None = None, accept: str | None = None):
    """Open url. Anonymous, as an editor is, unless a token is passed."""
    request = urllib.request.Request(url, headers={"User-Agent": "unrealcanvas-verify-store"})
    if accept:
        request.add_header("Accept", accept)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    return urllib.request.build_opener(_DropTokenOnRedirect).open(request, timeout=60)


def is_refused(exc: Exception) -> bool:
    """GitHub answers 404 for a private repository's files, and 401 or 403 for a bad or missing login."""
    return isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403, 404)


def api_index_url(store_url: str) -> str | None:
    match = GITHUB_RAW_URL.fullmatch(store_url)
    if not match:
        return None
    owner, repo, ref = match.groups()
    return f"{GITHUB_API}/repos/{owner}/{repo}/contents/index.json?ref={urllib.parse.quote(ref)}"


def api_asset_urls(base: str, version: str, token: str) -> dict[str, str] | None:
    """The API download URL of each asset on the release tagged version, by file name."""
    match = GITHUB_DOWNLOAD_BASE.fullmatch(base)
    if not match:
        return None
    owner, repo = match.groups()
    url = f"{GITHUB_API}/repos/{owner}/{repo}/releases/tags/{urllib.parse.quote(version)}"
    with open_url(url, token, "application/vnd.github+json") as response:
        release = json.loads(response.read().decode("utf-8"))
    return {asset["name"]: asset["url"] for asset in release.get("assets", [])}


def fetch_index(store_url: str, token: str | None):
    """The served index.json, and whether it had to be read through the API."""
    index_url = f"{store_url}/index.json"
    try:
        with open_url(index_url) as response:
            return json.loads(response.read().decode("utf-8")), False
    except urllib.error.URLError as exc:
        api_url = api_index_url(store_url) if token and is_refused(exc) else None
        if api_url is None:
            raise
    with open_url(api_url, token, "application/vnd.github.raw+json") as response:
        return json.loads(response.read().decode("utf-8")), True


def check_online(root: Path, store_url: str, index, releases: dict[str, dict[str, dict]], report: Report) -> None:
    """What an editor sees: the served index, then every zip the manifests name."""
    token = os.environ.get("GITHUB_TOKEN") or None
    index_url = f"{store_url}/index.json"
    try:
        served, through_api = fetch_index(store_url, token)
        for _ in range(INDEX_RETRIES):
            if served == index or through_api:
                break
            time.sleep(INDEX_RETRY_SECONDS)
            served, through_api = fetch_index(store_url, token)
        if served != index:
            report.error(index_url, "differs from index.json in this checkout")
        elif through_api:
            report.ok(f"{index_url} matches this checkout ({PRIVATE_NOTE})")
        else:
            report.ok(f"{index_url} matches this checkout")
    except (urllib.error.URLError, ValueError, OSError) as exc:
        report.error(index_url, f"cannot be read ({exc})")

    base = index.get("download_base") if isinstance(index, dict) else None
    if not isinstance(base, str):
        return
    for version, assets in sorted(releases.items()):
        api_urls: dict[str, str] | None = None
        for platform, asset in sorted(assets.items()):
            url = f"{base}/{version}/{asset['zip']}"
            through_api = False
            try:
                try:
                    response = open_url(url)
                except urllib.error.URLError as exc:
                    if not (token and is_refused(exc)):
                        raise
                    if api_urls is None:
                        api_urls = api_asset_urls(base, version, token) or {}
                    if asset["zip"] not in api_urls:
                        raise
                    response = open_url(api_urls[asset["zip"]], token, "application/octet-stream")
                    through_api = True
                with response:
                    sha256, size = hash_stream(response)
            except (urllib.error.URLError, ValueError, KeyError, OSError) as exc:
                report.error(url, f"cannot be downloaded ({exc})")
                continue
            check_bytes(f"{url} ({PRIVATE_NOTE})" if through_api else url, asset, sha256, size, report)


def verify(root: Path, assets_dir: Path | None = None, assets_version: str | None = None,
           online: bool = False, store_url: str = DEFAULT_STORE_URL) -> Report:
    report = Report()
    index = load_json(root / "index.json", report)
    if index is None:
        return report

    entries = check_index(index, report)
    if not isinstance(index, dict):
        return report
    releases: dict[str, dict[str, dict]] = {}
    for entry in entries:
        manifest = load_json(root / entry["manifest"], report)
        if manifest is None:
            continue
        before = len(report.errors)
        assets = check_manifest(entry, manifest, report)
        if len(report.errors) == before:
            releases[entry["version"]] = assets
            report.ok(f"{entry['version']}: index entry and manifest are valid ({', '.join(sorted(assets))})")
    if index.get("schema") == INDEX_SCHEMA:
        check_orphans(root, index, report)

    if assets_dir is not None:
        version = assets_version or (entries[0]["version"] if entries else None)
        if version not in releases:
            report.error("--assets-dir", f"no valid release {version!r} to check the zips against")
        else:
            check_local_assets(assets_dir, version, releases[version], report)

    if online:
        check_online(root, store_url.rstrip("/"), index, releases, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent,
                        help="Store checkout to verify. Default: the repository this script is in.")
    parser.add_argument("--assets-dir", type=Path,
                        help="Folder holding a release's zips; each is hashed against the manifest.")
    parser.add_argument("--version", help="Release the zips in --assets-dir belong to. Default: the newest listed.")
    parser.add_argument("--online", action="store_true",
                        help="Also read the served index.json and download and hash every published zip.")
    parser.add_argument("--store-url", default=DEFAULT_STORE_URL,
                        help=f"Where index.json is served from, for --online. Default: {DEFAULT_STORE_URL}")
    args = parser.parse_args(argv)

    report = verify(args.root, args.assets_dir, args.version, args.online, args.store_url)
    for line in report.checked:
        print(f"ok    {line}")
    for line in report.errors:
        print(f"FAIL  {line}")
    print(f"{len(report.checked)} passed, {len(report.errors)} failed")
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
