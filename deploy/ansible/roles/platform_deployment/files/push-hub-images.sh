#!/bin/sh
# Build the MeteorHub images that come with MeteorCloud and push them to this installation's
# registry as hub/<name>:<the version of its catalog app>, for every CPU devices have. The Dockerfiles run nothing of
# another CPU, so this needs no QEMU.
#
#   push-hub-images.sh SOURCE_DIR REGISTRY_HOST GRANT_COMMAND...
#
# GRANT_COMMAND (app.cli platform-images-grant) gets the hash of a key made here and prints a
# grant that works only together with that key, so no secret is ever printed.
#
# Each build also gets a tag named by its source (src-<hash>), so an image a device still runs
# keeps a tag when it is built again. A build whose tag is there already is not built again.
set -eu
source_dir=$1
host=$2
shift 2

key=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
[ ${#key} -eq 64 ] || { echo "Could not make a random key." >&2; exit 1; }
grant=$("$@" "$(printf %s "$key" | sha256sum | cut -d' ' -f1)" </dev/null) || {
    echo "$grant" >&2 # the command logs its reason to stdout
    exit 1
}

# The sign-in lives only as long as this script; ~/.docker is not touched.
DOCKER_CONFIG=$(mktemp -d)
export DOCKER_CONFIG
trap 'rm -rf "$DOCKER_CONFIG"' EXIT
printf %s "$grant.$key" | docker login "$host" --username platform --password-stdin >/dev/null 2>"$DOCKER_CONFIG/login" || {
    cat "$DOCKER_CONFIG/login" >&2
    exit 1
}

push_image() {
    name=$1
    context=$source_dir/$2
    # The control plane asks for the version it ships, so it never hands out an older build.
    version=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$source_dir/src/control-plane/app/hub/catalog/$3/app.toml")
    shift 3
    hash=$(cd "$context" && find . -type f | LC_ALL=C sort | xargs sha256sum | sha256sum | cut -c1-16)
    image=$host/hub/$name
    if docker buildx imagetools inspect "$image:src-$hash" >/dev/null 2>&1; then
        docker buildx imagetools create --tag "$image:$version" "$image:src-$hash" >/dev/null 2>&1
        echo "$name is up to date"
        return
    fi
    parts=
    for platform in "$@"; do
        part=$image:src-$hash-$(echo "$platform" | tr / -)
        docker build --quiet --platform "linux/$platform" --provenance=false --build-arg "VERSION=src-$hash" \
            --tag "$part" "$context" >/dev/null
        docker push --quiet "$part" >/dev/null
        docker image rm "$part" >/dev/null
        parts="$parts $part"
    done
    # shellcheck disable=SC2086 # one word per image
    docker buildx imagetools create --tag "$image:src-$hash" --tag "$image:$version" $parts >/dev/null
    echo "Pushed $image:$version"
}

push_image meteor-bridge src/device-plane/bridge meteor-bridge arm64 amd64 arm/v7
push_image hub-tb-gateway src/device-plane/hub-images/tb-gateway thingsboard-gateway arm64 amd64 arm/v7
