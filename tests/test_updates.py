"""Offline integration tests for Long Core's updater and release assets."""

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tarfile
import tomllib
from types import SimpleNamespace
from urllib.error import URLError
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QSettings, Qt, QTimer
from PySide6.QtWidgets import QDialog, QPushButton
import pytest
import serial

from labupdate_signing import public_key, sign
from long_core_gui import __version__, app as app_module
from long_core_gui.labupdate import install, manifest, tls
from long_core_gui.labupdate.state import button_view
from long_core_gui.services.updates import InstrumentUpdater, long_core_busy_reason, update_config
from test_run_engine import APP, pump_until
from tools import package_release


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_URL = "https://example.invalid/LongCoreControl-9.0.0-windows-x64.zip"


@pytest.fixture(autouse=True)
def block_real_io(monkeypatch):
    unexpected = []

    def blocked(*args, **kwargs):
        unexpected.append("Test attempted real network, serial, or helper I/O")
        raise AssertionError(unexpected[-1])

    monkeypatch.setattr(tls, "urlopen", blocked)
    # These defaults captured the transport and helper before monkeypatching.
    monkeypatch.setattr(manifest.fetch_manifest, "__defaults__", (blocked,))
    monkeypatch.setattr(install.download_archive, "__defaults__", (blocked,))
    monkeypatch.setattr(install.prepare_install, "__defaults__", (blocked,))
    monkeypatch.setattr(install, "detached_runner", blocked)
    monkeypatch.setattr(serial, "Serial", blocked)
    yield
    assert not unexpected


@pytest.fixture
def prefs(tmp_path):
    return QSettings(str(tmp_path / "updates.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def make_updater(prefs):
    updaters = []

    def make(**kwargs):
        options = {
            "busy_reason": lambda: None,
            "confirm": lambda _version: True,
            "notify": lambda reason: pytest.fail(f"Unexpected notification: {reason}"),
            "settings": prefs,
        }
        options.update(kwargs)
        config = options.pop("config", replace(update_config(), pubkey=public_key()))
        updater = InstrumentUpdater(config, __version__, **options)
        updaters.append(updater)
        return updater

    yield make
    for updater in updaters:
        updater.shutdown()
        if updater._install_progress is not None:
            updater._install_progress.deleteLater()
        updater.deleteLater()
    APP.processEvents()


@pytest.fixture
def signed_release(tmp_path, monkeypatch):
    monkeypatch.setattr(manifest, "platform_key", lambda: "windows-x86_64")
    monkeypatch.setattr(install.tempfile, "tempdir", str(tmp_path))
    root = tmp_path / "Long Core Control"
    root.mkdir()
    executable = root / f"{root.name}.exe"
    executable.write_bytes(b"previous build")
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr(f"{root.name}/{executable.name}", b"new build")
    data = output.getvalue()
    config = update_config()
    payloads = {
        config.feed_url: json.dumps({
            "version": "9.0.0",
            "notes": "An offline test release.",
            "platforms": {"windows-x86_64": {"url": ARCHIVE_URL, "signature": sign(data)}},
        }).encode(),
        ARCHIVE_URL: data,
    }
    requests = []

    def opener(request, *, timeout):
        requests.append(request.full_url)
        response = BytesIO(payloads[request.full_url])
        response.headers = {"Content-Length": str(len(response.getvalue()))}
        return response

    return SimpleNamespace(root=root, opener=opener, requests=requests, payloads=payloads)


def _check_and_download(updater):
    updater.check(manual=True)
    pump_until(lambda: not updater._jobs)
    assert updater.state.status == "available"
    updater.download()
    pump_until(lambda: not updater._jobs)


def test_vendored_hashes():
    folder = ROOT / "long_core_gui" / "labupdate"
    lines = (folder / "VENDORED").read_text(encoding="utf-8").splitlines()
    assert "13b1ff2" in lines[0] and "c4eccc9" in lines[2]
    entries = [line.split() for line in lines[3:]]
    assert len(entries) == 12
    assert {name for _, name in entries} == {
        path.name for path in folder.iterdir() if path.suffix in {".py", ".md"}
    }
    for expected, name in entries:
        assert sha256((folder / name).read_bytes()).hexdigest() == expected, name


def test_version_matches_project():
    with (ROOT / "pyproject.toml").open("rb") as metadata:
        assert tomllib.load(metadata)["project"]["version"] == __version__


@pytest.mark.parametrize("decision", ["busy", "declined", "became busy"])
def test_install_stays_ready_when_operator_cannot_proceed(make_updater, signed_release, decision):
    launched, notified, confirmations = [], [], []
    busy = decision == "busy"

    def confirm(version):
        nonlocal busy
        confirmations.append(version)
        busy = decision == "became busy"
        return decision != "declined"

    updater = make_updater(root=signed_release.root, opener=signed_release.opener,
                           runner=launched.append, busy_reason=lambda: "Instrument busy" if busy else None,
                           confirm=confirm, notify=notified.append)
    _check_and_download(updater)
    ready = updater.state
    assert ready.status == "ready"
    updater.install()
    assert updater.state is ready
    assert launched == []
    assert confirmations == ([] if decision == "busy" else ["9.0.0"])
    assert notified == ([] if decision == "declined" else ["Instrument busy"])


@pytest.mark.parametrize("fail_launch", [False, True])
def test_confirmed_update_stages_helper_under_modal(
    monkeypatch, make_updater, signed_release, fail_launch,
):
    launched, quit_requests, dialogs = [], [], []
    if fail_launch:
        monkeypatch.setattr(QCoreApplication, "quit", lambda: quit_requests.append(True))

    def runner(command):
        launched.append(command)
        if fail_launch:
            raise PermissionError("Test helper refused to launch")

    updater = make_updater(root=signed_release.root, opener=signed_release.opener, runner=runner)

    def observe_state(state):
        if state.status == "installing":
            dialog = updater._install_progress
            was_visible = dialog.isVisible()
            dialog.reject()
            dialogs.append((was_visible, dialog.isVisible(), dialog.windowModality(),
                            dialog.findChildren(QPushButton)))

    updater.stateChanged.connect(observe_state)
    _check_and_download(updater)
    assert updater.state.status == "ready"
    updater.install()
    updater.install()
    if fail_launch:
        pump_until(lambda: not updater._jobs)
    else:
        watchdog = QTimer()
        watchdog.setSingleShot(True)
        watchdog.timeout.connect(lambda: APP.exit(1))
        watchdog.start(4000)
        try:
            code = APP.exec()
            assert code == 0, "The install did not let Qt quit; visible windows: " + repr(
                [(type(w).__name__, w.windowTitle()) for w in APP.topLevelWidgets() if w.isVisible()])
        finally:
            watchdog.stop()
    assert dialogs == [(True, True, Qt.WindowModality.ApplicationModal, [])]
    assert len(launched) == 1
    assert not updater._install_progress.isVisible()
    if fail_launch:
        assert updater.state.status == "error"
        assert not quit_requests
        return
    command, = launched
    script = Path(command[-1])
    assert script.name == "install.cmd" and script.is_file()
    staged_exe, = script.parent.rglob("Long Core Control.exe")
    assert staged_exe.read_bytes() == b"new build"
    assert updater._install_progress.windowModality() == Qt.WindowModality.NonModal


@pytest.mark.parametrize(
    ("platform", "executable", "runtime", "allow_install", "expected"),
    [
        ("win32", "App/App.exe", "App/_internal", True, True),
        ("win32", "App/App.exe", "App", True, True),
        ("win32", "App/App.exe", "_MEI123", True, False),
        ("win32", "App/App.exe", None, True, False),
        ("win32", "App/App.exe", "App", False, False),
        ("darwin", "App.app/Contents/MacOS/App", "App.app/Contents/Frameworks", True, True),
        ("darwin", "App.app/Contents/MacOS/App", "_MEI123", True, False),
    ],
)
def test_frozen_root_guard(
    monkeypatch, tmp_path, make_updater, platform, executable, runtime, allow_install, expected,
):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / executable))
    if runtime is None:
        monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    else:
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / runtime), raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    detected = install.install_root()
    updater = make_updater(allow_install=allow_install)
    assert detected is not None
    assert updater.root == (detected if expected else None)
    injected = tmp_path / "injected"
    assert make_updater(allow_install=allow_install, root=injected).root == (injected if expected else None)


@pytest.mark.parametrize("stored", [None, True, False])
def test_auto_download_preference_defaults_to_off(make_updater, prefs, stored):
    if stored is not None:
        prefs.setValue("updates/auto_download", stored)
    updater = make_updater()
    assert prefs.contains("updates/auto_download")
    assert updater.auto_download is (stored is True)


def test_download_rejects_tampered_archive(make_updater, signed_release):
    signed_release.payloads[ARCHIVE_URL] += b"tampered"
    launched = []
    updater = make_updater(root=signed_release.root, opener=signed_release.opener, runner=launched.append)
    _check_and_download(updater)
    assert (updater.state.status, updater.state.kind) == ("error", "signature")
    assert updater.state.path is None and launched == []


def test_offline_check_is_reported_without_dialog(make_updater):
    def offline(_request, *, timeout):
        raise URLError("offline")

    dialogs = {widget for widget in APP.topLevelWidgets() if isinstance(widget, QDialog)}
    updater = make_updater(opener=offline)
    updater.check(manual=True)
    pump_until(lambda: not updater._jobs)
    assert (updater.state.status, updater.state.kind) == ("error", "offline")
    assert {widget for widget in APP.topLevelWidgets() if isinstance(widget, QDialog)} == dialogs


@pytest.mark.parametrize(
    ("active", "page", "reason"),
    [
        (True, {"track_busy": True, "busy": True}, "A run is active"),
        (False, {"track_busy": True, "busy": True}, "A sample-handler motor command is running"),
        (False, {"busy": True}, "A serial probe is running"),
        (False, {"busy": False, "track_busy": False}, None),
        (False, {}, None),
        (False, None, None),
    ],
)
def test_long_core_busy_gate(active, page, reason):
    pages = {} if page is None else {"Commissioning": SimpleNamespace(**page)}
    window = SimpleNamespace(engine=SimpleNamespace(active=active), pages=pages)
    assert long_core_busy_reason(window) == reason


@pytest.mark.parametrize("configured", [False, True])
def test_create_application_wires_source_updater(monkeypatch, tmp_path, prefs, signed_release, configured):
    monkeypatch.delenv("LONG_CORE_HARDWARE", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setenv("LONG_CORE_HOME", str(tmp_path))
    monkeypatch.setattr(app_module, "QApplication", lambda _argv: APP)

    def create_updater(config, version, parent, **kwargs):
        # The shipped build has the release key; the unconfigured case clears it.
        config = replace(config, pubkey=public_key() if configured else "")
        return InstrumentUpdater(config, version, parent, settings=prefs, opener=signed_release.opener, **kwargs)

    monkeypatch.setattr(app_module, "InstrumentUpdater", create_updater)
    app, window = app_module.create_application([])
    updater = window.updater
    try:
        assert isinstance(updater, InstrumentUpdater)
        assert updater.parent() is window
        assert updater.version == app.applicationVersion() == __version__
        assert (updater.config.settings_org, updater.config.settings_app) == (
            app.organizationName(), app.applicationName()
        )
        assert updater._busy_reason() is None
        assert updater.root is None
        updater.start()
        expected = "not_writable" if configured else "not_configured"
        assert updater.state.kind == expected
        if not configured:
            assert button_view(updater.state, updater.version).text == "Updates are not configured for this build yet."
        assert not updater._initial_timer.isActive() and not updater._timer.isActive()
        assert signed_release.requests == []
        updater.check(manual=True)
        pump_until(lambda: not updater._jobs)
        assert updater.state.kind == expected
        assert button_view(updater.state, updater.version).action == "page"
        assert signed_release.requests == [updater.config.feed_url]
    finally:
        updater.shutdown()
        window.close()
        window.deleteLater()
        APP.processEvents()


@pytest.mark.parametrize("smoke_test", [False, True])
def test_main_starts_updater_after_show_except_smoke_test(monkeypatch, smoke_test):
    calls = []
    window = SimpleNamespace(show=lambda: calls.append("show"),
                             updater=SimpleNamespace(start=lambda: calls.append("start")))
    app = SimpleNamespace(exec=lambda: calls.append("exec") or 0, quit=lambda: None)
    monkeypatch.setattr(app_module, "create_application", lambda: (app, window))
    monkeypatch.setattr(app_module, "QTimer", SimpleNamespace(singleShot=lambda *_: calls.append("smoke timer")))
    monkeypatch.setattr(sys, "argv", ["long-core-control"] + (["--smoke-test"] if smoke_test else []))
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    assert app_module.main() == 0
    assert calls == ["show", "smoke timer" if smoke_test else "start", "exec"]


@pytest.mark.parametrize(("signing", "macos"), [("unsigned", False), ("flag", False), ("env", True)])
def test_package_release(tmp_path, monkeypatch, signing, macos):
    app_name = "Long Core Control"
    dist = tmp_path / "dist"
    windows = dist / app_name
    windows.mkdir(parents=True)
    (windows / f"{app_name}.exe").write_bytes(b"Windows test app")
    mac_binary = dist / f"{app_name}.app" / "Contents" / "MacOS" / app_name
    if macos:
        mac_binary.parent.mkdir(parents=True)
        mac_binary.write_bytes(b"macOS test app")

    key = tmp_path / "test.key"
    key.touch()
    key.with_suffix(".key.pub").write_text(public_key(), encoding="utf-8")
    notes = tmp_path / "notes.md"
    notes.write_text("Test release notes", encoding="utf-8")
    args = ["--dist", str(dist)]
    monkeypatch.delenv("TAURI_SIGNING_PRIVATE_KEY_PATH", raising=False)
    if signing != "unsigned":
        args.extend(["--notes-file", str(notes)])
    if signing == "flag":
        args.extend(["--sign-with", str(key)])
    if signing == "env":
        monkeypatch.setenv("TAURI_SIGNING_PRIVATE_KEY_PATH", str(key))

    signed = []

    def fake_cargo(command, *, check):
        assert command[:-1] == ["cargo", "tauri", "signer", "sign", "-f", str(key)]
        assert check is True
        archive = Path(command[-1])
        archive.with_name(archive.name + ".sig").write_text(sign(archive.read_bytes()), encoding="utf-8")
        signed.append(archive.name)

    monkeypatch.setattr(package_release.subprocess, "run", fake_cargo)
    assert package_release.main(args) == 0
    out = dist / "release"
    windows_archive = out / f"LongCoreControl-{__version__}-windows-x64.zip"
    with ZipFile(windows_archive) as archive:
        assert archive.namelist() == [f"{app_name}/", f"{app_name}/{app_name}.exe"]
    archives = {"windows-x86_64": windows_archive}
    if macos:
        mac_archive = out / f"LongCoreControl-{__version__}-macOS-arm64.app.tar.gz"
        with tarfile.open(mac_archive) as archive:
            assert archive.extractfile(f"{app_name}.app/Contents/MacOS/{app_name}").read() == b"macOS test app"
        archives["darwin-aarch64"] = mac_archive
    sums = (out / "SHA256SUMS.txt").read_text().splitlines()
    assert sums == [f"{sha256(path.read_bytes()).hexdigest()}  {path.name}" for path in archives.values()]
    feed_path = out / "latest.json"
    if signing == "unsigned":
        assert not signed and not feed_path.exists() and not list(out.glob("*.sig"))
        return
    assert signed == [path.name for path in archives.values()]
    feed = json.loads(feed_path.read_text(encoding="utf-8"))
    assert feed["version"] == __version__
    assert feed["platforms"].keys() == archives.keys()
    for target, path in archives.items():
        assert feed["platforms"][target]["url"].endswith(f"/v{__version__}/{path.name}")
