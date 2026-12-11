#!/usr/bin/env bash
set -euo pipefail

if ! command -v gemini >/dev/null 2>&1; then
  echo "gemini CLI is not installed or not in PATH" >&2
  exit 1
fi

prompt="$(cat)"
# The prompt contains untrusted container logs: enable Gemini sandbox mode when supported.
if gemini --help 2>/dev/null | grep -q -- '--sandbox'; then
  exec gemini --sandbox -p "$prompt"
fi
# `exec` so a timeout kills the real process, not just this wrapper.
exec gemini -p "$prompt"
