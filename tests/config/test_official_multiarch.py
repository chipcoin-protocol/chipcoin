"""Execute release-import shell gates with local mock Docker/curl; no daemon/network."""
import hashlib
import os
from pathlib import Path
import subprocess
import pytest
ROOT=Path(__file__).resolve().parents[2]
COMMIT='bcb971927806da13e44410f371c3fed21b23e068'

@pytest.mark.parametrize('arch,version,change,success,loaded',[
 ('amd64','0.1.4.2','none',True,True),('arm64','0.1.4.2','none',True,True),
 ('amd64','0.1.4.1','none',True,True),('arm64','0.1.4.2','missing-pin',False,False),
 ('ppc64le','0.1.4.2','none',False,False),('arm64','0.1.4.2','wrong-pin-arch',False,False),
 ('arm64','0.1.4.2','bad-sha',False,False),('arm64','0.1.4.2','bad-revision',False,True),
 ('arm64','0.1.4.2','bad-version',False,True),('arm64','0.1.4.2','bad-arch',False,True),
 ('arm64','0.1.4.2','bad-id',False,True),('amd64','0.1.4.2','bad-version',False,True),
])
def test_release_import_gates(tmp_path,arch,version,change,success,loaded):
 repo=tmp_path/'repo';pins=repo/'config/releases';pins.mkdir(parents=True)
 bins=tmp_path/'bin';bins.mkdir();log=tmp_path/'docker.log'
 digest=hashlib.sha256(b'fixture-archive').hexdigest()
 pin=f'RELEASE_PLATFORM=linux/{arch}\nRELEASE_TAG=mainnet-v{version}\nRELEASE_COMMIT={COMMIT}\nRELEASE_VERSION={version}\nRELEASE_IMAGE=chipcoin-mainnet:{version}\nRELEASE_ARCHIVE=image-{arch}.tar.gz\nRELEASE_SHA256={digest}\n'
 if change=='wrong-pin-arch':pin=pin.replace('linux/arm64','linux/amd64')
 if change=='bad-sha':pin=pin.replace(digest,'0'*64)
 if version!='0.1.4.1':pin+='RELEASE_IMAGE_ID=sha256:expected\n'
 if change!='missing-pin':(pins/('mainnet-current-arm64.conf' if arch=='arm64' else 'mainnet-current.conf')).write_text(pin)
 def command(name,content):
  p=bins/name;p.write_text('#!/usr/bin/env python3\n'+content);p.chmod(0o755)
 command('git',f"import sys\nif 'rev-parse' in sys.argv: print('{COMMIT}')\n")
 command('curl',"from pathlib import Path\nimport sys\nPath(sys.argv[sys.argv.index('--output')+1]).write_bytes(b'fixture-archive')\n")
 observed={'revision': 'wrong' if change=='bad-revision' else COMMIT,'version':'wrong' if change=='bad-version' else version,'arch':'amd64' if change=='bad-arch' else arch,'id':'sha256:wrong' if change=='bad-id' else 'sha256:expected'}
 command('docker',f'''from pathlib import Path
import sys
with Path({str(log)!r}).open('a') as f:f.write(' '.join(sys.argv[1:])+'\\n')
v={observed!r}
if 'inspect' in sys.argv:
 fmt=sys.argv[-1]
 print(v['revision'] if 'image.revision' in fmt else v['version'] if 'image.version' in fmt else v['arch'] if 'Architecture' in fmt else v['id'])
''')
 script='set -eu\nfail(){ echo "$*" >&2; exit 1; }\nrepo="$1"\nplatform="$2"\n. "$3"\n'
 env={**os.environ,'PATH':str(bins)+os.pathsep+os.environ['PATH']}
 r=subprocess.run(['sh','-c',script,'fixture',str(repo),'linux/'+arch,str(ROOT/'scripts/setup/official_release.sh')],env=env,capture_output=True,text=True)
 assert (r.returncode==0)==success,r.stdout+r.stderr
 lines=log.read_text() if log.exists() else ''
 assert ('load --input' in lines)==loaded
 if success:assert 'image-'+arch+'.tar.gz' in lines
 if change=='missing-pin':assert not log.exists() # No fallback to AMD64.
