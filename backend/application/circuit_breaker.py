import random
import time


class CircuitBreaker:
    """closed -> (кілька помилок) -> open -> (пауза) -> half_open -> closed або знову open."""

    def __init__(self, failures: int = 2, base_delay: float = 2.0,
                 max_delay: float = 30.0, clock=time.monotonic) -> None:
        self.threshold = failures
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._clock = clock
        self._failures = 0
        self._opens = 0
        self._retry_at: float | None = None

    @property
    def state(self) -> str:
        if self._retry_at is None:
            return "closed"
        return "open" if self._clock() < self._retry_at else "half_open"

    def allow(self) -> bool:
        return self.state != "open"

    def success(self) -> None:
        self._failures = 0
        self._opens = 0
        self._retry_at = None

    def failure(self) -> None:
        self._failures += 1
        if self.state == "half_open" or self._failures >= self.threshold:
            # Експоненційна пауза + jitter, щоб повтори не били в одну мить
            delay = min(self.max_delay, self.base_delay * 2 ** self._opens)
            self._retry_at = self._clock() + delay * random.uniform(0.8, 1.2)
            self._opens += 1
