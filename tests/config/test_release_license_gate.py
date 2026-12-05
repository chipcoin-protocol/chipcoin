import io
import tarfile

import pytest

from scripts.release.third_party_sources import safe_file, source_files, verify_archive


def test_source_path_must_stay_inside_bundle(tmp_path):
    for name in ("../secret", "/etc/passwd", "."):
        with pytest.raises(ValueError):
            safe_file(tmp_path, name)


def test_conflicting_duplicate_source_digest_fails():
    inventory = {
        "debian_source_packages": [{"files": [{"name": "libffi.tar.gz", "sha256": "a"}]}],
        "python_source_packages": [],
        "rust_crates": [],
        "native_sources": [{"filename": "debian/libffi.tar.gz", "sha256": "b"}],
    }
    with pytest.raises(ValueError, match="conflicting source digests"):
        source_files(inventory)


def test_source_archive_rejects_unexpected_file(tmp_path):
    archive_path = tmp_path / "bundle.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        payload = b"private material"
        member = tarfile.TarInfo("third-party-sources/private.txt")
        member.size = len(payload)
        archive.addfile(member, io.BytesIO(payload))
    inventory = {"debian_source_packages": [], "python_source_packages": [], "rust_crates": [], "native_sources": []}
    root = tmp_path / "third-party-sources"
    root.mkdir()
    with pytest.raises(ValueError, match="unexpected source archive file"):
        verify_archive(archive_path, inventory, root)
