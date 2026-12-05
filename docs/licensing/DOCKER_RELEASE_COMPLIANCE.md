# Docker release compliance gate

This procedure applies to each **exact** published image. It does not change the MIT scope of original Core code or extend it to browser wallets, branding, dependencies or complete container images. Keep the third-party source archive outside Git and Git LFS. A user installing the node does not need to download it.

## Prepare a future release

1. Build the candidate image using the release process and record its immutable image ID, OCI revision and platform. Do not infer identity from a mutable tag.
2. Inventory **all** installed Debian binary packages and their source package/version, Python distributions, bundled wheel libraries, Rust crates, vendored libraries and native runtime components. Start from the previous release's `INVENTORY.json`, then update every changed component and source URL using the actual candidate image, upstream release metadata and lockfiles. Do not copy unchanged version claims without comparison. Include source copyright notices, vendor licenses and exact release metadata in a reviewed source tree.
3. Keep verified downloaded sources in a private local cache keyed by SHA-256. `scripts/release/third_party_sources.py --cache CACHE` retrieves missing files over HTTPS using the pinned inventory URLs and checks SHA-256 before use. New dependencies require an explicit reviewed inventory entry; a missing digest, missing notice or changed installed package fails the gate.
4. Run the gate **before** publication. Example using the v0.1.4 reference bundle (this is validation only; the 395 MB bundle need not be rebuilt):

```bash
python3 scripts/release/third_party_sources.py \
  --source-root /private/path/third-party-sources \
  --image chipcoin-mainnet:0.1.4-private \
  --docker-archive /private/path/mainnet-v0.1.4-docker-linux-amd64.tar.gz \
  --docker-sha256 84507f6a8ea558b04b7d733a07817af7f5058ea59d1d791761351dd51af5db6b \
  --source-archive /private/path/mainnet-v0.1.4-third-party-sources.tar.gz \
  --sbom /private/path/image-sbom.cdx.json \
  --manifest-out /private/path/COMPLIANCE-MANIFEST.json \
  --checksums-out /private/path/COMPLIANCE-SHA256SUMS
```

For a **new** release, use `--archive /private/path/third-party-sources.tar.gz` to create the separate source archive after the tree passes verification. The gate checks image ID, OCI revision, architecture, exact Debian/Python inventory, CPython/OpenSSL versions, source digests, notices, archive content, Docker digest and generates SBOM/manifest/checksums. Review the SBOM and any dynamically linked or vendored components that the inventory cannot infer automatically.

5. After explicit publication approval, use `scripts/release/publish_verified_docker.sh TAG IMAGE SOURCE_TREE ASSET_DIR` against an existing GitHub Release **draft**. It runs the local gate, uploads the eight allowlisted assets, downloads them back and compares every byte before changing the draft to public. A failure leaves the draft unpublished. The release notes must place the separate source link beside the Docker link. The image and source bundle become public together.
6. After publication, stream both public downloads anonymously and rerun the gate with `--public-image-url`, `--public-image-sha256`, `--public-sources-url`, `--public-sources-sha256`. Keep the source archive available for the life of the public binary. Record the public evidence in the release gate.

The v0.1.4 bundle is the reference case. Its verified inventory includes 87 Debian binaries from 61 source packages, five Python source packages, 36 Rust crates, pip-vendored components, CPython 3.11.17, OpenSSL 3.5.5 and upstream ML-DSA notices. The exact statically incorporated libffi copy in CFFI remains a provenance limitation; required copyright and permission notices are present. Historical image remediation is tracked separately.

**Fail closed:** missing source URLs/digests, changed package versions, missing notices, archive mismatch, absent public source asset or public checksum mismatch must block image publication. Version-specific source mapping and legal review are deliberately human-reviewed; this program does not certify license compatibility automatically.
