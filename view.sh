#!/bin/bash
set -euo pipefail

PORT="${1:-8000}"

# Build the forest into output/forest/
forester build forest.toml

# Serve from output/ (not output/forest/) because the site is built under a
# `/forest/` path prefix (see `url` in forest.toml), and index.html redirects
# to the absolute path /forest/clearing/.
cd output

echo "Serving forest at http://localhost:${PORT}/forest/ (Ctrl-C to stop)"
python3 -m http.server "${PORT}"
