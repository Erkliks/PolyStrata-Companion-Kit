"""Official runtime selection, SHA checks and offline fallback."""
import shutil,sys,json,tempfile,zipfile,hashlib,io
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import runtime as r,updater
from app import hardware as h
def release(k):
    _,url,size,digest=r.PACKAGES[k][0]
    return dict(tag_name='v0.2.20-poly.19',draft=False,prerelease=False,assets=[
        dict(name=url.split('/')[-1],browser_download_url=url,size=size,digest='sha256:'+digest)])
for k in h.STOCK:
    info=release(k)
    assert r.release_asset(info,k)==(r.BASELINE,r.PACKAGES[k][0])
    for change in (dict(digest=''),dict(browser_download_url='https://invalid.example/'),dict(name='../a.zip')):
        try:r.release_asset(dict(info,assets=[dict(info['assets'][0],**change)]),k)
        except ValueError:pass
        else:raise AssertionError(change)
with tempfile.TemporaryDirectory() as d:
    root=Path(d)
    info=json.loads(json.dumps(release('cuda')).replace('poly.19','poly.20'))
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as z:
        z.writestr('BUILD.json','{"cuda":"13.0","archs":[75,86]}')
        z.writestr('strata-poly.exe','new')
    data=buf.getvalue()
    info['assets'][0].update(size=len(data),digest='sha256:'+hashlib.sha256(data).hexdigest())
    def fake(dest,url,size,sha):
        if 'libcublas' in url:
            with zipfile.ZipFile(dest,'w') as z:
                for n in r.DLLS:z.writestr(n,'dll')
        else:
            assert hashlib.sha256(data).hexdigest()==sha and size==len(data)
            dest.write_bytes(data)
    with patch.object(updater,'fetch',return_value=json.dumps(info)) as lookup,patch.object(r.weights,'fetch',side_effect=fake),patch.object(r,'probe') as probe:
        folder=r.install(root,'cuda')
        assert folder.name=='cuda-v0.2.20-poly.20' and probe.called
        assert h.official(folder,'cuda').read_bytes()==b'new'
        lookup.side_effect=TimeoutError('offline')
        assert r.install(root,'cuda')==folder
        lookup.reset_mock()
        (root/updater.STATE).mkdir()
        (root/updater.STATE/'skip-checks').touch()
        assert r.install(root,'cuda')==folder and not lookup.called
        shutil.copytree(folder,folder.parent/'cuda-poly19')
        (folder/'strata-poly.exe').write_bytes(b'changed')
        assert r.install(root,'cuda').name=='cuda-poly19'
print('PASS official selection, invalid assets, offline, disabled checks and changed executable')
