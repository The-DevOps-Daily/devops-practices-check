#!/usr/bin/env python3
"""Print a DevOps practices scorecard for a git repository.

Reads only git data: the file list and CI files on the default branch, the
first-parent history of the last N days, branch tips and tags. It never runs
project code. Works on a partial clone (--filter=blob:none) and on a clone
made with --shallow-since, as long as the window fits inside the clone.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys

CI_PATTERNS = [
    r"^\.github/workflows/[^/]+\.ya?ml$",
    r"^\.gitlab-ci\.ya?ml$",
    r"^Jenkinsfile$",
    r"^\.circleci/config\.ya?ml$",
    r"^azure-pipelines\.ya?ml$",
    r"^\.buildkite/[^/]+\.ya?ml$",
    r"^bitbucket-pipelines\.ya?ml$",
    r"^\.drone\.ya?ml$",
    r"^\.woodpecker(\.ya?ml|/[^/]+\.ya?ml)$",
    r"^bitrise\.ya?ml$",
    r"^\.forgejo/workflows/[^/]+\.ya?ml$",
]
IAC_PATTERNS = [
    r"\.tf$", r"\.tofu$", r"\.pkr\.hcl$", r"(^|/)Pulumi\.ya?ml$",
    r"(^|/)Chart\.yaml$", r"(^|/)kustomization\.ya?ml$", r"\.bicep$",
    r"(^|/)cdk\.json$", r"(^|/)ansible\.cfg$", r"(^|/)playbooks?/",
    r"(^|/)serverless\.ya?ml$", r"(^|/)terragrunt\.hcl$",
]
DEPLOY_CONFIG_PATTERNS = [
    r"(^|/)Dockerfile[^/]*$", r"(^|/)Containerfile$",
    r"(^|/)(docker-)?compose[^/]*\.ya?ml$", r"(^|/)wrangler\.(toml|jsonc?)$",
    r"(^|/)fly\.toml$", r"(^|/)netlify\.toml$", r"(^|/)vercel\.json$",
    r"(^|/)app\.ya?ml$", r"(^|/)Procfile$",
]
TEST_PATTERNS = [
    r"(^|/)(tests?|__tests__|spec|e2e|integration-tests?)/",
    r"_test\.(go|py|rs|exs?)$", r"(^|/)test_[^/]+\.py$",
    r"\.(test|spec)\.(js|jsx|ts|tsx|mjs|cjs)$", r"Tests?\.(java|kt|cs)$",
]
LOCKFILES = {
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "bun.lock",
    "go.sum", "poetry.lock", "uv.lock", "Pipfile.lock", "Cargo.lock",
    "Gemfile.lock", "composer.lock", "mix.lock", "packages.lock.json",
    ".terraform.lock.hcl", "requirements.lock",
}
DEP_BOT_FILES = {
    ".github/dependabot.yml", ".github/dependabot.yaml", "renovate.json",
    "renovate.json5", ".renovaterc", ".renovaterc.json", ".github/renovate.json",
    ".github/renovate.json5", ".gitlab/renovate.json",
}
CODEOWNERS_FILES = {"CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS", ".gitlab/CODEOWNERS"}
HOOK_FILES = {".pre-commit-config.yaml", "lefthook.yml", ".lefthook.yml"}
OPS_DOC_PATTERN = r"(^|/)(runbooks?|postmortems?|post-mortems?)(/|\.md$)"

TEST_CMD = re.compile(
    r"(go test|cargo (test|nextest)|pytest|tox\b|nox\b|npm (run )?test|pnpm (run )?test|"
    r"yarn (run )?test|bun test|vitest|jest|mvn (-\S+ )*(test|verify)|gradle\w* (test|check)|"
    r"make (test|check)|rspec|phpunit|dotnet test|mix test|ctest)", re.I)
DEPLOY_CMD = re.compile(
    r"(^\s*environment:|^\s*(deploy|publish|release)[\w-]*:\s*$|kubectl (apply|rollout)|helm (upgrade|install)|"
    r"terraform apply|tofu apply|wrangler (deploy|pages deploy)|docker push|docker/build-push-action|"
    r"goreleaser|twine upload|gh-action-pypi-publish|(npm|pnpm|yarn) publish|cargo publish|"
    r"flyctl deploy|gcloud \S+ deploy|aws deploy|sam deploy|cdk deploy|serverless deploy|"
    r"argocd app sync|vercel deploy|netlify deploy|action-gh-release|gh release create|deploy-pages)",
    re.I | re.M)
SECURITY_CMD = re.compile(
    r"(codeql|trivy|grype|syft|gitleaks|trufflehog|semgrep|snyk|osv-scanner|zizmor|"
    r"dependency-review|govulncheck|cargo[- ]audit|cargo[- ]deny|pip-audit|npm audit|"
    r"pnpm audit|bandit|checkov|tfsec|kics|scorecard|cosign|slsa)", re.I)
# GitHub/Forgejo workflows must name a push, PR or merge-queue event; other CI systems run on push by default.
GH_TRIGGER = re.compile(r"\b(push|pull_request|pull_request_target|merge_group)\b")
PR_REF = re.compile(r"(\(#\d+\)\s*$|^Merge pull request #\d+|^See merge request \S*!\d+)", re.M)
BOT_BRANCH = re.compile(r"(dependabot|renovate|gh-readonly-queue|release-please|changeset-release|pre-commit-ci|snyk-)", re.I)


def git(repo, *args, check=True):
    res = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if check and res.returncode != 0:
        sys.exit(f"git {' '.join(args)} failed: {res.stderr.strip()}")
    return res.stdout


def default_branch(repo, given):
    if given:
        return given
    ref = git(repo, "symbolic-ref", "-q", "refs/remotes/origin/HEAD", check=False).strip()
    if ref:
        return ref.replace("refs/remotes/", "")
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()


def matches(path, patterns):
    return any(re.search(p, path) for p in patterns)


def read_files(repo, ref, paths):
    return {p: git(repo, "show", f"{ref}:{p}") for p in paths}  # exits with git's error if a blob cannot be fetched


def on_block(text):
    """The top-level `on:` section of a GitHub/Forgejo workflow (YAML 1.1 may read the key as `true`)."""
    lines, out, inside = text.splitlines(), [], False
    for line in lines:
        top = line[:1] not in ("", " ", "\t")
        if top:
            inside = bool(re.match(r"""^["']?(on|true)["']?\s*:""", line))
        if inside:
            out.append(line)
    return "\n".join(out)


def shallow_boundary(repo):
    path = git(repo, "rev-parse", "--git-path", "shallow").strip()
    if not os.path.isabs(path):
        path = os.path.join(repo, path)
    if os.path.exists(path):
        with open(path) as fh:
            return {line.strip() for line in fh if line.strip()}
    return set()


def history(repo, ref, since_ts):
    """First-parent landings on the default branch since since_ts."""
    fmt = "\x1e%H\x1f%ct\x1f%P\x1f%s"
    bodies = {}
    for block in git(repo, "log", "--first-parent", f"--since={since_ts}", "--format=%H%x1f%B%x1e", ref).split("\x1e"):
        sha, _, body = block.strip().partition("\x1f")
        bodies[sha] = body
    raw = git(repo, "log", "--first-parent", "--diff-merges=first-parent", "--name-only",
              f"--since={since_ts}", f"--format={fmt}", ref)
    boundary = shallow_boundary(repo)
    oldest = git(repo, "log", "--first-parent", "--format=%H %ct", ref).splitlines()[-1].split()
    if oldest[0] in boundary and int(oldest[1]) > since_ts:
        sys.exit(f"shallow clone ends at {dt.datetime.fromtimestamp(int(oldest[1]), dt.timezone.utc):%Y-%m-%d}, "
                 "inside the window: deepen it (git fetch --shallow-since=<older date>) or use a full clone")
    changes = []
    for block in raw.split("\x1e")[1:]:
        head, _, files = block.partition("\n")
        sha, ts, parents, subject = head.split("\x1f", 3)
        if sha in boundary:  # parent not in the clone, its file list would be the whole tree
            continue
        changes.append({
            "sha": sha, "ts": int(ts), "subject": subject,
            "pr_ref": bool(PR_REF.search(subject) or PR_REF.search(bodies.get(sha, ""))),
            "files": len([f for f in files.splitlines() if f.strip()]),
            "merge": len(parents.split()) > 1,
        })
    return changes


def weekdays(start, end):
    days, d = 0, start
    while d < end:
        if d.weekday() < 5:
            days += 1
        d += dt.timedelta(days=1)
    return days


def percentile(values, q):
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(q * (len(s) - 1) + 0.5)))  # round half up, same as the jq in the post
    return s[k]


def collect(repo, ref, days, branch_days):
    now = int(git(repo, "log", "-1", "--format=%ct", ref).strip())
    since = now - days * 86400
    files = git(repo, "ls-tree", "-r", "--name-only", ref).splitlines()
    base = {f.rsplit("/", 1)[-1] for f in files}

    ci = [f for f in files if matches(f, CI_PATTERNS)]
    ci_texts = {p: "\n".join(l for l in t.splitlines() if not l.lstrip().startswith(("#", "//")))
                for p, t in read_files(repo, ref, ci).items()}
    ci_text = "\n".join(ci_texts.values())
    ci_triggered = [p for p, t in ci_texts.items()
                    if not p.startswith((".github/", ".forgejo/")) or GH_TRIGGER.search(on_block(t))]
    changes = history(repo, ref, since)

    start = dt.datetime.fromtimestamp(since, dt.timezone.utc).date() + dt.timedelta(days=1)
    end = dt.datetime.fromtimestamp(now, dt.timezone.utc).date() + dt.timedelta(days=1)
    landing_days = {dt.datetime.fromtimestamp(c["ts"], dt.timezone.utc).date() for c in changes}
    weekday_landings = len([d for d in landing_days if d.weekday() < 5 and start <= d < end])
    total_weekdays = weekdays(start, end)

    short_ref = ref.split("/", 1)[-1]
    branches = []
    for line in git(repo, "for-each-ref", "--format=%(refname)\x1f%(committerdate:unix)",
                    "refs/remotes", "refs/heads").splitlines():
        name, _, ts = line.partition("\x1f")
        short = re.sub(r"^refs/(remotes/[^/]+|heads)/", "", name)
        if short in ("HEAD", short_ref) or not ts:
            continue
        if now - int(ts) <= branch_days * 86400:
            branches.append(short)
    branches = sorted(set(branches))
    bot = [b for b in branches if BOT_BRANCH.search(b)]
    ages = []  # commit span: oldest author date to newest commit date among commits not on the default branch
    for b in branches:
        if BOT_BRANCH.search(b):
            continue
        full = next((r for r in (f"origin/{b}", b) if git(repo, "rev-parse", "-q", "--verify", r, check=False)), None)
        stamps = git(repo, "log", "--format=%at %ct", f"{ref}..{full}", check=False).split()
        if full and stamps:
            first_author = min(int(x) for x in stamps[0::2])
            tip = max(int(x) for x in stamps[1::2])
            ages.append(max(0.0, (tip - first_author) / 86400))

    tags = []
    for line in git(repo, "for-each-ref", "--format=%(refname:short)\x1f%(creatordate:unix)",
                    "refs/tags").splitlines():
        name, _, ts = line.partition("\x1f")
        if ts and since <= int(ts) <= now:
            tags.append(name)

    sizes = [c["files"] for c in changes]
    return {
        "window_days": days,
        "branch_window_days": branch_days,
        "files_total": len(files),
        "ci_files": ci,
        "ci_files_triggered": len(ci_triggered),
        "ci_triggered_example": ci_triggered[0] if ci_triggered else None,
        "ci_runs_tests": sorted({m.group(0).lower() for m in TEST_CMD.finditer(ci_text)}),
        "ci_deploy_config": sorted({m.group(0).strip().lower() for m in DEPLOY_CMD.finditer(ci_text)}),
        "ci_security_tools": sorted({m.group(0).lower() for m in SECURITY_CMD.finditer(ci_text)}),
        "iac_files": [f for f in files if matches(f, IAC_PATTERNS)],
        "deploy_config_files": [f for f in files if matches(f, DEPLOY_CONFIG_PATTERNS)],
        "test_files": len([f for f in files if matches(f, TEST_PATTERNS)]),
        "lockfiles": sorted(LOCKFILES & base),
        "dep_bot": sorted(DEP_BOT_FILES & set(files)),
        "codeowners": sorted(CODEOWNERS_FILES & set(files)),
        "hooks": sorted((HOOK_FILES & set(files)) | ({".husky/"} if any(f.startswith(".husky/") for f in files) else set())),
        "ops_docs": sorted({re.search(OPS_DOC_PATTERN, f, re.I).group(0) for f in files if re.search(OPS_DOC_PATTERN, f, re.I)})[:10],
        "landings": len(changes),
        "landings_via_pr": len([c for c in changes if c["pr_ref"]]),
        "merge_commits": len([c for c in changes if c["merge"]]),
        "reverts": len([c for c in changes if c["subject"].startswith(("Revert ", 'Revert"'))]),
        "weekdays_with_landing": weekday_landings,
        "weekdays_total": total_weekdays,
        "files_per_change_median": statistics.median(sizes) if sizes else None,
        "files_per_change_p90": percentile(sizes, 0.9),
        "active_branches": len(branches),
        "active_bot_branches": len(bot),
        "branches_measured": len(ages),
        "branch_age_days_median": round(statistics.median(ages), 2) if ages else None,
        "branches_older_than_7d": len([x for x in ages if x > 7]),
        "tags_in_window": len(tags),
    }


def score(m):
    rows = []

    def add(practice, status, evidence):
        rows.append({"practice": practice, "status": status, "evidence": evidence})

    if m["iac_files"]:
        add("Infrastructure as code", "found", f"{len(m['iac_files'])} IaC files, e.g. {m['iac_files'][0]}")
    elif m["deploy_config_files"]:
        add("Infrastructure as code", "partial", f"deploy config only: {', '.join(m['deploy_config_files'][:3])}")
    else:
        add("Infrastructure as code", "not found", "no Terraform/Helm/Kustomize/Pulumi/Ansible/Dockerfile")

    human = m["active_branches"] - m["active_bot_branches"]
    share = m["weekdays_with_landing"] / m["weekdays_total"] if m["weekdays_total"] else 0
    age = m["branch_age_days_median"]
    ok_days, ok_branches = share >= 0.8, age is not None and age <= 1
    if age is None:  # no branch data: a single-branch clone, or pushes straight to main
        status = "partial" if ok_days else "not found"
        age_txt = "no branch commits to measure"
    else:
        status = "found" if ok_days and ok_branches else "partial" if ok_days or ok_branches else "not found"
        age_txt = (f"median commit span {age:g}d over {m['branches_measured']} branches, "
                   f"{m['branches_older_than_7d']} over 7d")
    add("Trunk-based development", status,
        f"landings on {m['weekdays_with_landing']}/{m['weekdays_total']} weekdays; "
        f"{human} branches active in {m['branch_window_days']}d, {age_txt}")

    if m["ci_files"] and m["ci_files_triggered"]:
        add("Continuous integration", "found",
            f"{m['ci_files_triggered']} of {len(m['ci_files'])} CI files run on push/PR, e.g. {m['ci_triggered_example']}")
    elif m["ci_files"]:
        add("Continuous integration", "partial", "CI files but no push/PR trigger seen")
    else:
        add("Continuous integration", "not found", "no CI config in the repo")

    tests, runs = m["test_files"] > 0, bool(m["ci_runs_tests"])
    status = "found" if tests and runs else "partial" if tests or runs else "not found"
    add("Test automation", status,
        f"{m['test_files']} test files; test commands in CI files: {', '.join(m['ci_runs_tests'][:4]) or 'none seen'}")

    if m["ci_deploy_config"]:
        add("Deployment automation", "found",
            f"deploy/release config in CI: {', '.join(m['ci_deploy_config'][:4])}; {m['tags_in_window']} tags in {m['window_days']}d")
    elif m["tags_in_window"]:
        add("Deployment automation", "partial",
            f"{m['tags_in_window']} tags in {m['window_days']}d, but no deploy or publish step seen in CI")
    else:
        add("Deployment automation", "not found",
            "no deploy config in CI and no tags (a platform may deploy on push)")

    med = m["files_per_change_median"]
    if med is None:
        add("Small batches", "not found", "no landings in the window")
    else:
        status = "found" if med <= 5 and (m["files_per_change_p90"] or 0) <= 20 else "partial" if med <= 10 else "not found"
        add("Small batches", status,
            f"{m['landings']} landings; files per change median {med:g}, p90 {m['files_per_change_p90']}")

    if m["landings"]:
        pr_share = m["landings_via_pr"] / m["landings"]
        status = "found" if pr_share >= 0.9 else "partial" if pr_share >= 0.5 else "not found"
        add("Peer review, not a CAB", status,
            f"{m['landings_via_pr']}/{m['landings']} landings reference a PR/MR; "
            f"CODEOWNERS: {'yes' if m['codeowners'] else 'no'}")
    else:
        add("Peer review, not a CAB", "not found", "no landings in the window")

    parts = [bool(m["dep_bot"]), bool(m["ci_security_tools"]), bool(m["lockfiles"])]
    status = "found" if all(parts) else "partial" if any(parts) else "not found"
    add("Security in the pipeline", status,
        f"dependency bot: {', '.join(m['dep_bot']) or 'no'}; scanners in CI: "
        f"{', '.join(m['ci_security_tools'][:4]) or 'none seen'}; lockfiles: {', '.join(m['lockfiles'][:3]) or 'none'}")

    docs = ", ".join(m["ops_docs"][:3])
    add("Observability and on-call", "ask", f"a scan cannot judge this, ask the team{'; ops docs: ' + docs if docs else ''}")
    add("Blameless postmortems", "ask", f"a scan cannot judge this, ask the team{'; ops docs: ' + docs if docs else ''}")
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("repo", nargs="?", default=".")
    ap.add_argument("--branch", help="default branch ref, e.g. origin/main")
    ap.add_argument("--days", type=int, default=90, help="history window (default 90)")
    ap.add_argument("--branch-days", type=int, default=14, help="a branch is active if its tip is this recent (default 14)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of the table")
    a = ap.parse_args()

    repo = os.path.abspath(a.repo)
    ref = default_branch(repo, a.branch)
    m = collect(repo, ref, a.days, a.branch_days)
    rows = score(m)
    with open(__file__, "rb") as fh:
        script_sha = hashlib.sha256(fh.read()).hexdigest()[:12]
    stamp = {
        "repo": os.path.basename(repo), "ref": ref,
        "head": git(repo, "rev-parse", ref).strip(),
        "head_date": git(repo, "log", "-1", "--format=%cI", ref).strip(),
        "script_sha256": script_sha,
    }
    if a.json:
        print(json.dumps({"stamp": stamp, "metrics": m, "scorecard": rows}, indent=2))
        return
    print(f"{stamp['repo']} @ {stamp['head'][:10]} ({stamp['head_date']}), window {a.days}d, script {script_sha}\n")
    width = max(len(r["practice"]) for r in rows)
    for r in rows:
        print(f"  {r['practice']:<{width}}  {r['status']:<9}  {r['evidence']}")
    counts = {s: len([r for r in rows if r["status"] == s]) for s in ("found", "partial", "not found", "ask")}
    print(f"\n  found {counts['found']}, partial {counts['partial']}, not found {counts['not found']}, "
          f"ask a person {counts['ask']}")


if __name__ == "__main__":
    main()
