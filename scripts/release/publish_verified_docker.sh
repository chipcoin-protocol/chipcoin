#!/bin/sh
# Run only after explicit release authorization. No Core build or deployment.
set -eu
[ "$#" -eq 4 ] || { echo 'usage: publish_verified_docker.sh TAG IMAGE SOURCE_TREE ASSET_DIR' >&2; exit 2; }
tag=$1 image=$2 source_tree=$3 asset_dir=$4
case "$tag" in mainnet-v*) ;; *) echo 'unexpected tag' >&2; exit 2;; esac
command -v gh >/dev/null
command -v sha256sum >/dev/null
command -v docker >/dev/null
asset_dir=$(cd "$asset_dir" && pwd -P)
source_tree=$(cd "$source_tree" && pwd -P)
docker_archive="$asset_dir/$tag-docker-linux-amd64.tar.gz"
source_archive="$asset_dir/$tag-third-party-sources.tar.gz"
assets="IMAGE-LICENSES.md MANIFEST.json RELEASE-NOTES.md SHA256SUMS $tag-docker-linux-amd64.tar.gz $tag-image-sbom.cdx.json $tag-source.tar.gz $tag-third-party-sources.tar.gz"
for name in $assets; do [ -f "$asset_dir/$name" ] || { echo "missing asset: $name" >&2; exit 1; }; done
(cd "$asset_dir" && sha256sum -c SHA256SUMS)
docker_sha=$(sha256sum "$docker_archive" | cut -d ' ' -f 1)
python3 "$(dirname "$0")/third_party_sources.py" --source-root "$source_tree" --image "$image" \
  --docker-archive "$docker_archive" --docker-sha256 "$docker_sha" --source-archive "$source_archive"
[ "$(gh release view "$tag" --repo chipcoin-protocol/chipcoin --json isDraft --jq .isDraft)" = true ] || {
  echo 'GitHub Release must exist as a private draft' >&2; exit 1;
}
set --
for name in $assets; do set -- "$@" "$asset_dir/$name"; done
gh release upload "$tag" "$@" --repo chipcoin-protocol/chipcoin
download_dir=$(mktemp -d)
trap 'rm -rf -- "$download_dir"' EXIT HUP INT TERM
gh release download "$tag" --repo chipcoin-protocol/chipcoin --dir "$download_dir"
for name in $assets; do cmp "$asset_dir/$name" "$download_dir/$name" >/dev/null || {
  echo "draft asset mismatch: $name" >&2; exit 1;
}; done
gh release edit "$tag" --repo chipcoin-protocol/chipcoin --draft=false
python3 "$(dirname "$0")/third_party_sources.py" --source-root "$source_tree" \
  --public-image-url "https://github.com/chipcoin-protocol/chipcoin/releases/download/$tag/$(basename "$docker_archive")" \
  --public-image-sha256 "$docker_sha" \
  --public-sources-url "https://github.com/chipcoin-protocol/chipcoin/releases/download/$tag/$(basename "$source_archive")" \
  --public-sources-sha256 "$(sha256sum "$source_archive" | cut -d ' ' -f 1)"
