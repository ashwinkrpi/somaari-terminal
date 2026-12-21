"""Openers: browser choice, URL/path safety, web search URLs, app registry and launching.

Every launch goes through openers.spawn_detached, which conftest replaces with a recorder.
"""

from __future__ import annotations

import subprocess

import pytest

from somaari_terminal import openers
from somaari_terminal.config import BrowserConfig, SearchConfig
from somaari_terminal.openers import (
    AppEntry,
    AppRegistry,
    OpenerError,
    browser_argv,
    launch_app,
    open_path,
    open_url,
    search_url,
    web_search,
)
from somaari_terminal.openers import (
    spawn_detached as real_spawn_detached,
)  # before conftest patches


def which_from(*installed):
    return lambda name: f"/usr/bin/{name}" if name in installed else None


# --- browser / URLs ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "installed", "expected"),
    [
        (None, {"xdg-open"}, "/usr/bin/xdg-open"),
        ("brave-browser", {"brave-browser", "xdg-open"}, "/usr/bin/brave-browser"),
        ("firefox", {"xdg-open"}, "/usr/bin/xdg-open"),  # configured one not installed
        (None, {"chromium"}, "/usr/bin/chromium"),  # no xdg-open: first installed fallback
    ],
)
def test_browser_choice(command, installed, expected):
    cfg = BrowserConfig(command=command)
    assert browser_argv("https://x.org", cfg, which_from(*installed)) == [expected, "https://x.org"]


def test_no_browser_at_all():
    with pytest.raises(OpenerError, match="no browser found"):
        browser_argv("https://x.org", BrowserConfig(), which_from())


def test_open_url_launches_detached(launches, tmp_path):
    open_url("https://github.com", BrowserConfig(), tmp_path, {}, which_from("xdg-open"))
    assert launches == [(["/usr/bin/xdg-open", "https://github.com"], tmp_path)]


@pytest.mark.parametrize(
    "url", ["file:///etc/passwd", "javascript:alert(1)", "ftp://x.org", "https://", "github.com"]
)
def test_open_url_only_http(launches, tmp_path, url):
    with pytest.raises(OpenerError, match="only http"):
        open_url(url, BrowserConfig(), tmp_path, {}, which_from("xdg-open"))
    assert launches == []


# --- search -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("engine", "prefix"),
    [
        ("duckduckgo", "https://duckduckgo.com/?q="),
        ("google", "https://www.google.com/search?q="),
        ("bing", "https://www.bing.com/search?q="),
        ("brave", "https://search.brave.com/search?q="),
    ],
)
def test_search_url_encodes_query(engine, prefix):
    url = search_url("pi 5 & gpio?/c++", SearchConfig(engine=engine))
    assert url == prefix + "pi+5+%26+gpio%3F%2Fc%2B%2B"


def test_web_search_opens_browser(launches, tmp_path):
    url = web_search("rust", SearchConfig(), BrowserConfig(), tmp_path, {}, which_from("xdg-open"))
    assert url == "https://duckduckgo.com/?q=rust"
    assert launches[0][0] == ["/usr/bin/xdg-open", url]


# --- paths ------------------------------------------------------------------------------------


def test_open_path_file_and_dir(launches, tmp_path):
    doc = tmp_path / "a.pdf"
    doc.write_text("x")
    open_path(doc, tmp_path, {}, which_from("xdg-open"))
    open_path(tmp_path, tmp_path, {}, which_from("xdg-open"))
    assert [argv for argv, _ in launches] == [
        ["/usr/bin/xdg-open", str(doc)],
        ["/usr/bin/xdg-open", str(tmp_path)],
    ]


def test_open_path_missing(launches, tmp_path):
    with pytest.raises(OpenerError, match="not found"):
        open_path(tmp_path / "nope", tmp_path, {}, which_from("xdg-open"))


@pytest.mark.parametrize("name", ["run.sh", "evil.desktop", "evil.DESKTOP"])
def test_open_path_refuses_executables(launches, tmp_path, name):
    target = tmp_path / name
    target.write_text("x")
    if name.endswith(".sh"):
        target.chmod(0o755)
    with pytest.raises(OpenerError, match="won't open executable"):
        open_path(target, tmp_path, {}, which_from("xdg-open"))
    assert launches == []


def test_open_path_needs_xdg_open(tmp_path):
    with pytest.raises(OpenerError, match="xdg-open not found"):
        open_path(tmp_path, tmp_path, {}, which_from())


# --- app registry -----------------------------------------------------------------------------


def desktop(dir_, stem, body):
    apps = dir_ / "applications"
    apps.mkdir(parents=True, exist_ok=True)
    (apps / f"{stem}.desktop").write_text("[Desktop Entry]\nType=Application\n" + body)


@pytest.fixture
def data_dirs(tmp_path):
    user, system = tmp_path / "user", tmp_path / "system"
    desktop(system, "brave-browser", "Name=Brave Web Browser\nName[de]=Brave\nExec=brave %U\n")
    desktop(system, "com.brave.Browser", "Name=Brave Web Browser\nExec=brave %U\n")
    desktop(system, "code", "Name=Visual Studio Code\nExec=/usr/share/code/code --new %F\n")
    desktop(system, "hidden", "Name=Hidden App\nExec=brave\nNoDisplay=true\n")
    desktop(system, "gone", "Name=Gone App\nExec=gone-app\n")  # binary not installed
    desktop(system, "tryexec", "Name=Try App\nTryExec=missing\nExec=brave\n")
    desktop(system, "tui", "Name=Htop\nExec=htop\nTerminal=true\n")
    desktop(system, "envy", "Name=Envy\nExec=env FOO=1 brave --x\n")
    desktop(system, "link", "Type=Link\nName=Some Link\nURL=https://x.org\n")
    desktop(system, "gimp", "Name=GIMP\n[Desktop Action new]\nName=Other\nExec=brave\n")
    desktop(user, "brave-browser", "Name=My Brave\nExec=brave\n")  # user dir overrides
    return [user, system]


def registry_which(name):
    return (
        "/usr/share/code/code"
        if name == "/usr/share/code/code"
        else which_from("brave", "thunar", "gio")(name)
    )


def test_registry_desktop_lookup(data_dirs):
    reg = AppRegistry({}, data_dirs=data_dirs, which=registry_which)
    assert reg.find("Visual Studio Code").desktop_file.name == "code.desktop"
    assert reg.find("code").name == "Visual Studio Code"  # file id
    assert reg.find("visual").name == "Visual Studio Code"  # unique first word
    assert reg.find("brave-browser").name == "My Brave"  # user dir first
    assert reg.find("ENVY").name == "Envy"
    for skipped in ("hidden app", "gone app", "try app", "htop", "some link", "gimp", "other"):
        assert reg.find(skipped) is None, skipped


def test_registry_ambiguous_first_word_not_matched(data_dirs):
    # "brave" is the first word of "Brave Web Browser" and "My Brave"'s id stem: ambiguous.
    reg = AppRegistry({}, data_dirs=data_dirs, which=registry_which)
    assert reg.find("brave") is None


def test_registry_aliases(data_dirs):
    reg = AppRegistry(
        {"Files": "thunar", "editor": "mousepad", "web": "brave --incognito"},
        data_dirs=data_dirs,
        which=registry_which,
    )
    assert reg.find("files") == AppEntry(name="files", command=("thunar",))
    assert reg.find("  FILES ").command == ("thunar",)
    assert reg.find("editor") is None  # alias wins, but mousepad isn't installed
    assert reg.find_alias("web").command == ("brave", "--incognito")
    assert reg.find_alias("Visual Studio Code") is None  # aliases only


def test_registry_index_built_once(data_dirs, monkeypatch):
    reg = AppRegistry({}, data_dirs=data_dirs, which=registry_which)
    builds = []
    original = reg._build_index
    monkeypatch.setattr(reg, "_build_index", lambda: builds.append(1) or original())
    reg.warm()
    reg.find("code")
    reg.find("nothing")
    assert builds == [1]


def test_launch_alias_and_desktop(launches, tmp_path, data_dirs):
    which = which_from("thunar", "gio")
    launch_app(AppEntry(name="files", command=("thunar", "--daemon")), tmp_path, {}, which)
    entry = AppRegistry({}, data_dirs=data_dirs, which=registry_which).find("code")
    launch_app(entry, tmp_path, {}, which)
    assert [argv for argv, _ in launches] == [
        ["/usr/bin/thunar", "--daemon"],
        ["/usr/bin/gio", "launch", str(entry.desktop_file)],
    ]


def test_launch_not_installed(tmp_path):
    with pytest.raises(OpenerError, match="not installed"):
        launch_app(AppEntry(name="Firefox", command=("firefox",)), tmp_path, {}, which_from())


# --- spawn_detached ---------------------------------------------------------------------------


def test_spawn_detached_popen_args(monkeypatch, tmp_path):
    calls = []

    class FakePopen:
        def __init__(self, argv, **kwargs):
            calls.append((argv, kwargs))

        def poll(self):
            return 0

    monkeypatch.setattr(openers.subprocess, "Popen", FakePopen)
    real_spawn_detached(["/usr/bin/xdg-open", "x"], tmp_path, {"A": "1"})
    argv, kwargs = calls[0]
    assert argv == ["/usr/bin/xdg-open", "x"]
    assert kwargs["start_new_session"] is True
    assert kwargs["cwd"] == tmp_path and kwargs["env"] == {"A": "1"}
    assert kwargs["stdout"] is subprocess.DEVNULL and kwargs["stdin"] is subprocess.DEVNULL
    assert "shell" not in kwargs


def test_spawn_detached_reports_failure(monkeypatch, tmp_path):
    def boom(*a, **kw):
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(openers.subprocess, "Popen", boom)
    with pytest.raises(OpenerError, match="cannot start /no/app"):
        real_spawn_detached(["/no/app"], tmp_path, {})
