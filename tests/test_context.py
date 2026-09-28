import json
from pathlib import Path

from somaari_ai import context
from somaari_ai.config import AppConfig
from somaari_ai.openers import AppRegistry


def registry(installed: set[str], aliases: dict[str, str] | None = None) -> AppRegistry:
    aliases = aliases or {"files": "thunar", "vs code": "code", "editor": "mousepad"}
    return AppRegistry(
        aliases, data_dirs=[], which=lambda n: f"/usr/bin/{n}" if n in installed else None
    )


def test_state_has_small_named_fields(isolated_home):
    cwd = isolated_home / "code" / "somaari-ai"
    state = context.build_jev_state(
        "  open the README ", cwd, {"XDG_CURRENT_DESKTOP": "XFCE"}, AppConfig(), registry({"code"})
    )
    assert set(state) == {"request", "system", "current_folder", "installed_apps"}
    assert state["request"] == "open the README"
    assert state["system"]["desktop"] == "XFCE"
    assert state["system"]["os"]
    assert state["current_folder"] == "somaari-ai"
    assert state["installed_apps"] == ["vs code"]


def test_paths_not_shared_by_default(isolated_home):
    cwd = isolated_home / "private" / "project"
    state = context.build_jev_state("x", cwd, {}, AppConfig(), registry(set()))
    assert str(isolated_home) not in json.dumps(state)


def test_share_paths_sends_full_path(isolated_home):
    cwd = isolated_home / "private" / "project"
    cfg = AppConfig.model_validate({"privacy": {"share_paths": True}})
    state = context.build_jev_state("x", cwd, {}, cfg, registry(set()))
    assert state["current_folder"] == str(cwd)


def test_root_folder_label():
    assert context.folder_label(Path("/"), AppConfig()) == "/"


def test_desktop_fallbacks():
    assert context.desktop_name({"DESKTOP_SESSION": "xfce"}) == "xfce"
    assert context.desktop_name({}) == "unknown"


def test_apps_capped(tmp_path):
    aliases = {f"app{i}": f"cmd{i}" for i in range(50)}
    reg = registry({f"cmd{i}" for i in range(50)}, aliases)
    state = context.build_jev_state("x", tmp_path, {}, AppConfig(), reg)
    assert len(state["installed_apps"]) == context.MAX_APPS


def test_installed_aliases_only_lists_installed():
    assert registry({"thunar", "mousepad"}).installed_aliases() == ["editor", "files"]
