"""Package local Long Core Control builds for a GitHub release."""

import argparse
from hashlib import file_digest
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from long_core_gui import __version__
from long_core_gui.labupdate.release import build_feed

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_signing  # noqa: E402


APP_NAME = "Long Core Control"
REPO = "Institute-for-Rock-Magnetism/Long_core"


def _windows_zip(app, destination):
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        archive.write(app, app.name)
        for path in sorted(app.rglob("*")):
            archive.write(path, path.relative_to(app.parent).as_posix())


def _macos_tar(app, destination):
    with tarfile.open(destination, "w:gz", dereference=False) as archive:
        archive.add(app, arcname=app.name)


def _write_checksums(archives, destination):
    with destination.open("w", encoding="utf-8", newline="\n") as sums:
        for path in archives:
            with path.open("rb") as archive:
                digest = file_digest(archive, "sha256").hexdigest()
            sums.write(f"{digest}  {path.name}\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=ROOT / "dist", help="Folder containing the built apps")
    parser.add_argument("--out", type=Path, help="Asset folder (default: <dist>/release)")
    parser.add_argument("--sign-with", type=Path, help="Private key: tools/release_signing.py or Tauri (or TAURI_SIGNING_PRIVATE_KEY_PATH)")
    parser.add_argument("--notes-file", type=Path, help="Release notes, required when signing")
    parser.add_argument("--pubkey-file", type=Path, help="Public key file (default: <private key>.pub)")
    args = parser.parse_args(argv)

    key = args.sign_with or os.environ.get("TAURI_SIGNING_PRIVATE_KEY_PATH")
    if key and args.notes_file is None:
        parser.error("--notes-file is required when signing")
    if key:
        key = Path(key).expanduser().resolve()
        pubkey = args.pubkey_file or key.with_name(key.name + ".pub")
        for path in (key, pubkey, args.notes_file):
            if not path.is_file():
                parser.error(f"File not found: {path}")

    windows_app = args.dist / APP_NAME
    macos_app = args.dist / f"{APP_NAME}.app"
    builds = []
    if (windows_app / f"{APP_NAME}.exe").is_file():
        builds.append(("windows-x86_64", windows_app, "windows-x64.zip", _windows_zip))
    if (macos_app / "Contents" / "MacOS" / APP_NAME).is_file():
        builds.append(("darwin-aarch64", macos_app, "macOS-arm64.app.tar.gz", _macos_tar))
    if not builds:
        parser.error(f"No built Long Core Control app found in {args.dist}")

    out = (args.out or args.dist / "release").resolve()
    if any(out.is_relative_to(app.resolve()) for _, app, _, _ in builds):
        parser.error("The asset folder must be outside the built apps")
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".package-", dir=out) as temp:
        stage = Path(temp)
        archives = {}
        for target, app, suffix, package in builds:
            archive = stage / f"LongCoreControl-{__version__}-{suffix}"
            package(app, archive)
            archives[target] = archive
        checksums = stage / "SHA256SUMS.txt"
        _write_checksums(archives.values(), checksums)

        assets = [*archives.values(), checksums]
        if key:
            for archive in archives.values():
                if release_signing.is_python_key(key):
                    release_signing.sign_file(key, archive)  # tools/release_signing.py, no cargo needed
                else:
                    subprocess.run(
                        ["cargo", "tauri", "signer", "sign", "-f", str(key), str(archive)],
                        check=True,
                    )
                assets.append(archive.with_name(archive.name + ".sig"))
            feed = stage / "latest.json"
            build_feed(repo=REPO, version=__version__, notes_file=args.notes_file,
                       archives=archives, pubkey_file=pubkey, out=feed)
            assets.append(feed)

        for asset in assets:
            destination = out / asset.name
            asset.replace(destination)
            print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
