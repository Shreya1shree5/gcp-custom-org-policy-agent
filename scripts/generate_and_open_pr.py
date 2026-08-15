"""CLI entry point: takes a plain-English requirement, calls the deployed
generator service, writes the validated output into generated-policies/<slug>/,
and opens a PR.

All the actual generation + CEL validation + retry work already happened
inside the Cloud Run service (service/main.py) before this script ever runs -
this script's only job is turning an already-validated response into a
reviewable PR. It never applies anything.

Optionally composes with gcp-iac-review-agent (a separate project/repo) for
a second AI opinion, if REVIEW_AGENT_URL/REVIEW_TOKEN are configured - see
get_review(). Deliberately NOT a second GitHub Actions workflow triggered on
pull_request: a PR opened via the default GITHUB_TOKEN (which is what
gh_api.create_pull_request uses) doesn't trigger other pull_request-triggered
workflows in the same repo, by GitHub's own design (recursion guard) - a
separate workflow file would have silently never fired. Folding the review
into this same run sidesteps that entirely, and also avoids needing a real
`terraform plan` (confirmed live: even a pure resource-creation plan requires
real GCP credentials this script doesn't have) - it sends the generated HCL
directly as the review input instead.

Also calls /impact-analysis on the same generator service (see get_impact())
- a dry run via Cloud Asset Inventory showing how many resources that
already exist would violate the policy if it were enforced today, before
anyone decides to merge it. No separate configuration needed for this one,
since it's the same service/token as /generate.

Usage: python scripts/generate_and_open_pr.py "<requirement text>"
"""

import os
import re
import sys

import requests

import gh_api
import git_ops


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        print(f"Missing required environment variable: {name}", file=sys.stderr)
        sys.exit(1)
    return value


def get_review(plan_text: str) -> str | None:
    """Optional second opinion from gcp-iac-review-agent's already-deployed
    service. Returns None (not an error) if REVIEW_AGENT_URL/REVIEW_TOKEN
    aren't set - this script works standalone without that integration.
    A configured-but-failing review degrades the same way (prints a warning,
    returns None) rather than failing the whole PR: the review is a bonus,
    not something the actual deliverable (the validated policy PR) should
    depend on.
    """
    agent_url = os.environ.get("REVIEW_AGENT_URL")
    review_token = os.environ.get("REVIEW_TOKEN")
    if not agent_url or not review_token:
        return None

    try:
        resp = requests.post(
            f"{agent_url.rstrip('/')}/review",
            headers={"X-Review-Token": review_token, "Content-Type": "application/json"},
            json={"plan": plan_text},
            timeout=60,
        )
        resp.raise_for_status()
        return resp.json()["summary"]
    except requests.RequestException as e:
        print(f"Second-opinion review unavailable, continuing without it: {e}", file=sys.stderr)
        return None


def get_impact(agent_url: str, generate_token: str, result: dict) -> dict | None:
    """Dry-run: how many resources that already exist would violate this
    policy today, via Cloud Asset Inventory (service/asset_inventory.py).
    Uses the same GENERATE_AGENT_URL/GENERATE_TOKEN already required for
    /generate - unlike get_review(), no separate configuration needed, since
    this hits a second endpoint on the same already-deployed service.
    Degrades the same way as get_review() on any failure (most likely on a
    fresh deploy: the service account not yet granted
    roles/cloudasset.viewer, or no GCP Organization/project access to scan)
    - prints a warning, returns None, never blocks the PR.
    """
    try:
        resp = requests.post(
            f"{agent_url}/impact-analysis",
            headers={"X-Generate-Token": generate_token, "Content-Type": "application/json"},
            json={
                "condition": result["condition"],
                "action_type": result["action_type"],
                "resource_types": result["resource_types"],
            },
            timeout=120,
        )
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        print(f"Impact analysis unavailable, continuing without it: {e}", file=sys.stderr)
        return None


def format_impact_section(impact: dict) -> list[str]:
    if impact["violating_count"] > 0:
        shown = impact["violating_resource_names"]
        lines = [
            "",
            "---",
            "### Impact if enforced today",
            "",
            f"**{impact['violating_count']} of {impact['total_checked']}** existing resource(s) in "
            f"`{impact['scope']}` would violate this policy right now:",
            "",
        ]
        lines += [f"- `{name}`" for name in shown]
        remaining = impact["violating_count"] - len(shown)
        if remaining > 0:
            lines.append(f"- ...and {remaining} more")
    else:
        lines = [
            "",
            "---",
            "### Impact if enforced today",
            "",
            f"Checked {impact['total_checked']} existing resource(s) in `{impact['scope']}` - "
            "none would violate this policy.",
        ]
    if impact["errors"]:
        lines += ["", f"_Couldn't check some resource types: {'; '.join(impact['errors'])}_"]
    return lines


def slugify(constraint_name: str) -> str:
    """'custom.disallowPublicSqlInstances' -> 'disallow-public-sql-instances'
    'custom.requireSSLOnCloudSQL' -> 'require-ssl-on-cloud-sql' (acronym runs
    stay together rather than exploding into one dash per letter).
    """
    base = constraint_name.split(".", 1)[-1]
    kebab = re.sub(r"(.)([A-Z][a-z]+)", r"\1-\2", base)
    kebab = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", kebab).lower()
    kebab = re.sub(r"[^a-z0-9-]+", "-", kebab).strip("-")
    return kebab or "generated-policy"


def main() -> None:
    if len(sys.argv) < 2:
        print('Usage: generate_and_open_pr.py "<requirement text>"', file=sys.stderr)
        sys.exit(1)
    requirement = sys.argv[1]

    agent_url = require_env("GENERATE_AGENT_URL").rstrip("/")
    generate_token = require_env("GENERATE_TOKEN")
    base_branch = os.environ.get("BASE_BRANCH", "main")

    resp = requests.post(
        f"{agent_url}/generate",
        headers={"X-Generate-Token": generate_token, "Content-Type": "application/json"},
        json={"requirement": requirement},
        timeout=120,
    )
    resp.raise_for_status()
    result = resp.json()

    constraint_name = result["name"]
    slug = slugify(constraint_name)
    out_dir = f"generated-policies/{slug}"
    os.makedirs(out_dir, exist_ok=True)

    with open(f"{out_dir}/custom_constraint.tf", "w", encoding="utf-8") as f:
        f.write(result["constraint_hcl"])
    with open(f"{out_dir}/test_fixtures.tf", "w", encoding="utf-8") as f:
        f.write(result["fixtures_hcl"])

    branch = f"org-policy/{slug}"
    git_ops.create_branch(branch)
    committed = git_ops.commit_all(out_dir, f"Add custom org policy: {constraint_name}")
    if not committed:
        print("No changes to commit (generated output matches what's already there).")
        return

    git_ops.push(branch)

    impact = get_impact(agent_url, generate_token, result)
    review_summary = get_review(result["constraint_hcl"])

    body_lines = [
        "Generated from this requirement:",
        "",
        f"> {requirement}",
        "",
        f"**Constraint:** `{constraint_name}` ({result['action_type']})",
        f"**Resource types:** {', '.join(result['resource_types'])}",
        "",
        "The CEL condition in `custom_constraint.tf` was checked with a real CEL "
        "interpreter against a compliant and a non-compliant example fixture "
        "(`test_fixtures.tf`) before this PR was opened - it discriminates the two "
        "correctly. This was **not** auto-applied to any organization; review the "
        "condition and both examples before merging, and confirm the example HCL "
        "actually matches the fixture the condition was validated against (see the "
        "comment at the top of `test_fixtures.tf`).",
    ]
    if impact:
        body_lines += format_impact_section(impact)
    if review_summary:
        body_lines += [
            "",
            "---",
            "### Second opinion from gcp-iac-review-agent",
            "",
            review_summary,
        ]
    body = "\n".join(body_lines)
    pr_url = gh_api.create_pull_request(
        branch=branch,
        base=base_branch,
        title=f"Add custom org policy: {constraint_name}",
        body=body,
    )
    print(f"Opened PR: {pr_url}")


if __name__ == "__main__":
    main()
