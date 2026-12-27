import socket
import threading
import zipfile
from pathlib import Path

import pytest


def _serve(answer, *, keep_open=False):
    """A one-shot local server sending exactly these bytes. Returns its URL."""
    server = socket.create_server(("127.0.0.1", 0))
    held = []

    def run():
        connection, _ = server.accept()
        connection.recv(4096)
        connection.sendall(answer)
        held.append(connection) if keep_open else connection.close()

    threading.Thread(target=run, daemon=True).start()
    return "http://127.0.0.1:%d/OllamaSetup.exe" % server.getsockname()[1]


@pytest.fixture(autouse=True)
def _direct_loopback(monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def test_download_with_progress_works_under_pythonw(monkeypatch, tmp_path):
    from installer.core import download

    monkeypatch.setattr(download.sys, "stdout", None)
    target = tmp_path / "OllamaSetup.exe"
    url = _serve(b"HTTP/1.0 200 OK\r\nContent-Length: 9\r\n\r\ninstaller")
    download.download_with_progress(url, target, "Ollama")
    assert target.read_bytes() == b"installer"


def test_a_download_cut_short_is_an_error_and_leaves_no_file(tmp_path):
    from installer.core import download

    target = tmp_path / "OllamaSetup.exe"
    url = _serve(b"HTTP/1.0 200 OK\r\nContent-Length: 1000\r\n\r\nabc")
    with pytest.raises(RuntimeError):
        download.download_with_progress(url, target, "Ollama")
    assert not target.exists()


def test_a_stalled_download_ends_instead_of_hanging_setup(monkeypatch, tmp_path):
    from installer.core import download

    monkeypatch.setattr(download, "STALL_TIMEOUT", 0.3)
    target = tmp_path / "OllamaSetup.exe"
    url = _serve(b"HTTP/1.0 200 OK\r\nContent-Length: 1000\r\n\r\nabc", keep_open=True)
    with pytest.raises(RuntimeError):
        download.download_with_progress(url, target, "Ollama")
    assert not target.exists()


def _portable_zip(path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("ollama.exe", b"program")
        archive.writestr("lib/ollama/cuda.dll", b"library")


def test_portable_ollama_is_unpacked_completely(monkeypatch, tmp_path):
    from installer.steps import ollama

    monkeypatch.setattr(ollama.utils, "download_with_progress",
                        lambda _url, dest, _label: _portable_zip(dest))
    ollama.install_portable({"ollama": tmp_path})
    assert (tmp_path / "ollama.exe").read_bytes() == b"program"
    assert (tmp_path / "lib" / "ollama" / "cuda.dll").read_bytes() == b"library"
    assert sorted(item.name for item in tmp_path.iterdir()) == ["lib", "ollama.exe"]


def test_an_interrupted_unpack_does_not_look_installed(monkeypatch, tmp_path):
    from installer.steps import ollama

    monkeypatch.setattr(ollama.utils, "download_with_progress",
                        lambda _url, dest, _label: _portable_zip(dest))
    unpack = zipfile.ZipFile._extract_member

    def full_disk(self, member, *args):
        if getattr(member, "filename", member).endswith(".dll"):
            raise OSError("No space left on device")
        return unpack(self, member, *args)

    monkeypatch.setattr(zipfile.ZipFile, "_extract_member", full_disk)
    with pytest.raises(OSError):
        ollama.install_portable({"ollama": tmp_path})
    assert ollama.find_existing({"ollama": tmp_path}) is None
    assert not list(tmp_path.glob("*.zip"))


def test_a_dropped_connection_fails_only_open_interpreter(monkeypatch, tmp_path):
    from installer.steps import python_tools

    monkeypatch.setattr(python_tools, "OPEN_INTERPRETER_INSTALL_SCRIPT",
                        _serve(b"HTTP/1.0 200 OK\r\nContent-Length: 1000\r\n\r\nabc"))
    assert python_tools.install_open_interpreter({"env": tmp_path}) is False


def test_official_ollama_download_failure_returns_to_portable_fallback(monkeypatch, tmp_path):
    from installer.steps import ollama

    class Temp:
        name = str(tmp_path / "OllamaSetup.exe")
        def close(self):
            pass

    monkeypatch.setattr(ollama, "_is_windows", lambda: True)
    monkeypatch.setattr(ollama.tempfile, "NamedTemporaryFile", lambda **_kw: Temp())
    monkeypatch.setattr(
        ollama.utils, "download_with_progress",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("network unavailable")),
    )

    assert ollama.install_official(tmp_path / "Ollama") is None
    assert not (tmp_path / "OllamaSetup.exe").exists()


def test_install_uses_portable_when_official_ollama_is_unavailable(monkeypatch, tmp_path):
    from installer.steps import ollama

    portable = tmp_path / "runtime"
    portable.mkdir()
    paths = {"ollama": portable, "models": tmp_path / "models"}
    calls = []

    monkeypatch.setattr(ollama, "find_existing", lambda _paths: None)
    monkeypatch.setattr(ollama, "install_official", lambda *_args: None)

    def install_portable(_paths):
        calls.append("portable")
        (portable / "ollama.exe").write_bytes(b"portable")

    monkeypatch.setattr(ollama, "install_portable", install_portable)

    result = ollama.install(paths)
    assert result == portable / "ollama.exe"
    assert calls == ["portable"]
