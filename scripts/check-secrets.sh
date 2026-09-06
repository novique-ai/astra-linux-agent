#!/usr/bin/env bash
# Scan the working tree and every reachable Git commit for likely secrets.
#
# Usage: bash scripts/check-secrets.sh [ADDITIONAL_REGEX_FILE]
#
# The optional file contains one extended regular expression per line. Blank
# lines and lines beginning with '#' are ignored. Keep that file outside the
# repository when it contains project-specific privacy terms. The scanner uses
# only Bash, Git, grep, and coreutils and exits non-zero when any match is found.

set -uo pipefail

readonly additional_file_input="${1:-}"
readonly invocation_directory="$PWD"

repository_root=$(git rev-parse --show-toplevel 2>/dev/null) || {
  printf '%s\n' "error: run this script from inside a Git working tree" >&2
  exit 2
}
readonly repository_root

additional_file=""
additional_repository_path=""
if [[ -n "$additional_file_input" ]]; then
  if [[ "$additional_file_input" = /* ]]; then
    additional_file="$additional_file_input"
  else
    additional_file="$invocation_directory/$additional_file_input"
  fi

  if [[ ! -r "$additional_file" ]]; then
    printf 'error: cannot read additional regex file: %s\n' "$additional_file_input" >&2
    exit 2
  fi

  additional_directory=$(cd "$(dirname -- "$additional_file")" && pwd -P) || exit 2
  additional_file="$additional_directory/$(basename -- "$additional_file")"
  if [[ "$additional_file" == "$repository_root/"* ]]; then
    additional_repository_path="${additional_file#"$repository_root/"}"
  fi
fi

cd "$repository_root" || exit 2

# Split recognizable prefixes in the source so the scanner does not match its
# own signature definitions. Adjacent quoted strings concatenate in Bash.
patterns=(
  's''k-proj-[A-Za-z0-9_-]{20,}'
  's''k-[A-Za-z0-9_-]{20,}'
  'gh''(p|o|s)_[A-Za-z0-9]{20,}'
  'github''_pat_[A-Za-z0-9_]{20,}'
  'AK''IA[0-9A-Z]{16}'
  '-----BEGIN[[:space:]]+([A-Z0-9]+[[:space:]]+)*PRIVATE[[:space:]]+KEY-----'
  'password[[:space:]]*='
  '[Bb]earer[[:space:]]+[A-Za-z0-9._~+/-]{20,}={0,2}'
)

# This repository tests its own audit redactor with inert example values. Only
# these exact values, in that exact unit-test file, are exempt from reporting.
# Keep their recognizable prefixes split for the same self-scan reason above.
known_audit_fixtures=(
  'Bear''er eyJhbGciOiJIUzI1NiJ9.payload.signature'
  's''k-proj-abcdefghijklmnopqrstuvwxyz012345'
  'gh''p_abcdefghijklmnopqrstuvwxyz0123456789'
  'github''_pat_abcdefghijklmnopqrstuvwxyz0123456789'
  'AK''IAIOSFODNN7EXAMPLE'
  'password''=hunter2'
  '-----BEGIN PRIVATE'' KEY-----'
)

if [[ -n "$additional_file" ]]; then
  while IFS= read -r pattern || [[ -n "$pattern" ]]; do
    [[ -z "$pattern" || "$pattern" == \#* ]] && continue
    patterns+=("$pattern")
  done < "$additional_file"
fi

grep_arguments=()
for pattern in "${patterns[@]}"; do
  grep_arguments+=(-e "$pattern")
done

is_known_audit_fixture() {
  local match="$1"
  local fixture

  [[ "$match" == *"tests/unit/test_audit.py:"* ]] || return 1
  for fixture in "${known_audit_fixtures[@]}"; do
    [[ "$match" == *"$fixture"* ]] && return 0
  done
  return 1
}

report_matches() {
  local matches="$1"
  local location="$2"
  local match
  local reported=0

  while IFS= read -r match; do
    [[ -n "$match" ]] || continue
    is_known_audit_fixture "$match" && continue
    if [[ $reported -eq 0 ]]; then
      printf 'potential secret: %s\n' "$location"
      reported=1
    fi
    found=1
  done <<< "$matches"
}

found=0
scan_error=0

printf '%s\n' "Scanning working tree..."
while IFS= read -r -d '' path; do
  [[ -n "$additional_repository_path" && "$path" == "$additional_repository_path" ]] && continue
  [[ -f "$path" && ! -L "$path" ]] || continue

  if [[ "$path" =~ (^|/)(\.env($|\.)|[^/]+\.env$) ]]; then
    printf 'environment file: %s\n' "$path"
    found=1
  fi

  matches=$(grep -I -H -n -E "${grep_arguments[@]}" -- "$path")
  grep_status=$?
  if [[ $grep_status -eq 0 ]]; then
    report_matches "$matches" "$path"
  elif [[ $grep_status -ne 1 ]]; then
    scan_error=1
  fi
done < <(git ls-files --cached --others --exclude-standard -z)

# Git's normal untracked listing excludes ignored local configuration. Inspect
# ignored names separately so an environment file cannot evade the scan, while
# dependency and build caches remain outside the content scan.
while IFS= read -r -d '' path; do
  [[ -n "$additional_repository_path" && "$path" == "$additional_repository_path" ]] && continue
  if [[ "$path" =~ (^|/)(\.env($|\.)|[^/]+\.env$) ]]; then
    printf 'environment file: %s\n' "$path"
    found=1
  fi
done < <(git ls-files --others --ignored --exclude-standard -z)

printf '%s\n' "Scanning full Git history..."
history_pathspec=(.)
if [[ -n "$additional_repository_path" ]]; then
  history_pathspec+=(":(exclude)$additional_repository_path")
fi

while IFS= read -r commit; do
  [[ -n "$commit" ]] || continue

  matches=$(git grep -I -n -E "${grep_arguments[@]}" "$commit" -- "${history_pathspec[@]}")
  grep_status=$?
  if [[ $grep_status -eq 0 ]]; then
    report_matches "$matches" "commit $commit"
  elif [[ $grep_status -ne 1 ]]; then
    scan_error=1
  fi

  while IFS= read -r environment_path; do
    [[ -n "$environment_path" ]] || continue
    printf 'environment file in %s: %s\n' "$commit" "$environment_path"
    found=1
  done < <(
    git ls-tree -r --name-only "$commit" \
      | grep -E '(^|/)(\.env($|\.)|[^/]+\.env$)'
  )
done < <(git rev-list --all)

if [[ $scan_error -ne 0 ]]; then
  printf '%s\n' "Secret scan could not inspect one or more files." >&2
  exit 2
fi

if [[ $found -ne 0 ]]; then
  printf '%s\n' "Potential secrets or private environment files were found." >&2
  exit 1
fi

printf '%s\n' "Secret scan passed: no matching content or environment files found."
