"""A standing problem is logged when it starts, when it changes and now and then - not on every retry."""
import logging

from bot import lognews


def test_the_same_reason_is_news_once_then_again_later(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(lognews.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(lognews, "_last", {})
    assert lognews.news("k", "disk full") and not lognews.news("k", "disk full")
    assert lognews.news("other", "disk full")
    assert lognews.news("k", "no network"), "a different reason is news"
    now[0] += lognews.AGAIN_S
    assert lognews.news("k", "no network"), "a problem that lasts stays visible"
    lognews.over("k")
    assert lognews.news("k", "no network"), "a problem that came back is news"


def test_a_hub_that_will_not_start_is_logged_once(monkeypatch, caplog):
    from bot.modelmistress import supervisor

    def fail():
        raise RuntimeError("no such program")

    monkeypatch.setattr(lognews, "_last", {})
    monkeypatch.setattr(supervisor, "_state", dict(supervisor._state, last_start=0.0, next_try=0.0, up=None))
    monkeypatch.setattr(supervisor.client, "find", lambda refresh=False: None)
    monkeypatch.setattr(supervisor.guard, "hub_processes", lambda home: [])
    monkeypatch.setattr(supervisor, "autostart_enabled", lambda: True)
    monkeypatch.setattr(supervisor, "_sandboxed", lambda: None)
    monkeypatch.setattr(supervisor, "_start", fail)
    with caplog.at_level(logging.WARNING, logger=supervisor.logger.name):
        for _ in range(4):
            supervisor._state.update(last_start=0.0, next_try=0.0)
            supervisor.tick()
    said = [r.getMessage() for r in caplog.records if r.name == supervisor.logger.name]      # other loggers may speak too
    assert len(said) == 1 and "no such program" in said[0]
