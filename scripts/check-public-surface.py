#!/usr/bin/env python3
"""Fail-closed review of tracked sources and release archives; standard library only.
Never extract archives or print matching secret values. No runtime/node imports.
"""
import argparse
import hashlib
import io
import json
import posixpath
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import zipfile

MAX_MEMBER = 32 * 1024 * 1024
MAX_TOTAL = 512 * 1024 * 1024
MAX_MEMBERS = 100000
MAX_DEPTH = 4
RULE_SOURCES = {'.gitignore', '.dockerignore', 'MANIFEST.in',
                'scripts/check-public-surface.py', 'tests/scripts/test_public_surface.py',
                'docs/public-repository-policy.md'}
PRIVATE_NAMES = {'agents.md', 'claude.md', 'gemini.md', '.cursorrules', '.clinerules',
                 '.aider.conf.yml', '.aider.conf.yaml', '.roomodes',
                 'opencode.json', 'opencode.jsonc', '.opencode.json', '.opencode.jsonc',
                 'codex.json', 'codex.yaml', 'claude.local.md', 'agents.override.md',
                 '.claude.json', '.aider.chat.history.md', '.aider.input.history',
                 'mempalace.yaml', 'mempalace.yml'}
PRIVATE_DIRS = {'.codex', '.claude', '.opencode', '.cursor', '.continue', '.aider', '.roo', '.windsurf',
                '.agents', '.clinerules', '.gemini', '.kilocode', '.goose'}
OPS = re.compile(r'\bMemPalace\b|\bmempalace_(?:search|get_drawer|add_drawer)\b|\bdrawer_Chipcoin_', re.I)
LOCAL = re.compile(r'/(?:home|Users)/(?:komarek|claudio|pi)(?:/|\b)|Documents/CODEX', re.I)
SECRET = re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bAKIA[0-9A-Z]{16}\b')
INTERNAL_NAME = re.compile(r'(^|/)(?:CODEX[-_].*(?:HANDOVER|SESSION)|AGENT[-_]SESSION|SESSION[-_]CHECKPOINT)[^/]*$', re.I)


# Owner-reviewed historical technical evidence; only the memory acknowledgement
# on these exact file bytes is accepted. Any edit requires renewed review.
PUBLIC_EVIDENCE_SHA256 = {'docs/integrations/SUBMIT_BLOCK_AUDIT.md': '10c2287b777dfabecc948dd9c5de3f8b17581847c584178fbd0d4cb65f477262', 'docs/mainnet-cross-network-replay-wallet-isolation-report.md': 'df70f84d971a5a0f474ffeea9912d53d7009ad2c928203f6cca7a6f596ae27a0', 'docs/mainnet-p2p-reconnect-fix-validation-report.md': '9eb1eeea2ec75f7e3fdefb0033bb1b8e1f4f13f11820843b200fd160a8a9ee9a', 'docs/mainnet-p2p-reconnect-live-validation-report.md': 'cbe5eaf3854fd114b9556b05e2d75908496091150b2b9ce4e3436b8d989fa50a', 'docs/mainnet-p2p-reconnect-reliability-report.md': 'f376913b47ccfc2289762c8ca7f7422a0ddb9487d13ea8e740d74c4d563f1fae', 'docs/mainnet-pq-legacy-rejection-report.md': '7e1224959226261609004af0a25f59a03d49527e65d7c4fa6fc75e3e2b9dd036', 'docs/mainnet-pq-reward-node-registration-report.md': '7459d40b54cf850bd22162583e73eaecafccc63242e2a7d53b33ccb74aa9f3f6', 'docs/mainnet-real-pq-multi-input-transaction-report.md': 'dcd9d99c3e658e0c07a20ca85699e8d289318361ef6b5bd71ae6ea37acc7cf55', 'docs/mainnet-reward-warmup-height400-report.md': 'bdbd640cfe4f91a20b10a0ee61346706f8af21d83ac0837b391700d09b49b81c', 'docs/mainnet-scenario-b-closure-report.md': 'eaf5ff259d33828e754f4647ed4eba4ac9a8c1953fc334c2e43acd53bd2fdc73', 'docs/mainnet-scenario-b-definitive-report.md': 'adfc4d49e890fc97f67410bc4b845a2e04b8780af36210e071892cb6784f881b', 'docs/mainnet-scenario-b-final-report.md': '65b2dd6b2a928139c0f8678fb1daab91318544a18087bb252179d62ee4b4b5d8', 'docs/mainnet-sigkill-wal-recovery-report.md': '8c051cbcb69148dd3c1b562b0673b43922d9117b97e25a118ceab2c3c405cde7', 'docs/mainnet-snapshot-signer-security-report.md': '7f85b520eb08d2b4856b8918349d0b9e190ffe3871ecb3469988bce263012c60', 'docs/public-mainnet-rc1-gate-security-closure-report.md': 'e4fff0d260e7b7a85a8d85582cefd794561a07ef630df6a4dda04fc1c8831639'}
# Private operational reports retained locally, prohibited in future payloads.
EXCLUDED_INTERNAL_DOCS = {'docs/native-reward-multihost-ops.md', 'docs/public-mainnet-rc1-repository-build-gate-runner-report.md', 'docs/public-mainnet-rc1-pre-freeze-report.md', 'docs/devnet-operator-upgrade-runbook.md'}


def issue(source, path, code, line=None):
    return {'source': source, 'path': path, 'code': code, 'line': line}


def canonical_name(name):
    name = name.replace('\\', '/')
    p = PurePosixPath(name)
    if name.startswith('/') or re.match(r'^[A-Za-z]:', name) or '..' in p.parts:
        raise ValueError('unsafe archive member path')
    parts = tuple(x for x in p.parts if x != '.')
    if parts and (parts[0].startswith(('chipcoin-', 'chipcoin_', 'mainnet-')) or parts[0] == 'source'):
        parts = parts[1:]
    return '/'.join(parts)


def scan_file(source, name, data):
    path = canonical_name(name)
    parts = PurePosixPath(path).parts
    if not parts:
        return []
    findings = []
    if path in EXCLUDED_INTERNAL_DOCS:
        findings.append(issue(source, name, 'PRIVATE_OPERATIONAL_DOCUMENT'))
    accepted_acknowledgement = PUBLIC_EVIDENCE_SHA256.get(path) == hashlib.sha256(data).hexdigest()
    lower = [x.lower() for x in parts]
    if lower[-1] in PRIVATE_NAMES or any(x in PRIVATE_DIRS for x in lower):
        findings.append(issue(source, name, 'PRIVATE_AGENT_CONFIG'))
    if path.lower() == '.github/copilot-instructions.md' or any(x in path.lower() for x in ('.github/instructions/', '.github/prompts/')):
        findings.append(issue(source, name, 'AGENT_INSTRUCTIONS_REVIEW'))
    if INTERNAL_NAME.search(path):
        findings.append(issue(source, name, 'INTERNAL_SESSION_DOCUMENT'))
    if b'\x00' in data:
        return findings
    for number, line in enumerate(data.decode('utf-8', 'replace').splitlines(), 1):
        if SECRET.search(line):
            findings.append(issue(source, name, 'POTENTIAL_SECRET_REVIEW', number))
        # These exact public policy/test sources contain rule literals intentionally.
        # Filename checks and secret checks still apply; no directory-wide exemption.
        if path not in RULE_SOURCES:
            if OPS.search(line) and not accepted_acknowledgement:
                findings.append(issue(source, name, 'INTERNAL_MEMORY_REFERENCE_REVIEW', number))
            if LOCAL.search(line):
                findings.append(issue(source, name, 'PERSONAL_PATH_REVIEW', number))
    return findings


def scan_git(repo, ref=None):
    if ref:
        raw = subprocess.check_output(['git', 'ls-tree', '-r', '-z', ref], cwd=repo)
        entries = [(x.split(b'\t', 1)[1], x.split(b'\t', 1)[0].split()[2]) for x in raw.split(b'\0') if x]
    else:
        raw = subprocess.check_output(['git', 'ls-files', '--stage', '-z'], cwd=repo)
        entries = []
        for entry in raw.split(b'\0'):
            if not entry:
                continue
            meta, name = entry.split(b'\t', 1)
            if meta.split()[2] != b'0':
                raise ValueError('unresolved Git index')
            entries.append((name, meta.split()[1]))
    findings = []
    total = 0
    if len(entries) > MAX_MEMBERS:
        raise ValueError('source member budget exceeded')
    for name, oid in entries:
        size = int(subprocess.check_output(['git', 'cat-file', '-s', oid.decode()], cwd=repo))
        total += size
        if size > MAX_MEMBER or total > MAX_TOTAL:
            raise ValueError('source byte budget exceeded')
        data = subprocess.check_output(['git', 'cat-file', 'blob', oid.decode()], cwd=repo)
        findings.extend(scan_file('git:' + (ref or 'index'), name.decode('utf-8'), data))
    return findings, len(entries)


def scan_archive(path, budget=None, depth=0, label=None):
    if depth > MAX_DEPTH:
        raise ValueError('nested archive depth exceeded')
    budget = budget if budget is not None else {'bytes': 0, 'members': 0}
    label = label or str(path)
    findings = []
    handle = path if hasattr(path, 'read') else open(path, 'rb')
    owned = not hasattr(path, 'read')
    def consume(name, data, size):
        budget['bytes'] += size
        if size > MAX_MEMBER or budget['bytes'] > MAX_TOTAL or budget['members'] > MAX_MEMBERS:
            raise ValueError('archive scan budget exceeded; not certified')
        findings.extend(scan_file(label, name, data))
        if name.lower().endswith(('.tar', '.tar.gz', '.tgz', '.zip', '.whl')):
            findings.extend(scan_archive(io.BytesIO(data), budget, depth + 1, label + '!' + name)[0])
    try:
        if zipfile.is_zipfile(handle):
            handle.seek(0)
            with zipfile.ZipFile(handle) as archive:
                for member in archive.infolist():
                    budget['members'] += 1
                    if budget['members'] > MAX_MEMBERS:
                        raise ValueError('archive member budget exceeded')
                    canonical_name(member.filename)
                    if member.is_dir():
                        continue
                    if member.file_size > MAX_MEMBER:
                        raise ValueError('archive member too large; not certified')
                    consume(member.filename, archive.read(member), member.file_size)
        else:
            handle.seek(0)
            with tarfile.open(fileobj=handle, mode='r:*') as archive:
                for member in archive:
                    budget['members'] += 1
                    if budget['members'] > MAX_MEMBERS:
                        raise ValueError('archive member budget exceeded')
                    canonical_name(member.name)
                    if member.issym() or member.islnk():
                        # Never follow links; require release review for ambiguous targets.
                        if member.linkname.startswith('/') or re.match(r'^[A-Za-z]:', member.linkname):
                            raise ValueError('unsafe archive link target')
                        target = member.linkname if member.islnk() else posixpath.join(posixpath.dirname(member.name), member.linkname)
                        target = posixpath.normpath(target)
                        canonical_name(target)
                        findings.extend(scan_file(label, target, b''))
                        consume(member.name, b'', 0)
                    elif member.isfile():
                        if member.size > MAX_MEMBER:
                            raise ValueError('archive member too large; not certified')
                        with archive.extractfile(member) as content:
                            consume(member.name, content.read(MAX_MEMBER + 1), member.size)
        return findings, budget['members']
    finally:
        if owned:
            handle.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', default='.')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--ref', help='audit immutable Git tree')
    group.add_argument('--index', action='store_true', help='audit index, excluding ignored local files')
    parser.add_argument('--artifact', action='append', default=[], help='tar/zip/sdist/wheel; repeatable')
    args = parser.parse_args(argv)
    findings = []
    scanned = 0
    try:
        if args.ref or args.index or not args.artifact:
            result, count = scan_git(args.repo, args.ref)
            findings.extend(result); scanned += count
        for artifact in args.artifact:
            result, count = scan_archive(artifact)
            findings.extend(result); scanned += count
        print(json.dumps({'status': 'BLOCKED_REVIEW' if findings else 'PASS', 'scanned_members': scanned,
                          'findings': findings}, indent=2))
        return 1 if findings else 0
    except (OSError, ValueError, UnicodeError, subprocess.CalledProcessError, tarfile.TarError, zipfile.BadZipFile) as exc:
        print(json.dumps({'status': 'NOT_CERTIFIED', 'error_type': type(exc).__name__}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
