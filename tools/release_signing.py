"""Update-signing key and minisign signatures for Long Core Control releases, in pure Python.

The in-app updater (long_core_gui/labupdate/minisign.py) verifies Tauri/minisign
signatures: Ed25519 over the BLAKE2b-512 hash of the archive ("ED"), plus a
global signature over the signature and its trusted comment. This module makes
the same signatures without cargo or minisign, using the updater's own curve
arithmetic (RFC 8032).

    python tools/release_signing.py keygen ~/.longcore/longcore-updater.key
    python tools/release_signing.py sign ~/.longcore/longcore-updater.key dist/release/<archive>.zip

``keygen`` writes the private key (JSON, keep it outside the repository and
back it up: without it no installed copy can be updated) and ``<key>.pub``,
the minisign public key whose second line goes into ``PUBLIC_KEY`` in
long_core_gui/services/updates.py. ``sign`` writes ``<file>.sig`` in Tauri's
format (base64 of the minisign signature text) and checks it with the
updater's verifier before returning.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from long_core_gui.labupdate import minisign  # noqa: E402

KEY_FORMAT = "longcore-ed25519-minisign-1"


def _encode(point) -> bytes:
    x, y, z, _ = point
    inverse = pow(z, minisign.P - 2, minisign.P)
    x, y = x * inverse % minisign.P, y * inverse % minisign.P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _expand(seed: bytes) -> tuple[int, bytes, bytes]:
    digest = hashlib.sha512(seed).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    public = _encode(minisign._multiply(minisign._BASE, scalar))
    return scalar, digest[32:], public


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    scalar, prefix, public = _expand(seed)
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % minisign.L
    encoded_r = _encode(minisign._multiply(minisign._BASE, r))
    k = int.from_bytes(hashlib.sha512(encoded_r + public + message).digest(), "little") % minisign.L
    s = (r + k * scalar) % minisign.L
    return encoded_r + s.to_bytes(32, "little")


def public_key_line(key: dict) -> str:
    """The bare minisign public key (base64 of "Ed" + key id + key): the PUBLIC_KEY value."""
    seed, key_id = base64.b64decode(key["seed"]), base64.b64decode(key["key_id"])
    return base64.b64encode(b"Ed" + key_id + _expand(seed)[2]).decode("ascii")


def load_key(path: Path) -> dict:
    key = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    if key.get("format") != KEY_FORMAT:
        raise ValueError(f"{path} is not a {KEY_FORMAT} key")
    return key


def is_python_key(path: Path) -> bool:
    try:
        load_key(path)
    except (OSError, ValueError):
        return False
    return True


def keygen(path: Path) -> str:
    path = Path(path).expanduser()
    if path.exists():
        raise FileExistsError(f"{path} exists; refusing to overwrite a signing key")
    path.parent.mkdir(parents=True, exist_ok=True)
    key = {"format": KEY_FORMAT, "seed": base64.b64encode(os.urandom(32)).decode("ascii"),
           "key_id": base64.b64encode(os.urandom(8)).decode("ascii")}
    path.write_text(json.dumps(key) + "\n", encoding="utf-8")
    line = public_key_line(key)
    key_id_hex = base64.b64decode(key["key_id"])[::-1].hex().upper()
    Path(str(path) + ".pub").write_text(
        f"untrusted comment: minisign public key: {key_id_hex}\n{line}\n", encoding="utf-8")
    return line


def sign_file(key_path: Path, file_path: Path) -> Path:
    key = load_key(key_path)
    seed, key_id = base64.b64decode(key["seed"]), base64.b64decode(key["key_id"])
    file_path = Path(file_path)
    digest = hashlib.blake2b(digest_size=64)
    with file_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    signature = ed25519_sign(seed, digest.digest())
    trusted = f"timestamp:{int(time.time())}\tfile:{file_path.name}\tprehashed"
    global_signature = ed25519_sign(seed, signature + trusted.encode("utf-8"))
    text = (
        "untrusted comment: signature from Long Core Control release key\n"
        + base64.b64encode(b"ED" + key_id + signature).decode("ascii") + "\n"
        + f"trusted comment: {trusted}\n"
        + base64.b64encode(global_signature).decode("ascii") + "\n"
    )
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    minisign.verify_file(file_path, encoded, public_key_line(key))  # refuse to write a bad signature
    out = Path(str(file_path) + ".sig")
    out.write_text(encoded, encoding="utf-8")
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("keygen", help="create a signing key and its .pub")
    gen.add_argument("key", type=Path)
    sign = sub.add_parser("sign", help="sign files, writing <file>.sig")
    sign.add_argument("key", type=Path)
    sign.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args(argv)
    if args.command == "keygen":
        print(keygen(args.key))
    else:
        for path in args.files:
            print(sign_file(args.key, path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
