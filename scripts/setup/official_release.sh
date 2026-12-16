# Sourced by setup.sh after the host, network, architecture and storage gates.
case "$platform" in
  linux/amd64) release_pin="$repo/config/releases/mainnet-current.conf" ;;
  linux/arm64) release_pin="$repo/config/releases/mainnet-current-arm64.conf" ;;
  *) fail 'Unsupported Official Release platform.' ;;
esac
[ -f "$release_pin" ] || fail 'No official release is pinned for this architecture; no fallback is allowed.'
# Optional identity is reset so a previous sourced pin cannot leak into a legacy pin.
RELEASE_IMAGE_ID=
. "$release_pin"
[ "$RELEASE_PLATFORM" = "$platform" ] || fail 'Pinned release architecture does not match the host.'
tag_commit=$(git -C "$repo" rev-parse "refs/tags/$RELEASE_TAG^{}" 2>/dev/null) || fail 'Official tag is missing. Fetch the published tag and retry.'
[ "$tag_commit" = "$RELEASE_COMMIT" ] || fail 'Release tag does not point at the pinned commit.'
git -C "$repo" merge-base --is-ancestor "$RELEASE_COMMIT" HEAD || fail 'Checkout does not contain the pinned release.'
command -v curl >/dev/null 2>&1 || fail 'curl is required for Official Release download.'
if command -v sha256sum >/dev/null 2>&1; then
  hash_cmd=sha256sum
elif command -v shasum >/dev/null 2>&1; then
  hash_cmd=shasum
else
  fail 'Install a SHA-256 utility (sha256sum or shasum).'
fi
download_dir=$(mktemp -d) || fail 'Cannot create private release download directory.'
chmod 700 "$download_dir"
url="https://github.com/chipcoin-protocol/chipcoin/releases/download/$RELEASE_TAG/$RELEASE_ARCHIVE"
printf 'Downloading verified Mainnet Core v%s (%s)...\n' "$RELEASE_VERSION" "$RELEASE_TAG"
curl --fail --location --proto '=https' --proto-redir '=https' --tlsv1.2 --connect-timeout 20 --max-time 600 --max-filesize 100000000 --output "$download_dir/$RELEASE_ARCHIVE" "$url" || fail 'Release download failed or was interrupted; no image was imported.'
if [ "$hash_cmd" = sha256sum ]; then
  actual_sha=$(sha256sum "$download_dir/$RELEASE_ARCHIVE" | cut -d ' ' -f 1)
else
  actual_sha=$(shasum -a 256 "$download_dir/$RELEASE_ARCHIVE" | cut -d ' ' -f 1)
fi
[ "$actual_sha" = "$RELEASE_SHA256" ] || fail 'Release SHA-256 mismatch; no image was imported.'
docker load --input "$download_dir/$RELEASE_ARCHIVE" || fail 'Verified image could not be imported.'
loaded_revision=$(docker image inspect "$RELEASE_IMAGE" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}') || fail 'Imported image has an unexpected tag.'
loaded_arch=$(docker image inspect "$RELEASE_IMAGE" --format '{{.Architecture}}') || fail 'Cannot inspect imported image.'
[ "$loaded_revision" = "$RELEASE_COMMIT" ] && [ "$loaded_arch" = "${platform#linux/}" ] || fail 'Imported image revision or architecture does not match the pinned release.'
printf 'Verified archive SHA-256 %s, image %s, revision %s.\n' "$actual_sha" "$RELEASE_IMAGE" "$loaded_revision"
loaded_version=$(docker image inspect "$RELEASE_IMAGE" --format '{{index .Config.Labels "org.opencontainers.image.version"}}') || fail 'Cannot inspect imported image version.'
[ "$loaded_version" = "$RELEASE_VERSION" ] || fail 'Imported image version does not match the pinned release.'
if [ -n "$RELEASE_IMAGE_ID" ]; then
  loaded_id=$(docker image inspect "$RELEASE_IMAGE" --format '{{.Id}}') || fail 'Cannot inspect imported image identity.'
  [ "$loaded_id" = "$RELEASE_IMAGE_ID" ] || fail 'Imported image ID does not match the pinned release.'
fi
