"""tools/release_signing.py makes signatures the in-app updater accepts (no network, no real key)."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import release_signing  # noqa: E402
from long_core_gui.labupdate import minisign  # noqa: E402


def test_rfc8032_vector_1():
    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    assert release_signing._expand(seed)[2].hex() == (
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    assert release_signing.ed25519_sign(seed, b"").hex() == (
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")


def test_signed_archive_verifies_and_tampering_is_refused(tmp_path):
    key = tmp_path / "updater.key"
    public = release_signing.keygen(key)
    assert minisign.parse_public_key((tmp_path / "updater.key.pub").read_text(encoding="utf-8"))
    with pytest.raises(FileExistsError):
        release_signing.keygen(key)
    archive = tmp_path / "LongCoreControl-9.9.9-windows-x64.zip"
    archive.write_bytes(b"release" * 1000)
    signature = release_signing.sign_file(key, archive).read_text(encoding="utf-8")
    assert "LongCoreControl-9.9.9" in minisign.verify_file(archive, signature, public).comment
    archive.write_bytes(b"tampered" * 1000)
    with pytest.raises(minisign.SignatureError):
        minisign.verify_file(archive, signature, public)
    other = tmp_path / "other.key"
    with pytest.raises(minisign.SignatureError):
        minisign.verify_file(archive, signature, release_signing.keygen(other))
