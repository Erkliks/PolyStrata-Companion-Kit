"""Offline matrix regression tests. No real GPU or downloads required."""
from pathlib import Path
from unittest.mock import patch
import io, contextlib, sys, json, tempfile, os
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import companion as c, runtime
from app import hardware as h

def gpu(gb,sm=75,name='GTX 1650'):
    return ('0',name,gb*1024-64,sm)

def expect_failure(fn,*args):
    try:fn(*args)
    except ValueError:return
    raise AssertionError(args)

cases=[
 (1,12,'32 64',32),(1,16,'64 96 128',64),
 (2,12,'64',64),(2,16,'64 96 128 256',128),(2,20,'128 256 512',256),
 (3,8,'32 64',32),(3,12,'64 96 128',64),(3,16,'128 256',256),(3,20,'128 256 512',256),
 (3,24,'256 512 768',256),(3,32,'256 512 768 1m',256),
 (4,8,'32 64 96',32),(4,12,'96 128 256',128),(4,16,'128 256 512',256),(4,24,'256 512 768 1m',256),
 (5,8,'64 96 128',64),(6,12,'128 256',256),(6,16,'128 256 512 768',256),(6,24,'256 512 768 1m',256),
 (8,8,'128 256 512',256),(10,12,'256 512',256),(8,16,'256 512 768 1m',256),(10,24,'256 512 768 1m',512),
 (12,8,'256 512',256),(12,12,'256 512 768',256),(12,16,'256 512 768 1m',512),
 (16,8,'256 512',256),(16,12,'256 512 768',512),(16,16,'256 512 768 1m',512),
 (20,8,'256 512',256),(24,12,'256 512 768 1m',512)]
for gb,ram,menu,default in cases:
    p=c.plan(gpu(gb),ram)
    assert ' '.join(x.removesuffix('k') for x in p.menu)==menu and p.default==str(default)+'k'
for gb,ram,expected in [(4,12,'128k 256k 512k'),(4,16,'128k 256k 512k 768k'),
                        (6,16,'256k 512k 768k 1m'),(8,12,'256k 512k 768k')]:
    assert ' '.join(c.plan(gpu(gb,86,'RTX 3050'),ram).menu)==expected
for card in [gpu(4,61,'GTX 1650'),gpu(8,75,'RTX 3080'),gpu(8,'gfx803','RX 580'),gpu(4,'gfx1034','RX 6500 XT')]:
    expect_failure(c.plan,card,16)
for gb,ram in [(1,8),(2,11),(4,7)]:expect_failure(c.plan,gpu(gb),ram)
p=c.plan(gpu(4),16)
with patch('builtins.input',return_value='') as prompt,contextlib.redirect_stdout(io.StringIO()) as log:
    assert c.select_context(p.menu,None,p.default)=='256k'
    assert log.getvalue().strip()=='[1] 128K\n[2] 256K\n[3] 512K'
    assert '[2]' in prompt.call_args.args[0]
expect_failure(c.select_context,p.menu,'96k',p.default)
count=0
for sm,name in [(61,'GTX 1050 Ti'),(75,'GTX 1660 SUPER'),(75,'RTX 2060'),(86,'RTX 3050 Laptop GPU'),
                (89,'RTX 4090'),(120,'RTX 5090'),('gfx1030','RX 6800'),('gfx1031','RX 6700 XT'),
                ('gfx1032','RX 6600'),('gfx1100','RX 7900 XTX'),('gfx1101','RX 7800 XT'),
                ('gfx1102','RX 7600'),('gfx1200','RX 9060 XT'),('gfx1201','RX 9070 XT')]:
    for gb in (1,2,3,4,5,6,8,10,12,16,20,24,32):
        for ram in (8,11,12,15,16,19,20,23,24,31,32,64):
            if gb<3 and ram<12:continue
            card=gpu(gb,sm,name)
            p=c.plan(card,ram)
            assert p.gb==gb and p.default in p.menu
            assert p.quant==('IQ3_XXS' if gb>=12 or gb>=8 and ram>=12 else 'IQ2_S')
            assert (p.kv=='nvfp4')==(sm in (86,89))
            assert 1<=len(p.menu)<=4
            if gb>=12 or gb>=8 and ram>=12:assert min(c.CONTEXT[n] for n in p.menu)>=262144
            if p.series in ('Pascal','GTX 16'):
                assert h.variant(card) in json.loads((c.ROOT/'profiles/hardware-assets.json').read_bytes())
            else:
                assert h.variant(card) is None and p.kind in h.STOCK
            assert p.kind in runtime.PACKAGES
            for key,config in c.configs(p,card,Path(p.quant+'.gguf')).items():
                a=config['args']
                assert int(a[a.index('--max-context')+1])==c.CONTEXT[key]
                assert a[a.index('--kv-block-stage-above')+1]=='0'
                assert a[a.index('--kv')+1]==p.kv
                assert int(a[a.index('--max-vram-mib')+1])<=card[2]
                assert config['backend']==('hip' if isinstance(sm,str) else 'cuda')
                count+=1
print('PASS context boundaries, quantization, defaults, unsupported cards and',count,'preset combinations')


# Exercise the launcher through config generation without accessing a user's kit.
from contextlib import ExitStack
from unittest.mock import Mock
for card,ram,kind,quant in [
    (gpu(2,61,'GT 1030'),16,'cuda12','IQ2_S'),
    (gpu(4),16,'cuda','IQ2_S'),(gpu(6,86,'RTX 3050'),16,'cuda','IQ2_S'),
    (gpu(8,86,'RTX 3050'),8,'cuda','IQ2_S'),(gpu(8,86,'RTX 3050'),16,'cuda','IQ3_XXS'),
    (gpu(8,'gfx1032','RX 6600'),16,'hip2','IQ3_XXS'),
    (gpu(8,'gfx1102','RX 7600'),32,'hip','IQ3_XXS'),
    (gpu(16,'gfx1201','RX 9070 XT'),32,'hip4','IQ3_XXS')]:
    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        root=Path(td)
        backend='hip' if kind.startswith('hip') else 'cuda'
        profile=c.plan(card,ram)
        folder=runtime.directory(root,kind)
        stack.enter_context(patch.dict(os.environ,COMPANION_BACKEND=kind if backend=='hip' else 'cuda'))
        stack.enter_context(patch.object(sys,'argv',['companion.py','auto','--config-only']))
        stack.enter_context(patch.multiple(c,ROOT=root,CONF=root/'configs',preflight=Mock(),prepare=Mock(),
                          detect=Mock(return_value=card),system_ram=Mock(return_value=ram)))
        model=stack.enter_context(patch.object(c,'pick_model',return_value=root/(quant+'.gguf')))
        stack.enter_context(patch.object(c.weights,'ensure_mmproj',return_value=None))
        stack.enter_context(patch.object(runtime,'amd_card',return_value=card))
        stack.enter_context(patch.object(runtime,'install',return_value=folder))
        stack.enter_context(patch.object(h,'select',return_value=(folder/'strata-poly.exe',True)))
        with contextlib.redirect_stdout(io.StringIO()):
            c.main()
        model.assert_called_once_with(None,quant)
        for key in profile.menu:
            cfg=json.loads((root/'configs'/f'strata-{profile.key}-{key}.json').read_bytes())
            assert cfg['cwd']==str(folder) and cfg['backend']==backend
print('PASS end-to-end simulated launcher profiles')
