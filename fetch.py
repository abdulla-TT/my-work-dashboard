"""Fetch open PRs and issues authored by GH_USER and write them as JSON for the dashboard page."""

import json
import os
import sys
import urllib.request
from datetime import datetime, timezone

USER = os.environ.get("GH_USER", "abdulla-TT")
TOKEN = os.environ["GITHUB_TOKEN"]
OUT = sys.argv[1] if len(sys.argv) > 1 else "site/data.json"

QUERY = """
query($prq: String!, $issueq: String!) {
  prs: search(query: $prq, type: ISSUE, first: 100) {
    nodes {
      ... on PullRequest {
        number title url createdAt updatedAt isDraft reviewDecision mergeable
        repository { nameWithOwner }
        labels(first: 10) { nodes { name color } }
        comments(last: 1) { nodes { author { login __typename } createdAt url bodyText } }
        reviews(last: 1) { nodes { author { login __typename } createdAt url state bodyText } }
        commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
      }
    }
  }
  issues: search(query: $issueq, type: ISSUE, first: 100) {
    nodes {
      ... on Issue {
        number title url createdAt updatedAt
        repository { nameWithOwner }
        labels(first: 10) { nodes { name color } }
        assignees(first: 5) { nodes { login } }
        comments(last: 1) { nodes { author { login __typename } createdAt url bodyText } }
      }
    }
  }
}
"""


def graphql(query, variables):
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        body = json.load(resp)
    if body.get("errors"):
        raise RuntimeError(body["errors"])
    return body["data"]


def latest_message(*candidates):
    msgs = [c for c in candidates if c]
    if not msgs:
        return None
    m = max(msgs, key=lambda c: c["createdAt"])
    text = " ".join(m.get("bodyText", "").split())
    author = m.get("author") or {}
    return {
        "author": author.get("login", "ghost"),
        "is_bot": author.get("__typename") == "Bot",
        "at": m["createdAt"],
        "url": m["url"],
        "text": text[:200] + ("…" if len(text) > 200 else ""),
        "review_state": m.get("state"),
    }


def first(conn):
    nodes = conn["nodes"] if conn else []
    return nodes[0] if nodes else None


def main():
    base = f"author:{USER} is:open archived:false sort:updated-desc"
    data = graphql(QUERY, {"prq": f"{base} is:pr", "issueq": f"{base} is:issue"})

    prs = []
    for n in data["prs"]["nodes"]:
        if not n:
            continue
        commit = first(n["commits"])
        rollup = commit["commit"]["statusCheckRollup"] if commit else None
        prs.append(
            {
                "repo": n["repository"]["nameWithOwner"],
                "number": n["number"],
                "title": n["title"],
                "url": n["url"],
                "created": n["createdAt"],
                "updated": n["updatedAt"],
                "draft": n["isDraft"],
                "review": n["reviewDecision"],
                "mergeable": n["mergeable"],
                "ci": rollup["state"] if rollup else None,
                "labels": n["labels"]["nodes"],
                "last": latest_message(first(n["comments"]), first(n["reviews"])),
            }
        )

    issues = []
    for n in data["issues"]["nodes"]:
        if not n:
            continue
        issues.append(
            {
                "repo": n["repository"]["nameWithOwner"],
                "number": n["number"],
                "title": n["title"],
                "url": n["url"],
                "created": n["createdAt"],
                "updated": n["updatedAt"],
                "labels": n["labels"]["nodes"],
                "assignees": [a["login"] for a in n["assignees"]["nodes"]],
                "last": latest_message(first(n["comments"])),
            }
        )

    os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(
            {
                "user": USER,
                "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "prs": prs,
                "issues": issues,
            },
            f,
            indent=1,
        )
    print(f"Wrote {len(prs)} PRs and {len(issues)} issues to {OUT}")


if __name__ == "__main__":
    main()
