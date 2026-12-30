#!/usr/bin/env python3
"""Fail-closed review of tracked sources and release archives; standard library only.
Never extract archives or print matching secret values. No runtime/node imports.
"""
import argparse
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
            if OPS.search(line):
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
