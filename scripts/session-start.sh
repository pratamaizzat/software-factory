#!/usr/bin/env bash
set -euo pipefail

# Read hook payload from stdin (JSON)
cat >/dev/null

# Return valid empty protojson response
echo '{}'
