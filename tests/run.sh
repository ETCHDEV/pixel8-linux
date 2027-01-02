#!/bin/sh
# Tests of the helpers with a pretend phone, no root and no phone needed
set -eu
cd "$(dirname "$0")/.."
all=$(mktemp -d)
trap 'rm -rf "${all:?}"' EXIT
for d in files modem/files camera/plugin; do cp -R "$d/." "$all/"; done
export FILES="$all" SUSPEND="$all/usr/lib/pixel8/suspend"
for f in install.sh graphics/build.sh modem/build.sh camera/build.sh; do sh -n "$f"; done
# All at the same time, and each has to be fine
running=
for t in tests/test_*.py; do python3 "$t" & running="$running $!"; done
bad=
for p in $running; do wait "$p" || bad=yes; done
[ -z "$bad" ]
