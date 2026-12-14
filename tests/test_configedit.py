import pytest

from flurry.core import configedit
from flurry.core.configedit import ConfigEditError, add_package, list_packages, remove_package

WITH_PKGS = """{ config, pkgs, ... }:
{
  # Packages
  environment.systemPackages = with pkgs; [
    # editors
    vim   # the editor
    git wget curl
    python3Packages.requests
    (foo.override { x = 1; })
    inputs.zen.packages.${system}.default
    firefox
  ];
  networking.hostName = "box";
}
"""

PREFIXED = """{ pkgs, ... }: {
  environment = {
    systemPackages = [ pkgs.git pkgs."1password" ];
  };
}
"""

NESTED_PLUS = """{ pkgs, ... }: {
  environment.systemPackages = (with pkgs; [ git ]) ++ [ pkgs.vim ];
}
"""

EMPTY_MULTILINE = """{ pkgs, ... }: {
  environment.systemPackages = with pkgs; [
  ];
}
"""


@pytest.fixture(autouse=True)
def no_nix(monkeypatch):
    # Tests don't depend on Nix being installed; tree-sitter checks still run
    monkeypatch.setattr(configedit, "_nix_parses", lambda _text: None)


def test_list():
    assert list_packages(WITH_PKGS) == ["vim", "git", "wget", "curl", "python3Packages.requests", "firefox"]
    assert list_packages(PREFIXED) == ["git", "1password"]


def test_add_on_own_line_after_last_item():
    new = add_package(WITH_PKGS, "hello")
    assert "    firefox\n    hello\n  ];" in new
    assert list_packages(new)[-1] == "hello"


def test_add_keeps_style_and_quotes():
    new = add_package(PREFIXED, "2048-in-terminal")
    assert 'pkgs."1password" pkgs."2048-in-terminal" ];' in new
    assert add_package(PREFIXED, "python3Packages.rich").count("pkgs.python3Packages.rich") == 1


def test_add_to_empty_lists():
    new = add_package(EMPTY_MULTILINE, "git")
    assert "[\n    git\n  ];" in new
    inline = EMPTY_MULTILINE.replace("[\n  ]", "[ ]")
    assert "[ git ]" in add_package(inline, "git")


def test_add_after_trailing_comment():
    text = WITH_PKGS.replace("    firefox\n", "    firefox  # browser\n")
    new = add_package(text, "hello")
    assert "    firefox  # browser\n    hello\n" in new


def test_lists_joined_with_plus():
    assert list_packages(NESTED_PLUS) == ["git", "vim"]
    # Added to the `with pkgs;` list, so it comes before the second list's packages
    new = add_package(NESTED_PLUS, "hello")
    assert "(with pkgs; [ git hello ]) ++ [ pkgs.vim ]" in new
    assert list_packages(new) == ["git", "hello", "vim"]
    assert "(with pkgs; [ git ]) ++ [ ]" in remove_package(NESTED_PLUS, "vim")
    with pytest.raises(ConfigEditError, match="already"):
        add_package(NESTED_PLUS, "vim")


def test_add_duplicate_refused():
    with pytest.raises(ConfigEditError, match="already"):
        add_package(WITH_PKGS, "git")


def test_remove_alone_on_line_with_comment():
    new = remove_package(WITH_PKGS, "vim")
    assert "vim" not in new and "# the editor" not in new
    assert "    # editors\n    git wget curl\n" in new


def test_remove_from_shared_line():
    assert "    wget curl\n" in remove_package(WITH_PKGS, "git")
    assert "    git curl\n" in remove_package(WITH_PKGS, "wget")
    assert "    git wget\n" in remove_package(WITH_PKGS, "curl")


def test_remove_nested_and_quoted():
    new = remove_package(PREFIXED, "1password")
    assert "[ pkgs.git ]" in new
    assert list_packages(remove_package(WITH_PKGS, "python3Packages.requests")) == ["vim", "git", "wget", "curl", "firefox"]


def test_remove_missing_refused():
    with pytest.raises(ConfigEditError, match="not in"):
        remove_package(WITH_PKGS, "nope")


def test_unknown_layouts_refused():
    with pytest.raises(ConfigEditError, match="There is no"):
        list_packages("{ pkgs, ... }: { networking.hostName = \"x\"; }")
    with pytest.raises(ConfigEditError, match="not a list"):
        list_packages("{ pkgs, ... }: { environment.systemPackages = import ./pkgs.nix pkgs; }")
    with pytest.raises(ConfigEditError, match="syntax error"):
        list_packages("{ environment.systemPackages = [ git ")


def test_nix_parse_failure_blocks_edit(monkeypatch):
    monkeypatch.setattr(configedit, "_nix_parses", lambda _text: False)
    with pytest.raises(ConfigEditError, match="Nix can't parse"):
        add_package(WITH_PKGS, "hello")


def test_write_keeps_mode(tmp_path):
    path = tmp_path / "configuration.nix"
    path.write_text(WITH_PKGS)
    path.chmod(0o640)
    configedit.write(path, "x")
    assert path.read_text() == "x"
    assert path.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in tmp_path.iterdir()] == ["configuration.nix"]
