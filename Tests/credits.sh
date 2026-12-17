#!/bin/sh
set -eu
file=$(mktemp)
trap 'rm -f "$file"' EXIT
unset CODEX_THREAD_ID CLAUDECODE CUTPILOT_AI_TOOL
echo "Human edit" > "$file"
scripts/commit-msg "$file"
test "$(cat "$file")" = 'Human edit'
CODEX_THREAD_ID=test scripts/commit-msg "$file"
CODEX_THREAD_ID=test scripts/commit-msg "$file"
test "$(grep -c '^AI-Assisted-by: OpenAI Codex$' "$file")" = 1
test "$(grep -Fxc 'Co-authored-by: Codex <267193182+codex@users.noreply.github.com>' "$file")" = 1
echo "Antigravity edit" > "$file"
CUTPILOT_AI_TOOL=antigravity scripts/commit-msg "$file"
! grep -q '^Co-authored-by:' "$file"
grep -q '^AI-Assisted-by: Google Antigravity$' "$file"
echo "Manual change" > "$file"
CODEX_THREAD_ID=test CUTPILOT_AI_TOOL=none scripts/commit-msg "$file"
test "$(cat "$file")" = 'Manual change'
CLAUDECODE=1 scripts/commit-msg "$file"
grep -q '^AI-Assisted-by: Claude Code$' "$file"
echo 'PASS human, Codex, Antigravity, Claude, opt-out and deduplication'
