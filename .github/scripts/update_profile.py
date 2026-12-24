#!/usr/bin/env python3
"""Refresh the profile's pull-request statuses and contribution snapshot."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

LOGIN = "rajvirsingh2"
API_URL = "https://api.github.com/graphql"
START_MARKER = "<!-- PR_STATUS_TABLE:START -->"
END_MARKER = "<!-- PR_STATUS_TABLE:END -->"
PR_ROW = re.compile(
    r"^\|\s*\[([^]]+)\]\(https://github\.com/([^/]+)/([^/]+)\)\s*\|\s*"
    r"\[#(\d+)\]\(https://github\.com/([^/]+)/([^/]+)/pull/(\d+)\)\s*\|"
    r"\s*`[^`]+`\s*\|"
)

CONTRIBUTIONS_QUERY = """
query($login: String!) {
  user(login: $login) {
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays { date contributionCount }
        }
      }
    }
  }
}
"""

PR_QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) { state isDraft reviewDecision }
  }
}
"""

THEMES = {
    "dark": {
        "bg": "#17151D", "border": "#51465B", "text": "#FFF8FC",
        "body": "#E5DCE9", "muted": "#C5B7CE", "dim": "#9B8AA3",
        "bars": ["#342D3A", "#70536E", "#A66B8A", "#D28DA7", "#F0A6B8"],
    },
    "light": {
        "bg": "#FFFBFD", "border": "#E3D8E5", "text": "#32263A",
        "body": "#493B51", "muted": "#725A7A", "dim": "#8A778F",
        "bars": ["#F1EAF1", "#E8C6D3", "#D69DB5", "#B97795", "#8B526F"],
    },
}


def graphql(token: str, query: str, variables: dict) -> dict:
    payload = json.dumps({"query": query, "variables": variables}).encode()
    request = urllib.request.Request(
        API_URL,
        data=payload,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": f"{LOGIN}-profile-readme-updater",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read())
    if result.get("errors"):
        raise RuntimeError(f"GitHub GraphQL error: {result['errors']}")
    return result["data"]


def pr_status(token: str, owner: str, repo: str, number: int) -> str:
    data = graphql(token, PR_QUERY, {"owner": owner, "repo": repo, "number": number})
    pr = (data.get("repository") or {}).get("pullRequest")
    if not pr:
        raise RuntimeError(f"Pull request not found: {owner}/{repo}#{number}")
    if pr["state"] == "MERGED":
        return "Merged"
    if pr["state"] == "CLOSED":
        return "Closed"
    if pr["isDraft"]:
        return "Draft"
    if pr["reviewDecision"] == "APPROVED":
        return "Approved"
    return "Open"


def update_pr_table(readme: str, token: str) -> str:
    if readme.count(START_MARKER) != 1 or readme.count(END_MARKER) != 1:
        raise RuntimeError("README.md must contain exactly one PR status marker pair")
    start = readme.index(START_MARKER) + len(START_MARKER)
    end = readme.index(END_MARKER)
    if end < start:
        raise RuntimeError("PR status markers are out of order")

    block = readme[start:end]
    changed = []
    updated = []
    for line in block.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        match = PR_ROW.match(body)
        if not match:
            updated.append(line)
            continue
        _, owner, repo, number, pr_owner, pr_repo, pr_number = match.groups()
        if (owner, repo, number) != (pr_owner, pr_repo, pr_number):
            raise RuntimeError(f"Repository and pull request link disagree: {line}")
        status = pr_status(token, owner, repo, int(number))
        new_body = re.sub(r"\| `[^`]+` \|", f"| `{status}` |", body, count=1)
        if new_body != body:
            changed.append(f"{owner}/{repo}#{number}: {status}")
        updated.append(new_body + ending)
    if not any(PR_ROW.match(line.rstrip("\r\n")) for line in block.splitlines(keepends=True)):
        raise RuntimeError("No pull-request rows found inside the marked table")
    row_count = sum(PR_ROW.match(line) is not None for line in block.splitlines())
    print(f"Refreshed {row_count} PR statuses")
    for item in changed:
        print(f"  {item}")
    return readme[:start] + "".join(updated) + readme[end:]


def contribution_data(token: str) -> dict:
    data = graphql(token, CONTRIBUTIONS_QUERY, {"login": LOGIN})
    user = data.get("user")
    if not user:
        raise RuntimeError(f"GitHub user not found: {LOGIN}")
    collection = user["contributionsCollection"]
    calendar = collection["contributionCalendar"]
    days = [
        day
        for week in calendar["weeks"]
        for day in week["contributionDays"]
    ][-28:]
    if not days:
        raise RuntimeError("GitHub returned an empty contribution calendar")
    return {
        "days": days,
        "total": calendar["totalContributions"],
        "commits": collection["totalCommitContributions"],
        "prs": collection["totalPullRequestContributions"],
        "issues": collection["totalIssueContributions"],
    }


def render_activity(theme_name: str, stats: dict) -> str:
    theme = THEMES[theme_name]
    days = stats["days"]
    maximum = max((day["contributionCount"] for day in days), default=1)
    max_log = math.log1p(max(1, maximum))
    bars = []
    for index, day in enumerate(days):
        count = int(day["contributionCount"])
        height = 3.0 if count == 0 else max(6.0, math.log1p(count) / max_log * 36)
        y = 112 - height
        x = 18 + index * 10.7
        level = 0 if count == 0 else min(4, max(1, math.ceil(math.log1p(count) / max_log * 4)))
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="7.5" height="{height:.1f}" '
            f'rx="2" fill="{theme["bars"][level]}"><title>{escape(day["date"])}: {count}</title></rect>'
        )

    total = f'{stats["total"]:,}'
    value_x = 18 + len(total) * 14 + 8
    first = dt.date.fromisoformat(days[0]["date"])
    last = dt.date.fromisoformat(days[-1]["date"])
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="880" height="142" viewBox="0 0 880 142" role="img" aria-label="GitHub activity snapshot">
  <title>GitHub Activity Snapshot</title>
  <rect x="0.5" y="0.5" width="535" height="141" rx="12" fill="{theme["bg"]}" stroke="{theme["border"]}"/>
  <text x="18" y="25" fill="{theme["muted"]}" font-family="monospace" font-size="10" letter-spacing="1">ACTIVITY · LAST 28 DAYS</text>
  <text x="518" y="25" text-anchor="end" fill="{theme["dim"]}" font-family="monospace" font-size="10">{last.strftime("%b %Y").upper()}</text>
  <text x="18" y="57" fill="{theme["text"]}" font-family="sans-serif" font-size="25" font-weight="600">{total}</text>
  <text x="{value_x}" y="57" fill="{theme["muted"]}" font-family="sans-serif" font-size="12">contributions in the past year</text>
  {chr(10).join(bars)}
  <text x="18" y="130" fill="{theme["dim"]}" font-family="monospace" font-size="9.5">{first.strftime("%b")} {first.day}</text>
  <text x="268" y="130" text-anchor="middle" fill="{theme["muted"]}" font-family="monospace" font-size="9.5">{stats["commits"]} commits · {stats["prs"]} PRs · {stats["issues"]} issues</text>
  <text x="518" y="130" text-anchor="end" fill="{theme["dim"]}" font-family="monospace" font-size="9.5">{last.strftime("%b")} {last.day}</text>

  <rect x="550.5" y="0.5" width="329" height="141" rx="12" fill="{theme["bg"]}" stroke="{theme["border"]}"/>
  <text x="568" y="25" fill="{theme["muted"]}" font-family="monospace" font-size="10" letter-spacing="1">OPEN-SOURCE CONTRIBUTIONS</text>
  <text x="568" y="66" fill="{theme["text"]}" font-family="sans-serif" font-size="27" font-weight="600">{stats["prs"]}</text>
  <text x="608" y="66" fill="{theme["muted"]}" font-family="sans-serif" font-size="12">pull-request contributions this year</text>
  <line x1="568" y1="82" x2="862" y2="82" stroke="{theme["border"]}"/>
  <text x="568" y="105" fill="{theme["body"]}" font-family="sans-serif" font-size="12">Android · systems · open source</text>
  <text x="568" y="124" fill="{theme["dim"]}" font-family="monospace" font-size="9.5">updated {last.isoformat()}</text>
</svg>
'''
    return svg


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("GITHUB_TOKEN is required", file=sys.stderr)
        return 2
    root = Path(__file__).resolve().parents[2]
    readme_path = root / "README.md"
    assets = root / "assets"
    assets.mkdir(exist_ok=True)
    try:
        readme = readme_path.read_text(encoding="utf-8")
        updated_readme = update_pr_table(readme, token)
        stats = contribution_data(token)
        for theme in THEMES:
            (assets / f"activity-{theme}.svg").write_text(
                render_activity(theme, stats), encoding="utf-8"
            )
        readme_path.write_text(updated_readme, encoding="utf-8")
    except (OSError, KeyError, TypeError, ValueError, urllib.error.URLError, RuntimeError) as exc:
        print(f"Profile refresh failed: {exc}", file=sys.stderr)
        return 1
    print("Updated assets/activity-dark.svg and assets/activity-light.svg")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
