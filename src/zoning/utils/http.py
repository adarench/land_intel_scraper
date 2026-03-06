from __future__ import annotations

import time
from collections import defaultdict
from urllib.parse import urlparse

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from zoning.config.settings import get_settings


class HttpClient:
    def __init__(self):
        self.settings = get_settings()
        self._last_request_at: dict[str, float] = defaultdict(float)
        self._client = httpx.Client(
            timeout=self.settings.http_timeout_seconds,
            headers={"User-Agent": self.settings.http_user_agent},
            follow_redirects=True,
        )

    def _rate_limit(self, url: str) -> None:
        domain = urlparse(url).netloc
        elapsed = time.time() - self._last_request_at[domain]
        sleep_for = self.settings.rate_limit_per_domain_seconds - elapsed
        if sleep_for > 0:
            time.sleep(sleep_for)
        self._last_request_at[domain] = time.time()

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=8))
    def get(self, url: str) -> httpx.Response:
        self._rate_limit(url)
        return self._client.get(url)
