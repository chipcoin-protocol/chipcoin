#!/usr/bin/env python3
"""Fail-closed Docker source-bundle gate. No Core build or production access."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import urllib.request
from pathlib import Path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_file(root: Path, name: str) -> Path:
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError(f"unsafe source path: {name}")
    target = root / relative
    if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"unsafe source link: {name}")
    return target


def source_files(inventory: dict) -> list[tuple[str, dict]]:
    files = []
    for row in inventory["debian_source_packages"]:
        files.extend((f"debian/{item['name']}", item) for item in row["files"])
    for rows, prefix in ((inventory["python_source_packages"], "python"), (rust_rows(inventory), "rust"), (inventory["native_sources"], "")):
        files.extend((f"{prefix}/{item['filename']}" if prefix else item["filename"], item) for item in rows)
    unique = {}
    for name, item in files:
        if name in unique and item.get("sha256") and unique[name].get("sha256") != item["sha256"]:
            raise ValueError(f"conflicting source digests: {name}")
        unique.setdefault(name, item)
    return list(unique.items())


def rust_rows(inventory: dict) -> list[dict]:
    if "rust_crates" in inventory:
        return inventory["rust_crates"]
    matches = [value for key, value in inventory.items() if key.startswith("rust_crates_from_")]
    if len(matches) != 1:
        raise ValueError("exactly one Rust source inventory is required")
    return matches[0]


def fetch_verified(url: str, expected: dict, destination: Path) -> None:
    if not url.startswith("https://"):
        raise ValueError(f"HTTPS source URL required: {url}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".part")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "chipcoin-release-compliance/1"}), timeout=45) as response, temporary.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            output.write(chunk)
            if expected.get("size") and output.tell() > expected["size"]:
                raise ValueError("source download exceeded expected size")
    if expected.get("size") and temporary.stat().st_size != expected["size"]:
        raise ValueError("source size mismatch")
    if sha256(temporary) != expected["sha256"]:
        raise ValueError("source SHA-256 mismatch")
    os.replace(temporary, destination)


def validate_source_tree(root: Path, inventory: dict, cache: Path | None = None) -> list[str]:
    installed = {(row["source"], row["source_version"]) for row in inventory["debian_installed_packages"]}
    sources = {(row["source"], row["version"]) for row in inventory["debian_source_packages"]}
    if not installed or installed - sources:
        raise ValueError(f"missing Debian source packages: {sorted(installed - sources)}")
    if not inventory["python_source_packages"] or not rust_rows(inventory):
        raise ValueError("Python or Rust inventory missing")
    verified = []
    for name, item in source_files(inventory):
        target = safe_file(root, name)
        expected = item.get("sha256")
        if not expected:
            # A native file also covered by Debian source metadata is checked there.
            if name in verified:
                continue
            raise ValueError(f"source digest missing: {name}")
        if not target.is_file() or sha256(target) != expected:
            if cache is None or not item.get("url"):
                raise ValueError(f"missing or mismatched source: {name}")
            cached = safe_file(cache, expected)
            if not cached.is_file() or sha256(cached) != expected:
                fetch_verified(item["url"], item, cached)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(cached, target)
        if item.get("size") and target.stat().st_size != item["size"]:
            raise ValueError(f"source size mismatch: {name}")
        verified.append(name)
    for required in ("README.md", "SOURCE-ACCESS.md", "ATTRIBUTIONS.md", "INVENTORY.json", "SHA256SUMS"):
        if not safe_file(root, required).is_file():
            raise ValueError(f"missing notice or manifest: {required}")
    for row in inventory["debian_installed_packages"]:
        if not safe_file(root, f"notices/debian/{row['package'].split(':')[0]}/copyright").is_file():
            raise ValueError(f"missing Debian copyright notice: {row['package']}")
    for prefix, rows in (("python", inventory["python_source_packages"]), ("rust", rust_rows(inventory))):
        for row in rows:
            notice_dir = safe_file(root, f"notices/{prefix}/{row['name']}-{row['version']}")
            if not notice_dir.is_dir() or not any(notice_dir.rglob("*")):
                raise ValueError(f"missing {prefix} notice: {row['name']} {row['version']}")
    for notice_dir in ("notices/native", "notices/pip-vendored", "notices/vendor"):
        if not safe_file(root, notice_dir).is_dir():
            raise ValueError(f"missing notice group: {notice_dir}")
    for line in (root / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        if sha256(safe_file(root, name)) != digest:
            raise ValueError(f"source-bundle manifest mismatch: {name}")
    return verified


def check_image(image: str, inventory: dict) -> None:
    inspect = json.loads(subprocess.check_output(["docker", "image", "inspect", image], text=True))[0]
    if inspect["Id"] != inventory["image_id"]:
        raise ValueError("Docker image ID differs from source inventory")
    if inspect["Config"]["Labels"].get("org.opencontainers.image.revision") != inventory["core_commit"]:
        raise ValueError("Docker OCI revision differs from source inventory")
    if inspect["Architecture"] != inventory["platform"].split("/")[-1]:
        raise ValueError("Docker architecture differs from source inventory")
    output = subprocess.check_output(["docker", "run", "--rm", "--network", "none", "--read-only", "--entrypoint", "dpkg-query", image, "-W", "-f=${binary:Package}\t${Version}\n"], text=True)
    observed = {tuple(line.split("\t", 1)) for line in output.splitlines()}
    expected = {(row["package"], row["version"]) for row in inventory["debian_installed_packages"]}
    if observed != expected:
        raise ValueError(f"installed Debian package mismatch: added={sorted(observed - expected)}, removed={sorted(expected - observed)}")
    probe = (
        "import importlib.metadata as m,json,sys;"
        "from cryptography.hazmat.bindings.openssl.binding import Binding;"
        "print(json.dumps({'python':sys.version.split()[0],"
        "'openssl':Binding().ffi.string(Binding().lib.OpenSSL_version(0)).decode().split()[1],"
        "'packages':sorted((d.metadata.get('Name'),d.version) for d in m.distributions())}))"
    )
    installed_python = json.loads(subprocess.check_output(["docker", "run", "--rm", "--network", "none", "--read-only", "--entrypoint", "python", image, "-c", probe], text=True))
    expected_python = {(row["name"].lower(), row["version"]) for row in inventory["python_source_packages"]}
    actual_python = {(name.lower(), version) for name, version in installed_python["packages"] if not name.lower().startswith("chipcoin")}
    if actual_python != expected_python:
        raise ValueError(f"installed Python package mismatch: added={sorted(actual_python - expected_python)}, removed={sorted(expected_python - actual_python)}")
    cpython = next(row for row in inventory["native_sources"] if row["name"] == "CPython")
    if installed_python["python"] != cpython["version"] or installed_python["openssl"] != inventory["bundled_openssl"]:
        raise ValueError("native Python/OpenSSL version mismatch")


def create_sbom(inventory: dict, destination: Path) -> None:
    components = []
    for row in inventory["debian_installed_packages"]:
        components.append({"type": "library", "name": row["package"], "version": row["version"], "purl": f"pkg:deb/debian/{row['package']}@{row['version']}"})
    for row in inventory["python_source_packages"]:
        components.append({"type": "library", "name": row["name"], "version": row["version"], "purl": f"pkg:pypi/{row['name']}@{row['version']}"})
    for row in rust_rows(inventory):
        components.append({"type": "library", "name": row["name"], "version": row["version"], "purl": f"pkg:cargo/{row['name']}@{row['version']}"})
    for row in inventory["pip_24_0_vendored_components"]:
        components.append({"type": "library", "name": row["name"], "version": row["version"], "properties": [{"name": "chipcoin:provenance", "value": "vendored in pip"}]})
    for row in inventory["native_sources"]:
        components.append({"type": "library", "name": row["name"], "version": row["version"], "properties": [{"name": "chipcoin:source-archive", "value": row["filename"]}]})
    destination.write_text(json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1, "metadata": {"component": {"type": "container", "name": inventory["release"], "bom-ref": inventory["image_id"]}}, "components": components}, indent=2) + "\n")


def create_archive(root: Path, destination: Path) -> None:
    with tarfile.open(destination, "w:gz") as archive:
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"source bundle contains link: {path}")
            if path.is_file():
                archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)


def verify_archive(archive_path: Path, inventory: dict, root: Path) -> None:
    with tarfile.open(archive_path, "r:gz") as archive:
        names = set()
        for member in archive:
            name = member.name.removeprefix("./")
            if name.startswith(root.name + "/"):
                name = name[len(root.name) + 1:]
            if name == root.name and member.isdir():
                continue
            safe_file(Path("/tmp/chipcoin-source-bundle-safety"), name)
            if member.issym() or member.islnk() or member.isdev():
                raise ValueError(f"unsafe archive member: {name}")
            if member.isfile():
                original = safe_file(root, name)
                if not original.is_file():
                    raise ValueError(f"unexpected source archive file: {name}")
                digest = hashlib.sha256()
                content = archive.extractfile(member)
                assert content is not None
                for chunk in iter(lambda: content.read(1024 * 1024), b""):
                    digest.update(chunk)
                if digest.hexdigest() != sha256(original):
                    raise ValueError(f"source archive differs from verified tree: {name}")
            names.add(name)
    required = {"INVENTORY.json", "SHA256SUMS", "ATTRIBUTIONS.md", "SOURCE-ACCESS.md"}
    required.update(name for name, _ in source_files(inventory))
    if required - names:
        raise ValueError(f"incomplete source archive: {sorted(required - names)}")


def verify_public_asset(url: str, expected: str) -> None:
    if not url.startswith("https://github.com/chipcoin-protocol/chipcoin/releases/download/"):
        raise ValueError("unexpected public release URL")
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=60) as response:
        while chunk := response.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f"public asset digest mismatch: {url}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--image", help="Exact local Docker image to verify")
    parser.add_argument("--cache", type=Path, help="Verified source cache; missing files are fetched by HTTPS")
    parser.add_argument("--archive", type=Path, help="Create a new source archive only after passing all checks")
    parser.add_argument("--source-archive", type=Path, help="Verify an existing source archive without rebuilding it")
    parser.add_argument("--docker-archive", type=Path, help="Verify exact Docker archive digest; requires --docker-sha256")
    parser.add_argument("--docker-sha256")
    parser.add_argument("--manifest-out", type=Path, help="Write release compliance manifest")
    parser.add_argument("--checksums-out", type=Path, help="Write SHA256SUMS for release compliance artifacts")
    parser.add_argument("--sbom", type=Path, help="Write CycloneDX inventory for this exact image")
    parser.add_argument("--public-image-url")
    parser.add_argument("--public-image-sha256")
    parser.add_argument("--public-sources-url")
    parser.add_argument("--public-sources-sha256")
    args = parser.parse_args()
    inventory = json.loads((args.source_root / "INVENTORY.json").read_text())
    if args.image:
        check_image(args.image, inventory)
    files = validate_source_tree(args.source_root, inventory, args.cache)
    if args.sbom:
        create_sbom(inventory, args.sbom)
    if args.archive:
        create_archive(args.source_root, args.archive)
        print("SOURCE_ARCHIVE_SHA256", sha256(args.archive))
    source_archive = args.source_archive or args.archive
    if source_archive:
        verify_archive(source_archive, inventory, args.source_root)
    if args.docker_archive:
        if not args.docker_sha256 or sha256(args.docker_archive) != args.docker_sha256:
            raise ValueError("Docker archive digest missing or mismatched")
    if args.manifest_out or args.checksums_out:
        if not args.image or not args.docker_archive or not source_archive:
            raise ValueError("release manifest requires exact image and both archives")
        manifest = {"release": inventory["release"], "commit": inventory["core_commit"], "image_id": inventory["image_id"],
                    "docker_archive": {"name": args.docker_archive.name, "sha256": sha256(args.docker_archive)},
                    "third_party_sources": {"name": source_archive.name, "sha256": sha256(source_archive)},
                    "sbom": {"name": args.sbom.name, "sha256": sha256(args.sbom)} if args.sbom else None}
        if args.manifest_out:
            args.manifest_out.write_text(json.dumps(manifest, indent=2) + "\n")
        if args.checksums_out:
            paths = [args.docker_archive, source_archive]
            if args.sbom:
                paths.append(args.sbom)
            if args.manifest_out:
                paths.append(args.manifest_out)
            args.checksums_out.write_text("".join(f"{sha256(path)}  {path.name}\n" for path in paths))
    public = (args.public_image_url, args.public_image_sha256, args.public_sources_url, args.public_sources_sha256)
    if any(public):
        if not all(public):
            raise ValueError("public gate requires image and source URLs plus both digests")
        verify_public_asset(args.public_image_url, args.public_image_sha256)
        verify_public_asset(args.public_sources_url, args.public_sources_sha256)
    print("LICENSE_GATE_PASS" if args.image and source_archive and args.docker_archive else "SOURCE_TREE_PASS", inventory["release"], len(files), "verified sources")


if __name__ == "__main__":
    main()
