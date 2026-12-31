"""Public release-engineering fixtures; no node/runtime/crypto dependency."""
import importlib.util
import io
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('public_surface', ROOT / 'scripts/check-public-surface.py')
gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)


class SurfaceGateTests(unittest.TestCase):
    def test_agent_filename_nested_or_case_cannot_bypass(self):
        for name in ['AGENTS.md', 'docs/agents.md', '.codex/config.toml', '.opencode/agents/test.md', 'opencode.json', '.agents/skills/local.md', 'AGENTS.override.md', '.aider.chat.history.md']:
            self.assertTrue(gate.scan_file('fixture', name, b'harmless'))

    def test_public_technical_docs_and_ai_disclosure_preserved(self):
        self.assertEqual(gate.scan_file('fixture', 'docs/architecture.md', b'AI-assisted development may be used. ML-DSA-44 documentation.'), [])
        self.assertEqual(gate.scan_file('fixture', 'docs/benchmark-report.md', b'Public methodology and test results.'), [])
        self.assertEqual(gate.scan_file('fixture', 'src/api/session.py', b'# public session API'), [])

    def test_memory_paths_review_and_secret_value_not_returned(self):
        value=b'ghp_' + b'A'*36
        hits=gate.scan_file('fixture','docs/handoff.md',b'MemPalace\n/home/komarek/private\n'+value)
        self.assertEqual({x['code'] for x in hits},{'INTERNAL_MEMORY_REFERENCE_REVIEW','PERSONAL_PATH_REVIEW','POTENTIAL_SECRET_REVIEW'})
        self.assertNotIn(value.decode(),repr(hits))

    def test_policy_literals_exempt_content_only_not_private_filenames(self):
        self.assertEqual(gate.scan_file('fixture','.gitignore',b'mempalace.yaml\nAGENTS.md'),[])
        self.assertTrue(gate.scan_file('fixture','AGENTS.md',b''))

    def test_ignored_local_agent_vs_force_added_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);subprocess.run(['git','init','-q',str(p)],check=True)
            (p/'.gitignore').write_text('AGENTS.md\n');(p/'AGENTS.md').write_text('local only')
            subprocess.run(['git','add','.gitignore'],cwd=p,check=True)
            self.assertEqual(gate.scan_git(p)[0],[])
            subprocess.run(['git','add','-f','AGENTS.md'],cwd=p,check=True)
            self.assertEqual(gate.scan_git(p)[0][0]['code'],'PRIVATE_AGENT_CONFIG')
            self.assertTrue((p/'AGENTS.md').exists())

    def test_zip_nested_tar_and_path_traversal(self):
        blob=io.BytesIO()
        with tarfile.open(fileobj=blob,mode='w') as archive:
            item=tarfile.TarInfo('source/AGENTS.md');item.size=1;archive.addfile(item,io.BytesIO(b'x'))
        outer=io.BytesIO()
        with zipfile.ZipFile(outer,'w') as archive:archive.writestr('nested.tar',blob.getvalue())
        outer.seek(0);hits,_=gate.scan_archive(outer)
        self.assertTrue(any(x['code']=='PRIVATE_AGENT_CONFIG' for x in hits))
        unsafe=io.BytesIO()
        with zipfile.ZipFile(unsafe,'w') as archive:archive.writestr('../outside',b'x')
        unsafe.seek(0)
        with self.assertRaises(ValueError):gate.scan_archive(unsafe)

    def test_internal_symlink_kept_but_escape_rejected(self):
        blob=io.BytesIO()
        with tarfile.open(fileobj=blob,mode='w') as archive:
            link=tarfile.TarInfo('vendor/include/header.h');link.type=tarfile.SYMTYPE;link.linkname='../src/header.h';archive.addfile(link)
        blob.seek(0);self.assertEqual(gate.scan_archive(blob)[0],[])
        bad=io.BytesIO()
        with tarfile.open(fileobj=bad,mode='w') as archive:
            link=tarfile.TarInfo('link');link.type=tarfile.SYMTYPE;link.linkname='../outside';archive.addfile(link)
        bad.seek(0)
        with self.assertRaises(ValueError):gate.scan_archive(bad)

    def test_archive_budget_fails_closed(self):
        blob=io.BytesIO()
        with zipfile.ZipFile(blob,'w') as archive:archive.writestr('README.md',b'public')
        blob.seek(0)
        with self.assertRaises(ValueError):gate.scan_archive(blob,{'members':gate.MAX_MEMBERS,'bytes':0})


    def test_reviewed_evidence_is_byte_pinned_and_content_only(self):
        for path, digest in gate.PUBLIC_EVIDENCE_SHA256.items():
            data=(ROOT/path).read_bytes()
            self.assertEqual(gate.hashlib.sha256(data).hexdigest(), digest)
            self.assertEqual(gate.scan_file('fixture', path, data), [])
            hits=gate.scan_file('fixture', path, data+b'\nMemPalace new instructions')
            self.assertTrue(any(x['code']=='INTERNAL_MEMORY_REFERENCE_REVIEW' for x in hits))
            hits=gate.scan_file('fixture', path, data+b'\n/home/komarek/private')
            self.assertTrue(any(x['code']=='PERSONAL_PATH_REVIEW' for x in hits))
            hits=gate.scan_file('fixture', path, data+b'\nghp_'+b'A'*36)
            self.assertTrue(any(x['code']=='POTENTIAL_SECRET_REVIEW' for x in hits))
            self.assertTrue(gate.scan_file('fixture', 'docs/unreviewed.md', data))

    def test_removed_operational_report_is_blocked_in_archives(self):
        for path in gate.EXCLUDED_INTERNAL_DOCS:
            with self.subTest(path=path):
                blob=io.BytesIO()
                with zipfile.ZipFile(blob,'w') as archive:
                    archive.writestr('source/'+path,b'no sensitive text needed')
                blob.seek(0)
                hits,_=gate.scan_archive(blob)
                self.assertTrue(any(x['code']=='PRIVATE_OPERATIONAL_DOCUMENT' for x in hits))

if __name__ == '__main__': unittest.main()
