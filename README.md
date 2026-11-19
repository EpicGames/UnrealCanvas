# Unreal Canvas

Unreal Canvas is a node-graph canvas for AI asset generation workflows inside the Unreal Editor. It ships with Unreal Engine as an experimental plugin.

This repository publishes updates to the Unreal Canvas server, the program the plugin runs alongside the editor, so that fixes can reach you between engine releases. It holds release metadata and binaries only. The plugin's source code is part of Unreal Engine.

## Requirements

- Unreal Engine 5.9 or later, with the Unreal Canvas plugin enabled.
- Windows (x64), macOS (Apple silicon) or Linux (x64).

## Getting updates in the editor

1. Open **Edit > Editor Preferences > Plugins > Unreal Canvas Bridge**.
2. Under **Version Management**, set **Build Source** to **Unreal Canvas releases (offer updates)**.

The server that ships with your engine version keeps installing and updating on its own, as it does without this setting. Releases published here are extra: the editor lists the ones your plugin version supports, and when one is newer than the server you are running it tells you. Nothing is downloaded unless you choose **Download and update** on that message, or pick a release yourself under **Pinned Version**. The editor checks the download before it installs and runs it.

To stay on a particular release, set **Version Selection Mode** to **Pinned** and pick it. A pinned editor is not offered updates.

The editor only makes plain, anonymous HTTPS requests to this repository. It sends no account details and no project data.

## What is in a release

Each release has one server zip per platform:

| Platform | File |
|---|---|
| Windows x64 | `unrealcanvas-server-windows-x64.zip` |
| macOS Apple silicon | `unrealcanvas-server-macos-arm64.zip` |
| Linux x64 | `unrealcanvas-server-linux-x64.zip` |

The zips are attached to the release on the [Releases page](https://github.com/EpicGames/UnrealCanvas/releases). The release's manifest, `release/<version>/merlin-release.json` in this repository, records the size and SHA-256 of each one.

### Checking a download yourself

The editor checks every download against the manifest before installing it. To check a zip you downloaded by hand, compare its SHA-256 with the `sha256` value for your platform in the manifest:

```sh
# macOS and Linux
shasum -a 256 unrealcanvas-server-linux-x64.zip

# Windows (PowerShell)
Get-FileHash unrealcanvas-server-windows-x64.zip -Algorithm SHA256
```

## Compatibility

A plugin version supports a range of server versions, and the editor only offers releases inside that range. A release that needs a newer plugin than yours does not appear in your list. It becomes available after you update the engine.

## Repository layout

| Path | What it is |
|---|---|
| `index.json` | The list of releases the editor reads. |
| `release/<version>/merlin-release.json` | One release's manifest: its platforms, zip names, sizes and SHA-256 hashes. |
| `tools/verify_store.py` | Checks this repository against the rules the plugin applies. |
| `tests/` | Tests for the checker. |

`index.json` names a `download_base`. The editor downloads a release's zip from `<download_base>/<version>/<zip name>`, which is the release of that name on the Releases page.

## Reporting a problem

Open an issue in this repository. Include your engine version, your platform, and the Unreal Canvas version shown in the Unreal Canvas panel.

## For maintainers

### Verifying the store

The plugin drops an index entry that breaks its rules without reporting it, so a mistake here shows up as a release that never appears in the editor. `tools/verify_store.py` applies the same rules and names what is wrong. It needs Python 3.10 or later and nothing else.

```sh
# The files in this checkout
python3 tools/verify_store.py

# Also hash a folder of zips against the newest release's manifest, before uploading them
python3 tools/verify_store.py --assets-dir path/to/zips

# Also read the served index and download and hash every published zip
python3 tools/verify_store.py --online

# The checker's own tests
python3 -m unittest discover -s tests -v
```

The `Verify release store` workflow runs the tests and the first check on every push and pull request, and the `--online` check on every push to `main` and whenever a release is published.

`--online` fetches the URLs an editor fetches, without logging in. While this repository is private those URLs answer 404, so the check fails unless `GITHUB_TOKEN` is set; it then reads the same files through the GitHub API and says so in its report. The workflow sets the token.

### Publishing a release

1. Add the manifest as `release/<version>/merlin-release.json`.
2. Add the release to the top of `channels.release` in `index.json`. Releases are listed newest first.
3. Check the zips against the manifest: `python3 tools/verify_store.py --assets-dir path/to/zips`.
4. Create a GitHub release tagged `<version>` and attach the three zips under the names in the table above.
5. Merge the change to `main`. A release is offered to editors as soon as `index.json` on `main` lists it, so attach the zips before merging.

## License

The contents of this repository and the server zips attached to its releases are part of Unreal Engine and are licensed under the [Unreal Engine End User License Agreement](https://www.unrealengine.com/eula). See [LICENSE](LICENSE), which also covers the third-party software in the server.
