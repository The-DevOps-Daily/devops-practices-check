# devops-practices-check

```bash
python3 devops_practices_check.py /path/to/repo
```

Prints a scorecard of 10 DevOps practices for a git repository, from git data only: the file list and CI files on the default branch, 90 days of first-parent history, branch tips and tags. It never runs project code and needs only Python 3.9+ and git. No dependencies. It reports evidence a repository can hold; it cannot tell you whether the team does the practice well.

```text
prometheus @ f211ea680f (2026-12-01T23:00:42+01:00), window 90d, script 3ac0de09f9a0

  Infrastructure as code     partial    deploy config only: Dockerfile, Dockerfile.distroless
  Trunk-based development    found      landings on 61/64 weekdays; 30 branches active in 14d, median commit span 0.05d over 30 branches, 12 over 7d
  Continuous integration     found      9 of 16 CI files run on push/PR, e.g. .github/workflows/automerge-dependabot.yml
  Test automation            found      372 test files; test commands in CI files: go test, make check, make test
  Deployment automation      found      deploy/release config in CI: publish_main:, publish_release:, publish_ui_release:; 25 tags in 90d
  Small batches              found      455 landings; files per change median 2, p90 8
  Peer review, not a CAB     found      453/455 landings reference a PR/MR; CODEOWNERS: yes
  Security in the pipeline   found      dependency bot: renovate.json; scanners in CI: codeql, govulncheck, scorecard, zizmor; lockfiles: go.sum, pnpm-lock.yaml
  Observability and on-call  ask        a scan cannot judge this, ask the team
  Blameless postmortems      ask        a scan cannot judge this, ask the team

  found 7, partial 1, not found 0, ask a person 2
```

Options: `--days 90` (history window), `--branch-days 14` (a branch is active if its tip is this recent), `--branch origin/main` (default branch, detected from `origin/HEAD`), `--json`.

## Files

- `devops_practices_check.py`: the check. Every rule and threshold is at the top of the file or in `score()`.
- `test_check.py`: builds two throwaway fixture repos, one shaped like a team that follows the practices and one that does not, and checks both the statuses and the metrics behind them. The fixtures test the heuristics, not real workflows. Run `python3 test_check.py`.
- `run-examples.sh`: partial-clones uv, Prometheus and Flux and writes `results/`. The clone downloads history and trees; git then fetches only the CI files the check reads, on demand.
- `results/`: the recorded runs, as text and JSON, each stamped with the commit and the script hash.

## How each practice is scored

| Practice | found | partial |
|---|---|---|
| Infrastructure as code | Terraform, OpenTofu, Packer, Pulumi, Helm, Kustomize, Bicep, CDK, Ansible or Serverless files | only a Dockerfile, Compose file or platform config |
| Trunk-based development | landings on 80% or more of weekdays and a median branch commit span of 1 day or less | one of the two, or landings alone when no branch can be measured |
| Continuous integration | a CI file that runs on push or PR (GitHub and Forgejo workflows must name `push`, `pull_request`, `pull_request_target` or `merge_group` under the top-level `on:` key; other CI systems run on push by default) | CI files, none of them on push or PR |
| Test automation | test files and a test command in a CI file | one of the two |
| Deployment automation | deploy, publish or release config in CI: a known deploy command or action, an `environment:` key, or a job named `deploy*`, `publish*` or `release*` | tags in the window, but no such config |
| Small batches | median files per landing 5 or less and p90 20 or less | median 10 or less |
| Peer review, not a CAB | 90% of landings reference a PR or MR (`(#123)`, `Merge pull request #123`, or `See merge request group/project!123`) | 50% |
| Security in the pipeline | a dependency bot, a scanner in CI and a lockfile | one or two of the three |
| Observability and on-call | always `ask` | |
| Blameless postmortems | always `ask` | |

The thresholds are ours, not DORA's. DORA's own guidance is quoted in the post. Medians use the usual definition (mean of the two middle values for an even count); p90 is the sorted value at index `0.9 * (n - 1)`, rounded half up, the same as the `jq` commands in the post.

## What it cannot tell you

- `found` means the configuration exists, not that it runs or that the team uses it well. Files count wherever they are: in Flux, most of the IaC files are test fixtures and integration-test infrastructure. A job named `publish` counts even if it never publishes, and a CI file that nobody waits for still counts.
- Landing cadence measures how busy a project is as much as how it integrates: a project with few maintainers lands on fewer days even if every branch is short.
- Trunk-based development is scored on two proxies: landing cadence and the **commit span** of each active branch (oldest author date to newest commit date among the branch commits that are not on the default branch). This is not branch lifetime: a one-commit branch that stayed open for a week reads as 0 days, and a rebased commit keeps its old author date. The branch count is reported but not scored, so the score does not test DORA's "three or fewer active branches". Forks are invisible.
- A landing that references a PR may have been merged with no review. Use the GitHub API for reviews (`gh pr list --json reviews`).
- A deploy done by a platform on push (Cloudflare Pages, Vercel, Netlify Git integration) has no deploy config in CI, so it reads as `not found`.
- On-call configuration, alert rules, runbooks and postmortems can live in a repository, but a scan cannot tell whether anyone acts on them. Those two practices always read `ask`.
- Shallow clones: the check stops with an error if the default branch's first-parent history ends inside the window. Deepen it with `git fetch --deepen=<n>`. Branch commits older than the clone are not checked, so commit spans can read shorter than they are.

The post explains each practice, the DORA research behind it, and the questions a script cannot answer: https://devops-daily.com/posts/devops-practices

## License

MIT
