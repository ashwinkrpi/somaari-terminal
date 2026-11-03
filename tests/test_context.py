import json
from pathlib import Path

from jev_fakes import TEST_KEY, FakeClassifier, decision, target

from somaari_terminal import context, router
from somaari_terminal.builtins import run_builtin
from somaari_terminal.config import AppConfig
from somaari_terminal.history import OutputSummarizer, TurnHistory, new_turn
from somaari_terminal.openers import AppRegistry
from somaari_terminal.session import Session


def registry(installed: set[str], aliases: dict[str, str] | None = None) -> AppRegistry:
    aliases = aliases or {"files": "thunar", "vs code": "code", "editor": "mousepad"}
    return AppRegistry(
        aliases, data_dirs=[], which=lambda n: f"/usr/bin/{n}" if n in installed else None
    )


def test_state_has_small_named_fields(isolated_home):
    cwd = isolated_home / "code" / "somaari-terminal"
    state = context.build_jev_state(
        "  open the README ", cwd, {"XDG_CURRENT_DESKTOP": "XFCE"}, AppConfig(), registry({"code"})
    )
    assert set(state) == {"request", "system", "current_folder", "installed_apps"}
    assert state["request"] == "open the README"
    assert state["system"]["desktop"] == "XFCE"
    assert state["system"]["os"]
    assert state["current_folder"] == "somaari-terminal"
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


# --- Stage 9: recent turns ---------------------------------------------------------------------

SECRET = "sk-ant-api03-" + "Zq9" * 12


def shell_turn(cwd: Path, text: str, output: str, command: str = "", code: int = 0):
    turn = new_turn(text, cwd)
    turn.route, turn.source, turn.command = "shell_request", "jev", command
    summarizer = OutputSummarizer()
    summarizer.feed(output)
    turn.result = summarizer.summary(code, cwd)
    return turn


def test_recent_turns_are_summaries_not_output(tmp_path):
    output = "".join(f"row {i}\n" for i in range(500))
    turn = shell_turn(tmp_path, "show all rows", output, "cat rows.txt")
    [rt] = context.recent_turns([turn], AppConfig())
    assert rt.output_lines == 500
    assert rt.output_excerpt == ["row 0", "row 1", "row 2", "…", "row 497", "row 498", "row 499"]
    assert rt.command == "cat rows.txt" and rt.handled_as == "shell_request"
    assert "row 250" not in json.dumps(rt.payload())


def test_recent_turns_redacted(tmp_path):
    turn = shell_turn(
        tmp_path, f"use key {SECRET}", f"ANTHROPIC_API_KEY={SECRET}\n", f"echo {SECRET}"
    )
    sent = json.dumps([t.payload() for t in context.recent_turns([turn], AppConfig())])
    assert SECRET not in sent and "[REDACTED]" in sent


def test_recent_turns_keep_the_last_n(tmp_path):
    turns = [new_turn(f"request {i}", tmp_path) for i in range(8)]
    cfg = AppConfig.model_validate({"history": {"context_turns": 3}})
    assert [t.request for t in context.recent_turns(turns, cfg)] == [
        "request 5",
        "request 6",
        "request 7",
    ]
    off = AppConfig.model_validate({"history": {"context_turns": 0}})
    assert context.recent_turns(turns, off) == []


def test_budget_drops_oldest_first(tmp_path):
    turns = [shell_turn(tmp_path, f"request {i}", "x\n" * 10) for i in range(5)]
    cfg = AppConfig.model_validate({"history": {"context_chars": 400}})
    kept = context.recent_turns(turns, cfg)
    assert kept and kept[-1].request == "request 4"
    assert [t.request for t in kept] == [f"request {i}" for i in range(5 - len(kept), 5)]
    assert context._size(kept) <= 400


def test_budget_shrinks_a_big_newest_turn(tmp_path):
    (tmp_path / "a.txt").write_text("")
    turn = shell_turn(tmp_path, "list", "a.txt\n" + ("y" * 110 + "\n") * 20)
    cfg = AppConfig.model_validate({"history": {"context_chars": 150}})
    [rt] = context.recent_turns([turn], cfg)
    assert rt.output_excerpt == [] and rt.request == "list"
    tiny = AppConfig.model_validate({"history": {"context_chars": 10}})
    assert context.recent_turns([turn], tiny) == []


def test_no_output_excerpt_when_output_sharing_off(tmp_path):
    turn = shell_turn(tmp_path, "ls", "secret-looking-output\n")
    cfg = AppConfig.model_validate({"privacy": {"output_chars": 0}})
    [rt] = context.recent_turns([turn], cfg)
    assert rt.output_excerpt == [] and rt.output_lines == 1


def test_file_names_relative_and_private(isolated_home):
    project = isolated_home / "projects" / "x"
    project.mkdir(parents=True)
    (project / "main.py").write_text("")
    turn = shell_turn(project, "show the python files", "main.py\n", "ls *.py")
    [rt] = context.recent_turns([turn], AppConfig())
    assert rt.listed_files == ["main.py"] and rt.folder == "x"
    assert str(isolated_home) not in json.dumps(rt.payload())
    no_names = AppConfig.model_validate({"privacy": {"share_filenames": False}})
    assert context.recent_turns([turn], no_names)[0].listed_files == []


def test_jev_state_and_generator_context_carry_recent_turns(isolated_home):
    cfg = AppConfig()
    recent = context.recent_turns([new_turn("show the python files", isolated_home)], cfg)
    state = context.build_jev_state(
        "open the main one", isolated_home, {}, cfg, registry(set()), recent
    )
    assert state["recent_turns"] == [
        {"request": "show the python files", "handled_as": "unknown", "folder": "home"}
    ]
    gen = context.build_generator_context("delete those", isolated_home, cfg, recent)
    assert gen.payload()["recent_turns"][0]["request"] == "show the python files"
    empty = context.build_jev_state("x", isolated_home, {}, cfg, registry(set()))
    assert "recent_turns" not in empty


def test_three_turn_example(isolated_home, monkeypatch):
    """cd ~/projects/x → show the python files → open the main one (Jev + generator mocked)."""
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)
    project = isolated_home / "projects" / "x"
    project.mkdir(parents=True)
    for name in ("main.py", "utils.py", "README.md", "maintenance.txt"):
        (project / name).write_text("")
    cfg, apps = AppConfig(), registry(set())
    session = Session.create(cwd=isolated_home, base_env={"HOME": str(isolated_home)})
    history = TurnHistory()

    # 1. cd (builtin)
    turn = history.begin("cd ~/projects/x", session.cwd)
    turn.route = "builtin"
    assert run_builtin("cd ~/projects/x", session) is not None
    assert session.cwd == project

    # 2. "show the python files": Jev → shell_request; the generator's `ls *.py` ran here.
    turn = history.begin("show the python files", session.cwd)
    shell = FakeClassifier(decision("shell_request", 0.95))
    outcome = router.route(
        "show the python files", session, cfg, apps, shell, turns=history.recent(5)
    )
    assert outcome.ai.jev_intent == "shell_request"
    assert shell.states[0]["recent_turns"][0]["request"] == "cd ~/projects/x"
    turn.route, turn.command = "shell_request", "ls *.py"
    summarizer = OutputSummarizer()
    summarizer.feed("main.py  utils.py\r\n")
    turn.result = summarizer.summary(0, session.cwd)

    # 3. "open the main one": the listed files come first, labelled, and Jev picks one by id.
    history.begin("open the main one", session.cwd)

    def pick_main(ids):
        return target(ids[0])  # checked below: c01 is main.py, listed by the previous request

    jev = FakeClassifier(decision("open_file", 0.95), target=pick_main)
    outcome = router.route("open the main one", session, cfg, apps, jev, turns=history.recent(5))
    labels = jev.target_states[0]["candidates"]
    assert labels["c01"].startswith("main.py — Python script")
    assert "listed by the previous request" in labels["c01"]
    assert "listed by the previous request" in labels["c02"] and labels["c02"].startswith(
        "utils.py"
    )
    assert not any("listed" in v for k, v in labels.items() if k not in ("c01", "c02"))
    assert len(labels) == 4  # cwd duplicates of the listed files are not offered twice
    assert jev.target_states[0]["recent_requests"] == ["cd ~/projects/x", "show the python files"]
    assert outcome.decision.target == str(project / "main.py")


def test_jev_requests_are_redacted(isolated_home):
    hook = "https://hooks.slack.com/services/T000/B000/XyZ123abc"
    state = context.build_jev_state(
        f"post hi to {hook}", isolated_home, {}, AppConfig(), registry(set())
    )
    assert state["request"] == "post hi to https://hooks.slack.com/[REDACTED]"
    target_state = context.build_target_state(f"open {hook}", "x", [])
    assert "XyZ123abc" not in json.dumps(target_state)
