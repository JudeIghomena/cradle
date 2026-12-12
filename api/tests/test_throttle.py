from cradle.core.throttle import SlidingWindow


def test_blocks_after_the_limit_per_key():
    limiter = SlidingWindow(limit=2, window_seconds=60)
    assert [limiter.allow("a") for _ in range(3)] == [True, True, False]
    assert limiter.allow("b") is True


def test_a_flood_of_new_keys_does_not_reset_an_active_key():
    limiter = SlidingWindow(limit=1, window_seconds=60, max_keys=3)
    assert limiter.allow("attacker") is True
    for i in range(2):
        limiter.allow(f"flood-{i}")
    assert limiter.allow("attacker") is False  # still counted, and now the most recently seen key
    for i in range(2, 4):
        limiter.allow(f"flood-{i}")
    assert limiter.allow("attacker") is False
    assert len(limiter._hits) <= 3


def test_hits_expire_after_the_window(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("cradle.core.throttle.time.monotonic", lambda: now[0])
    limiter = SlidingWindow(limit=1, window_seconds=10)
    assert limiter.allow("a") is True
    assert limiter.allow("a") is False
    now[0] += 11
    assert limiter.allow("a") is True
