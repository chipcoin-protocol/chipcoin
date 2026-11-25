#!/bin/sh
# Docker-first public setup. This script does not invoke host Python or start services.
set -eu

fail() { printf 'Setup: %s\n' "$*" >&2; exit 1; }
quote_arg() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }

[ -t 0 ] && [ -t 1 ] || fail 'Run ./setup.sh from an interactive terminal.'
command -v git >/dev/null 2>&1 || fail 'Git is required.'
command -v docker >/dev/null 2>&1 || fail 'Docker Engine or Docker Desktop is required.'
docker info >/dev/null 2>&1 || fail 'Docker daemon is unavailable. Start Docker and check access.'
docker compose version >/dev/null 2>&1 || fail 'Docker Compose v2 is required.'

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
[ -f "$script_dir/Dockerfile" ] && [ -f "$script_dir/Dockerfile.setup" ] && [ -f "$script_dir/scripts/setup/wizard.py" ] && [ -f "$script_dir/docker-compose.yml" ] && [ -f "$script_dir/docker-compose.setup-runtime.yml" ] || fail 'Incomplete Chipcoin checkout.'
repo=$(git -C "$script_dir" rev-parse --show-toplevel 2>/dev/null) || fail 'Use a Git checkout of Chipcoin.'
[ "$repo" = "$script_dir" ] || fail 'Run this script from its Chipcoin checkout.'
[ -f "$repo/docker-compose.official-release.yml" ] && [ -f "$repo/config/releases/mainnet-current.conf" ] && [ -f "$repo/scripts/setup/official_release.sh" ] || fail 'Official release installer files are missing.'
git -C "$repo" diff --quiet HEAD -- .dockerignore Dockerfile Dockerfile.setup setup.sh scripts/setup src vendor docker docker-compose.yml docker-compose.setup-runtime.yml docker-compose.official-release.yml config/releases || fail 'Checkout has uncommitted setup or Core changes; use a clean, reviewable checkout.'
[ -z "$(git -C "$repo" ls-files --others --exclude-standard -- Dockerfile.setup setup.sh scripts/setup src vendor docker docker-compose.setup-runtime.yml docker-compose.official-release.yml config/releases)" ] || fail 'Checkout contains untracked setup or Core files; use a clean checkout.'

case "$(uname -s):$(uname -m)" in
  Linux:x86_64|Darwin:x86_64) platform=linux/amd64 ;;
  Linux:aarch64|Linux:arm64|Darwin:arm64) platform=linux/arm64 ;;
  *) fail 'Supported hosts: Linux x86_64/AArch64 and macOS Intel/Apple Silicon.' ;;
esac
docker_arch=$(docker info --format '{{.Architecture}}' 2>/dev/null) || fail 'Cannot inspect Docker architecture.'
case "$platform:$docker_arch" in
  linux/amd64:x86_64|linux/amd64:amd64|linux/arm64:aarch64|linux/arm64:arm64) ;;
  *) fail "Docker architecture $docker_arch does not match host target $platform; refusing emulation." ;;
esac

printf 'Network [mainnet/testnet/devnet] (default mainnet): '
IFS= read -r selected_network || fail 'No network selection received.'
selected_network=${selected_network:-mainnet}
case "$selected_network" in mainnet|testnet|devnet) ;; *) fail 'Unknown network.' ;; esac
default_mode=source
[ "$selected_network" != mainnet ] || default_mode=official
printf 'Installation mode [official/source] (default %s): ' "$default_mode"
IFS= read -r install_mode || fail 'No installation mode received.'
install_mode=${install_mode:-$default_mode}
case "$install_mode" in official|source) ;; *) fail 'Choose official or source.' ;; esac
[ "$install_mode" != official ] || [ "$selected_network" = mainnet ] || fail 'Official Release is available for Mainnet only; select source for Testnet or Devnet.'
if [ "$install_mode" = official ] && [ "$platform" != linux/amd64 ]; then
  fail 'The official image is AMD64 only. Select source for a native ARM64 build; emulation is not used.'
fi
printf 'Operation [new/update] (default new): '
IFS= read -r setup_operation || fail 'No operation selection received.'
setup_operation=${setup_operation:-new}
case "$setup_operation" in new|update) ;; *) fail 'Choose new or update.' ;; esac
[ "$setup_operation" != update ] || [ "$install_mode" = official ] || fail 'Guided update requires an Official Release; source updates need an operator-reviewed plan.'

case "$(uname -s)" in
  Darwin) default_storage="$HOME/Library/Application Support/Chipcoin" ;;
  *) default_storage="${XDG_DATA_HOME:-$HOME/.local/share}/chipcoin" ;;
esac
printf 'Persistent storage base [%s]: ' "$default_storage"
IFS= read -r storage_answer || fail 'No storage selection received.'
storage=${storage_answer:-$default_storage}
case "$storage" in /*) ;; *) fail 'Storage path must be absolute.' ;; esac
[ ! -L "$storage" ] || fail 'Storage base must not be a symbolic link.'
if [ ! -d "$storage" ]; then
  (umask 077; mkdir -p -- "$storage") || fail "Cannot create $storage. Choose a writable user-owned path or provision it explicitly."
fi
[ -w "$storage" ] || fail "Storage base is not writable: $storage"
storage=$(CDPATH= cd -- "$storage" && pwd -P)
result_path="$storage/.chipcoin-setup-result-$$.json"
[ ! -e "$result_path" ] || fail 'Setup result path already exists; retry.'
download_dir=
cleanup() { rm -f -- "$result_path"; if [ -n "$download_dir" ]; then rm -f -- "$download_dir/$RELEASE_ARCHIVE"; rmdir -- "$download_dir" 2>/dev/null || :; fi; }
trap cleanup EXIT HUP INT TERM

revision=$(git -C "$repo" rev-parse --short=12 HEAD)
full_revision=$(git -C "$repo" rev-parse HEAD)
core_image="chipcoin-setup-core:$revision-$docker_arch"
setup_image="chipcoin-setup:$revision-$docker_arch"
rollback_image=
if [ "$setup_operation" = update ]; then
  env_path="$storage/$selected_network/config/.env"
  [ -f "$env_path" ] && [ ! -L "$env_path" ] || fail 'No existing wizard environment file found in the selected storage root.'
  [ "$(sed -n 's/^CHIPCOIN_NETWORK=//p' "$env_path" | head -n 1)" = "$selected_network" ] || fail 'Existing config belongs to another network.'
  old_container=$(docker compose --env-file "$env_path" -f "$repo/docker-compose.yml" -f "$repo/docker-compose.setup-runtime.yml" ps -a -q node) || fail 'Cannot inspect the existing node service.'
  if [ -z "$old_container" ]; then
    old_container=$(docker compose --env-file "$env_path" -f "$repo/docker-compose.yml" -f "$repo/docker-compose.setup-runtime.yml" ps -a -q miner) || fail 'Cannot inspect the existing miner service.'
  fi
  if [ -n "$old_container" ]; then
    old_image_id=$(docker inspect "$old_container" --format '{{.Image}}') || fail 'Cannot inspect current node image.'
    rollback_image="chipcoin-rollback:before-$(date -u +%Y%m%d%H%M%S)-$$"
    docker image tag "$old_image_id" "$rollback_image" || fail 'Cannot retain the current node image for rollback.'
    old_revision=$(docker image inspect "$old_image_id" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' 2>/dev/null || :)
    printf 'Installed node image: %s; revision: %s; rollback tag: %s\n' "$old_image_id" "${old_revision:-unknown}" "$rollback_image"
  fi
fi
if [ "$install_mode" = official ]; then
  . "$repo/scripts/setup/official_release.sh"
  core_image=$RELEASE_IMAGE
  setup_image="chipcoin-setup:$RELEASE_COMMIT-amd64"
  expected_revision=$RELEASE_COMMIT
else
  printf 'Building pinned Chipcoin Core for %s from commit %s...\n' "$platform" "$revision"
  docker build --pull --platform "$platform" --label "org.opencontainers.image.revision=$full_revision" -f "$repo/Dockerfile" -t "$core_image" "$repo" || fail 'Core image build failed. Check Docker/network access and try again.'
  expected_revision=$full_revision
fi
core_revision=$(docker image inspect "$core_image" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}') || fail 'Cannot inspect Core image provenance.'
core_arch=$(docker image inspect "$core_image" --format '{{.Architecture}}') || fail 'Cannot inspect Core image architecture.'
[ "$core_revision" = "$expected_revision" ] || fail 'Core image revision does not match the selected source.'
case "$platform:$core_arch" in linux/amd64:amd64|linux/arm64:arm64) ;; *) fail 'Core image has the wrong architecture.' ;; esac

if [ "$setup_operation" = update ]; then
  export CHIPCOIN_OFFICIAL_IMAGE="$core_image"
  docker compose --env-file "$env_path" -f "$repo/docker-compose.yml" -f "$repo/docker-compose.setup-runtime.yml" -f "$repo/docker-compose.official-release.yml" config --quiet || fail 'Existing Compose configuration is invalid.'
  printf '\nUpdate prepared; wallet, database, configuration and running services were not changed.\n'
  printf 'Requested release: %s (%s). Rollback image: %s.\n' "$RELEASE_TAG" "$RELEASE_COMMIT" "${rollback_image:-none; no prior node container found}"
  q_env=$(quote_arg "$env_path")
  q_base=$(quote_arg "$repo/docker-compose.yml")
  q_runtime=$(quote_arg "$repo/docker-compose.setup-runtime.yml")
  q_official=$(quote_arg "$repo/docker-compose.official-release.yml")
  printf 'Run when ready: CHIPCOIN_OFFICIAL_IMAGE=%s docker compose --env-file %s -f %s -f %s -f %s up -d --no-build node\n' "$core_image" "$q_env" "$q_base" "$q_runtime" "$q_official"
  if [ -n "$rollback_image" ]; then
    printf 'Rollback image command: CHIPCOIN_OFFICIAL_IMAGE=%s docker compose --env-file %s -f %s -f %s -f %s up -d --no-build node\n' "$rollback_image" "$q_env" "$q_base" "$q_runtime" "$q_official"
  fi
  exit 0
fi
docker build --platform "$platform" --label "org.opencontainers.image.revision=$expected_revision" -f "$repo/Dockerfile.setup" --build-arg "CORE_IMAGE=$core_image" -t "$setup_image" "$repo" || fail 'Setup image build failed.'
setup_revision=$(docker image inspect "$setup_image" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}') || fail 'Cannot inspect setup image provenance.'
[ "$core_revision" = "$expected_revision" ] && [ "$setup_revision" = "$expected_revision" ] || fail 'Image revision does not match the selected source.'
image_arch=$(docker image inspect "$setup_image" --format '{{.Architecture}}') || fail 'Cannot inspect setup image.'
case "$platform:$image_arch" in
  linux/amd64:amd64|linux/arm64:arm64) ;;
  *) fail 'Built setup image has the wrong architecture.' ;;
esac

uid=$(id -u)
gid=$(id -g)
docker run --rm --interactive --tty --init --platform "$platform" --user "$uid:$gid" \
  --cap-drop ALL --security-opt no-new-privileges \
  --mount "type=bind,source=$repo,target=/workspace,readonly" \
  --mount "type=bind,source=$storage,target=$storage" \
  --env CHIPCOIN_SETUP_IN_CONTAINER=1 \
  --env CHIPCOIN_SETUP_REPO_ROOT=/workspace \
  --env "CHIPCOIN_SETUP_HOST_REPO=$repo" \
  --env "CHIPCOIN_SETUP_HOST_NAME=$(hostname)" \
  --env "CHIPCOIN_SETUP_STORAGE_BASE=$storage" \
  --env "CHIPCOIN_SETUP_RESULT_PATH=$result_path" \
  --env "CHIPCOIN_SETUP_SELECTED_NETWORK=$selected_network" \
  --env "CHIPCOIN_SETUP_INSTALL_MODE=$install_mode" \
  --env "CHIPCOIN_SETUP_CORE_REVISION=$core_revision" \
  --env "CHIPCOIN_SETUP_RELEASE_TAG=${RELEASE_TAG:-}" \
  --env "CHIPCOIN_OFFICIAL_IMAGE=${RELEASE_IMAGE:-}" \
  "$setup_image" || fail 'Wizard did not complete; existing wallets and settings were not replaced.'

[ -s "$result_path" ] || fail 'Wizard did not write a completion record.'
IFS= read -r env_path < "$result_path" || fail 'Cannot read setup completion record.'
[ -n "$env_path" ] && [ -f "$env_path" ] || fail 'Generated environment file is missing.'
if [ "$install_mode" = official ]; then
  export CHIPCOIN_OFFICIAL_IMAGE="$core_image"
  docker compose --env-file "$env_path" -f "$repo/docker-compose.yml" -f "$repo/docker-compose.setup-runtime.yml" -f "$repo/docker-compose.official-release.yml" config --quiet || fail 'Generated official-release Compose configuration is invalid.'
else
  docker compose --env-file "$env_path" -f "$repo/docker-compose.yml" -f "$repo/docker-compose.setup-runtime.yml" config --quiet || fail 'Generated Docker Compose configuration is invalid.'
fi
printf '\nCompose configuration verified. Services have not been started. Follow the commands printed above.\n'
