import asyncio
import json
import time
from datetime import date, datetime
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from plexboxd import ui
from plexboxd.db import DB
from plexboxd.letterboxd import (DiaryEntry, Film, LetterboxdClient, LetterboxdError, NotConfigured, NotSignedIn,
                                 build_creation_request, build_update_request, entry_from_api, film_from_api,
                                 to_letterboxd_rating)
from plexboxd.plex import PlexError, PlexReview, _find_review_nodes, parse_guids, plex_rating_to_letterboxd
from plexboxd.sync import SyncEngine, is_duplicate, watch_date


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- Plex helpers

def test_parse_guids_modern_agent():
    meta = {"guid": "plex://movie/5d7768ba96b655001fdc0408",
            "Guid": [{"id": "imdb://tt0137523"}, {"id": "tmdb://550"}, {"id": "tvdb://123"}]}
    assert parse_guids(meta) == {"tmdb": "550", "imdb": "tt0137523", "plex": "5d7768ba96b655001fdc0408"}


def test_parse_guids_legacy_agent():
    assert parse_guids({"guid": "com.plexapp.agents.imdb://tt0111161?lang=en"})["imdb"] == "tt0111161"


@pytest.mark.parametrize("plex,lb", [(None, None), (0, None), (1, 1), (7, 7), (8.6, 9), (10, 10), (11, 10), ("x", None)])
def test_plex_rating_mapping(plex, lb):
    assert plex_rating_to_letterboxd(plex) == lb


def test_review_node_walk():
    data = {"activityFeed": {"nodes": [
        {"__typename": "ActivityWatchHistory", "userV2": {"id": "u1"}},
        {"__typename": "ActivityReview", "message": "Loved it", "userV2": {"id": "u1", "username": "me"}},
    ]}}
    nodes = _find_review_nodes(data)
    assert len(nodes) == 1 and nodes[0]["message"] == "Loved it"


# ---------------------------------------------------------------- Letterboxd API helpers

@pytest.mark.parametrize("r10,r5", [(None, None), (0, None), (1, 0.5), (7, 3.5), (9, 4.5), (10, 5.0)])
def test_letterboxd_rating(r10, r5):
    assert to_letterboxd_rating(r10) == r5


def test_creation_request():
    body = build_creation_request(film_id="2b8a", watched=date(2026, 11, 5), rating10=9,
                                  review="Great.", spoilers=True, rewatch=False)
    assert body == {"filmId": "2b8a", "diaryDetails": {"diaryDate": "2026-11-05", "rewatch": False},
                    "rating": 4.5, "review": {"text": "Great.", "containsSpoilers": True}}
    bare = build_creation_request(film_id="2b8a", watched=date(2026, 11, 5), rating10=None,
                                  review=None, spoilers=False, rewatch=True)
    assert "rating" not in bare and "review" not in bare and bare["diaryDetails"]["rewatch"] is True
    assert build_update_request(rating10=None, review=None, spoilers=False) == {}


def test_film_and_entry_parsing():
    f = film_from_api({"id": "2b8a", "name": "Fight Club", "releaseYear": 1999,
                       "links": [{"type": "tmdb", "url": "https://themoviedb.org/movie/550"},
                                 {"type": "letterboxd", "url": "https://letterboxd.com/film/fight-club/"}]})
    assert (f.film_id, f.slug, f.year) == ("2b8a", "fight-club", 1999)
    e = entry_from_api({"id": "L1", "film": {"id": "2b8a"}, "diaryDetails": {"diaryDate": "2026-11-01", "rewatch": True}})
    assert (e.entry_id, e.film_id, e.watched_date, e.rewatch) == ("L1", "2b8a", date(2026, 11, 1), True)


def test_duplicate_window():
    feed = [DiaryEntry("L1", "2b8a", date(2026, 11, 4), False)]
    film = Film(film_id="2b8a", slug="fight-club", url="")
    other = Film(film_id="zzzz", slug="x", url="")
    assert is_duplicate(feed, film, date(2026, 11, 5))
    assert not is_duplicate(feed, film, date(2026, 11, 7))
    assert not is_duplicate(feed, other, date(2026, 11, 4))
    # web mode: the RSS feed only knows TMDB ids
    feed = [DiaryEntry("77", None, date(2026, 11, 4), False, tmdb_id="550")]
    assert is_duplicate(feed, Film(film_id="123", slug="fight-club", url="", tmdb_id="550"), date(2026, 11, 4))
    assert not is_duplicate(feed, Film(film_id="123", slug="fight-club", url="", tmdb_id="551"), date(2026, 11, 4))


# ---------------------------------------------------------------- Letterboxd API client (mocked HTTP)

class FakeLetterboxdServer:
    def __init__(self):
        self.calls = []
        self.token_counter = 0
        self.entries = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path.replace("/api/v0", "")
        if path == "/auth/token":
            form = parse_qs(request.content.decode())
            assert form["client_id"] == ["cid"] and form["client_secret"] == ["secret"]
            if form["grant_type"] == ["refresh_token"] and form["refresh_token"] != ["r1"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.token_counter += 1
            return httpx.Response(200, json={"access_token": f"a{self.token_counter}", "refresh_token": "r1",
                                             "expires_in": 3600})
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer a"):
            return httpx.Response(401)
        if path == "/me":
            return httpx.Response(200, json={"member": {"id": "M1", "username": "RamenNuudls"}})
        if path == "/films":
            ids = request.url.params.get_list("filmId")
            if "tmdb:550" in ids:
                return httpx.Response(200, json={"items": [{"id": "2b8a", "name": "Fight Club", "releaseYear": 1999,
                                                            "links": [{"type": "letterboxd",
                                                                       "url": "https://letterboxd.com/film/fight-club/"}]}]})
            return httpx.Response(200, json={"items": []})
        if path == "/log-entries" and request.method == "POST":
            body = json.loads(request.content)
            self.entries.insert(0, {"id": f"LE{len(self.entries) + 1}", "film": {"id": body["filmId"]},
                                    "diaryDetails": body["diaryDetails"], "body": body})
            return httpx.Response(200, json={})
        if path == "/log-entries" and request.method == "GET":
            film = request.url.params.get("film")
            items = [e for e in self.entries if not film or e["film"]["id"] == film]
            return httpx.Response(200, json={"items": items})
        if path.startswith("/log-entry/") and request.method == "PATCH":
            return httpx.Response(200, json={})
        return httpx.Response(404)


def make_client(server, tokens=None):
    store = {"t": tokens}
    client = LetterboxdClient("cid", "secret", load_tokens=lambda: store["t"],
                              save_tokens=lambda t: store.__setitem__("t", t),
                              transport=httpx.MockTransport(server))
    return client, store


def test_oauth_flow_and_logging():
    server = FakeLetterboxdServer()
    client, store = make_client(server)
    url = urlparse(client.authorize_url("http://nas:8977/letterboxd/callback", "st8"))
    q = parse_qs(url.query)
    assert url.path.endswith("/auth/authorize") and q["response_type"] == ["code"] and q["state"] == ["st8"]
    assert "content:modify" in q["scope"][0] and q["redirect_uri"] == ["http://nas:8977/letterboxd/callback"]

    async def flow():
        await client.exchange_code("code123", "http://nas:8977/letterboxd/callback")
        me = await client.me()
        film = await client.resolve_film("550", "tt0137523")
        entry_id = await client.create_entry(member_id=me["id"], film=film, watched=date(2026, 11, 5),
                                             rating10=9, review="Great", spoilers=False, rewatch=False)
        await client.update_entry(entry_id, rating10=10, review="Even better", spoilers=True)
        diary = await client.diary(me["id"])
        missing = await client.resolve_film("999999", None)
        await client.close()
        return me, film, entry_id, diary, missing

    me, film, entry_id, diary, missing = run(flow())
    assert store["t"]["access_token"] == "a1" and me["username"] == "RamenNuudls"
    assert film.film_id == "2b8a" and entry_id == "LE1" and missing is None
    assert diary[0].film_id == "2b8a" and diary[0].watched_date == date(2026, 11, 5)
    patch = [c for c in server.calls if c.method == "PATCH"][0]
    assert patch.url.path.endswith("/log-entry/LE1")
    assert json.loads(patch.content) == {"rating": 5.0, "review": {"text": "Even better", "containsSpoilers": True}}
    assert all("letterboxd.com/" not in str(c.url) or "api.letterboxd.com" in str(c.url) for c in server.calls)


def test_token_refresh_and_expiry():
    server = FakeLetterboxdServer()
    client, store = make_client(server, {"access_token": "a0", "refresh_token": "r1", "expires_at": 0})
    run(client.me())
    assert store["t"]["access_token"] == "a1"  # refreshed because it had expired

    client2, store2 = make_client(server, {"access_token": "a0", "refresh_token": "bad", "expires_at": 0})
    with pytest.raises(NotSignedIn):
        run(client2.me())
    assert store2["t"] is None  # dead sign-in is cleared


def test_missing_credentials():
    client = LetterboxdClient("", "", load_tokens=lambda: None, save_tokens=lambda t: None)
    assert not client.configured
    with pytest.raises(NotConfigured):
        client.authorize_url("http://x/letterboxd/callback", "s")


# ---------------------------------------------------------------- sync engine with fakes

class FakePlex:
    def __init__(self):
        self.history, self.items, self.item_hist, self.reviews = [], {}, {}, {}
        self.review_error = None

    async def close(self):
        pass

    async def movie_history(self, since, account_id=None, page_size=200, max_pages=25):
        return [h for h in self.history if h["viewedAt"] >= since]

    async def item(self, rk):
        return self.items.get(rk)

    async def item_history(self, rk, account_id=None):
        return self.item_hist.get(rk, [])

    async def my_review(self, plex_id, uid, uname):
        if self.review_error:
            raise PlexError(self.review_error)
        return self.reviews.get(plex_id)

    # review/rating scan (community profile) and Plex's catalogue
    activities: dict[str, list] = {}
    provider: dict[str, dict] = {}

    async def my_activities(self, kind, uuid, since=None, page_size=50, max_pages=200):
        return [a for a in self.activities.get(kind, []) if not since or a.timestamp >= since]

    async def provider_item(self, plex_id):
        return self.provider.get(plex_id)

    async def find_by_guid(self, guid):
        return [it for it in self.items.values() if it.get("guid") == guid]


class FakeLB:
    def __init__(self):
        self.created, self.updated, self.feed = [], [], []
        self.fail_with = None

    def signed_in(self):
        return True

    async def resolve_film(self, tmdb, imdb):
        return Film(film_id="2b8a", slug="fight-club", url="https://letterboxd.com/film/fight-club/") if tmdb == "550" else None

    async def diary(self, member_id, per_page=100):
        return self.feed

    async def create_entry(self, **kw):
        if self.fail_with:
            raise self.fail_with
        self.created.append(kw)
        return "LE9"

    async def update_entry(self, entry_id, **kw):
        self.updated.append((entry_id, kw))


class FakeEngine(SyncEngine):
    def __init__(self, db, lb, plex):
        super().__init__(db, lb, "/tmp")
        self._plex = plex

    def plex(self):
        return self._plex


@pytest.fixture
def setup(tmp_path):
    db = DB(tmp_path / "t.db")
    db.set("plex_token", "tok")
    db.set("plex_server_url", "http://pms:32400")
    db.set("lb_member_id", "M1")
    db.update_settings(grace_minutes=0)
    plex, lb = FakePlex(), FakeLB()
    plex.items["100"] = {"title": "Fight Club", "year": 1999, "userRating": 9.0, "viewCount": 1,
                         "guid": "plex://movie/abc", "Guid": [{"id": "tmdb://550"}, {"id": "imdb://tt0137523"}]}
    return db, plex, lb, FakeEngine(db, lb, plex)


def add_play(plex, ts, rk="100"):
    plex.history.append({"type": "movie", "ratingKey": rk, "title": "Fight Club", "year": 1999, "viewedAt": ts})


def start(db):
    db.set("sync_from", int(time.time()) - 7200)


def test_first_run_is_baseline(setup):
    db, plex, lb, eng = setup
    add_play(plex, int(time.time()) - 86400)
    assert run(eng.poll_once())["new"] == 0 and db.get("sync_from") is not None and db.recent_watches() == []


def test_preview_then_post_with_review(setup):
    db, plex, lb, eng = setup
    start(db)
    ts = int(time.time()) - 3600
    add_play(plex, ts)
    plex.reviews["abc"] = PlexReview("Tyler would approve.", True, 9.0, "2026-11-05")
    run(eng.poll_once())
    w = db.recent_watches()[0]
    assert w["status"] == "preview" and w["rating"] == 9 and w["review"] == "Tyler would approve." and lb.created == []
    w = run(eng.approve(w["id"]))
    assert w["status"] == "synced" and w["lb_viewing_id"] == "LE9"
    c = lb.created[0]
    assert c["member_id"] == "M1" and c["rating10"] == 9 and c["review"] == "Tyler would approve."
    assert c["spoilers"] is True and c["rewatch"] is False and c["watched"] == watch_date(ts)


def test_auto_post_and_rewatch(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False)
    start(db)
    ts = int(time.time()) - 3600
    add_play(plex, ts)
    plex.item_hist["100"] = [{"viewedAt": ts}, {"viewedAt": ts - 400 * 86400}]
    run(eng.poll_once())
    assert db.recent_watches()[0]["status"] == "synced" and lb.created[0]["rewatch"] is True


def test_rewatch_from_diary(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False)
    start(db)
    ts = int(time.time()) - 3600
    add_play(plex, ts)
    lb.feed = [DiaryEntry("LE1", "2b8a", date(2020, 1, 1), False)]
    run(eng.poll_once())
    assert lb.created[0]["rewatch"] is True


def test_duplicate_skipped(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False)
    start(db)
    ts = int(time.time()) - 3600
    add_play(plex, ts)
    lb.feed = [DiaryEntry("LE1", "2b8a", watch_date(ts), False)]
    run(eng.poll_once())
    assert db.recent_watches()[0]["status"] == "skipped" and lb.created == []


def test_grace_window_holds_entry(setup):
    db, plex, lb, eng = setup
    db.update_settings(grace_minutes=60, preview_mode=False)
    start(db)
    add_play(plex, int(time.time()) - 60)
    run(eng.poll_once())
    assert db.recent_watches()[0]["status"] == "waiting" and lb.created == []


def test_review_api_failure_does_not_block(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False)
    start(db)
    add_play(plex, int(time.time()) - 3600)
    plex.review_error = "Cannot query field activityFeed"
    run(eng.poll_once())
    assert db.recent_watches()[0]["status"] == "synced" and lb.created[0]["rating10"] == 9
    assert db.get("review_api_status")["ok"] is False


def test_signed_out_letterboxd_holds_entries(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False)
    start(db)
    add_play(plex, int(time.time()) - 3600)
    lb.fail_with = NotSignedIn("expired")
    run(eng.poll_once())
    w = db.recent_watches()[0]
    assert w["status"] == "waiting" and w["attempts"] == 0 and db.get("lb_status")["ok"] is False


def test_errors_back_off_then_fail(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False)
    start(db)
    add_play(plex, int(time.time()) - 3600)
    lb.fail_with = RuntimeError("boom")
    run(eng.poll_once())
    w = db.recent_watches()[0]
    assert w["status"] == "waiting" and w["attempts"] == 1 and w["due_at"] > time.time()
    for _ in range(4):
        db.update_watch(w["id"], due_at=0)
        run(eng.poll_once())
    assert db.recent_watches()[0]["status"] == "failed"


def test_late_review_updates_entry(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False)
    start(db)
    add_play(plex, int(time.time()) - 3600)
    plex.items["100"]["userRating"] = None
    run(eng.poll_once())
    assert lb.created[0]["review"] is None and lb.created[0]["rating10"] is None
    plex.items["100"]["userRating"] = 8.0
    plex.reviews["abc"] = PlexReview("Better the second time.", False, 8.0, "2026-11-05")
    w = db.recent_watches()[0]
    db.update_watch(w["id"], last_checked=0)
    run(eng.poll_once())
    assert len(lb.updated) == 1 and lb.updated[0][0] == "LE9"
    assert {k: lb.updated[0][1][k] for k in ("rating10", "review", "spoilers")} == \
        {"rating10": 8, "review": "Better the second time.", "spoilers": False}
    db.update_watch(w["id"], last_checked=0)
    run(eng.poll_once())
    assert len(lb.updated) == 1  # nothing new, no repeat update


def test_no_letterboxd_match_skipped(setup):
    db, plex, lb, eng = setup
    start(db)
    plex.items["200"] = {"title": "Home video", "guid": "local://1", "Guid": []}
    add_play(plex, int(time.time()) - 3600, rk="200")
    run(eng.poll_once())
    assert db.recent_watches()[0]["status"] == "skipped"


# ---------------------------------------------------------------- UI + web app

def test_dashboard_renders(setup):
    db, plex, lb, eng = setup
    start(db)
    add_play(plex, int(time.time()) - 3600)
    plex.reviews["abc"] = PlexReview("<script>x</script>", False, None, None)
    run(eng.poll_once())
    html = ui.dashboard({"settings": db.settings(), "watches": db.recent_watches(), "counts": db.counts(),
                         "plex_connected": True, "plex_server_url": "x", "lb_username": "RamenNuudls"})
    assert "Fight Club" in html and "★★★★½" in html and "<script>x</script>" not in html


def test_web_app_without_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("PLEXBOXD_NO_LOOP", "1")
    import plexboxd.web as web
    monkeypatch.setattr(web, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(web, "LB_CLIENT_ID", "")
    monkeypatch.setattr(web, "LB_CLIENT_SECRET", "")
    monkeypatch.setattr(web, "LB_MODE", "api")
    from fastapi.testclient import TestClient
    with TestClient(web.app) as c:
        r = c.get("/")
        assert r.status_code == 200 and "Sign in with Plex" in r.text and "LETTERBOXD_CLIENT_ID" in r.text
        r = c.post("/letterboxd/start", follow_redirects=False)
        assert r.status_code == 303 and "LETTERBOXD_CLIENT_ID" in r.headers["location"]
        r = c.post("/settings", data={"grace_minutes": "15", "poll_seconds": "120", "late_review_days": "3",
                                      "plex_account_id": "1", "sync_ratings": "1"}, follow_redirects=False)
        assert r.status_code == 303
        s = web.S.db.settings()
        assert s["grace_minutes"] == 15 and s["preview_mode"] is False and s["sync_reviews"] is False
        assert c.get("/health").json()["ok"] is True


def test_web_app_letterboxd_sign_in(tmp_path, monkeypatch):
    monkeypatch.setenv("PLEXBOXD_NO_LOOP", "1")
    import plexboxd.web as web
    monkeypatch.setattr(web, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(web, "LB_CLIENT_ID", "cid")
    monkeypatch.setattr(web, "LB_CLIENT_SECRET", "secret")
    monkeypatch.setattr(web, "PUBLIC_URL", "http://nas:8977")
    server = FakeLetterboxdServer()
    real_init = LetterboxdClient.__init__

    def patched_init(self, *a, **kw):
        kw["transport"] = httpx.MockTransport(server)
        real_init(self, *a, **kw)
    monkeypatch.setattr(LetterboxdClient, "__init__", patched_init)
    from fastapi.testclient import TestClient
    with TestClient(web.app) as c:
        assert "Sign in with Letterboxd" in c.get("/").text
        r = c.post("/letterboxd/start", follow_redirects=False)
        q = parse_qs(urlparse(r.headers["location"]).query)
        assert q["redirect_uri"] == ["http://nas:8977/letterboxd/callback"]
        bad = c.get("/letterboxd/callback?code=x&state=wrong", follow_redirects=False)
        assert "didn" in bad.headers["location"]
        ok = c.get(f"/letterboxd/callback?code=x&state={q['state'][0]}", follow_redirects=False)
        assert "RamenNuudls" in ok.headers["location"]
        assert web.S.db.get("lb_member_id") == "M1" and web.S.lb.signed_in()
        c.post("/letterboxd/logout")
        assert not web.S.lb.signed_in()


# ---------------------------------------------------------------- Web mode (no API) + Cloudflare solver

from plexboxd import solver as solver_mod
from plexboxd.letterboxd_web import (LetterboxdWebClient, build_diary_form, build_log_entry, parse_cookie_header,
                                     parse_film_page, parse_rss)

FILM_HTML = ('<html><head><meta name="production:identifier" content="{&quot;lid&quot;:&quot;2a9q&quot;,&quot;uid&quot;:'
             '&quot;film:2651&quot;,&quot;type&quot;:&quot;film&quot;}"><meta property="og:url" content="https://letterboxd.com/film/fight-club/">'
             '<meta property="og:title" content="Fight Club (1999)"></head><body>'
             '<script>(function(data){data.viewingable.uid = \'film:2651\';})(window.__BXD_DATA)</script>'
             '<div class="backdrop-wrapper" data-production-uid="film:2651"></div>'
             '<a href="https://www.themoviedb.org/movie/550/">TMDB</a></body></html>')
OLD_FILM_HTML = ('<html><head><meta property="og:title" content="Fight Club (1999)"></head><body>'
                 '<div id="poster" class="film-poster" data-film-id="2651" data-film-slug="fight-club"></div></body></html>')

RSS = """<?xml version="1.0"?><rss xmlns:letterboxd="https://letterboxd.com" xmlns:tmdb="https://themoviedb.org">
<channel><item><title>Fight Club, 1999 - ★★★★½</title><guid isPermaLink="false">letterboxd-watch-910</guid>
<letterboxd:watchedDate>2026-11-04</letterboxd:watchedDate><letterboxd:rewatch>Yes</letterboxd:rewatch>
<letterboxd:filmTitle>Fight Club</letterboxd:filmTitle><tmdb:movieId>550</tmdb:movieId><link>https://letterboxd.com/ramen/film/fight-club/</link></item>
<item><title>A list</title><guid>letterboxd-list-5</guid></item>
<item><title>Heat, 1995</title><guid>letterboxd-review-911</guid><letterboxd:watchedDate>2026-11-01</letterboxd:watchedDate>
<letterboxd:rewatch>No</letterboxd:rewatch><tmdb:movieId>949</tmdb:movieId></item></channel></rss>"""


def test_parse_cookie_header_formats():
    assert parse_cookie_header("Cookie: a=1; b=x=y") == {"a": "1", "b": "x=y"}
    assert parse_cookie_header("# Netscape\n.letterboxd.com\tTRUE\t/\tTRUE\t0\tcf_clearance\tabc\n") == {"cf_clearance": "abc"}
    assert parse_cookie_header("") == {}


def test_parse_film_page_and_rss():
    f = parse_film_page(FILM_HTML, "https://letterboxd.com/film/fight-club/")
    assert (f.film_id, f.slug, f.name, f.year, f.tmdb_id) == ("2a9q", "fight-club", "Fight Club", 1999, "550")
    assert parse_film_page(OLD_FILM_HTML, "https://letterboxd.com/film/fight-club/").film_id == "2651"
    assert parse_film_page('<a href="https://boxd.it/2958">share</a>', "https://letterboxd.com/film/x/").film_id == "2958"
    only_script = "<script>data.viewingable.uid = 'film:77';</script>"
    assert parse_film_page(only_script, "https://letterboxd.com/film/x/").film_id == "77"
    assert parse_film_page("<html>nothing</html>", "https://letterboxd.com/film/x/") is None
    entries = parse_rss(RSS)
    assert [(e.entry_id, e.tmdb_id, e.rewatch, e.watched_date) for e in entries] == \
        [("910", "550", True, date(2026, 11, 4)), ("911", "949", False, date(2026, 11, 1))]


def test_log_entry_body():
    body = build_log_entry(lid="2a9q", watched=date(2026, 12, 4), rating10=9, review="Great.", spoilers=True, rewatch=False)
    assert body == {"productionId": "2a9q", "diaryDetails": {"diaryDate": "2026-12-04", "rewatch": False}, "tags": [],
                    "like": False, "rating": 4.5, "review": {"text": "Great.", "containsSpoilers": True}}
    bare = build_log_entry(lid="Fbai", watched=date(2026, 12, 5), rating10=None, review=None, spoilers=False, rewatch=True)
    assert bare == {"productionId": "Fbai", "diaryDetails": {"diaryDate": "2026-12-05", "rewatch": True}, "tags": [],
                    "like": False}
    assert build_log_entry(lid="x", watched=date(2026, 1, 1), rating10=1, review=None, spoilers=False, rewatch=False)["rating"] == 0.5


def test_diary_form():
    form = build_diary_form(film_id="2651", watched=date(2026, 12, 4), rating10=9, review="Great.", spoilers=True,
                            rewatch=False, viewing_id="910")
    assert form == {"viewingableUid": "film:2651", "viewingableType": "film", "specifiedDate": "true",
                    "viewingDateStr": "2026-12-04", "rewatch": "false", "viewingId": "910", "rating": "9",
                    "review": "Great.", "containsSpoilers": "true"}
    bare = build_diary_form(film_id="1", watched=date(2026, 1, 1), rating10=None, review=None, spoilers=False, rewatch=True)
    assert "rating" not in bare and "review" not in bare and bare["rewatch"] == "true"


def test_challenge_detection():
    assert solver_mod.looks_like_challenge(403, {"server": "cloudflare"}, "<title>Just a moment...</title>")
    assert solver_mod.looks_like_challenge(200, {"cf-mitigated": "challenge"}, "")
    assert not solver_mod.looks_like_challenge(200, {}, "<html>fine</html>")
    assert not solver_mod.looks_like_challenge(404, {}, "not found")
    assert solver_mod.extract_json_from_html('<html><body><pre style="x">{"a": 1}</pre></body></html>') == '{"a": 1}'


class FakeSite:
    """letterboxd.com + a FlareSolverr endpoint, both behind one httpx MockTransport."""

    def __init__(self, challenge_until_cleared: bool = True):
        self.challenge = challenge_until_cleared
        self.posts: list[dict] = []
        self.solver_calls = 0
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, req: httpx.Request) -> httpx.Response:
        url, path = str(req.url), req.url.path
        if "solver" in req.url.host:
            self.solver_calls += 1
            return httpx.Response(200, json={"status": "ok", "solution": {
                "url": "https://letterboxd.com/", "status": 200, "response": "<html>ok</html>",
                "cookies": [{"name": "cf_clearance", "value": "cleared"}, {"name": "com.xk72.webparts.csrf", "value": "tok"}],
                "userAgent": "SolverBrowser/1.0"}})
        cookies = dict(p.strip().split("=", 1) for p in req.headers.get("cookie", "").split(";") if "=" in p)
        if self.challenge and cookies.get("cf_clearance") != "cleared":
            return httpx.Response(403, headers={"cf-mitigated": "challenge", "server": "cloudflare"},
                                  text="<title>Just a moment...</title>")
        if self.challenge and req.headers.get("user-agent") != "SolverBrowser/1.0":
            return httpx.Response(403, text="cloudflare: wrong UA for this clearance")
        signed_in = cookies.get("letterboxd.user.CURRENT") == "sess"
        if path == "/settings/":
            if not signed_in:
                return httpx.Response(302, headers={"location": "https://letterboxd.com/sign-in/"})
            return httpx.Response(200, text='<input name="username" value="ramen">')
        if path == "/sign-in/":
            return httpx.Response(200, text="sign in page")
        if path == "/tmdb/550/":
            return httpx.Response(302, headers={"location": "https://letterboxd.com/film/fight-club/"})
        if path == "/film/fight-club/":
            return httpx.Response(200, text=FILM_HTML)
        if path == "/tmdb/999999/":
            return httpx.Response(404, text="nope")
        if path == "/ramen/rss/":
            return httpx.Response(200, text=RSS)
        if path == "/ramen/film/fight-club/":
            return httpx.Response(200, text='<a href="https://boxd.it/2a9q">film</a> <a href="https://boxd.it/hEbKaz">entry</a>')
        if path == "/api/v0/production-log-entries" or path.startswith("/api/v0/production-log-entry/"):
            if not signed_in:
                return httpx.Response(302, headers={"location": "https://letterboxd.com/sign-in/"})
            body = json.loads(req.content.decode())
            body["_method"], body["_path"] = req.method, path
            body["_csrf_header"] = req.headers.get("x-csrf-token")
            body["_ctype"] = req.headers.get("content-type")
            self.posts.append(body)
            if body["_csrf_header"] != "tok":
                return httpx.Response(403, json={"message": "bad csrf"})
            if req.method == "POST":
                return httpx.Response(200, json={"lid": "hEbKaz", "id": 910, "productionId": body["productionId"]})
            return httpx.Response(200, json={"lid": path.rsplit("/", 1)[-1]})
        if path == "/s/save-diary-entry":
            if not signed_in:
                return httpx.Response(302, headers={"location": "https://letterboxd.com/sign-in/"})
            form = dict(parse_qs(req.content.decode()))
            form = {k: v[0] for k, v in form.items()}
            self.posts.append(form)
            if form.get("__csrf") != "tok":
                return httpx.Response(200, json={"result": False, "messages": ["bad csrf"]})
            return httpx.Response(200, json={"result": True, "csrf": "tok"})
        if path == "/user/login.do":
            form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            if form.get("password") == "pw":
                return httpx.Response(200, json={"result": "success"},
                                      headers=[("set-cookie", "letterboxd.user.CURRENT=sess; Path=/"),
                                               ("set-cookie", "letterboxd.signed.in.as=ramen; Path=/")])
            return httpx.Response(200, json={"result": "error", "messages": ["Wrong password"]})
        if path == "/":
            return httpx.Response(200, text="home", headers={"set-cookie": "com.xk72.webparts.csrf=tok; Path=/"})
        return httpx.Response(404, text="?")


def make_web_client(site: FakeSite, state: dict, solver_url: str | None = "http://solver:8191", **kw) -> LetterboxdWebClient:
    solver = solver_mod.make_solver(solver_url, transport=site.transport)
    return LetterboxdWebClient(load_state=lambda: state.get("s"), save_state=lambda v: state.__setitem__("s", v),
                               solver=solver, transport=site.transport, **kw)


def test_web_client_cookie_signin_solver_and_logging():
    site, state = FakeSite(), {}
    lb = make_web_client(site, state)
    assert not lb.signed_in()
    me = run(lb.sign_in_with_cookies("letterboxd.user.CURRENT=sess; letterboxd.signed.in.as=ramen"))
    assert me == {"id": "ramen", "username": "ramen", "displayName": "ramen"}
    assert site.solver_calls == 1 and state["s"]["user_agent"] == "SolverBrowser/1.0"
    film = run(lb.resolve_film("550", None))
    assert (film.film_id, film.slug, film.tmdb_id) == ("2a9q", "fight-club", "550")
    assert run(lb.resolve_film("999999", None)) is None
    feed = run(lb.diary("ramen"))
    assert len(feed) == 2 and feed[0].tmdb_id == "550"
    vid = run(lb.create_entry(member_id="ramen", film=film, watched=date(2026, 11, 4), rating10=9,
                              review="Great.", spoilers=False, rewatch=True))
    assert vid == "hEbKaz"  # the short id from the API's answer
    p = site.posts[-1]
    assert p["_method"] == "POST" and p["_path"] == "/api/v0/production-log-entries"
    assert p["productionId"] == "2a9q" and p["rating"] == 4.5 and p["diaryDetails"] == {"diaryDate": "2026-11-04", "rewatch": True}
    assert p["review"] == {"text": "Great.", "containsSpoilers": False} and "application/json" in p["_ctype"]
    run(lb.update_entry("hEbKaz", rating10=8, review="Edited.", spoilers=True, film_id="2a9q", watched=date(2026, 11, 4)))
    p = site.posts[-1]
    assert p["_method"] == "PATCH" and p["_path"] == "/api/v0/production-log-entry/hEbKaz"
    assert p["review"]["containsSpoilers"] is True and "productionId" not in p and p["privacyPolicy"] is None
    # an entry known only by its RSS numeric id: its page gives the short id
    run(lb.update_entry("910", rating10=7, review=None, spoilers=False, film_id="2a9q", watched=date(2026, 11, 4),
                        entry_url="https://letterboxd.com/ramen/film/fight-club/"))
    assert site.posts[-1]["_path"] == "/api/v0/production-log-entry/hEbKaz" and site.posts[-1]["rating"] == 3.5
    # a film cached by an older Plexboxd with the numeric id gets re-resolved to its LID
    old = Film(film_id="2651", slug="fight-club", url="https://letterboxd.com/film/fight-club/", tmdb_id=None)
    run(lb.create_entry(member_id="ramen", film=old, watched=date(2026, 11, 5), rating10=None, review=None,
                        spoilers=False, rewatch=False))
    assert site.posts[-1]["productionId"] == "2a9q" and old.film_id == "2a9q"
    assert site.solver_calls == 1  # the clearance kept working; no second solve
    run(lb.close())


def test_web_client_password_signin_and_expiry():
    site, state = FakeSite(), {}
    lb = make_web_client(site, state)
    with pytest.raises(NotSignedIn):
        run(lb.sign_in_with_password("ramen", "wrong"))
    assert not lb.signed_in()
    me = run(lb.sign_in_with_password("ramen", "pw"))
    assert me["username"] == "ramen" and lb.signed_in()
    # session gone: the site bounces to sign-in -> NotSignedIn, and the engine holds entries
    state["s"]["cookies"]["letterboxd.user.CURRENT"] = "stale"
    with pytest.raises(NotSignedIn):
        run(lb.create_entry(member_id="ramen", film=Film("2a9q", "fight-club", "", tmdb_id="550"),
                            watched=date(2026, 11, 4), rating10=None, review=None, spoilers=False, rewatch=False))
    run(lb.close())


def test_web_client_blocked_without_solver():
    site, state = FakeSite(), {}
    lb = make_web_client(site, state, solver_url=None)
    with pytest.raises(solver_mod.Blocked):
        run(lb.sign_in_with_cookies("letterboxd.user.CURRENT=sess; letterboxd.signed.in.as=ramen"))
    run(lb.close())


def test_web_client_cookies_without_signin_rejected():
    site, state = FakeSite(challenge_until_cleared=False), {}
    lb = make_web_client(site, state, solver_url=None)
    with pytest.raises(NotSignedIn):
        run(lb.sign_in_with_cookies("cf_clearance=x; something=else"))
    run(lb.close())


def test_sync_engine_holds_watch_when_blocked(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False)
    start(db)
    add_play(plex, int(time.time()) - 3600)
    lb.fail_with = solver_mod.Blocked("Cloudflare challenge")
    run(eng.poll_once())
    w = db.recent_watches()[0]
    assert w["status"] == "waiting" and w["due_at"] > time.time() and db.get("lb_status")["ok"] is False


def test_web_app_in_web_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("PLEXBOXD_NO_LOOP", "1")
    import plexboxd.web as web
    monkeypatch.setattr(web, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(web, "LB_CLIENT_ID", "")
    monkeypatch.setattr(web, "LB_CLIENT_SECRET", "")
    monkeypatch.setattr(web, "LB_MODE", "auto")
    monkeypatch.setattr(web, "FLARESOLVERR_URL", "")
    from fastapi.testclient import TestClient
    with TestClient(web.app) as c:
        r = c.get("/")
        assert r.status_code == 200 and "No API access needed" in r.text and "FLARESOLVERR_URL" in r.text
        assert web.S.lb.mode == "web"
        r = c.post("/letterboxd/start", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/letterboxd/connect"
        r = c.get("/letterboxd/connect")
        assert r.status_code == 200 and "Cookie header" in r.text
        r = c.post("/letterboxd/cookies", data={"cookies": "junk=1"}, follow_redirects=False)
        assert r.status_code == 303 and "don%27t%20include" in r.headers["location"]
        r = c.get("/doctor.json")
        assert any(x["check"] == "Letterboxd mode" for x in r.json())


def test_turning_preview_off_releases_held_entries(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=True)
    start(db)
    add_play(plex, int(time.time()) - 3600)
    run(eng.poll_once())
    assert db.recent_watches()[0]["status"] == "preview"
    assert db.release_previews(int(time.time())) == 1
    db.update_settings(preview_mode=False)
    run(eng.poll_once())
    assert db.recent_watches()[0]["status"] == "synced"


# ---------------------------------------------------------------- Plex review scan (no watch needed)

from plexboxd.plex import PlexActivity


def _review(activity_id, plex_id, title, when, message="Great.", rating=9.0, kind="review"):
    return PlexActivity(activity_id=activity_id, kind=kind, date=when, plex_id=plex_id, title=title, year=1999,
                        media_type="MOVIE", message=message, has_spoilers=False, rating=rating)


def test_review_scan_logs_film_never_watched_on_plex(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False, review_scan=True)
    start(db)
    db.set("plex_user_id", "uuid1")
    plex.activities = {"review": [_review("r1", "abc", "Fight Club", "2026-11-20T18:00:00.000Z")]}
    plex.provider["abc"] = {"title": "Fight Club", "year": 1999, "guid": "plex://movie/abc",
                            "Guid": [{"id": "tmdb://550"}]}
    assert run(eng.poll_once())["new"] == 1
    w = db.recent_watches()[0]
    assert w["status"] == "synced" and w["rating_key"] == "plex:abc" and w["review"] == "Great."
    assert lb.created[-1]["watched"] == date(2026, 11, 20) and lb.created[-1]["review"] == "Great." \
        and lb.created[-1]["rating10"] == 9
    # second poll: nothing new, nothing duplicated
    assert run(eng.poll_once())["new"] == 0 and len(lb.created) == 1


def test_review_scan_updates_existing_letterboxd_entry(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False, review_scan=True)
    start(db)
    db.set("plex_user_id", "uuid1")
    plex.activities = {"review": [_review("r1", "abc", "Fight Club", "2026-11-20T18:00:00.000Z")]}
    plex.provider["abc"] = {"title": "Fight Club", "year": 1999, "guid": "plex://movie/abc",
                            "Guid": [{"id": "tmdb://550"}]}
    lb.feed = [DiaryEntry("LE1", "2b8a", date(2026, 10, 2), False)]
    run(eng.poll_once())
    w = db.recent_watches()[0]
    assert w["status"] == "synced" and w["lb_viewing_id"] == "LE1" and lb.created == []
    assert lb.updated[-1][0] == "LE1" and lb.updated[-1][1]["review"] == "Great."


def test_review_scan_skips_films_covered_by_a_watch_and_non_movies(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False, review_scan=True, rating_scan=False, grace_minutes=0)
    start(db)
    db.set("plex_user_id", "uuid1")
    add_play(plex, int(time.time()) - 3600)          # Fight Club watched on Plex (rating key 100, guid abc)
    run(eng.poll_once())                              # logs it from the watch
    assert len(lb.created) == 1
    show = _review("r2", "zzz", "Some Show", "2026-11-21T18:00:00.000Z")
    show.media_type = "SHOW"
    bare_rating = _review("r3", "qqq", "Rated Only", "2026-11-22T18:00:00.000Z", message="", rating=6.0, kind="rating")
    plex.activities = {"review": [_review("r1", "abc", "Fight Club", "2026-11-20T18:00:00.000Z"), show],
                       "rating": [bare_rating]}
    assert run(eng.poll_once())["new"] == 0
    # turning on the rating scan picks up the bare rating
    db.update_settings(rating_scan=True)
    plex.provider["qqq"] = {"title": "Rated Only", "year": 1999, "guid": "plex://movie/qqq", "Guid": [{"id": "tmdb://550"}]}
    assert run(eng.poll_once())["new"] == 1
    rated = [w for w in db.recent_watches() if w["rating_key"] == "plex:qqq"]
    assert rated and rated[0]["status"] == "synced" and rated[0]["rating"] == 6 and rated[0]["review"] is None


def test_review_scan_from_date_filters(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False, review_scan=True,
                       review_scan_from=int(datetime(2026, 11, 1).timestamp()))
    start(db)
    db.set("plex_user_id", "uuid1")
    plex.activities = {"review": [_review("old", "abc", "Fight Club", "2025-01-01T00:00:00.000Z")]}
    assert run(eng.poll_once())["new"] == 0


def test_review_scan_bare_rating_in_both_feeds_logged_once(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False, review_scan=True, rating_scan=True)
    start(db)
    db.set("plex_user_id", "uuid1")
    bare = _review("r9", "abc", "Fight Club", "2026-11-20T18:00:00.000Z", message="", rating=10.0, kind="rating")
    plex.activities = {"review": [bare], "rating": [bare]}
    plex.provider["abc"] = {"title": "Fight Club", "year": 1999, "guid": "plex://movie/abc", "Guid": [{"id": "tmdb://550"}]}
    assert run(eng.poll_once())["new"] == 1 and len(lb.created) == 1


def test_review_scan_update_failure_is_skipped_not_retried(setup):
    db, plex, lb, eng = setup
    db.update_settings(preview_mode=False, review_scan=True)
    start(db)
    db.set("plex_user_id", "uuid1")
    plex.activities = {"review": [_review("r1", "abc", "Fight Club", "2026-11-20T18:00:00.000Z")]}
    plex.provider["abc"] = {"title": "Fight Club", "year": 1999, "guid": "plex://movie/abc", "Guid": [{"id": "tmdb://550"}]}
    lb.feed = [DiaryEntry("LE1", "2b8a", date(2026, 10, 2), False)]

    async def boom(entry_id, **kw):
        raise LetterboxdError("HTTP 403")
    lb.update_entry = boom
    run(eng.poll_once())
    w = db.recent_watches()[0]
    assert w["status"] == "skipped" and "couldn't add your Plex review" in w["error"] and lb.created == []


def test_dedupe_review_sourced_rows(tmp_path):
    db = DB(tmp_path / "d.db")
    now = int(time.time())
    db.add_watch(history_key="review:1", rating_key="plex:abc", title="X", year=1, viewed_at=now, due_at=now, plex_guid="abc")
    db.add_watch(history_key="rating:1", rating_key="plex:abc", title="X", year=1, viewed_at=now, due_at=now, plex_guid="abc")
    db.add_watch(history_key="review:2", rating_key="plex:def", title="Y", year=1, viewed_at=now, due_at=now, plex_guid="def")
    db.add_watch(history_key="100:5", rating_key="100", title="Z", year=1, viewed_at=now, due_at=now, plex_guid="abc")
    second = [w for w in db.recent_watches() if w["history_key"] == "rating:1"][0]
    db.update_watch(second["id"], status="synced")
    assert db.dedupe_review_sourced() == 1
    rows = {w["history_key"]: w["status"] for w in db.recent_watches()}
    assert rows["rating:1"] == "synced" and rows["review:1"] == "skipped"   # the synced one wins
    assert rows["review:2"] == "waiting" and rows["100:5"] == "waiting"      # untouched
    assert db.dedupe_review_sourced() == 0
