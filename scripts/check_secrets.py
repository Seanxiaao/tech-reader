#!/usr/bin/env python3
"""Refuse secrets and AWS or personal identifiers: this repository is public.

    scripts/check_secrets.py            every tracked file (CI)
    scripts/check_secrets.py --staged   what is about to be committed (.githooks/pre-commit)

Prints where a match is, never the match, because CI logs are public too. Standard library only.
"""
import os
import re
import subprocess
import sys

FORBIDDEN_FILES = re.compile(r"(^|/)(\.env(\..+)?|cdk\.context\.json|credentials|[^/]+\.(pem|key|db))$"
                             r"|(^|/)(cdk\.out|data|\.aws)/")
ALLOWED_FILES = re.compile(r"(^|/)\.env\.example$")
SKIP = re.compile(r"(^|/)package-lock\.json$")
PATTERNS = {
    "AWS access key": r"\b(AKIA|ASIA)[0-9A-Z]{16}\b",
    "AWS secret or session": r"""(?i)aws_?(secret_?access_?key|session_?token)["']?\s*[=:]\s*["']?[A-Za-z0-9/+=]{20,}""",
    "AWS account id": r"""(?i)arn:aws[\w-]*:[\w-]*:[\w-]*:\d{12}\b|account[\w -]{0,12}["']?\s*[=:]\s*["']?\d{12}\b"""
                      r"""|\b\d{12}\.dkr\.ecr""",
    "AWS resource id": r"\b(i|vol|vpc|subnet|sg|snap|eni)-[0-9a-f]{17}\b",
    "Tailscale key or name": r"\btskey-[\w-]{8,}|\b[a-z0-9-]+\.ts\.net\b",
    "Token or private key": r"\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_\w{20,}|\bsk-[A-Za-z0-9-]{20,}"
                            r"|-----BEGIN [A-Z ]*PRIVATE KEY",
    "Personal email": r"(?i)[\w.+-]+@(gmail|qq|163|outlook|hotmail|icloud)\.com\b",
}


def scan(path: str, content: str) -> list[str]:
    """Problems in one file, as "path:line: what"."""
    if FORBIDDEN_FILES.search(path) and not ALLOWED_FILES.search(path):
        return [f"{path}: must not be in git"]
    if SKIP.search(path):
        return []
    return [f"{path}:{n}: {name}" for n, line in enumerate(content.splitlines(), 1)
            for name, pattern in PATTERNS.items() if re.search(pattern, line)]


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def main(staged: bool) -> int:
    listing = ["diff", "--cached", "--name-only", "--diff-filter=d", "-z"] if staged else ["ls-files", "-z"]
    paths = [p for p in git(*listing).decode().split("\0") if p]
    problems = []
    for path in paths:                                       # ":path" is the staged version of the file
        problems += scan(path, git("show", f":{path}").decode("utf-8", errors="replace"))
    if problems:
        print("Not safe for a public repository:", *problems, sep="\n  ")
        return 1
    print(f"No secrets found in {len(paths)} files.")
    return 0


if __name__ == "__main__":
    os.chdir(git("rev-parse", "--show-toplevel").decode().strip())
    sys.exit(main("--staged" in sys.argv[1:]))
