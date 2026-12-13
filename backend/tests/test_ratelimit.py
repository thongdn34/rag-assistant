from app.core.ratelimit import WINDOW_SECONDS, RateLimiter


def test_blocks_above_the_limit_and_recovers_after_the_window() -> None:
    now = [0.0]
    limiter = RateLimiter(clock=lambda: now[0])
    assert [limiter.hit("a", 2) for _ in range(2)] == [None, None]
    now[0] = 10.0
    assert limiter.hit("a", 2) == 50
    assert limiter.hit("b", 2) is None, "keys are independent"
    now[0] = WINDOW_SECONDS
    assert limiter.hit("a", 2) is None


def test_zero_turns_the_limit_off() -> None:
    limiter = RateLimiter()
    assert all(limiter.hit("a", 0) is None for _ in range(100))
