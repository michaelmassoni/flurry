import json
import subprocess
import sys
from pathlib import Path

import pytest

from flurry.core import actions, installed, settings, updates, versions
from flurry.core.installed import ProfilePackage, SystemPackage


@pytest.mark.parametrize(
    "a,b,expected",
    [
        ("1.0", "1.0", 0),
        ("1.0", "1.0.1", -1),
        ("2.0", "10.0", -1),
        ("1.0pre1", "1.0", -1),
        ("1.0", "1.0a", -1),
        ("162.0", "153.9.0esr", 1),
        ("2026.11.0", "2026.2.1", 1),
        ("0-unstable-2026-07-25", "0-unstable-2026-08-01", -1),
    ],
)
def test_compare_versions(a, b, expected):
    assert versions.compare(a, b) == expected
    assert versions.compare(b, a) == -expected


def test_store_names():
    assert versions.store_name("/nix/store/7x9kww2n9j030vzhl8nv69n276qprc3n-vim-9.2.1252-xxd") == "vim-9.2.1252-xxd"
    assert versions.split_name("firefox-162.0") == ("firefox", "162.0")
    assert versions.split_name("gnome-text-editor-51.0") == ("gnome-text-editor", "51.0")
    names = ["vim-9.2.1252-xxd", "vim-9.2.1252", "vimix-1.0", "python3.14-yubikey-manager-5.9.2", "gnused-4.10-info"]
    assert versions.version_for("vim", names) == "9.2.1252"
    assert versions.version_for("yubikey-manager", names) == "5.9.2"
    assert versions.version_for("gnused", names) == "4.10"
    assert versions.version_for("missing", names) is None


def test_settings_from_old_file(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "systemconfig": "/home/u/nixos-config/configuration.nix",
        "flake": "/home/u/nixos-config/flake.nix",
        "flakearg": "t480s",
        "defaultinstall": "system",
        "flatpak": True,
    }))
    s = settings.load(path)
    assert s.flake == Path("/home/u/nixos-config")
    assert s.flake_ref == "/home/u/nixos-config#t480s"
    assert s.default_install == "system" and s.flatpak


def test_settings_detected_and_saved(tmp_path, monkeypatch):
    etc = tmp_path / "etc"
    etc.mkdir()
    monkeypatch.setattr(settings, "ETC_NIXOS", etc)
    assert settings.load(tmp_path / "missing.json") == settings.Settings()
    (etc / "configuration.nix").write_text("{ }")
    (etc / "flake.nix").write_text("{ }")
    found = settings.load(tmp_path / "missing.json")
    assert found.system_config == etc / "configuration.nix" and found.flake == etc and found.flake_host

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"generations": 5, "flatpak": False}))
    chosen = settings.Settings(system_config=etc / "configuration.nix", flake=etc, flake_host="box",
                               default_install="system", flatpak=True)
    settings.save(chosen, path)
    data = json.loads(path.read_text())
    assert data["generations"] == 5  # kept for the old app
    assert data["flake"] == str(etc / "flake.nix")
    assert settings.load(path) == chosen


def test_profile_packages(monkeypatch):
    listing = {
        "version": 3,
        "elements": {
            "hello": {"active": True, "attrPath": "legacyPackages.x86_64-linux.hello", "originalUrl": "flake:nixpkgs",
                      "storePaths": ["/nix/store/" + "a" * 32 + "-hello-2.12.2"]},
            "proj": {"active": True, "attrPath": "packages.x86_64-linux.default", "originalUrl": "path:/home/u/proj",
                     "storePaths": ["/nix/store/" + "b" * 32 + "-jotdown-0.18.0"]},
        },
    }
    monkeypatch.setattr(installed, "_run", lambda argv: json.dumps(listing))
    pkgs = installed.profile_packages()
    assert [(p.name, p.attr, p.version) for p in pkgs] == [("hello", "hello", "2.12.2"), ("proj", None, "0.18.0")]


def test_updates(index):
    sys_pkgs = [SystemPackage("gedit", "50.0", True), SystemPackage("python3", "3.14.10", True),
                SystemPackage("unknown", "1", False), SystemPackage("steam", None, True)]
    assert [(u.attr, u.installed, u.available) for u in updates.system_updates(sys_pkgs, index)] == [("gedit", "50.0", "51.1")]
    prof = [ProfilePackage("req", "python3Packages.requests", "flake:nixpkgs", "2.30.0"),
            ProfilePackage("proj", None, "path:/x", "1.0")]
    assert [u.name for u in updates.user_updates(prof, index)] == ["req"]


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_job_streams_output_and_undoes_on_failure():
    log, undone = [], []
    job = actions.Job("t", [
        actions.Step("first", func=lambda: None, undo=lambda: undone.append("first")),
        actions.Step("second", argv=_py("print('hello'); print('world')")),
        actions.Step("third", argv=_py("import sys; print('bad'); sys.exit(3)")),
        actions.Step("never", func=lambda: undone.append("never ran")),
    ])
    assert job.run(log.append) is False
    assert "hello" in log and "world" in log and "bad" in log
    assert any("exited with status 3" in line for line in log)
    assert undone == ["first"]


def test_job_success():
    log = []
    assert actions.Job("t", [actions.Step("ok", argv=_py("print(1)"))]).run(log.append)
    assert log == ["==> ok", "1"]


def test_system_install_job_restores_config_when_rebuild_fails(tmp_path, monkeypatch):
    cfg = tmp_path / "configuration.nix"
    original = "{ pkgs, ... }: {\n  environment.systemPackages = with pkgs; [\n    git\n  ];\n}\n"
    cfg.write_text(original)
    monkeypatch.setattr(actions.configedit, "_nix_parses", lambda _t: None)
    monkeypatch.setattr(actions, "_rebuild_steps",
                        lambda _s, _r: [actions.Step("rebuild", argv=_py("import sys; sys.exit(1)"))])
    monkeypatch.setattr(actions.RootSession, "start", lambda self, output: True)
    job = actions.install_system("hello", settings.Settings(system_config=cfg))
    assert job.steps[0].description == "Ask for your password"  # first, before the long part
    seen = []
    job.steps[1].func, write = (lambda: (write(), seen.append(cfg.read_text()))), job.steps[1].func
    assert job.run(lambda _l: None) is False
    assert "hello" in seen[0]
    assert cfg.read_text() == original


def test_job_descriptions():
    s = settings.Settings(flake=Path("/home/u/cfg"), flake_host="box")
    lines = actions.rebuild(s).describe()
    # The password is asked for first; built as the user, switched as root
    assert lines[0].startswith("Ask for your password: pkexec ") and lines[0].endswith(" session")
    assert lines[1].startswith("Build the new system: nix build --out-link ")
    assert lines[1].endswith('/home/u/cfg#nixosConfigurations."box".config.system.build.toplevel')
    assert lines[2].startswith("Switch to the new system: flurry-helper switch $(readlink ")
    assert actions.install_user("steam", unfree=True).describe() == [
        "Install steam for your user: NIXPKGS_ALLOW_UNFREE=1 nix profile install --impure nixpkgs#steam"
    ]
    with pytest.raises(actions.ActionError):
        actions.update_system(settings.Settings())


def test_helper_refuses_without_root():
    helper = Path(actions.HELPER)
    result = subprocess.run([sys.executable, str(helper), "session"], capture_output=True, text=True)
    assert result.returncode == 2 and "root" in result.stderr


def test_pkexec_gets_a_valid_shell(monkeypatch):
    monkeypatch.setattr(actions, "_valid_shells", lambda: {"/bin/sh", "/run/current-system/sw/bin/fish"})
    login = type("pw", (), {"pw_shell": "/run/current-system/sw/bin/fish"})()
    monkeypatch.setattr(actions.pwd, "getpwuid", lambda _uid: login)
    # Inside `nix develop`: a store bash that isn't in /etc/shells
    env = actions._pkexec_env({"SHELL": "/nix/store/x-bash/bin/bash", "PATH": "/bin"})
    assert env == {"SHELL": "/run/current-system/sw/bin/fish", "PATH": "/bin"}
    assert actions._pkexec_env({"SHELL": "/bin/sh"})["SHELL"] == "/bin/sh"
    login.pw_shell = "/nix/store/y-zsh/bin/zsh"
    assert "SHELL" not in actions._pkexec_env({"SHELL": "/nix/store/x-bash/bin/bash"})


def test_switch_needs_a_built_system(tmp_path, monkeypatch):
    monkeypatch.setattr(actions.paths, "cache_dir", lambda: tmp_path)
    requests = []

    class Root:
        def request(self, output, command, path):
            requests.append((command, path))
            return 0

    with pytest.raises(actions.ActionError, match="wasn't built"):
        actions._switch(Root(), print)
    (tmp_path / "new-system").symlink_to("/nix/store/" + "a" * 32 + "-nixos-system-box-27.05")
    assert actions._switch(Root(), print) is True
    assert requests == [("switch", "/nix/store/" + "a" * 32 + "-nixos-system-box-27.05")]


def test_settings_carry_over_from_nix_software_center(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    legacy = tmp_path / "nix-data" / "config.json"
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"flake": "/home/u/cfg/flake.nix", "flakearg": "box", "flatpak": True}))
    s = settings.load()
    assert s.flake_ref == "/home/u/cfg#box" and s.flatpak
    s.flatpak = False
    settings.save(s)
    assert settings.settings_path() == tmp_path / "flurry" / "settings.json"
    assert settings.load().flatpak is False  # Flurry's own file now wins
    assert json.loads(legacy.read_text())["flatpak"] is True  # the old file is left alone


def test_root_session_conversation(tmp_path, monkeypatch):
    """The real helper session loop, with the root check and the switch itself replaced."""
    etc = tmp_path / "etc-nixos"
    etc.mkdir()
    (etc / "configuration.nix").write_text("{ }\n")
    script = f"""
import importlib.util, pathlib, sys
spec = importlib.util.spec_from_file_location("h", {str(actions.HELPER)!r})
h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)
h.ETC_NIXOS = pathlib.Path({str(etc)!r})
h.switch = lambda path: (h.say("switching " + path), 3)[1]
print("polkit says hello", flush=True)
h.session()
"""
    monkeypatch.setattr(actions, "_helper", lambda *args: [sys.executable, "-c", script])
    root = actions.RootSession()
    out = []
    assert root.start(out.append) and out == ["polkit says hello"]
    out.clear()
    assert root.request(out.append, "switch", "/nix/store/abc") == 3 and out == ["switching /nix/store/abc"]
    text = "{ pkgs, ... }: {\n  # comment with a newline\n}\n"
    assert root.request(out.append, "write-config", str(etc / "configuration.nix"), text.encode()) == 0
    assert (etc / "configuration.nix").read_text() == text
    out.clear()
    assert root.request(out.append, "write-config", str(tmp_path / "x.nix"), b"") == 2
    assert out == ["flurry-helper: no such file: " + str(tmp_path / "x.nix")]
    assert root.request(out.append, "reboot", "/") == 2  # anything else is refused
    proc = root._proc
    root.close()
    assert proc.poll() == 0


def test_root_session_password_refused(monkeypatch):
    monkeypatch.setattr(actions, "_helper", lambda *args: [sys.executable, "-c", "import sys; sys.exit(126)"])
    out = []
    assert actions.RootSession().start(out.append) is False
    assert out == ["error: pkexec exited with status 126"]
