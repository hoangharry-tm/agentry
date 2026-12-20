import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import apply_sets  # noqa: E402


def test_same_handles_stored_types():
    assert apply_sets.same("gpt-6.2-sol", "gpt-6.2-sol")
    assert apply_sets.same(4, "4") and apply_sets.same(True, "true")
    assert apply_sets.same(["100000000000000001"], '["100000000000000001"]')
    assert apply_sets.same([{"provider": "openrouter", "model": "m"}], '[{"provider": "openrouter", "model": "m"}]')
    assert apply_sets.same("1,2", "1,2")
    assert not apply_sets.same(None, "x") and not apply_sets.same("low", "medium")


def test_read_sets_and_env_sets(tmp_path):
    (tmp_path / "c.sets").write_text("# c\nmodel.default = x\n\nstt.enabled = true\n")
    (tmp_path / "e.sets").write_text("# e\nA=1\nB=[\"x:y\"]\n")
    assert apply_sets.read_sets(tmp_path / "c.sets") == [("model.default", "x"), ("stt.enabled", "true")]
    assert apply_sets.read_env_sets(tmp_path / "e.sets") == [("A", "1"), ("B", '["x:y"]')]
    assert apply_sets.read_sets(tmp_path / "missing") == []


def test_apply_env_dedupes_and_keeps_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(apply_sets, "HOME", tmp_path)
    env = tmp_path / ".env"
    env.write_text("SECRET=abc\nA=old\nA=old2\n")
    env.chmod(0o600)
    apply_sets.apply_env("default", tmp_path, [("A", "new")])
    assert env.read_text().splitlines() == ["SECRET=abc", "A=new"]
    assert env.stat().st_mode & 0o777 == 0o600


def test_read_names_and_apply_plugins(tmp_path, monkeypatch):
    f = tmp_path / "plugins.txt"
    f.write_text("# c\nalpha\n\nbeta  # trailing\n")
    assert apply_sets.read_names(f) == ["alpha", "beta"]
    assert apply_sets.read_names(tmp_path / "missing") == []

    home = tmp_path / "home"
    (home / "plugins" / "beta").mkdir(parents=True)
    (home / "plugins" / "gamma").mkdir(parents=True)
    (home / "config.yaml").write_text("plugins:\n  enabled: [gamma]\n")
    calls = []

    class R:
        returncode = 0

    monkeypatch.setattr(apply_sets, "hermes", lambda p, *a: (calls.append(a), R())[1])
    apply_sets.apply_plugins("career-scout", home, ["alpha", "beta", "gamma"])
    assert calls == [("plugins", "install", "alpha", "--enable", "--yes-deps"), ("plugins", "enable", "beta")]
