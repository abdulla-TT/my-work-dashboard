"""Fetch GH_USER's open PRs, open assigned issues and recent @-mentions and write them as JSON for the dashboard page."""

import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone

USER = os.environ.get("GH_USER", "abdulla-TT")
TOKEN = os.environ["GITHUB_TOKEN"]
OUT = sys.argv[1] if len(sys.argv) > 1 else "site/data.json"
MAX_MENTIONS = 10

AUTHOR = "author { login __typename }"

QUERY = f"""
query($prq: String!, $issueq: String!, $mentionq: String!) {{
  prs: search(query: $prq, type: ISSUE, first: 100) {{
    nodes {{
      ... on PullRequest {{
        number title url createdAt updatedAt isDraft reviewDecision mergeable mergeStateStatus baseRefName
        repository {{ nameWithOwner }}
        labels(first: 10) {{ nodes {{ name color }} }}
        comments(last: 100) {{ nodes {{ {AUTHOR} createdAt }} }}
        latestReviews(first: 50) {{ nodes {{ {AUTHOR} state submittedAt }} }}
        latestOpinionatedReviews(first: 50) {{ nodes {{ {AUTHOR} state submittedAt }} }}
        reviewRequests(first: 20) {{
          nodes {{ asCodeOwner requestedReviewer {{ ... on User {{ login }} ... on Team {{ name }} }} }}
        }}
      }}
    }}
  }}
  issues: search(query: $issueq, type: ISSUE, first: 100) {{
    nodes {{
      ... on Issue {{
        number title url createdAt updatedAt
        repository {{ nameWithOwner }}
        labels(first: 10) {{ nodes {{ name color }} }}
        comments(last: 1) {{ nodes {{ {AUTHOR} createdAt }} }}
      }}
    }}
  }}
  mentions: search(query: $mentionq, type: ISSUE, first: 30) {{
    nodes {{
      ... on Issue {{
        __typename number title url state
        repository {{ nameWithOwner }}
        {AUTHOR} createdAt body bodyText
        comments(last: 100) {{ nodes {{ {AUTHOR} createdAt url body bodyText }} }}
      }}
      ... on PullRequest {{
        __typename number title url state
        repository {{ nameWithOwner }}
        {AUTHOR} createdAt body bodyText
        comments(last: 100) {{ nodes {{ {AUTHOR} createdAt url body bodyText }} }}
        reviews(last: 30) {{
          nodes {{
            {AUTHOR} createdAt url body bodyText
            comments(first: 30) {{ nodes {{ {AUTHOR} createdAt url body bodyText }} }}
          }}
        }}
      }}
    }}
  }}
}}
"""

MENTION_RE = re.compile(rf"(?<![\w-])@{re.escape(USER)}(?![\w-])", re.IGNORECASE)


def graphql(query, variables):
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        body = json.load(resp)
    if body.get("errors"):
        if not body.get("data"):
            raise RuntimeError(body["errors"])
        # Partial results, e.g. team reviewers hidden from the Actions token.
        for err in body["errors"]:
            print("warning:", err.get("message"), file=sys.stderr)
    return body["data"]


_rules_cache = {}


def merge_rules(repo, branch):
    """Approval requirements from the repo's rulesets for branch (strictest rule wins)."""
    key = (repo, branch)
    if key not in _rules_cache:
        rules = {"required_approvals": 0, "code_owner_review": False}
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/rules/branches/{branch}",
            headers={"Authorization": f"bearer {TOKEN}", "Accept": "application/vnd.github+json"},
        )
        try:
            with urllib.request.urlopen(req) as resp:
                for rule in json.load(resp):
                    if rule.get("type") == "pull_request":
                        p = rule.get("parameters", {})
                        rules["required_approvals"] = max(
                            rules["required_approvals"], p.get("required_approving_review_count", 0)
                        )
                        rules["code_owner_review"] |= bool(p.get("require_code_owner_review"))
        except Exception as e:
            print(f"warning: could not read rules for {repo}@{branch}: {e}", file=sys.stderr)
        _rules_cache[key] = rules
    return _rules_cache[key]


def approval_status(pr, revs):
    rules = merge_rules(pr["repository"]["nameWithOwner"], pr["baseRefName"])
    missing = []
    if revs["blocked"]:
        missing.append("changes requested must be resolved")
    more = rules["required_approvals"] - len(revs["approved"])
    if more > 0:
        missing.append(f"{more} more approval{'s' if more > 1 else ''}")
    if revs["code_owners_pending"]:
        missing.append("code-owner approval")
    elif pr["reviewDecision"] == "REVIEW_REQUIRED" and more <= 0:
        missing.append("code-owner approval" if rules["code_owner_review"] else "a required approval")
    return {
        "ok": pr["reviewDecision"] in ("APPROVED", None) and not missing,
        "required_approvals": rules["required_approvals"],
        "code_owner_review": rules["code_owner_review"],
        "approvals": len(revs["approved"]),
        "missing": missing,
    }


def nodes(conn):
    return [n for n in (conn or {}).get("nodes") or [] if n]


def login(node):
    return (node.get("author") or {}).get("login", "ghost")


def is_human_other(node):
    author = node.get("author") or {}
    return author.get("__typename") != "Bot" and author.get("login") not in (None, USER)


def snippet(text, limit=220):
    text = " ".join((text or "").split())
    return text[:limit] + ("…" if len(text) > limit else "")


def reviewers(pr):
    opinionated = {login(r): r["state"] for r in nodes(pr["latestOpinionatedReviews"]) if is_human_other(r)}
    approved = sorted(u for u, s in opinionated.items() if s == "APPROVED")
    blocked = sorted(u for u, s in opinionated.items() if s == "CHANGES_REQUESTED")

    commenters = {login(r) for r in nodes(pr["latestReviews"]) if is_human_other(r)}
    commenters |= {login(c) for c in nodes(pr["comments"]) if is_human_other(c)}
    commented = sorted(commenters - set(approved) - set(blocked))

    requested, code_owners, review_requests = [], [], []
    for rr in nodes(pr["reviewRequests"]):
        who = rr.get("requestedReviewer") or {}
        name = who.get("login") or (who.get("name") and f"team:{who['name']}") or "team:(hidden team)"
        review_requests.append({"name": name, "code_owner": bool(rr.get("asCodeOwner"))})
        if rr.get("asCodeOwner"):
            code_owners.append(name)
        else:
            requested.append(name)

    return {
        "blocked": blocked,
        "approved": approved,
        "commented": commented,
        "requested": sorted(set(requested) - set(approved) - set(blocked)),
        "code_owners_pending": sorted(set(code_owners)),
        "review_requests": sorted(review_requests, key=lambda r: (not r["code_owner"], r["name"].lower())),
    }


def last_activity(*conns):
    items = [n for conn in conns for n in nodes(conn)]
    if not items:
        return None
    n = max(items, key=lambda x: x.get("submittedAt") or x["createdAt"])
    return {"author": login(n), "is_bot": (n.get("author") or {}).get("__typename") == "Bot"}


def mentions_in(item):
    """Every comment/review/body in item where someone else tagged USER."""
    where = {
        "repo": item["repository"]["nameWithOwner"],
        "number": item["number"],
        "title": item["title"],
        "item_url": item["url"],
        "kind": "PR" if item["__typename"] == "PullRequest" else "Issue",
        "state": item["state"],
    }
    sources = [dict(item, url=item["url"])]
    sources += nodes(item.get("comments"))
    for review in nodes(item.get("reviews")):
        sources.append(review)
        sources += nodes(review.get("comments"))

    found = []
    for s in sources:
        if not is_human_other(s):
            continue
        unquoted = "\n".join(l for l in (s.get("body") or "").splitlines() if not l.lstrip().startswith(">"))
        if MENTION_RE.search(unquoted):
            found.append(dict(where, by=login(s), at=s["createdAt"], url=s["url"], text=snippet(s.get("bodyText"))))
    return found


def main():
    data = graphql(
        QUERY,
        {
            "prq": f"author:{USER} is:pr is:open archived:false sort:updated-desc",
            "issueq": f"assignee:{USER} is:issue is:open archived:false sort:updated-desc",
            "mentionq": f"mentions:{USER} sort:updated-desc",
        },
    )

    prs = []
    for n in nodes(data["prs"]):
        revs = reviewers(n)
        prs.append(
            {
                "repo": n["repository"]["nameWithOwner"],
                "number": n["number"],
                "title": n["title"],
                "url": n["url"],
                "updated": n["updatedAt"],
                "draft": n["isDraft"],
                "review": n["reviewDecision"],
                "mergeable": n["mergeable"],
                "merge_state": n["mergeStateStatus"],
                "labels": nodes(n["labels"]),
                "reviewers": revs,
                "approval": approval_status(n, revs),
                "last": last_activity(n["comments"], n["latestReviews"]),
            }
        )

    issues = []
    for n in nodes(data["issues"]):
        issues.append(
            {
                "repo": n["repository"]["nameWithOwner"],
                "number": n["number"],
                "title": n["title"],
                "url": n["url"],
                "updated": n["updatedAt"],
                "labels": nodes(n["labels"]),
                "last": last_activity(n["comments"]),
            }
        )

    mentions = [m for n in nodes(data["mentions"]) for m in mentions_in(n)]
    mentions.sort(key=lambda m: m["at"], reverse=True)

    os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(
            {
                "user": USER,
                "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "prs": prs,
                "issues": issues,
                "mentions": mentions[:MAX_MENTIONS],
            },
            f,
            indent=1,
        )
    print(f"Wrote {len(prs)} PRs, {len(issues)} issues, {min(len(mentions), MAX_MENTIONS)} mentions to {OUT}")


if __name__ == "__main__":
    main()
