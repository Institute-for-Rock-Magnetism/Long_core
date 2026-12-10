# Long Core Control releases

## Set up the signing key

The release key was made on 2026-12-10 with the pure-Python signer (no cargo or
minisign needed):

```sh
python tools/release_signing.py keygen ~/.longcore/longcore-updater.key
```

It lives at `%USERPROFILE%\.longcore\longcore-updater.key` on the release
machine, never in the repository. **Back it up somewhere safe**: installed copies
accept only updates signed with it, so losing it means reinstalling every copy by
hand. Its public key is `PUBLIC_KEY` in `long_core_gui/services/updates.py`.

A Tauri key from `cargo tauri signer generate` also works; `package_release.py`
uses cargo for that kind of key.

## Build and package

Set the same version in `long_core_gui/__init__.py` and `pyproject.toml`.
Build with x64 Python on Windows or arm64 Python on macOS.

```sh
python -m pip install -e ".[packaging]"
python -m PyInstaller --noconfirm --clean LongCoreControl.spec
```

Package the resulting `dist/Long Core Control/` on Windows or
`dist/Long Core Control.app` on macOS. If both builds are available, place both
in the same `dist/` directory before packaging. Prepare a UTF-8 release notes
file with 1–600 characters so the updater can display it.

```sh
python tools/package_release.py --sign-with ~/.longcore/longcore-updater.key --notes-file release-notes.md
```

`TAURI_SIGNING_PRIVATE_KEY_PATH` can supply the key path instead of
`--sign-with`. For a password-protected key, set
`TAURI_SIGNING_PRIVATE_KEY_PASSWORD` in the local environment. Use
`--pubkey-file` if the public key is stored separately from the private key.
To create unsigned archives and checksums, run without a key and use a
separate output folder via `--out` for those files.

## Publish the release

Commit the version bump, tag it `v<version>` and push the tag. Then create the
GitHub release and upload everything in `dist/release/`:

```sh
python tools/publish_github_release.py v<version> --notes-file release-notes.md
```

It uses the GitHub login git already has (`git credential fill`), checks that
`latest.json` names this version and that every signature verifies against
`PUBLIC_KEY` before uploading, and never prints the token. Installed copies
read `releases/latest/download/latest.json`, so the newest release is the one
they are offered.

To upload by hand instead, create a stable release tagged `v<version>` on
GitHub and attach the zip, its `.sig`, `latest.json` and `SHA256SUMS.txt`.

Source checkouts can check manually and link to the release page. Scheduled
checks and installation are available in supported packaged builds.
