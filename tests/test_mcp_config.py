"""The shipped MCP client configuration must stay valid for its own checkout.

Before 1.10 the committed file hard-coded a developer's clone path, so every other
machine inherited a stale ``cwd`` and the server failed at startup. The portable
form (a relative cwd) plus scripts/make_mcp_config.py is what this test guards:
any absolute cwd that does ship must point at a directory containing main.py on the
machine where the tests run, otherwise regeneration was forgotten after a move.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
VENV_COMMANDS = {".venv/Scripts/pythonw.exe", ".venv/Scripts/python.exe", ".venv/bin/python"}


def _expected_interpreter(root: Path) -> str:
    if os.name == "nt":
        for relative in (".venv/Scripts/pythonw.exe", ".venv/Scripts/python.exe"):
            if (root / relative).is_file():
                return (root / relative).as_posix()
        return "pythonw"
    for relative in (".venv/Scripts/python.exe", ".venv/bin/python"):
        if (root / relative).is_file():
            return (root / relative).as_posix()
    return "python"


def _import_generator():
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import make_mcp_config

        return make_mcp_config
    finally:
        sys.path.pop(0)


def _expected_entry(root: Path) -> dict:
    """What the generator should emit for ``root``, bypass included.

    The bypass computation itself lives in the generator and is unit-tested
    below; here it is reused so this pins the selection and the entry shape
    (including the hand-off env) rather than reimplementing them.
    """
    make_mcp_config = _import_generator()
    if os.name == "nt":
        bypass = make_mcp_config._windowless_venv_entry(root)
        if bypass is not None:
            return bypass
    return {
        "command": _expected_interpreter(root),
        "args": ["main.py"],
        "cwd": root.as_posix(),
    }


def _server_entry() -> dict:
    config = json.loads((REPO_ROOT / "mcp_servers.json").read_text(encoding="utf-8"))
    entry = config["mcpServers"]["web-search-neo"]
    assert isinstance(entry, dict), "the web-search-neo entry must be an object"
    return entry


def test_shipped_mcp_config_points_at_a_real_checkout():
    entry = _server_entry()

    command = str(entry.get("command"))
    # A bare interpreter, the checkout's virtualenv (relative to cwd, as the
    # portable form ships), or an absolute virtualenv path the generator wrote.
    portable = command in {"python", "python.exe"} or command in VENV_COMMANDS
    pinned = Path(command).is_absolute() and command.replace("\\", "/").endswith(
        tuple(VENV_COMMANDS)
    )
    assert portable or pinned, f"unexpected interpreter command: {command!r}"
    if pinned:
        assert Path(command).is_file(), f"the pinned interpreter is missing: {command!r}"
    assert entry.get("args") == ["main.py"], f"unexpected args: {entry.get('args')!r}"

    raw_cwd = entry.get("cwd", ".")
    cwd_path = Path(raw_cwd)
    if not cwd_path.is_absolute():
        # A relative cwd is resolved the way an MCP client would resolve it:
        # against the location of this configuration file, which is the repo root.
        cwd_path = REPO_ROOT / raw_cwd

    assert cwd_path.is_dir(), (
        f"mcp_servers.json names a cwd that does not exist on this machine: {raw_cwd!r}. "
        "Run `python scripts/make_mcp_config.py` to pin the configuration to this "
        "checkout, or restore the portable form with \"cwd\": \".\"."
    )
    assert (cwd_path / "main.py").is_file(), (
        f"the configured cwd {raw_cwd!r} has no main.py; it does not look like a web-search-neo checkout"
    )


def test_make_mcp_config_pins_this_checkout_and_preserves_foreign_servers():
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "make_mcp_config.py"), "--print"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"generator failed: {result.stderr}"

    config = json.loads(result.stdout)
    entry = config["mcpServers"]["web-search-neo"]

    # Forward slashes keep the JSON portable across platforms (INSTALL.md).
    expected_cwd = REPO_ROOT.as_posix().replace("\\", "/")
    assert entry["cwd"] == expected_cwd
    assert entry["args"] == ["main.py"]
    assert entry == _expected_entry(REPO_ROOT)


def test_make_mcp_config_prefers_the_checkout_virtualenv(tmp_path):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import make_mcp_config
    finally:
        sys.path.pop(0)
    assert make_mcp_config.entry_for(tmp_path)["command"] == (
        "pythonw" if os.name == "nt" else "python"
    )
    unix = tmp_path / ".venv" / "bin" / "python"
    unix.parent.mkdir(parents=True)
    unix.write_text("", encoding="utf-8")
    if os.name != "nt":
        assert make_mcp_config.entry_for(tmp_path)["command"] == unix.as_posix()
    windows = tmp_path / ".venv" / "Scripts" / "python.exe"
    windows.parent.mkdir(parents=True)
    windows.write_text("", encoding="utf-8")
    assert make_mcp_config.entry_for(tmp_path)["command"] == windows.as_posix()


def test_make_mcp_config_prefers_windowless_python_on_windows(tmp_path):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import make_mcp_config
    finally:
        sys.path.pop(0)
    windowless = tmp_path / ".venv" / "Scripts" / "pythonw.exe"
    windowless.parent.mkdir(parents=True)
    windowless.write_text("", encoding="utf-8")
    if os.name == "nt":
        # A console interpreter under a windowed MCP client owns a visible
        # console for the whole session; pythonw runs the same stdio soundless.
        assert make_mcp_config.entry_for(tmp_path)["command"] == windowless.as_posix()
    else:
        # POSIX has no console window to avoid; resolution is unchanged there.
        assert make_mcp_config.entry_for(tmp_path)["command"] == "python"


def test_make_mcp_config_out_rewrites_only_its_own_entry(tmp_path):
    foreign = tmp_path / "mcp_servers.json"
    foreign.write_text(
        json.dumps({"mcpServers": {"other-server": {"command": "node", "args": ["x.js"]}}}),
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "make_mcp_config.py"), "--out", str(foreign)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"generator failed: {result.stderr}"

    config = json.loads(foreign.read_text(encoding="utf-8"))
    servers = config["mcpServers"]
    # The foreign entry survives the regeneration...
    assert servers["other-server"] == {"command": "node", "args": ["x.js"]}
    # ...while web-search-neo is pinned to this checkout.
    assert servers["web-search-neo"]["cwd"] == REPO_ROOT.as_posix().replace("\\", "/")
    assert servers["web-search-neo"]["args"] == ["main.py"]


def test_make_mcp_config_bypasses_a_launcher_redirector(tmp_path):
    # A venv pythonw.exe that is a launcher shim starts the real interpreter
    # as a child - a visible console under a windowed client. Pointing at the
    # base interpreter with __PYVENV_LAUNCHER__ starts one windowless process.
    make_mcp_config = _import_generator()
    scripts = tmp_path / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    venv_pythonw = scripts / "pythonw.exe"
    venv_pythonw.write_text("", encoding="utf-8")
    base = tmp_path / "base-python"
    base.mkdir()
    base_pythonw = base / "pythonw.exe"
    base_pythonw.write_text("", encoding="utf-8")
    (tmp_path / ".venv" / "pyvenv.cfg").write_text(
        f"home = {base}\nuv = 0.11.16\n", encoding="utf-8"
    )
    if os.name != "nt":
        assert make_mcp_config.entry_for(tmp_path)["command"] == "python"
        return
    assert make_mcp_config.entry_for(tmp_path) == {
        "command": base_pythonw.as_posix(),
        "args": ["main.py"],
        "cwd": tmp_path.as_posix(),
        "env": {"__PYVENV_LAUNCHER__": venv_pythonw.as_posix()},
    }
    # No base interpreter, no bypass: the venv launcher is the entry again.
    base_pythonw.unlink()
    assert make_mcp_config.entry_for(tmp_path)["command"] == venv_pythonw.as_posix()


def _gate_fixture(tmp_path, monkeypatch):
    generator = _import_generator()
    monkeypatch.setattr(generator, "repo_root", lambda: tmp_path)
    (tmp_path / "main.py").write_text("", encoding="utf-8")
    config = tmp_path / "client.json"
    original = '{"mcpServers":{"foreign":{"command":"node"}}}'
    config.write_text(original, encoding="utf-8")
    console = tmp_path / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    monkeypatch.setattr(sys, "argv", ["make_mcp_config.py", "--out", str(config), "--require-python", "3.13"])
    return generator, config, original, console


def _probe_result(args, prefix, base_prefix, version="3.13", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args, returncode,
                                       json.dumps({"version": version, "prefix": str(prefix),
                                                   "base_prefix": str(base_prefix)}), stderr)


def test_version_gate_uses_checkout_console_and_preserves_default_generator(tmp_path, monkeypatch, capsys):
    generator, config, original, console = _gate_fixture(tmp_path, monkeypatch)
    console.parent.mkdir(parents=True)
    console.write_bytes(b"fixture")
    monkeypatch.setenv("__PYVENV_LAUNCHER__", "old-env/python.exe")
    monkeypatch.setenv("PYTHONHOME", "old-python-home")
    monkeypatch.setenv("PYTHONPATH", "old-python-path")

    def probe(args, **kwargs):
        assert args[:3] == [str(console), "-I", "-c"]
        assert kwargs["cwd"] == tmp_path and kwargs["capture_output"] and kwargs["text"]
        assert kwargs["timeout"] == generator._VERSION_PROBE_TIMEOUT and kwargs["check"] is False
        assert not any(key in kwargs["env"] for key in ("__PYVENV_LAUNCHER__", "PYTHONHOME", "PYTHONPATH"))
        assert kwargs["creationflags"] == (getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
        return _probe_result(args, tmp_path / ".venv", tmp_path / "base-python")

    monkeypatch.setattr(generator.subprocess, "run", probe)
    assert generator.main() == 0
    result = json.loads(config.read_text(encoding="utf-8"))
    assert result["mcpServers"]["foreign"] == {"command": "node"}
    assert result["mcpServers"]["web-search-neo"] == generator.entry_for(tmp_path)
    capsys.readouterr()
    # Printing a verified configuration preserves the input file bytewise.
    config.write_text(original, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--print"])
    assert generator.main() == 0
    assert json.loads(capsys.readouterr().out)["mcpServers"]["web-search-neo"] == generator.entry_for(tmp_path)
    assert config.read_text(encoding="utf-8") == original


def test_version_gate_missing_venv_does_not_fall_back_to_path_or_write(tmp_path, monkeypatch, capsys):
    generator, config, original, _ = _gate_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(generator.subprocess, "run", lambda *a, **k: pytest.fail("must not launch PATH Python"))
    assert generator.main() == 1
    assert "checkout .venv console interpreter is missing" in capsys.readouterr().err
    assert config.read_text(encoding="utf-8") == original
    config.unlink()
    assert generator.main() == 1
    assert not config.exists()


@pytest.mark.parametrize("problem", ["mismatch", "outside-venv", "base-prefix", "invalid", "timeout", "launch", "nonzero"])
def test_version_gate_bad_probe_leaves_existing_config_and_sanitizes_errors(tmp_path, monkeypatch, capsys, problem):
    generator, config, original, console = _gate_fixture(tmp_path, monkeypatch)
    console.parent.mkdir(parents=True)
    console.write_bytes(b"fixture")
    marker = "untrusted-private-child-output"

    def probe(args, **kwargs):
        prefix, base = tmp_path / ".venv", tmp_path / "base-python"
        if problem == "timeout":
            raise subprocess.TimeoutExpired(args, 10, output=marker, stderr=marker)
        if problem == "launch":
            raise OSError(marker)
        if problem == "nonzero":
            return _probe_result(args, prefix, base, returncode=1, stderr=marker)
        if problem == "invalid":
            return subprocess.CompletedProcess(args, 0, marker, marker)
        if problem == "outside-venv":
            prefix = tmp_path / "some-other-venv"
        if problem == "base-prefix":
            base = prefix
        return _probe_result(args, prefix, base, version="3.10" if problem == "mismatch" else "3.13", stderr=marker)

    monkeypatch.setattr(generator.subprocess, "run", probe)
    assert generator.main() == 1
    captured = capsys.readouterr()
    assert not captured.out and marker not in captured.err
    if problem == "mismatch":
        assert "uses Python 3.10; required Python 3.13" in captured.err
    assert config.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("value", ["3", "3.13.0", "03.13", "3.013", "3.13;echo", "3.13\n", "3.x"])
def test_version_gate_invalid_major_minor_rejected_before_launch(tmp_path, monkeypatch, capsys, value):
    generator, config, original, _ = _gate_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["make_mcp_config.py", "--out", str(config), "--require-python", value])
    monkeypatch.setattr(generator.subprocess, "run", lambda *a, **k: pytest.fail("must not launch interpreter"))
    with pytest.raises(SystemExit) as exc:
        generator.main()
    assert exc.value.code == 2
    assert "MAJOR.MINOR" in capsys.readouterr().err
    assert config.read_text(encoding="utf-8") == original
