"""Delete scheduled Buffer posts whose text starts with MATCH_TEXT (and, if
given, whose dueAt starts with MATCH_DUE). DRY_RUN=true only lists them."""
import json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import buffer_client as bc

TOKEN_ENV = "BUFFER_ACCESS_TOKEN_DOGS"
match_text = os.environ["MATCH_TEXT"].strip()
match_due = os.environ.get("MATCH_DUE", "").strip()
dry = os.environ.get("DRY_RUN", "true").lower() == "true"

POSTS_Q = """
query Posts($input: PostsInput!, $after: String) {
  posts(input: $input, first: 100, after: $after) {
    edges { node { id text dueAt status channelId } }
    pageInfo { hasNextPage endCursor }
  }
}"""
DELETE_M = """
mutation Del($input: DeletePostInput!) {
  deletePost(input: $input) {
    __typename
    ... on MutationError { message }
  }
}"""

def introspect():
    q = '{ __type(name: "Mutation") { fields { name args { name type { name kind ofType { name } } } } } }'
    try:
        print(json.dumps(bc._graphql(q, TOKEN_ENV), indent=1)[:6000])
    except Exception as e:
        print("introspection failed:", e)

org = bc.get_organization_id(TOKEN_ENV)
try:
    found, after = [], None
    while True:
        d = bc._graphql(POSTS_Q, TOKEN_ENV, {"input": {"organizationId": org, "filter": {"status": ["scheduled"]}}, "after": after})
        p = d["posts"]
        found += [e["node"] for e in p["edges"]]
        if not p["pageInfo"]["hasNextPage"]:
            break
        after = p["pageInfo"]["endCursor"]
except Exception as e:
    print("posts query failed:", e); introspect(); raise

targets = [n for n in found if (n.get("text") or "").strip().startswith(match_text)
           and (not match_due or (n.get("dueAt") or "").startswith(match_due))]
print(f"{len(found)} scheduled posts, {len(targets)} match:")
for t in targets:
    print(" ", t["id"], t["channelId"], t["dueAt"], (t["text"] or "")[:40].replace("\n", " "))
if dry or not targets:
    sys.exit(0)
bad = 0
for t in targets:
    try:
        r = bc._graphql(DELETE_M, TOKEN_ENV, {"input": {"id": t["id"]}})["deletePost"]
        print("[DELETE]", t["id"], r)
        if r.get("message"): bad += 1
    except Exception as e:
        print("[ERROR]", t["id"], e); bad += 1
if bad:
    introspect(); sys.exit(1)
