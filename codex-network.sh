#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
exec codex --cd "$project_dir" --sandbox workspace-write \
    --config 'sandbox_workspace_write.network_access=true' "$@"
