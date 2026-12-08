#!/bin/sh
# Add an enclosing ad-hoc resource seal to an already-built LushiLocal bundle.
# Run on x86-64 Linux/WSL with curl, sha256sum and bsdtar. No signing key is used.
set -eu

if [ "$#" -ne 2 ]; then
    echo "Usage: sh tools/seal_macos.sh input.zip new-sealed.zip" >&2
    exit 2
fi
input=$(realpath "$1")
output=$(realpath -m "$2")
test -f "$input"
test ! -e "$output"
test "$(uname -sm)" = "Linux x86_64"

stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
cd "$stage"
archive=apple-codesign-0.29.0-x86_64-unknown-linux-musl.tar.gz
release=https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F0.29.0
curl --fail --show-error --silent --location "$release/$archive" --output "$archive"
echo "dbe85cedd8ee4217b64e9a0e4c2aef92ab8bcaaa41f20bde99781ff02e600002  $archive" | sha256sum -c -
tar -xzf "$archive" --strip-components=1 "${archive%.tar.gz}/rcodesign"

# bsdtar preserves the runtime's POSIX symlinks and file modes when extracting
# onto this directory. Use an ordinary Linux filesystem for TMPDIR under WSL.
bsdtar -xf "$input"
test -x LushiLocal.app/Contents/MacOS/LushiLocal
./rcodesign sign --shallow --binary-identifier com.lushilocal.controller LushiLocal.app
test -s LushiLocal.app/Contents/_CodeSignature/CodeResources
bsdtar --format zip -cf sealed.zip LushiLocal.app
(set -C; cat sealed.zip > "$output")
sha256sum "$output"
