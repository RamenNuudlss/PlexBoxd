"""Letterboxd side, *web mode*: no API access needed.

Plexboxd talks to letterboxd.com the way your browser does, signed in as you:

  - sign in with your browser's letterboxd.com cookies (pasted into the dashboard), or with
    your username and password (sent straight to letterboxd.com's own sign-in form);
  - finds a film's numeric id from letterboxd.com/tmdb/<id>/ (or /imdb/<id>/);
  - reads your diary from your public RSS feed, letterboxd.com/<you>/rss/;
  - logs and updates diary entries through the site's diary form, POST /s/save-diary-entry.

These are the site's internal pages and forms, not a supported API: Letterboxd can change
them at any time, and using them is on you. Cloudflare sits in front of the site, so a
solver (see solver.py / FLARESOLVERR_URL) is normally needed too.

Stored state (one JSON blob, saved through the callbacks you pass in):
  {"cookies": {name: value}, "user_agent": str, "username": str, "solved_at": int}
"""

from __future__ import annotations

import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from html import unescape
from datetime import date
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

from . import __version__
from .letterboxd import DiaryEntry, Film, LetterboxdError, NotSignedIn
from .solver import Blocked, FlareSolverr, NoSolver, SolverError, extract_json_from_html, looks_like_challenge

log = logging.getLogger("plexboxd.letterboxd.web")

BASE = "https://letterboxd.com"
DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")
CSRF_COOKIE = "com.xk72.webparts.csrf"
SIGNED_IN_AS_COOKIE = "letterboxd.signed.in.as"
SESSION_COOKIES = ("letterboxd.user.CURRENT", SIGNED_IN_AS_COOKIE)
RSS_NS = {"letterboxd": "https://letterboxd.com", "tmdb": "https://themoviedb.org"}

StateLoader = Callable[[], dict | None]
StateSaver = Callable[[dict | None], None]


class NotConfigured(LetterboxdError):
    """Kept for symmetry with the API client; web mode has nothing to configure."""


# ---- pure helpers (unit tested) -------------------------------------------------

def parse_cookie_header(text: str) -> dict[str, str]:
    """'a=1; b=2' (as copied from the browser's Cookie header) -> {'a': '1', 'b': '2'}.

    Also accepts one cookie per line, and a Netscape cookies.txt export.
    """
    out: dict[str, str] = {}
    text = (text or "").strip()
    if not text:
        return out
    if text.startswith("Cookie:"):
        text = text[len("Cookie:"):]
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:  # cookies.txt: domain, flag, path, secure, expiry, name, value
            out[parts[5].strip()] = parts[6].strip()
            continue
        for piece in line.split(";"):
            if "=" in piece:
                k, v = piece.split("=", 1)
                k, v = k.strip(), v.strip()
                if k:
                    out[k] = v
    return out


def slug_from_url(url: str) -> str | None:
    m = re.search(r"/film/([^/?#]+)/?", url or "")
    return m.group(1) if m else None


def parse_film_page(html: str, url: str) -> Film | None:
    """Pull the numeric film id (and name/year) out of a letterboxd.com/film/<slug>/ page.

    Preferred: the short LID from the production:identifier meta tag (used by the diary API).
    Fallbacks expose the numeric id as "film:<id>" in a few places:
      <meta name="production:identifier" content="{&quot;lid&quot;:&quot;2a9q&quot;,&quot;uid&quot;:&quot;film:51568&quot;,...}">
      data.viewingable.uid = 'film:51568';        (window.__BXD_DATA script)
      data-production-uid="film:51568"            (backdrop wrapper)
    Older layouts used data-film-id="51568" on the poster.
    """
    html = html or ""
    film_id = None
    m = re.search(r'<meta\s+name="production:identifier"\s+content="([^"]*)"', html)
    if m:
        ident = unescape(m.group(1))
        lm = re.search(r'"lid"\s*:\s*"([A-Za-z0-9]+)"', ident)
        if lm:
            film_id = lm.group(1)  # the short LID (boxd.it/<lid>) is what the diary API wants
        else:
            um = re.search(r'"uid"\s*:\s*"film:(\d+)"', ident)
            if um:
                film_id = um.group(1)
    if not film_id:
        # the share box / canonical short link: https://boxd.it/<lid>
        m = re.search(r'boxd\.it/([A-Za-z0-9]+)', html)
        if m:
            film_id = m.group(1)
    if not film_id:
        m = re.search(r"viewingable\.uid\s*=\s*'film:(\d+)'", html)
        if m:
            film_id = m.group(1)
    if not film_id:
        m = re.search(r'data-production-uid="film:(\d+)"', html)
        if m:
            film_id = m.group(1)
    if not film_id:
        m = re.search(r'data-film-id="(\d+)"', html)
        if m:
            film_id = m.group(1)
    if not film_id:
        return None
    slug = slug_from_url(url)
    og_url = re.search(r'<meta\s+property="og:url"\s+content="([^"]*)"', html)
    if not slug and og_url:
        slug = slug_from_url(og_url.group(1))
    name = year = None
    og = re.search(r'<meta\s+property="og:title"\s+content="([^"]*)"', html)
    if og:
        title = unescape(og.group(1)).strip()
        ym = re.match(r"^(.*)\s\((\d{4})\)$", title)
        if ym:
            name, year = ym.group(1), int(ym.group(2))
        else:
            name = title
    tm = re.search(r'themoviedb\.org/movie/(\d+)', html)
    return Film(film_id=film_id, slug=slug, url=f"{BASE}/film/{slug}/" if slug else url,
                name=name, year=year, tmdb_id=tm.group(1) if tm else None)


def parse_rss(xml_text: str) -> list[DiaryEntry]:
    """Diary entries from letterboxd.com/<user>/rss/ (newest first, ~50 entries)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise LetterboxdError(f"Couldn't read your Letterboxd RSS feed: {e}")
    entries: list[DiaryEntry] = []
    for item in root.iter("item"):
        watched = item.findtext("letterboxd:watchedDate", namespaces=RSS_NS)
        if not watched:
            continue  # lists and other non-diary items
        try:
            d = date.fromisoformat(watched.strip()[:10])
        except ValueError:
            continue
        guid = (item.findtext("guid") or "").strip()
        gm = re.search(r"(\d+)\s*$", guid)
        rewatch = (item.findtext("letterboxd:rewatch", namespaces=RSS_NS) or "").strip().lower() == "yes"
        tmdb = (item.findtext("tmdb:movieId", namespaces=RSS_NS) or "").strip() or None
        entries.append(DiaryEntry(entry_id=gm.group(1) if gm else None, film_id=None, watched_date=d,
                                  rewatch=rewatch, tmdb_id=tmdb, url=(item.findtext("link") or "").strip() or None))
    return entries


def build_log_entry(*, lid: str, watched: date, rating10: int | None, review: str | None, spoilers: bool,
                    rewatch: bool) -> dict:
    """Body for POST /api/v0/production-log-entries, as the site's own log form sends it (Dec 2025):
    {"productionId": "<lid>", "diaryDetails": {"diaryDate": "2026-12-05", "rewatch": true},
     "tags": [], "rating": 0.5-5 (stars, half steps), "like": false, review fields when there is a review}
    """
    body: dict[str, Any] = {
        "productionId": lid,
        "diaryDetails": {"diaryDate": watched.isoformat(), "rewatch": bool(rewatch)},
        "tags": [],
        "like": False,
    }
    if rating10:
        body["rating"] = max(1, min(10, int(rating10))) / 2
    if review:
        body["review"] = {"text": review, "containsSpoilers": bool(spoilers)}
    return body


def build_log_entry_update(*, watched: date, rating10: int | None, review: str | None, spoilers: bool,
                           rewatch: bool) -> dict:
    """Body for PATCH /api/v0/production-log-entry/<entry lid>: same as creation, minus productionId."""
    body = build_log_entry(lid="", watched=watched, rating10=rating10, review=review, spoilers=spoilers,
                           rewatch=rewatch)
    body.pop("productionId", None)
    body["privacyPolicy"] = None
    return body


def entry_lid_from_page(html: str, film_lid: str | None = None) -> str | None:
    """A diary entry's short id (boxd.it/<lid>) from its own page; the film's own short link is skipped."""
    for m in re.finditer(r'boxd\.it/([A-Za-z0-9]+)', html or ""):
        lid = m.group(1)
        if film_lid and lid == film_lid:
            continue
        return lid
    return None


def build_diary_form(*, film_id: str, watched: date, rating10: int | None, review: str | None,
                     spoilers: bool, rewatch: bool, viewing_id: str | None = None) -> dict[str, str]:
    """Legacy /s/save-diary-entry form (kept for reference; the site now uses build_log_entry)."""
    uid = str(film_id) if str(film_id).startswith("film:") else f"film:{film_id}"
    form = {"viewingableUid": uid, "viewingableType": "film", "specifiedDate": "true",
            "viewingDateStr": watched.isoformat(), "rewatch": "true" if rewatch else "false"}
    if viewing_id:
        form["viewingId"] = str(viewing_id)
    if rating10:
        form["rating"] = str(max(1, min(10, int(rating10))))
    if review:
        form["review"] = review
        form["containsSpoilers"] = "true" if spoilers else "false"
    return form


def username_from_cookies(cookies: dict[str, str]) -> str | None:
    u = (cookies.get(SIGNED_IN_AS_COOKIE) or "").strip().strip('"')
    return u or None


# ---- client ------------------------------------------------------------------------------

class LetterboxdWebClient:
    mode = "web"

    def __init__(self, load_state: StateLoader, save_state: StateSaver, solver: FlareSolverr | NoSolver,
                 *, via_solver: str = "challenge", proxy: str | None = None, timeout: float = 30.0,
                 login_username: str | None = None, login_password: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        self._load = load_state
        self._save = save_state
        self.solver = solver
        self.via_solver = "all" if via_solver == "all" else "challenge"
        self._login = (login_username or "", login_password or "")
        self._http = httpx.AsyncClient(timeout=timeout, transport=transport, follow_redirects=False,
                                       proxy=proxy or None)

    async def close(self) -> None:
        await self._http.aclose()
        await self.solver.close()

    # ---- state -----------------------------------------------------------------------
    @property
    def configured(self) -> bool:
        return True  # nothing to configure: no API keys in web mode

    def _state(self) -> dict:
        return dict(self._load() or {})

    def _cookies(self) -> dict[str, str]:
        return dict(self._state().get("cookies") or {})

    def _user_agent(self) -> str:
        return self._state().get("user_agent") or DEFAULT_UA

    def _update(self, *, cookies: dict[str, str] | None = None, **fields: Any) -> None:
        st = self._state()
        if cookies:
            merged = dict(st.get("cookies") or {})
            merged.update({k: v for k, v in cookies.items() if v is not None})
            st["cookies"] = merged
        st.update(fields)
        self._save(st)

    def signed_in(self) -> bool:
        c = self._cookies()
        return any(c.get(k) for k in SESSION_COOKIES)

    def sign_out(self) -> None:
        self._save(None)

    @property
    def username(self) -> str | None:
        return self._state().get("username") or username_from_cookies(self._cookies())

    @property
    def solver_configured(self) -> bool:
        return self.solver.configured

    # ---- signing in --------------------------------------------------------------------
    async def sign_in_with_cookies(self, cookie_text: str, username: str | None = None) -> dict:
        cookies = parse_cookie_header(cookie_text)
        if not any(cookies.get(k) for k in SESSION_COOKIES):
            raise NotSignedIn("Those cookies don't include a Letterboxd sign-in. Copy the whole Cookie header "
                              f"from a request to letterboxd.com while signed in (it should contain {SESSION_COOKIES[0]}).")
        self._save({"cookies": cookies, "user_agent": self._user_agent(),
                    "username": (username or "").strip().lstrip("@") or username_from_cookies(cookies)})
        return await self.me()

    async def sign_in_with_password(self, username: str, password: str) -> dict:
        """Post to letterboxd.com's own sign-in form. The password is used once and never stored."""
        username = username.strip().lstrip("@")
        if not (username and password):
            raise NotSignedIn("Enter your Letterboxd username and password.")
        self._save({"cookies": {}, "user_agent": self._user_agent(), "username": username})
        if self.solver.configured:
            await self._solve(f"{BASE}/sign-in/")  # the sign-in page is always challenged
        csrf = await self._csrf()
        r = await self._request("POST", "/user/login.do",
                                data={"__csrf": csrf, "username": username, "password": password, "remember": "true"},
                                check_signed_in=False)
        data = _json_or_none(r)
        ok = bool(data and str(data.get("result", "")).lower() in ("success", "true"))
        if not ok or not self.signed_in():
            self._save(None)
            msg = ", ".join(str(m) for m in (data or {}).get("messages") or []) or f"HTTP {r.status_code}"
            raise NotSignedIn(f"Letterboxd didn't accept the sign-in ({msg}). If you use two-factor sign-in, "
                              "paste your browser cookies instead.")
        self._update(username=username)
        return await self.me()

    async def _auto_relogin(self) -> bool:
        u, p = self._login
        if not (u and p):
            return False
        try:
            await self.sign_in_with_password(u, p)
            return True
        except LetterboxdError as e:
            log.warning("Automatic Letterboxd re-sign-in failed: %s", e)
            return False

    # ---- low-level requests ----------------------------------------------------------
    async def _solve(self, url: str) -> None:
        """Ask the solver to pass the Cloudflare challenge and keep the cookies + User-Agent it got."""
        sol = await self.solver.get(url, cookies=self._cookies())
        self._update(cookies=sol.cookies, user_agent=sol.user_agent or self._user_agent(),
                     solved_at=int(time.time()))
        log.info("Cloudflare challenge passed; got %d cookie(s)", len(sol.cookies))

    def _headers(self, post: bool) -> dict[str, str]:
        # Cookies are sent as one explicit header (we keep the jar ourselves, in the database).
        h = {"User-Agent": self._user_agent(), "Referer": f"{BASE}/",
             "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
             "Accept-Language": "en-US,en;q=0.9",
             "Cookie": "; ".join(f"{k}={v}" for k, v in self._cookies().items())}
        if post:
            h.update({"Origin": BASE, "X-Requested-With": "XMLHttpRequest"})
        return h

    async def _request(self, method: str, path: str, *, data: dict | None = None, json_body: Any = None,
                       headers: dict[str, str] | None = None, check_signed_in: bool = True,
                       _retry: bool = True) -> httpx.Response:
        url = path if path.startswith("http") else f"{BASE}{path}"
        if self.via_solver == "all" and json_body is None:
            r = await self._via_solver(method, url, data)
        else:
            # JSON API calls always go direct: the solver can only submit url-encoded forms.
            r = await self._fetch(method, url, data, json_body=json_body, extra_headers=headers)
            if looks_like_challenge(r.status_code, r.headers, r.text):
                if not _retry:
                    raise Blocked("Cloudflare is still challenging requests after the solver ran. Try "
                                  "LETTERBOXD_VIA_SOLVER=all, or check that Plexboxd and the solver share the "
                                  "same public IP address.")
                await self._solve(url if method == "GET" else f"{BASE}/")
                return await self._request(method, path, data=data, json_body=json_body, headers=headers,
                                           check_signed_in=check_signed_in, _retry=False)
        if check_signed_in and self._looks_signed_out(r):
            if _retry and await self._auto_relogin():
                return await self._request(method, path, data=data, json_body=json_body, headers=headers,
                                           check_signed_in=check_signed_in, _retry=False)
            raise NotSignedIn("Your Letterboxd session has expired. Sign in to Letterboxd again from the dashboard.")
        return r

    async def _fetch(self, method: str, url: str, data: dict | None, *, json_body: Any = None,
                     extra_headers: dict[str, str] | None = None) -> httpx.Response:
        """One request, following redirects by hand so every hop carries our cookie jar and User-Agent
        (httpx drops a hand-made Cookie header on redirects)."""
        history: list[httpx.Response] = []
        for _ in range(8):
            headers = self._headers(post=method != "GET")
            if json_body is not None:
                headers["Accept"] = "application/json"
            headers.update(extra_headers or {})
            try:
                r = await self._http.request(method, url, data=data, json=json_body, headers=headers)
            except httpx.HTTPError as e:
                raise LetterboxdError(f"Couldn't reach letterboxd.com: {e}") from e
            new_cookies = _set_cookies(r)
            if new_cookies:
                self._update(cookies=new_cookies)
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                history.append(r)
                url = str(r.url.join(r.headers["location"]))
                if r.status_code in (301, 302, 303):
                    method, data, json_body = "GET", None, None
                continue
            r.history = history
            return r
        raise LetterboxdError("letterboxd.com redirected too many times.")

    async def _via_solver(self, method: str, url: str, data: dict | None) -> httpx.Response:
        try:
            sol = (await self.solver.post(url, data or {}, cookies=self._cookies()) if method != "GET"
                   else await self.solver.get(url, cookies=self._cookies()))
        except SolverError:
            raise
        self._update(cookies=sol.cookies, user_agent=sol.user_agent or self._user_agent(), solved_at=int(time.time()))
        body = sol.html
        if method != "GET" or "/rss/" in url:
            body = extract_json_from_html(body) if "<pre" in body[:2000].lower() else body
        return httpx.Response(sol.status, text=body, request=httpx.Request(method, sol.url or url))

    def _looks_signed_out(self, r: httpx.Response) -> bool:
        if r.status_code in (401,):
            return True
        final = str(r.url or "")
        if "/sign-in" in final or "/user/login" in final:
            return True
        if not self.signed_in():
            return True
        return False

    async def _csrf(self) -> str:
        token = self._cookies().get(CSRF_COOKIE)
        if not token:
            await self._request("GET", "/", check_signed_in=False)
            token = self._cookies().get(CSRF_COOKIE)
        if not token:
            raise LetterboxdError("letterboxd.com didn't hand out a CSRF token; the site may have changed, or "
                                  "Cloudflare is blocking the request.")
        return token

    async def _post_form(self, path: str, form: dict[str, str]) -> dict:
        form = {"__csrf": await self._csrf(), **form}
        log.info("POST %s fields=%s", path, {k: (v if k not in ("review", "__csrf") else f"<{len(v)} chars>")
                                              for k, v in form.items()})
        r = await self._request("POST", path, data=form)
        ctype = r.headers.get("content-type", "?")
        log.info("POST %s -> HTTP %s, final URL %s, %s, %d bytes, redirects=%d", path, r.status_code, r.url, ctype,
                 len(r.content or b""), len(r.history))
        if r.status_code >= 400:
            raise LetterboxdError(f"letterboxd.com answered HTTP {r.status_code} to {path} (final URL {r.url}, "
                                  f"{ctype}): {(r.text or '')[:200]}")
        data = _json_or_none(r)
        if data is None:
            raise LetterboxdError(f"letterboxd.com didn't answer {path} with JSON; the site may have changed.")
        result = data.get("result")
        if result in (False, "error", "failure") or (data.get("messages") and not result):
            msgs = ", ".join(str(m) for m in data.get("messages") or []) or json.dumps(data)[:200]
            raise LetterboxdError(f"Letterboxd refused the diary entry: {msgs}")
        return data

    async def _api(self, method: str, path: str, body: Any, *, referer: str | None = None) -> dict:
        """Call one of the site's own JSON endpoints (/api/v0/...) the way its log form does."""
        headers = {"X-Csrf-Token": await self._csrf(), "Referer": referer or f"{BASE}/"}
        safe = {k: (v if k != "review" else "<review>") for k, v in body.items()} if isinstance(body, dict) else body
        log.info("%s %s body=%s", method, path, safe)
        r = await self._request(method, path, json_body=body, headers=headers)
        ctype = r.headers.get("content-type", "?")
        log.info("%s %s -> HTTP %s (%s, %d bytes)", method, path, r.status_code, ctype, len(r.content or b""))
        data = _json_or_none(r)
        if r.status_code >= 400:
            msg = _api_message(data) or (r.text or "")[:200]
            raise LetterboxdError(f"letterboxd.com answered HTTP {r.status_code} to {path}: {msg}")
        if data is None:
            raise LetterboxdError(f"letterboxd.com didn't answer {path} with JSON; the site may have changed.")
        return data

    # ---- the interface the sync engine uses (same as LetterboxdClient) ------------------
    async def me(self) -> dict:
        """Check the session really works and return {'id': username, 'username': username}."""
        if not self.signed_in():
            raise NotSignedIn("Not signed in to Letterboxd.")
        r = await self._request("GET", "/settings/")
        username = self.username
        text = r.text or ""
        if r.status_code != 200 or "/settings" not in str(r.url):
            raise NotSignedIn("letterboxd.com doesn't recognise this session. Sign in again.")
        if not username:
            m = re.search(r'name="username"\s+[^>]*value="([^"]+)"', text) or \
                re.search(r'data-person="([^"]+)"', text)
            username = m.group(1) if m else None
        if not username:
            raise NotSignedIn("Couldn't work out your Letterboxd username from the session. Enter it when you "
                              "paste your cookies.")
        if username.lower() not in text.lower():
            raise NotSignedIn("letterboxd.com doesn't recognise this session. Sign in again.")
        self._update(username=username)
        return {"id": username, "username": username, "displayName": username}

    async def resolve_film(self, tmdb_id: str | None, imdb_id: str | None) -> Film | None:
        for path in ([f"/tmdb/{tmdb_id}/"] if tmdb_id else []) + ([f"/imdb/{imdb_id}/"] if imdb_id else []):
            r = await self._request("GET", path, check_signed_in=False)
            if r.status_code == 404:
                continue
            if r.status_code >= 400:
                raise LetterboxdError(f"letterboxd.com answered HTTP {r.status_code} for {path}.")
            film = parse_film_page(r.text, str(r.url))
            if film:
                if tmdb_id and not film.tmdb_id:
                    film.tmdb_id = str(tmdb_id)
                return film
            # The page exists but we can't read its id: that's a Plexboxd problem, not a missing film,
            # so fail the watch (retryable) instead of skipping it as "no match".
            raise LetterboxdError(f"Found {r.url} but couldn't read the film id from the page "
                                  "(letterboxd.com changed its layout?). Please open an issue.")
        return None

    async def diary(self, member_id: str | None = None, per_page: int = 50) -> list[DiaryEntry]:
        username = member_id or self.username
        if not username:
            raise NotSignedIn("No Letterboxd username on file.")
        r = await self._request("GET", f"/{username}/rss/", check_signed_in=False)
        if r.status_code >= 400:
            raise LetterboxdError(f"Couldn't read letterboxd.com/{username}/rss/ (HTTP {r.status_code}).")
        return parse_rss(r.text)[:per_page]

    async def find_entry(self, member_id: str | None, film: Film | str, watched: date) -> str | None:
        """The diary entry id for this film on this date, from your RSS feed (newest ~50 entries)."""
        tmdb = film.tmdb_id if isinstance(film, Film) else None
        if not tmdb:
            return None
        best = None
        for e in await self.diary(member_id):
            if e.tmdb_id == str(tmdb):
                if e.watched_date == watched:
                    return e.entry_id
                best = best or e.entry_id
        return best

    async def _lid_for(self, film: Film) -> str:
        """The film's short LID. Films cached by an older Plexboxd carry the numeric film id instead; a real
        LID can be all digits too (Point Break is "2958"), so a digit-only id is simply re-read from the
        film page, and whatever LID the page states wins."""
        if film.film_id and not str(film.film_id).isdigit():
            return str(film.film_id)
        fresh = None
        if film.slug:
            r = await self._request("GET", f"/film/{film.slug}/", check_signed_in=False)
            if r.status_code < 400:
                fresh = parse_film_page(r.text, str(r.url))
        if not fresh and film.tmdb_id:
            fresh = await self.resolve_film(film.tmdb_id, None)
        if not fresh:
            raise LetterboxdError(f"Couldn't find the Letterboxd id for {film.name or film.slug}; retry later.")
        film.film_id = fresh.film_id
        return fresh.film_id

    async def create_entry(self, *, member_id: str | None, film: Film, watched: date, rating10: int | None,
                           review: str | None, spoilers: bool, rewatch: bool) -> str | None:
        lid = await self._lid_for(film)
        data = await self._api("POST", "/api/v0/production-log-entries",
                               build_log_entry(lid=lid, watched=watched, rating10=rating10, review=review,
                                               spoilers=spoilers, rewatch=rewatch),
                               referer=film.url or f"{BASE}/")
        entry_id = _entry_id_from(data)
        log.info("Log entry created; answer keys=%s id=%s", list(data)[:12], entry_id)
        if entry_id:
            return entry_id
        try:
            return await self.find_entry(member_id, film, watched)
        except LetterboxdError as e:
            log.warning("Logged %s but couldn't look up the new entry id: %s", film.name, e)
            return None

    async def entry_lid(self, entry_id: str, entry_url: str | None, film_lid: str | None = None) -> str:
        """The short id the edit API wants. Entries we created already carry it; ones found in the RSS feed
        carry the numeric id, so their page is read for the boxd.it short link."""
        if entry_id and not str(entry_id).isdigit():
            return str(entry_id)
        if not entry_url:
            # Look the entry up in the RSS feed to find its page.
            entry_url = next((e.url for e in await self.diary() if e.entry_id == str(entry_id) and e.url), None)
        if not entry_url:
            raise LetterboxdError("Can't update this entry: it's no longer in your recent diary feed.")
        r = await self._request("GET", entry_url, check_signed_in=False)
        if r.status_code >= 400:
            raise LetterboxdError(f"Couldn't open the diary entry page {entry_url} (HTTP {r.status_code}).")
        lid = entry_lid_from_page(r.text, film_lid)
        if not lid:
            raise LetterboxdError(f"Couldn't find the entry's id on {entry_url}; the site may have changed.")
        return lid

    async def update_entry(self, entry_id: str, *, rating10: int | None, review: str | None, spoilers: bool,
                           film_id: str | None = None, watched: date | None = None, rewatch: bool = False,
                           entry_url: str | None = None, **_ignored: Any) -> None:
        """Edit an existing diary entry the way the site's own edit form does:
        PATCH /api/v0/production-log-entry/<entry lid>."""
        if not watched:
            raise LetterboxdError("Can't update this entry: its watch date isn't on file.")
        lid = await self.entry_lid(entry_id, entry_url, film_id)
        await self._api("PATCH", f"/api/v0/production-log-entry/{lid}",
                        build_log_entry_update(watched=watched, rating10=rating10, review=review, spoilers=spoilers,
                                               rewatch=rewatch))


def _api_message(data: dict | None) -> str | None:
    if not data:
        return None
    for key in ("message", "error", "detail"):
        if data.get(key):
            return str(data[key])
    msgs = data.get("messages") or data.get("errors")
    if msgs:
        return ", ".join(str(m.get("message", m) if isinstance(m, dict) else m) for m in msgs)
    return None


def _entry_id_from(data: Any) -> str | None:
    """Find the new log entry's id in the API's answer, wherever it put it. The short id (lid) is
    preferred, since that's what the edit call wants."""
    if not isinstance(data, dict):
        return None
    for key in ("lid", "entryLid", "logEntryLid"):
        v = data.get(key)
        if v and isinstance(v, str):
            return v
    for key in ("id", "logEntryId", "viewingId", "diaryEntryId"):
        v = data.get(key)
        if v and isinstance(v, (str, int)):
            return str(v)
    for key in ("logEntry", "entry", "diaryEntry", "productionLogEntry", "data", "result"):
        found = _entry_id_from(data.get(key))
        if found:
            return found
    return None


def _set_cookies(r: httpx.Response) -> dict[str, str]:
    """Cookies set by one response (name -> value)."""
    out: dict[str, str] = {}
    for raw in r.headers.get_list("set-cookie"):
        first = raw.split(";", 1)[0]
        if "=" in first:
            k, v = first.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _json_or_none(r: httpx.Response) -> dict | None:
    text = (r.text or "").strip()
    if text.startswith("<") and "<pre" in text[:2000].lower():
        text = extract_json_from_html(text).strip()
    if not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


