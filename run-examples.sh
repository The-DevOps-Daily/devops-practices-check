#!/usr/bin/env bash
# Re-create results/: partial clones (no file contents), 90-day window.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
work=${WORK:-$(mktemp -d)}
for r in astral-sh/uv prometheus/prometheus fluxcd/flux2; do
  n=${r#*/}
  [ -d "$work/$n" ] || git clone -q --filter=blob:none --no-checkout --depth=3000 --no-single-branch \
    "https://github.com/$r.git" "$work/$n"
  python3 "$here/devops_practices_check.py" "$work/$n" | tee "$here/results/$n.txt"
  python3 "$here/devops_practices_check.py" --json "$work/$n" > "$here/results/$n.json"
done
