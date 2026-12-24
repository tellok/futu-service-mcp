#!/usr/bin/env bash
set -euo pipefail
version=$(node -p 'require("./package.json").version')
source_sha=$(git rev-parse HEAD)
ref="$IMAGE:$version"
dir=.release-tmp
mkdir -p "$dir"
archive="$dir/futu-service-mcp_${version}_linux-arm64.tar.gz"
sum="$dir/futu-service-mcp_${version}_SHA256SUMS"
docker run --rm --network none --read-only -e EXPECTED="$version" "$ref" -c '
import os, service
assert service.server.version == service.app.version == os.environ["EXPECTED"]
assert len(service.app.openapi()["paths"]) == 12
'
docker save "$ref" | gzip -n -1 > "$archive"
(cd "$dir" && sha256sum "$(basename "$archive")") > "$sum"
hash=$(cut -d' ' -f1 "$sum")
docker image inspect "$ref" | jq -e --arg source "$source_sha" --arg version "$version" --arg ref "$ref" --arg hash "sha256:$hash" '
  .[0] | select(.Os=="linux" and .Architecture=="arm64" and
  .Config.Labels["org.opencontainers.image.revision"]==$source and
  .Config.Labels["org.opencontainers.image.version"]==$version) |
  {source:$source,version:$version,reference:$ref,imageId:.Id,layers:.RootFS.Layers,
   platform:([.Os,.Architecture,.Variant] | map(select(. != null and . != "")) | join("/")),archiveHash:$hash}
' > "$dir/identity.json"
jq -n --arg a "$archive" --arg b "$sum" --arg h "$hash" --arg sh "$(sha256sum "$sum" | cut -d' ' -f1)" '
  [[$a,$h],[$b,$sh]] | map({path:.[0],name:(.[0]|split("/")|last),hash:("sha256:"+.[1])})
' > "$dir/assets.json"
echo "archive=$archive" >> "$GITHUB_OUTPUT"
