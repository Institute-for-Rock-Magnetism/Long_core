"""Create a GitHub release for an existing tag and upload the signed assets.

    python tools/publish_github_release.py v0.4.1 --notes-file notes.md

The GitHub login comes from git's own credential helper (``git credential
fill`` for https://github.com), the same one ``git push`` uses. The token is
held in memory for the API calls only: it is never printed, logged or saved.

Assets are every file in ``dist/release`` (zip, .sig, latest.json,
SHA256SUMS.txt). Before anything is uploaded, ``latest.json`` must name this
version and every archive's signature must verify against the app's
PUBLIC_KEY, so a release the installed apps would refuse is never published.
An existing release for the tag is reused; assets already on it are kept.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from long_core_gui.labupdate import minisign  # noqa: E402
from long_core_gui.services.updates import PUBLIC_KEY, REPO  # noqa: E402

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"


def _git_token() -> str:
    query = "protocol=https\nhost=github.com\n\n"
    result = subprocess.run(["git", "credential", "fill"], input=query, capture_output=True, text=True,
                            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, check=False)
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    token = fields.get("password", "")
    if result.returncode != 0 or not token:
        raise SystemExit("git has no stored GitHub login for https://github.com")
    return token


def _request(token, method, url, data=None, content_type="application/json"):
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "long-core-release",
        **({"Content-Type": content_type} if data is not None else {}),
    })
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            body = response.read()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        return exc.code, {"error": detail}


def _check_assets(version: str, folder: Path) -> list[Path]:
    feed = json.loads((folder / "latest.json").read_text(encoding="utf-8"))
    if feed.get("version") != version:
        raise SystemExit(f"latest.json is for {feed.get('version')}, not {version}")
    for target, entry in feed["platforms"].items():
        archive = folder / entry["url"].rsplit("/", 1)[-1]
        if f"/releases/download/v{version}/" not in entry["url"] or not archive.is_file():
            raise SystemExit(f"{target}: {entry['url']} does not match a file in {folder}")
        minisign.verify_file(archive, entry["signature"], PUBLIC_KEY)
    return sorted(path for path in folder.iterdir() if path.is_file())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tag")
    parser.add_argument("--notes-file", type=Path, required=True)
    parser.add_argument("--assets", type=Path, default=ROOT / "dist" / "release")
    args = parser.parse_args(argv)
    version = args.tag.removeprefix("v")
    assets = _check_assets(version, args.assets)
    token = _git_token()

    status, release = _request(token, "GET", f"{API}/repos/{REPO}/releases/tags/{args.tag}")
    if status == 404:
        body = json.dumps({"tag_name": args.tag, "name": f"Long Core Control {version}",
                           "body": args.notes_file.read_text(encoding="utf-8"),
                           "draft": False, "prerelease": False, "make_latest": "true"}).encode("utf-8")
        status, release = _request(token, "POST", f"{API}/repos/{REPO}/releases", body)
    if status not in (200, 201):
        raise SystemExit(f"GitHub refused the release ({status}): {release}")
    print(f"Release {args.tag}: {release['html_url']}")
    existing = {asset["name"] for asset in release.get("assets", [])}
    for path in assets:
        if path.name in existing:
            print(f"  kept {path.name} (already uploaded)")
            continue
        url = f"{UPLOADS}/repos/{REPO}/releases/{release['id']}/assets?name={urllib.parse.quote(path.name)}"
        content_type = "application/json" if path.suffix == ".json" else "application/octet-stream"
        status, asset = _request(token, "POST", url, path.read_bytes(), content_type)
        if status != 201:
            raise SystemExit(f"Upload of {path.name} failed ({status}): {asset}")
        print(f"  uploaded {path.name} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
