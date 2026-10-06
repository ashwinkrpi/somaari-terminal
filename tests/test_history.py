import json
import stat
import threading

from somaari_ai.history import (
    COMMANDS_FILE,
    MAX_LISTED_FILES,
    TURNS_FILE,
    CommandHistory,
    OutputSummarizer,
    TurnHistory,
    listed_files,
    load_turns,
    new_turn,
)

SECRET = "sk-or-v1-" + "a1B2" * 10


def summarize(chunks, cwd, keep=3, exit_code=0):
    s = OutputSummarizer(keep=keep)
    for chunk in chunks:
        s.feed(chunk)
    return s.summary(exit_code, cwd)


# --- turns -------------------------------------------------------------------------------------


def test_turn_input_is_redacted(tmp_path):
    turn = new_turn(f"  export OPENROUTER_API_KEY={SECRET}  ", tmp_path, now=1.0)
    assert SECRET not in turn.input
    assert turn.input == "export OPENROUTER_API_KEY=[REDACTED]"
    assert turn.cwd == str(tmp_path) and turn.time == 1.0


def test_ring_buffer_keeps_the_newest(tmp_path):
    h = TurnHistory(max_turns=3)
    for i in range(5):
        h.begin(f"t{i}", tmp_path)
    assert len(h) == 3
    assert [t.input for t in h.recent(10, include_current=True)] == ["t2", "t3", "t4"]


def test_recent_leaves_out_the_open_turn(tmp_path):
    h = TurnHistory()
    h.begin("first", tmp_path)
    h.begin("second", tmp_path)
    assert [t.input for t in h.recent(5)] == ["first"]
    h.finish()
    assert [t.input for t in h.recent(5)] == ["first", "second"]
    assert h.recent(0) == []


def test_recent_returns_copies(tmp_path):
    h = TurnHistory()
    h.begin("a", tmp_path)
    h.finish()
    h.recent(1)[0].result.opened.append("/x")
    assert h.recent(1)[0].result.opened == []


def test_persist_appends_redacted_jsonl(tmp_path):
    directory = tmp_path / "history"
    h = TurnHistory(directory=directory)
    turn = h.begin(f"curl -H 'Authorization: Bearer {SECRET}' x", tmp_path)
    turn.route = "shell"
    h.persist(h.finish())
    path = directory / TURNS_FILE
    assert SECRET not in path.read_text()
    assert json.loads(path.read_text())["route"] == "shell"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert [t.route for t in load_turns(directory, 10)] == ["shell"]


def test_persist_off_writes_nothing(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    h = TurnHistory(directory=None)
    h.begin("pwd", work)
    h.persist(h.finish())
    assert list(work.iterdir()) == []


def test_turns_file_rotates(tmp_path, monkeypatch):
    monkeypatch.setattr("somaari_ai.history.MAX_TURNS_FILE_BYTES", 200)
    h = TurnHistory(directory=tmp_path)
    for i in range(10):
        h.begin(f"echo {i}", tmp_path)
        h.persist(h.finish())
    assert (tmp_path / (TURNS_FILE + ".1")).exists()
    assert (tmp_path / TURNS_FILE).stat().st_size < 1000


def test_load_turns_skips_bad_lines(tmp_path):
    (tmp_path / TURNS_FILE).write_text('not json\n{"time": 1, "input": "x", "cwd": "/"}\n')
    assert [t.input for t in load_turns(tmp_path, 10)] == ["x"]
    assert load_turns(tmp_path / "missing", 10) == []


# --- output summary ----------------------------------------------------------------------------


def test_summary_keeps_head_and_tail_only(tmp_path):
    out = "".join(f"line {i}\r\n" for i in range(100))
    s = summarize([out[:37], out[37:]], tmp_path, exit_code=2)  # split mid-line
    assert s.head == ["line 0", "line 1", "line 2"]
    assert s.tail == ["line 97", "line 98", "line 99"]
    assert s.lines == 100 and s.exit_code == 2


def test_summary_short_output_has_no_tail(tmp_path):
    s = summarize(["one\ntwo"], tmp_path)  # no trailing newline
    assert s.head == ["one", "two"] and s.tail == [] and s.lines == 2


def test_summary_strips_ansi_and_progress(tmp_path):
    s = summarize(["\x1b[1;31mred\x1b[0m\n10%\r50%\r100%\n"], tmp_path)
    assert s.head == ["red", "100%"]


def test_summary_is_redacted_and_capped(tmp_path):
    s = summarize([f"token={SECRET}\n", "x" * 5000 + "\n"], tmp_path)
    assert SECRET not in json.dumps(s.model_dump())
    assert len(s.head[1]) == 200


def test_listed_files_from_ls_output(tmp_path):
    for name in ("main.py", "utils.py", "notes.md"):
        (tmp_path / name).write_text("x")
    (tmp_path / "pkg").mkdir()
    s = summarize(["\x1b[0mmain.py  utils.py\x1b[0m\r\n", "pkg/  gone.py  'notes.md'\n"], tmp_path)
    assert s.listed == [str(tmp_path / n) for n in ("main.py", "utils.py", "pkg", "notes.md")]


def test_listed_files_from_ls_long_and_find(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x")
    lines = ["-rw-r--r-- 1 pi pi 0 Sep 29 10:00 src", "./src/app.py", "total 4"]
    assert listed_files(lines, tmp_path) == [str(tmp_path / "src"), str(tmp_path / "src/app.py")]


def test_listed_files_capped(tmp_path):
    names = [f"f{i}.txt" for i in range(MAX_LISTED_FILES + 10)]
    for n in names:
        (tmp_path / n).write_text("")
    assert len(listed_files([" ".join(names)], tmp_path)) == MAX_LISTED_FILES


# --- command recall ----------------------------------------------------------------------------


def test_command_history_saved_redacted(tmp_path):
    path = tmp_path / "history" / COMMANDS_FILE
    h = CommandHistory(path)
    h.append("ls -la")
    h.append(f"export ANTHROPIC_API_KEY={SECRET}")
    h.append("   ")
    assert SECRET not in path.read_text()
    assert CommandHistory(path).load() == ["ls -la", "export ANTHROPIC_API_KEY=[REDACTED]"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_command_history_keeps_typing_order_with_concurrent_flushes(tmp_path):
    # The window queues each command on the GUI thread and flushes on a 2-thread pool;
    # flush jobs racing each other must not reorder the file.
    path = tmp_path / "history" / COMMANDS_FILE
    h = CommandHistory(path)
    n = 50
    gate = threading.Barrier(n)  # every flush starts together, the worst case for ordering

    def flush():
        gate.wait()
        h.flush()

    threads = [threading.Thread(target=flush) for _ in range(n)]
    for i, t in enumerate(threads):
        h.queue(f"cmd {i}")
        t.start()
    for t in threads:
        t.join()
    assert CommandHistory(path).load() == [f"cmd {i}" for i in range(n)]


def test_command_history_trimmed_on_load(tmp_path):
    path = tmp_path / COMMANDS_FILE
    path.write_text("".join(f"cmd {i}\n" for i in range(20)))
    assert CommandHistory(path, max_entries=5).load() == [f"cmd {i}" for i in range(15, 20)]
    assert path.read_text().count("\n") == 5


def test_command_history_off(tmp_path):
    h = CommandHistory(None)
    h.append("ls")
    assert h.load() == []
