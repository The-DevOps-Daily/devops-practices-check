#!/usr/bin/env python3
"""Build two throwaway repos and check that the scorecard tells them apart.

Run: python3 test_check.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DAY = 86400


def sh(repo, *args, when=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{int(when)} +0000"
    subprocess.run(["git", "-C", repo, *args], check=True, env=env, capture_output=True)


def write(repo, path, text):
    full = os.path.join(repo, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as fh:
        fh.write(text)


def good_repo(repo, now):
    sh(repo, "init", "-q", "-b", "main")
    write(repo, ".github/workflows/ci.yml", "on: [push, pull_request]\njobs:\n  test:\n    steps:\n      - run: go test ./...\n"
          "  scan:\n    steps:\n      - uses: github/codeql-action/analyze@v3\n  deploy:\n    environment: production\n")
    write(repo, ".github/dependabot.yml", "version: 2\n")
    write(repo, "infra/main.tf", "terraform {}\n")
    write(repo, "go.sum", "")
    write(repo, "app_test.go", "package app\n")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "Initial setup (#1)", when=now - 100 * DAY)
    for i in range(90):  # one small change a day, each through a PR
        write(repo, f"src/f{i}.go", "package app\n")
        sh(repo, "add", "-A")
        sh(repo, "commit", "-qm", f"Change {i} (#{i + 2})", when=now - (89 - i) * DAY)
    sh(repo, "checkout", "-qb", "feature/small-fix")  # a branch opened a few hours ago
    write(repo, "src/fix.go", "package app\n")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "wip", when=now - 3 * 3600)
    sh(repo, "checkout", "-q", "main")


def bad_repo(repo, now):
    sh(repo, "init", "-q", "-b", "main")
    write(repo, "README.md", "x\n")
    write(repo, ".github/workflows/manual.yml",  # manual-only: must not count as CI
          "on:\n  workflow_dispatch:\njobs:\n  build:\n    steps:\n      - run: docker push example/app\n")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "init", when=now - 100 * DAY)
    for i in range(3):  # three big drops a month apart, pushed straight to main
        for j in range(40):
            write(repo, f"src/{i}/f{j}.py", "x = 1\n")
        sh(repo, "add", "-A")
        sh(repo, "commit", "-qm", f"release {i}", when=now - (80 - 30 * i) * DAY)
    sh(repo, "checkout", "-qb", "feature/big-rewrite")  # a branch that lives for weeks
    for d in (40, 20, 1):
        write(repo, f"rewrite/{d}.py", "y = 2\n")
        sh(repo, "add", "-A")
        sh(repo, "commit", "-qm", f"wip {d}", when=now - d * DAY)
    sh(repo, "checkout", "-q", "main")


def run(repo):
    out = subprocess.run([sys.executable, os.path.join(HERE, "devops_practices_check.py"), "--json", repo],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def main():
    now = time.time()
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        good, bad = os.path.join(tmp, "good"), os.path.join(tmp, "bad")
        os.makedirs(good)
        os.makedirs(bad)
        good_repo(good, now)
        bad_repo(bad, now)
        expect_good = {"Infrastructure as code": "found", "Trunk-based development": "found",
                       "Continuous integration": "found",
                       "Test automation": "found", "Deployment automation": "found",
                       "Small batches": "found", "Peer review, not a CAB": "found",
                       "Security in the pipeline": "found"}
        expect_bad = {"Infrastructure as code": "not found", "Trunk-based development": "not found",
                      "Continuous integration": "partial", "Test automation": "not found",
                      "Deployment automation": "found", "Small batches": "not found",
                      "Peer review, not a CAB": "not found", "Security in the pipeline": "not found"}
        for name, repo, expect in (("good", good, expect_good), ("bad", bad, expect_bad)):
            result = run(repo)
            got = {r["practice"]: r["status"] for r in result["scorecard"]}
            for practice, want in expect.items():
                ok = got[practice] == want
                failures += not ok
                print(f"{'ok  ' if ok else 'FAIL'} {name:<4} {practice:<26} want {want:<9} got {got[practice]}")
            if name == "bad":  # the metrics behind the statuses, not only the labels
                m = result["metrics"]
                for key, want in (("branches_older_than_7d", 1), ("landings_via_pr", 0),
                                  ("files_per_change_median", 40), ("ci_files_triggered", 0)):
                    ok = m[key] == want
                    failures += not ok
                    print(f"{'ok  ' if ok else 'FAIL'} bad  metric {key:<19} want {want:<9} got {m[key]}")
    print("all checks passed" if not failures else f"{failures} checks failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
