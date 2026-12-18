"""Demo mode wiring on the SDK options (constructs Brain; never connects)."""
from pathlib import Path

import pytest

pytest.importorskip("claude_agent_sdk")

REPO = Path(__file__).resolve().parent.parent


def _cfg(demo: bool):
    from zero.config import load_config
    cfg = load_config(str(REPO / "config.toml"))
    cfg.demo.enabled = demo
    return cfg


def test_demo_options_are_read_only_and_memory_free(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(REPO)
    import zero.brain as brain

    def boom():
        raise AssertionError("profile must not be built in demo mode")
    monkeypatch.setattr(brain, "build_user_profile", boom)
    monkeypatch.setattr(brain, "build_memory_mcp", lambda store: boom())

    b = brain.Brain(_cfg(True), store=None, confirm_aloud=lambda q: False)
    o = b._options
    assert set(o.allowed_tools) == {"Read", "Glob", "Grep", "WebSearch"}
    for t in ("Bash", "Write", "Edit", "WebFetch", "mcp__memory__recall",
              "mcp__memory__remember"):
        assert t in o.disallowed_tools
    assert not o.mcp_servers
    assert "DEMO MODE" in o.system_prompt
    assert "About Ahmad" not in o.system_prompt
    assert "whisky-os-state" not in o.system_prompt
    if hasattr(o, "setting_sources"):
        assert o.setting_sources == []


def test_full_mode_keeps_tools_and_alias_model(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(REPO)
    import zero.brain as brain
    monkeypatch.setattr(brain, "build_user_profile", lambda: "")
    monkeypatch.setattr(brain, "build_memory_mcp", lambda store: {"type": "sdk"})
    b = brain.Brain(_cfg(False), store=None, confirm_aloud=lambda q: False)
    assert "Bash" in b._options.allowed_tools
    assert b._options.model == "sonnet"


def test_model_switch_failure_is_logged(monkeypatch, caplog):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(REPO)
    import zero.brain as brain
    monkeypatch.setattr(brain, "build_user_profile", lambda: "")
    monkeypatch.setattr(brain, "build_memory_mcp", lambda store: {"type": "sdk"})
    b = brain.Brain(_cfg(False), store=None, confirm_aloud=lambda q: False)

    class FakeClient:
        async def __aenter__(self): return self
        async def set_model(self, m): raise RuntimeError("bad model")
        async def query(self, p): pass
        async def receive_response(self):
            return
            yield  # pragma: no cover

    b._client = FakeClient()
    with caplog.at_level("WARNING", logger="zero.brain"):
        assert b.ask("please think hard about this") == ""   # routes to opus
    assert any("model switch" in r.getMessage() for r in caplog.records)
