"""Getting past the bot protection in front of letterboxd.com (web mode only).

letterboxd.com sits behind Cloudflare. Plain HTTP requests from a container usually get a
"Just a moment..." challenge page instead of the real page, and the sign-in page is always
challenged. A *solver* is a separate service that opens the page in a real browser, passes
the challenge, and hands back the resulting cookies (``cf_clearance`` and friends) plus the
browser's User-Agent. Plexboxd then sends its own requests with those cookies and that exact
User-Agent, which Cloudflare accepts for a while, and asks the solver again when they stop
working.

Supported: anything that speaks the FlareSolverr v1 API, e.g.
  - FlareSolverr   https://github.com/FlareSolverr/FlareSolverr
  - Byparr         https://github.com/ThePhaseless/Byparr (drop-in compatible)
Point ``FLARESOLVERR_URL`` at it (e.g. http://flaresolverr:8191).

Two ways to use it (``LETTERBOXD_VIA_SOLVER``):
  - ``challenge`` (default): only to clear a challenge; everything else is a direct request.
  - ``all``: every Letterboxd request goes through the solver's browser. Slower, but works
    when Cloudflare won't accept direct requests even with the clearance cookie.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from html import unescape
from urllib.parse import urlencode

import httpx

log = logging.getLogger("plexboxd.solver")

CHALLENGE_MARKERS = ("just a moment", "cf-chl", "challenge-platform", "cf_chl_opt", "turnstile",
                     "attention required! | cloudflare", "cf-error-details")


class SolverError(Exception):
    pass


class Blocked(SolverError):
    """Cloudflare challenged the request and no solver was available (or it failed)."""


@dataclass
class Solution:
    cookies: dict[str, str]
    user_agent: str
    status: int = 200
    html: str = ""
    url: str = ""


def looks_like_challenge(status: int, headers: httpx.Headers | dict, body: str) -> bool:
    """Was this response a Cloudflare challenge/block page rather than the real page?"""
    h = {k.lower(): v for k, v in dict(headers).items()}
    if h.get("cf-mitigated", "").lower() == "challenge":
        return True
    if status in (403, 429, 503):
        low = (body or "")[:20000].lower()
        if "cloudflare" in low or any(m in low for m in CHALLENGE_MARKERS):
            return True
    return False


def extract_json_from_html(html: str) -> str:
    """A browser shows a JSON response wrapped in <pre>...</pre>; unwrap it."""
    m = re.search(r"<pre[^>]*>(.*?)</pre>", html or "", flags=re.S | re.I)
    return unescape(m.group(1)) if m else (html or "")


class NoSolver:
    """Placeholder when FLARESOLVERR_URL isn't set."""
    url = ""

    @property
    def configured(self) -> bool:
        return False

    async def get(self, url: str, cookies: dict[str, str] | None = None) -> Solution:
        raise Blocked("letterboxd.com asked for a Cloudflare challenge and no solver is configured. "
                      "Run FlareSolverr (or Byparr) and set FLARESOLVERR_URL in your .env file.")

    async def post(self, url: str, data: dict, cookies: dict[str, str] | None = None) -> Solution:
        raise Blocked("No solver is configured (FLARESOLVERR_URL).")

    async def close(self) -> None:
        pass


@dataclass
class FlareSolverr:
    """Client for the FlareSolverr v1 JSON API (POST {url}/v1)."""
    url: str
    max_timeout_ms: int = 60000
    transport: httpx.AsyncBaseTransport | None = None
    _http: httpx.AsyncClient = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.url = self.url.strip().rstrip("/")
        if not self.url.endswith("/v1"):
            self.url += "/v1"
        self._http = httpx.AsyncClient(timeout=self.max_timeout_ms / 1000 + 15, transport=self.transport)

    @property
    def configured(self) -> bool:
        return bool(self.url)

    async def close(self) -> None:
        await self._http.aclose()

    async def _cmd(self, body: dict) -> Solution:
        try:
            r = await self._http.post(self.url, json={"maxTimeout": self.max_timeout_ms, **body})
        except httpx.HTTPError as e:
            raise SolverError(f"Couldn't reach the solver at {self.url}: {e}") from e
        try:
            data = r.json()
        except ValueError:
            raise SolverError(f"Solver returned something that isn't JSON (HTTP {r.status_code}).")
        if data.get("status") != "ok":
            raise Blocked(f"Solver couldn't pass the challenge: {data.get('message') or data}")
        sol = data.get("solution") or {}
        cookies = {c["name"]: c["value"] for c in sol.get("cookies") or [] if c.get("name")}
        return Solution(cookies=cookies, user_agent=sol.get("userAgent") or "",
                        status=int(sol.get("status") or 200), html=sol.get("response") or "",
                        url=sol.get("url") or body.get("url", ""))

    @staticmethod
    def _cookie_list(cookies: dict[str, str] | None, domain: str = "letterboxd.com") -> list[dict]:
        return [{"name": k, "value": v, "domain": domain} for k, v in (cookies or {}).items()]

    async def get(self, url: str, cookies: dict[str, str] | None = None) -> Solution:
        log.info("Asking the solver to open %s", url)
        return await self._cmd({"cmd": "request.get", "url": url, "cookies": self._cookie_list(cookies)})

    async def post(self, url: str, data: dict, cookies: dict[str, str] | None = None) -> Solution:
        log.info("Asking the solver to post to %s", url)
        return await self._cmd({"cmd": "request.post", "url": url, "postData": urlencode(data, doseq=True),
                                "cookies": self._cookie_list(cookies)})


def make_solver(url: str | None, transport: httpx.AsyncBaseTransport | None = None) -> FlareSolverr | NoSolver:
    url = (url or "").strip()
    return FlareSolverr(url, transport=transport) if url else NoSolver()
