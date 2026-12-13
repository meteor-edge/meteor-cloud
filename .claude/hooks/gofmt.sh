#!/bin/sh
# PostToolUse hook: gofmt a Go file Claude just edited (CI fails on unformatted Go).
# Reads the hook JSON on stdin. Never blocks: exits 0 when gofmt or python3 is missing.
command -v gofmt >/dev/null 2>&1 || exit 0
command -v python3 >/dev/null 2>&1 || exit 0
file=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("tool_input",{}).get("file_path",""))' 2>/dev/null)
case "$file" in
*.go) [ -f "$file" ] && gofmt -w "$file" ;;
esac
exit 0
