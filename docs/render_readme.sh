#!/usr/bin/env bash
# Render a Markdown file to HTML styled like GitHub's README view.
#
# Usage: docs/render_readme.sh [--embed] [--watch] [INPUT.md] [OUTPUT.html]
#   INPUT   defaults to README.md in the repo root
#   OUTPUT  defaults to the input's name, lowercased, with .html, next to the input
#           (README.md -> readme.html). If OUTPUT is in another directory, --embed is
#           turned on so relative image paths don't break.
#   --embed inlines the stylesheet and images, so the file opens offline
#   --watch re-renders whenever INPUT changes (uses inotifywait if present, else polls)
set -euo pipefail

CSS_URL="https://cdnjs.cloudflare.com/ajax/libs/github-markdown-css/5.8.1/github-markdown.min.css"

embed=()
watch=false
while [[ "${1:-}" == --* ]]; do
  case "$1" in
    --embed) embed=(--embed-resources) ;;
    --watch) watch=true ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
input="${1:-$repo_root/README.md}"
in_name="$(basename "$input")"
in_name="${in_name%.*}"
output="${2:-$(dirname "$input")/$(printf '%s' "$in_name" | tr '[:upper:]' '[:lower:]').html}"

# Relative image paths only resolve if the HTML sits next to the Markdown.
in_dir="$(cd "$(dirname "$input")" && pwd)"
out_dir="$(cd "$(dirname "$output")" && pwd)"
if [[ "$in_dir" != "$out_dir" && -z "${embed[*]-}" ]]; then
  echo "Output is in another directory; embedding resources so images still load" >&2
  embed=(--embed-resources)
fi

command -v pandoc >/dev/null || { echo "pandoc not found" >&2; exit 1; }

tmp="$(mktemp -d)"
watcher_pid=""
cleanup() {
  if [[ -n "$watcher_pid" ]]; then kill "$watcher_pid" 2>/dev/null || true; fi
  rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Page wrapper: GitHub's stylesheet only applies inside .markdown-body.
cat > "$tmp/github.html" <<EOF
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>\$pagetitle\$</title>
<link rel="stylesheet" href="$CSS_URL">
\$if(highlighting-css)\$<style>
\$highlighting-css\$
</style>\$endif\$
<style>
  .markdown-body { box-sizing: border-box; min-width: 200px; max-width: 980px; margin: 0 auto; padding: 45px; }
  @media (max-width: 767px) { .markdown-body { padding: 15px; } }
  @media (prefers-color-scheme: dark) { body { background-color: #0d1117; } }
</style>
</head>
<body>
<article class="markdown-body">
\$body\$
</article>
</body>
</html>
EOF

# Map pandoc's alert output (> [!WARNING] etc.) onto GitHub's alert classes.
cat > "$tmp/alerts.lua" <<'EOF'
local kinds = { note = true, tip = true, important = true, warning = true, caution = true }

function Div(el)
  local kind = el.classes[1]
  if #el.classes ~= 1 or not kinds[kind] then return nil end
  local first = el.content[1]
  if not (first and first.t == "Div" and first.classes:includes("title")) then return nil end
  local title = pandoc.utils.stringify(first)
  el.content[1] = pandoc.RawBlock("html", '<p class="markdown-alert-title">' .. title .. "</p>")
  el.classes = { "markdown-alert", "markdown-alert-" .. kind }
  return el
end
EOF

render() {
  pandoc "$input" \
    --from gfm \
    --to html5 \
    --standalone \
    --template "$tmp/github.html" \
    --lua-filter "$tmp/alerts.lua" \
    --highlight-style pygments \
    --metadata pagetitle="$in_name" \
    --resource-path "$(dirname "$input")" \
    ${embed[@]+"${embed[@]}"} \
    --output "$output" || return
  echo "$(date +%H:%M:%S) wrote $output"
}

render
$watch || exit 0

echo "Watching $input (Ctrl-C to stop)"
if command -v inotifywait >/dev/null; then
  # Watch the directory, not the file: many editors save by replacing the file.
  dir="$(dirname "$input")"
  name="$(basename "$input")"
  # close_write covers in-place saves, moved_to covers save-by-rename. "create" is
  # left out on purpose: it fires while the new file is still empty.
  exec 3< <(inotifywait -m -q -e close_write,moved_to --format '%f' "$dir")
  watcher_pid=$!  # killed in cleanup, or it outlives the script on SIGTERM
  while read -r changed <&3; do
    [[ "$changed" == "$name" ]] && { render || true; }
  done
  # Only reached if inotifywait exits (watch limit hit, directory removed, ...).
  echo "inotifywait stopped; no longer watching $input" >&2
  exit 1
else
  mtime() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1"; }
  last="$(mtime "$input")"
  while sleep 1; do
    now="$(mtime "$input" 2>/dev/null)" || continue
    [[ "$now" != "$last" ]] && { last="$now"; render || true; }
  done
fi
