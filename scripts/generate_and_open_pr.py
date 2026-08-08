"""CLI entry point: takes a plain-English requirement, calls the deployed
generator service, writes the validated output into generated-policies/<slug>/,
and opens a PR.

All the actual generation + CEL validation + retry work already happened
inside the Cloud Run service (service/main.py) before this script ever runs -
this script's only job is turning an already-validated response into a
reviewable PR. It never applies anything.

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

    body = "\n".join(
        [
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
    )
    pr_url = gh_api.create_pull_request(
        branch=branch,
        base=base_branch,
        title=f"Add custom org policy: {constraint_name}",
        body=body,
    )
    print(f"Opened PR: {pr_url}")


if __name__ == "__main__":
    main()
