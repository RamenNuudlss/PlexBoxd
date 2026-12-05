"""Print the bits of Plex's community GraphQL schema that Plexboxd needs for a reviews scan.

Run inside the container (it reads your Plex token from the database):
    sudo docker exec plexboxd python -m scripts.introspect_plex_community
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from plexboxd.db import DB  # noqa: E402
from plexboxd.plex import PlexClient  # noqa: E402

Q_FIELDS = """{ __schema { queryType { fields { name args { name type { name kind ofType { name kind ofType { name } } } } } } } }"""
Q_TYPE = """query T($n: String!) { __type(name: $n) { name kind fields { name type { name kind ofType { name kind ofType { name kind ofType { name } } } } } possibleTypes { name } enumValues { name } } }"""


def tname(t: dict | None) -> str:
    if not t:
        return "?"
    if t.get("name"):
        return t["name"]
    inner = tname(t.get("ofType"))
    return f"[{inner}]" if t.get("kind") == "LIST" else f"{inner}!"


async def gql(plex: PlexClient, query: str, variables: dict | None = None) -> dict | None:
    """Like plex._graphql but prints the raw body on any error instead of raising."""
    from plexboxd.plex import COMMUNITY_API
    r = await plex._http.post(COMMUNITY_API, json={"query": query, "variables": variables or {}},
                              headers={**plex._headers(plex.token), "Content-Type": "application/json"})
    try:
        body = r.json()
    except ValueError:
        body = {"raw": r.text[:1500]}
    if r.status_code != 200 or body.get("errors"):
        print(f"  -> HTTP {r.status_code}: {json.dumps(body)[:1500]}")
        return None
    return body.get("data") or {}


async def main() -> None:
    db = DB(os.path.join(os.environ.get("DATA_DIR", "/data"), "plexboxd.db"))
    plex = PlexClient(client_id=db.get("plex_client_id"), token=db.get("plex_token"))
    try:
        print("== Query fields mentioning activity / review / user / profile")
        data = await gql(plex, Q_FIELDS)
        if data:
            for f in data["__schema"]["queryType"]["fields"]:
                if any(w in f["name"].lower() for w in ("activ", "review", "user", "profile", "rating")):
                    args = ", ".join(f"{a['name']}: {tname(a['type'])}" for a in f["args"])
                    print(f"  {f['name']}({args})")
        else:
            print("  (full introspection refused; trying the lighter query the Diagnostics page uses)")
            data = await gql(plex, "{ __schema { queryType { fields { name args { name } } } } }")
            if data:
                for f in data["__schema"]["queryType"]["fields"]:
                    print(f"  {f['name']}({', '.join(a['name'] for a in f['args'])})")
        for name in ("ActivityReview", "ActivityData", "ActivityFeed", "ActivityRating", "MetadataItem",
                     "ActivityType", "ActivityWatchHistory", "Activity"):
            d = await gql(plex, Q_TYPE, {"n": name})
            t = (d or {}).get("__type")
            if not t:
                continue
            print(f"\n== {name} ({t['kind']})")
            for f in t.get("fields") or []:
                print(f"  {f['name']}: {tname(f['type'])}")
            if t.get("possibleTypes"):
                print("  possibleTypes:", ", ".join(p["name"] for p in t["possibleTypes"]))
            if t.get("enumValues"):
                print("  values:", ", ".join(v["name"] for v in t["enumValues"]))
        # Try the obvious listing: your own activity feed, reviews only
        print("\n== Trial: activityFeed for your user")
        uid = db.get("plex_user_id")
        for variables, q in [
            ({"first": 3, "userID": uid}, "query($first: PaginationInt!, $userID: ID!) { activityFeed(first: $first, userID: $userID, types: [REVIEW, RATING]) { pageInfo { hasNextPage endCursor } nodes { __typename id date ... on ActivityReview { message reviewRating: rating hasSpoilers updatedAt } ... on ActivityRating { rating } metadataItem { id title type year guid } } } }"),
        ]:
            d = await gql(plex, q, variables)
            if d is not None:
                print(json.dumps(d, indent=1)[:3000])
    finally:
        await plex.close()


asyncio.run(main())
