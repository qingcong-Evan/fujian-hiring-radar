#!/usr/bin/env bash
# A single authoritative server writer. Never reset, force-push or discard unsynced data.
set -euo pipefail
cd "$(dirname "$0")/.."
export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=yes"
export RADAR_NODE=aliyun-cn
export NO_PROXY='*'
umask 077
exec 9>"$(git rev-parse --git-dir)/radar.lock"
flock -n 9 || { echo "Another radar run is active"; exit 0; }
if [[ "$(git branch --show-current)" != main ]]; then
  echo "Expected main branch"; exit 1
fi
if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "Tracked files changed; preserve them and resolve before proceeding"; exit 1
fi
if timeout 90 git fetch origin main; then
  if git merge-base --is-ancestor HEAD origin/main; then
    git merge --ff-only origin/main
  elif git merge-base --is-ancestor origin/main HEAD; then
    echo "Publishing previously unsynced commits"
    timeout 120 git push origin HEAD:main || echo "Push unavailable; retaining local commits"
  else
    base=$(git merge-base HEAD origin/main)
    # Outage recovery is safe when local changes are snapshot data and remote
    # changes are outside it. Never auto-resolve overlapping snapshot changes.
    if git diff --quiet "$base" HEAD -- . ':(exclude)docs/data/**' ':(exclude)data/monitor_state.json' &&
       git diff --quiet "$base" origin/main -- docs/data data/monitor_state.json; then
      git merge --no-edit origin/main
    else
      echo "Local and remote changes may overlap; stop to protect both histories."; exit 1
    fi
  fi
else
  echo "GitHub unavailable; using existing local code and state"
fi
if [[ ! -x .venv/bin/python ]]; then
  echo "Install .venv and requirements first"; exit 1
fi
# Never silently switch code dependencies when offline. Install updates manually if needed.
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python scripts/monitor.py
git add docs/data data/monitor_state.json
if ! git diff --cached --quiet; then
  git commit -m 'chore: refresh recruitment notices (Aliyun CN)'
fi
if ! timeout 120 git push origin HEAD:main; then
  echo "GitHub sync failed. Local commits retained; next run will retry."
  exit 1
fi
