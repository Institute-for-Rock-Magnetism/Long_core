# Long Core Control releases

## Set up the signing key

Generate the repository's updater key once with the [Tauri signer](https://v2.tauri.app/reference/cli/).

```sh
cargo tauri signer generate -w ~/.tauri/longcore-updater.key
```

Keep the private key outside the repository. Paste the contents of
`longcore-updater.key.pub` into `PUBLIC_KEY` in
`long_core_gui/services/updates.py` before building the first release.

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
python tools/package_release.py --sign-with ~/.tauri/longcore-updater.key --notes-file release-notes.md
```

`TAURI_SIGNING_PRIVATE_KEY_PATH` can supply the key path instead of
`--sign-with`. For a password-protected key, set
`TAURI_SIGNING_PRIVATE_KEY_PASSWORD` in the local environment. Use
`--pubkey-file` if the public key is stored separately from the private key.
To create unsigned archives and checksums, run without a key and use a
separate output folder via `--out` for those files.

## Upload the signed release assets

In GitHub, create a stable release tagged `v<version>` and upload these files
from `dist/release/`.

- `LongCoreControl-<version>-windows-x64.zip` and its `.sig`
- `LongCoreControl-<version>-macOS-arm64.app.tar.gz` and its `.sig`, if built
- `latest.json` and `SHA256SUMS.txt`

Source checkouts can check manually and link to the release page. Scheduled
checks and installation are available in supported packaged builds.
