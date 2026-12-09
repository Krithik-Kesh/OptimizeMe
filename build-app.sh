#!/bin/sh
set -eu

cd "$(dirname "$0")"
output=${1:-dist}
mkdir -p "$output"
stage=$(mktemp -d "$output/.optimizeme-build.XXXXXX")
trap 'rm -rf "$stage"' EXIT
bundle="$stage/OptimizeMe.app"
mkdir -p "$bundle/Contents/MacOS" "$bundle/Contents/Resources"
xcrun swiftc -Osize -module-cache-path "${TMPDIR:-/tmp}/optimizeme-swift-cache" \
    -target "$(uname -m)-apple-macos12.0" macos/OptimizeMe.swift \
    -o "$bundle/Contents/MacOS/OptimizeMe"
cp macos/Info.plist "$bundle/Contents/Info.plist"
if [ -f research/model.json ]; then
    cp research/model.json "$bundle/Contents/Resources/model.json"
fi
codesign --force --sign - "$bundle"
codesign --verify --strict "$bundle"
if [ -e "$output/OptimizeMe.app" ]; then
    mv "$output/OptimizeMe.app" "$stage/previous.app"
fi
if ! mv "$bundle" "$output/OptimizeMe.app"; then
    if [ -e "$stage/previous.app" ]; then
        mv "$stage/previous.app" "$output/OptimizeMe.app"
    fi
    exit 1
fi
printf 'Built %s/OptimizeMe.app\n' "$output"
