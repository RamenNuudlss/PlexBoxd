"""Probe Plex's community GraphQL API for the fields Plexboxd needs to scan your reviews.

Introspection is disabled there, so this sends small trial queries and prints the answers
and the validator's error messages (which suggest the right field names).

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
from plexboxd.plex import COMMUNITY_API, PlexClient  # noqa: E402

NODE = ("{ __typename id date ... on ActivityReview { message reviewRating: rating hasSpoilers updatedAt } "
        "... on ActivityRating { rating } metadataItem { id title year type guid } }")

TRIALS = [
    ("user.watchHistory (known good)",
     "query($uuid: ID!) { user(id: $uuid) { id username watchHistory(first: 2) { pageInfo { hasNextPage endCursor } "
     "nodes { id date metadataItem { id title year type guid } } } } }"),
    ("user.reviews", "query($uuid: ID!) { user(id: $uuid) { reviews(first: 2) { nodes " + NODE + " } } }"),
    ("user.ratings", "query($uuid: ID!) { user(id: $uuid) { ratings(first: 2) { nodes " + NODE + " } } }"),
    ("user.activityFeed", "query($uuid: ID!) { user(id: $uuid) { activityFeed(first: 2) { nodes " + NODE + " } } }"),
    ("user.activity", "query($uuid: ID!) { user(id: $uuid) { activity(first: 2) { nodes " + NODE + " } } }"),
    ("user.<bogus> (for suggestions)",
     "query($uuid: ID!) { user(id: $uuid) { reviewz ratingz activityz feedz historyz } }"),
    ("activityFeed(uuid)", "query($uuid: ID!) { activityFeed(first: 2, uuid: $uuid, types: [REVIEW]) { nodes " + NODE + " } }"),
    ("activityFeed(<bogus arg>)", "query { activityFeed(first: 2, userz: 1, types: [REVIEW]) { nodes { id } } }"),
    ("activityFeed types (bogus enum)", "query { activityFeed(first: 2, types: [REVIEWZ]) { nodes { id } } }"),
    ("activityFeed plain (whose feed is it?)",
     "query { activityFeed(first: 3, types: [REVIEW]) { nodes " + NODE.replace("metadataItem", "userV2 { id username } metadataItem") + " } }"),
    ("me", "query { me { id username } }"),
]


async def gql(plex: PlexClient, query: str, variables: dict | None = None) -> None:
    r = await plex._http.post(COMMUNITY_API, json={"query": query, "variables": variables or {}},
                              headers={**plex._headers(plex.token), "Content-Type": "application/json"})
    try:
        body = r.json()
    except ValueError:
        body = {"raw": r.text[:1500]}
    for e in body.get("errors") or []:
        print("   error:", e.get("message"))
    if body.get("data"):
        print("   data:", json.dumps(body["data"])[:1800])
    if r.status_code != 200 and not body.get("errors"):
        print(f"   HTTP {r.status_code}: {json.dumps(body)[:500]}")


async def main() -> None:
    db = DB(os.path.join(os.environ.get("DATA_DIR", "/data"), "plexboxd.db"))
    plex = PlexClient(client_id=db.get("plex_client_id"), token=db.get("plex_token"))
    uuid = db.get("plex_user_id")
    print("user uuid on file:", uuid)
    try:
        for label, q in TRIALS:
            print(f"\n== {label}")
            await gql(plex, q, {"uuid": uuid} if "$uuid" in q else None)
    finally:
        await plex.close()


asyncio.run(main())
