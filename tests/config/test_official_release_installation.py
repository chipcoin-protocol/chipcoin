"""Installer boundary checks; no Docker daemon or network required."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import pty
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
COMMIT = "12e4dbc8974bd76885e30e6dacdf1b7be898e126"
IMAGE = f"chipcoin-mainnet-core:{COMMIT}"


def _executable(path: Path, content: str) -> None:
    path.write_text("#!/bin/sh\nset -eu\n" + content, encoding="utf-8")
    path.chmod(0o700)


def _run_release_helper(tmp_path: Path, *, payload: bytes = b"synthetic image", bad_hash: bool = False,
                        bad_tag: bool = False, bad_revision: bool = False, fail_download: bool = False):
    repo = tmp_path / "repo"
    (repo / "config/releases").mkdir(parents=True)
    artifact = tmp_path / "artifact.tar.gz"
    artifact.write_bytes(payload)
    expected_hash = "0" * 64 if bad_hash else hashlib.sha256(payload).hexdigest()
    (repo / "config/releases/mainnet-current.conf").write_text(
        f"RELEASE_TAG=mainnet-v0.1.2\nRELEASE_VERSION=0.1.2\nRELEASE_COMMIT={COMMIT}\n"
        f"RELEASE_ARCHIVE=artifact.tar.gz\nRELEASE_SHA256={expected_hash}\n"
        f"RELEASE_IMAGE={IMAGE}\nRELEASE_PLATFORM=linux/amd64\n", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _executable(bin_dir / "git", f'case "$*" in *rev-parse*) echo {"f" * 40 if bad_tag else COMMIT};; *merge-base*) exit 0;; esac\n')
    _executable(bin_dir / "curl", 'if [ "${FAIL_DOWNLOAD:-0}" = 1 ]; then exit 18; fi\n'
                'while [ "$1" != --output ]; do shift; done\ncp "$FAKE_ARCHIVE" "$2"\n')
    _executable(bin_dir / "docker", f'case "$*" in *"load --input"*) echo load >> "$DOCKER_CALLS";; '
                f'*".Architecture"*) echo amd64;; *"org.opencontainers.image.revision"*) echo {"f" * 40 if bad_revision else COMMIT};; esac\n')
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_ARCHIVE=str(artifact),
               DOCKER_CALLS=str(tmp_path / "docker-calls"), FAIL_DOWNLOAD="1" if fail_download else "0")
    script = '. "$1"'
    wrapper = f'fail() {{ echo "$*" >&2; exit 17; }}\nrepo="$2"\nplatform=linux/amd64\ndownload_dir=\n{script}\n'
    result = subprocess.run(["sh", "-c", wrapper, "sh", str(ROOT / "scripts/setup/official_release.sh"), str(repo)],
                            env=env, text=True, capture_output=True, check=False)
    calls = (tmp_path / "docker-calls").read_text() if (tmp_path / "docker-calls").exists() else ""
    return result, calls


@pytest.mark.parametrize("failure", ["bad_hash", "bad_tag", "bad_revision", "fail_download"])
def test_official_release_fails_closed(tmp_path: Path, failure: str):
    result, calls = _run_release_helper(tmp_path, **{failure: True})
    assert result.returncode != 0
    if failure in {"bad_hash", "bad_tag", "fail_download"}:
        assert calls == ""


def test_official_release_imports_only_after_digest_and_revision_checks(tmp_path: Path):
    result, calls = _run_release_helper(tmp_path)
    assert result.returncode == 0, result.stderr
    assert calls == "load\n"
    assert COMMIT in result.stdout


def test_official_compose_removes_build_and_keeps_mounts():
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI is unavailable")
    env = dict(os.environ, CHIPCOIN_RUNTIME_COMPAT_HOST_DIR="/tmp/chipcoin-test-runtime", CHIPCOIN_OFFICIAL_IMAGE=IMAGE)
    result = subprocess.run(
        ["docker", "compose", "--env-file", ".env.mainnet.example", "-f", "docker-compose.yml",
         "-f", "docker-compose.setup-runtime.yml", "-f", "docker-compose.official-release.yml",
         "config", "--format", "json"], cwd=ROOT, env=env, text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    for role in ("node", "miner"):
        assert services[role]["image"] == IMAGE
        assert "build" not in services[role]
    assert any(v["target"] == "/runtime" for v in services["node"]["volumes"])
    assert any(v["target"] == "/runtime/miner-wallet.json" and v["read_only"] for v in services["miner"]["volumes"])


@pytest.mark.skipif(platform.system() != "Linux" or platform.machine() != "x86_64", reason="AMD64 launcher smoke")
def test_update_preserves_state_and_does_not_build_or_start(tmp_path: Path):
    """Exercise the real launcher with a synthetic tagged repo and fake Docker."""
    repo = tmp_path / "checkout"
    repo.mkdir()
    for name in ("setup.sh", "Dockerfile", "Dockerfile.setup", "docker-compose.yml",
                 "docker-compose.setup-runtime.yml", "docker-compose.official-release.yml",
                 "scripts/setup/wizard.py", "scripts/setup/official_release.sh"):
        dest = repo / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, dest)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "synthetic base"], check=True)
    base = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    subprocess.run(["git", "-C", str(repo), "tag", "mainnet-v0.1.2"], check=True)
    artifact = tmp_path / "fixture.tar.gz"
    artifact.write_bytes(b"synthetic release")
    pin = repo / "config/releases/mainnet-current.conf"
    pin.parent.mkdir(parents=True)
    pin.write_text(
        f"RELEASE_TAG=mainnet-v0.1.2\nRELEASE_VERSION=0.1.2\nRELEASE_COMMIT={base}\n"
        f"RELEASE_ARCHIVE=fixture.tar.gz\nRELEASE_SHA256={hashlib.sha256(artifact.read_bytes()).hexdigest()}\n"
        f"RELEASE_IMAGE=chipcoin-test:{base}\nRELEASE_PLATFORM=linux/amd64\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "synthetic pin"], check=True)
    storage = tmp_path / "data with ' quote $literal"
    config = storage / "mainnet/config/.env"
    config.parent.mkdir(parents=True)
    config.write_text("CHIPCOIN_NETWORK=mainnet\n", encoding="utf-8")
    before = config.read_bytes()
    wallet = storage / "mainnet/wallets/reward/reward-owner-wallet.json"
    database = storage / "mainnet/chain/node.sqlite3"
    for path, data in ((wallet, b"wallet fixture"), (database, b"database fixture")):
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _executable(bin_dir / "curl", 'while [ "$1" != --output ]; do shift; done\ncp "$FAKE_ARCHIVE" "$2"\n')
    _executable(bin_dir / "docker", 'echo "$*" >> "$DOCKER_CALLS"\n'
                'case "$*" in\n'
                '"info --format"*) echo amd64;;\n'
                '*"ps -a -q node"*) echo existing-container;;\n'
                '"inspect existing-container"*) echo sha256:oldimage;;\n'
                '*"org.opencontainers.image.revision"*) echo "$FAKE_COMMIT";;\n'
                '*".Architecture"*) echo amd64;;\n'
                '*" build "*|*" run "*) exit 91;;\n'
                'esac\n')
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_ARCHIVE=str(artifact),
               FAKE_COMMIT=base, DOCKER_CALLS=str(tmp_path / "docker-calls"))
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(["sh", str(repo / "setup.sh")], cwd=repo, env=env, stdin=slave,
                                stdout=slave, stderr=slave)
        os.close(slave)
        os.write(master, f"mainnet\nofficial\nupdate\n{storage}\n".encode())
        assert proc.wait(timeout=30) == 0
        output = bytearray()
        while True:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            output.extend(chunk)
    finally:
        os.close(master)
        if proc.poll() is None:
            proc.kill()
    assert config.read_bytes() == before
    assert wallet.read_bytes() == b"wallet fixture"
    assert database.read_bytes() == b"database fixture"
    calls = (tmp_path / "docker-calls").read_text()
    assert "image tag sha256:oldimage chipcoin-rollback:" in calls
    assert "load --input" in calls
    assert " build " not in calls and " run " not in calls
    assert "up -d --no-build node" in output.decode(errors="replace")
    assert "data with '\\'' quote $literal" in output.decode(errors="replace")
