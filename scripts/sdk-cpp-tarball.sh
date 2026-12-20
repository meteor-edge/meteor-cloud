#!/usr/bin/env bash
# Build the C++ SDK source tarball for a release from the committed tree (HEAD):
#   scripts/sdk-cpp-tarball.sh 0.1.0 dist
# writes dist/meteorcloud-cpp-0.1.0.tar.gz (sdk/cpp plus LICENSE, under
# meteorcloud-cpp-0.1.0/) and dist/SHA256SUMS. Fails if the version is not the one
# in sdk/cpp/CMakeLists.txt. Uncommitted changes are not included.
set -euo pipefail

version="${1:?usage: $0 VERSION OUTDIR}"
out="${2:?usage: $0 VERSION OUTDIR}"
root="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
cd "$root"

have="$(git show HEAD:sdk/cpp/CMakeLists.txt | sed -nE 's/^project\(meteorcloud VERSION ([0-9.]+).*/\1/p')"
if [[ "$have" != "$version" ]]; then
  echo "error: sdk/cpp/CMakeLists.txt at HEAD is version '$have', not '$version'" >&2
  exit 1
fi

name="meteorcloud-cpp-$version"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
# Same bytes for the same commit. git archive stamps a bare tree with the current
# time, so archive a throwaway commit of sdk/cpp that carries HEAD's commit time
# (the object is written, no ref points to it).
when="$(git log -1 --format=%ct HEAD)"
commit="$(GIT_AUTHOR_NAME=release GIT_AUTHOR_EMAIL=release@invalid GIT_AUTHOR_DATE="@$when +0000" \
  GIT_COMMITTER_NAME=release GIT_COMMITTER_EMAIL=release@invalid GIT_COMMITTER_DATE="@$when +0000" \
  git commit-tree HEAD:sdk/cpp -m "$name")"
git archive --format=tar --prefix="$name/" --add-file=LICENSE "$commit" \
  | gzip -n -9 > "$out/$name.tar.gz"
(cd "$out" && sha256sum "$name.tar.gz" > SHA256SUMS)
echo "$out/$name.tar.gz"
cat "$out/SHA256SUMS"
