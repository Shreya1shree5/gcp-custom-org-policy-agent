"""Branch/commit/push via plain git subprocess calls. Runs inside a real
checkout on the Actions runner (with GITHUB_TOKEN wired for push access via
actions/checkout's default credential persistence), so this is simpler and
more reliable than reimplementing commits over the Contents API.
"""

import subprocess
import sys


def run(*args: str) -> str:
    try:
        result = subprocess.run(args, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as e:
        # capture_output means git's actual stdout/stderr only lives on the
        # exception object - without printing it here, a failure like a
        # rejected push shows only "exit status 1" in the Actions log with
        # no way to tell what actually went wrong.
        print(f"Command failed: {' '.join(args)}", file=sys.stderr)
        if e.stdout:
            print(f"--- stdout ---\n{e.stdout}", file=sys.stderr)
        if e.stderr:
            print(f"--- stderr ---\n{e.stderr}", file=sys.stderr)
        raise
    return result.stdout


def create_branch(name: str) -> None:
    run("git", "checkout", "-b", name)


def commit_all(path: str, message: str) -> bool:
    """Returns False if there was nothing to commit.

    Deliberately `git add <path>`, never `git add -A` - scoping to the one
    directory this script actually writes to (generated-policies/<slug>/)
    makes it structurally impossible to accidentally sweep up something else
    in the workspace (e.g. a stray credential file a future step drops at
    the repo root) into a generated-policy PR.
    """
    run("git", "add", path)
    status = run("git", "status", "--porcelain")
    if not status.strip():
        return False
    run("git", "-c", "user.name=org-policy-bot", "-c", "user.email=bot@example.com", "commit", "-m", message)
    return True


def push(branch: str) -> None:
    run("git", "push", "origin", branch)
