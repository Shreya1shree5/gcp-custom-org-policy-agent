"""Thin GitHub REST API wrapper for the one call this project needs beyond
plain git: opening the PR itself.
"""

import os

import requests

GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]
REPO = os.environ["GITHUB_REPOSITORY"]  # "owner/repo", set automatically by Actions

API_ROOT = "https://api.github.com"
HEADERS = {
    "Authorization": f"Bearer {GITHUB_TOKEN}",
    "Accept": "application/vnd.github+json",
}


def create_pull_request(branch: str, base: str, title: str, body: str) -> str:
    resp = requests.post(
        f"{API_ROOT}/repos/{REPO}/pulls",
        headers=HEADERS,
        json={"title": title, "head": branch, "base": base, "body": body},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["html_url"]
