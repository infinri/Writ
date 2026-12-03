#!/usr/bin/env bash
# Stage the reviewed advisory hook and its installation-bound registration together.
set -euo pipefail

if [[ $# -ne 4 ]]; then
    echo "usage: $0 BUILT_HOOK ABSOLUTE_INSTALLED_HOOK ABSOLUTE_PROJECT_ROOT NEW_BUNDLE_DIRECTORY" >&2
    exit 2
fi

hook=$1
installed_hook=$2
project_root=$3
bundle=$4
if [[ -e $bundle || -L $bundle ]]; then
    echo "advisory bundle destination already exists: $bundle" >&2
    exit 2
fi

stage=$(mktemp -d -- "$(dirname -- "$bundle")/.writ-hook.XXXXXXXX")
cleanup() {
    if [[ -d $stage ]]; then
        for file in "$stage/writ-claude-hook" "$stage/registration.json"; do
            if [[ -e $file ]]; then
                rm -- "$file"
            fi
        done
        rmdir -- "$stage"
    fi
}
trap cleanup EXIT
install -m 0755 -- "$hook" "$stage/writ-claude-hook"
"$stage/writ-claude-hook" --registration "$installed_hook" "$project_root" > "$stage/registration.json"
chmod 0644 -- "$stage/registration.json"

mv -nT -- "$stage" "$bundle"
if [[ -d $stage ]]; then
    echo "advisory bundle destination already exists: $bundle" >&2
    exit 2
fi
