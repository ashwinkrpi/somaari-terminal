import os

from somaari_terminal import envfile


def test_loads_only_known_keys(tmp_path, monkeypatch):
    monkeypatch.delenv("OTHER_SECRET", raising=False)
    env = tmp_path / ".env"
    env.write_text("TYPESAFE_API_KEY=abc\nOTHER_SECRET=nope\nOPENROUTER_API_KEY=\n")
    assert envfile.load_api_keys([env]) == ["TYPESAFE_API_KEY"]
    assert os.environ["TYPESAFE_API_KEY"] == "abc"
    assert "OTHER_SECRET" not in os.environ
    assert "OPENROUTER_API_KEY" not in os.environ


def test_environment_wins_and_first_file_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env")
    a, b = tmp_path / "a.env", tmp_path / "b.env"
    a.write_text("ANTHROPIC_API_KEY=file-a\nTYPESAFE_API_KEY=first\n")
    b.write_text("TYPESAFE_API_KEY=second\n")
    envfile.load_api_keys([a, b])
    assert os.environ["ANTHROPIC_API_KEY"] == "from-env"
    assert os.environ["TYPESAFE_API_KEY"] == "first"


def test_missing_files_ignored(tmp_path):
    assert envfile.load_api_keys([tmp_path / "nope.env"]) == []


def test_default_locations(isolated_home):
    files = envfile.default_env_files()
    assert files[0] == envfile.REPO_ENV_FILE and files[0].name == ".env"
    assert files[1] == isolated_home / ".config" / "somaari-terminal" / ".env"


def test_missing_api_keys_names_only(tmp_path):
    a, b = tmp_path / "a.env", tmp_path / "b.env"
    a.write_text("TYPESAFE_API_KEY=secret-value\nOPENROUTER_API_KEY=\n")
    b.write_text("ANTHROPIC_API_KEY=  \nOPENROUTER_API_KEY=other\n")
    missing = envfile.missing_api_keys([a, b, tmp_path / "nope.env"])
    assert missing == ["ANTHROPIC_API_KEY"]


def test_missing_api_keys_all_when_no_files(tmp_path):
    assert envfile.missing_api_keys([tmp_path / "nope.env"]) == sorted(envfile.PRIVATE_ENV_KEYS)
