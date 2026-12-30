"""Offline release tests. No real chat, device or GitHub credentials needed."""
import json, tempfile, sys, hashlib
from pathlib import Path
from unittest.mock import patch, Mock
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root),str(root/'local-agent')]
import companion as c, runtime, updater, local_agent as la
from app import hardware as h
def sha(data): return hashlib.sha256(data).hexdigest()

with tempfile.TemporaryDirectory() as td:
    base=Path(td)
    folder=base/'runtime/cuda-poly16'
    folder.mkdir(parents=True)
    (base/'profiles').mkdir()
    variants=json.loads((root/'profiles/hardware-assets.json').read_bytes())
    for name in variants:
        variants[name]=dict(bytes=3,sha256=sha(b'new'))
    (base/'profiles/hardware-assets.json').write_text(json.dumps(variants))
    def card(label,sm):return ('0',label,4096,sm)
    gtx=card("GeForce GTX 1650",75)
    assert h.variant(gtx)=="strata-poly-dp4a.exe"
    assert h.variant(card("GTX 1080",61))=="strata-poly-experimental-sm61.exe"
    for label,sm,kind in [("RTX 2080 Ti",75,"cuda"),("RTX 3050",86,"cuda"),("RTX 4090",89,"cuda"),
                          ("RTX 5060 Ti",120,"cuda"),("RX 6600","gfx1032","hip2"),
                          ("RX 7600","gfx1102","hip"),("RX 9070","gfx1201","hip4")]:
        gpu=card(label,sm)
        assert not h.variant(gpu)
        with patch.object(h,"official",return_value=folder/"strata-poly.exe") as stock:
            assert h.select(base,folder,kind,gpu,ask=True)==(folder/"strata-poly.exe",False)
            stock.assert_called_once_with(folder,kind)
    for label,sm in [('GTX 1080',75),('RTX 3050',75),('RX 470','gfx803'),('Tesla T4',75)]:
        assert not h.variant(card(label,sm))
    orig=folder/'strata-poly.exe'
    orig.write_bytes(b'old')
    c.CONF=base
    def select(**kw):return h.select(base,folder,'cuda',gtx,**kw)
    with patch.dict(h.STOCK,cuda=sha(b'old')), patch.object(runtime,'probe') as probe, \
         patch.object(updater,'fetch',side_effect=TimeoutError), patch.object(h.weights,'fetch') as dl, \
         patch('builtins.input',return_value='n') as answer:
        assert select()==select()==(orig,False)
        assert answer.call_count==1 and not dl.called
        assert (base/h.HELPER).read_bytes()==h.BAT
        data=c.configs(c.plan(gtx,16),gtx,base/'IQ2_S.gguf')
        c.write_presets(data,'gtx1650',orig)
        for key in ('128k','256k','512k'):
            cfg=json.loads((base/f'strata-gtx1650-{key}.json').read_bytes())
            assert cfg['exe']==str(orig) and '--prompt-int8' not in cfg['args']
            assert cfg['args'][cfg['args'].index('--kv-block-stage-above')+1]=='0'
        answer.return_value='y'
        dl.side_effect=lambda p,*args:p.write_bytes(b'bad')
        assert select(ask=True)==(orig,False) and (base/h.HELPER).exists()
        dl.side_effect=lambda p,*args:p.write_bytes(b'new')
        probe.side_effect=RuntimeError('GPU init error')
        assert select(ask=True)==(orig,False)
        probe.side_effect=None
        exe,custom=select(ask=True)
        assert custom and exe.read_bytes()==b'new' and not (base/h.HELPER).exists()
        dl.reset_mock()
        assert select()==(exe,True) and not dl.called
        n='strata-poly-dp4a-r2.exe'
        api=json.dumps(dict(assets=[dict(name=n,size=3,browser_download_url=h.SOURCE+n,digest='sha256:'+sha(b'rev'))]))
        dl.side_effect=lambda p,*args:p.write_bytes(b'rev')
        with patch.object(updater,'fetch',return_value=api):
            assert select()==(exe,True) and exe.read_bytes()==b'rev'
        assert select()==(exe,True)
        assert select(stock=True)==(orig,False) and orig.read_bytes()==b'old'
    # Upgrading runtimes preserves a previous explicit decline without a second prompt.
    current=runtime.directory(base,'cuda')
    current.mkdir()
    with patch.object(h,'official',return_value=orig),patch('builtins.input',side_effect=AssertionError):
        assert h.select(base,current,'cuda',gtx)==(orig,False)
    print('PASS hardware selection, decline, helper, corruption, rollback, offline reuse and revisions')

    la.CHATS_DIR=base
    handler=object.__new__(la.AgentHandler)
    m=[dict(role='user',content='test'),dict(role='assistant',think='private reasoning',content='first')]
    with patch.object(handler,'_count_exact_tokens',return_value=(250,True,'test')),patch.object(la.requests,'post') as post:
        post.return_value.__enter__.return_value.json.return_value={'choices':[{'message':{'content':'summary'}}]}
        response=post.return_value.__enter__.return_value
        response.headers={"Content-Type":"text/event-stream"}
        events=[]
        response.iter_lines.return_value=['data: {"prompt_progress":{"processed":50,"total":100}}',
            'data: {"choices":[{"delta":{"content":"summary"}}]}','data: [DONE]']
        result=handler._run_compaction('local','model','workspace','',m,progress=events.append)
        assert [e['phase'] for e in events]==['counting','reading','reading','writing','writing','checking']
        assert events[2]['done']==50 and events[3]['chars']==7 and result['summary']=='summary'
        response.iter_lines.return_value=response.iter_lines.return_value[:-1]
        try: handler._run_compaction('local','model','workspace','',m,progress=events.append)
        except RuntimeError as err: assert 'ended early' in str(err)
        else: raise AssertionError('Incomplete summary accepted')
        response.iter_lines.return_value.append("data: [DONE]")
        print('PASS streamed progress and early disconnect')
        def compact(msgs): return handler._run_compaction('local','model','workspace','',msgs)['messages']
        a=compact(m)
        b=compact(a+[dict(role='user',content='again')])
        assert len(b[0]['checkpoints'])==2 and b[0]['checkpoints'][0]['messages']==m
        prompt=handler._build_llm_messages('workspace','',b)
        assert 'private reasoning' not in json.dumps(prompt)
        la.save_chat(dict(id='chat_test',messages=b))
        assert la.load_chat('chat_test')['messages']==b
        with patch.dict(la.CONFIG,backend='polystrata'):
            assert handler._build_llm_messages('workspace','',m)[-1]['reasoning_content']==m[1]['think']
        params=dict(chat_id='chat_test',workspace='workspace',api_base='local',model='model',
                    backend='polystrata',approval_mode='ask_write',allow_outside=False,web_enabled=False,
                    auto_compact=True,auto_compact_pct=85,auto_restore_kv=False,max_steps=1,reasoning_mode='xhigh',
                    temperature=.3,extra_sys='',live_max_ctx=262144,history=m+[dict(role='user',content='pending')])
        params['llm_history']=params['history']
        failed=Mock(status_code=400,text='request exceeds the context window',ok=False)
        success=Mock(status_code=200,ok=True)
        success.iter_lines.return_value=[b'data: {"choices":[{"delta":{"content":"ok"}}]}',b'data: [DONE]']
        post.side_effect=[failed,post.return_value,success]
        run=la.AgentRun('test','chat_test',1)
        handler._run_agent_background(run,params)
        messages=la.load_chat('chat_test')['messages']
        assert messages[0]['checkpoints'][0]['messages']==m and messages[-2]['content']=='pending' and messages[-1]['content']=='ok'
        print('PASS multi-checkpoint save/load, prompt isolation, reasoning and overflow retry')
