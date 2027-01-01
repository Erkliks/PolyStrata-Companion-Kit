from pathlib import Path
import tempfile, sys, json, base64, io, copy
from unittest.mock import patch, Mock
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'local-agent'))
import local_agent as la

def response(delta):
    r=Mock(status_code=200,ok=True)
    r.iter_lines.return_value=[b'data: '+json.dumps(dict(choices=[dict(delta=delta)])).encode(),b'data: [DONE]']
    return r

with tempfile.TemporaryDirectory() as td:
    la.CHATS_DIR=Path(td)
    ws=Path(td)/'work'
    ws.mkdir()
    Image.new('RGB',(2048,1024),'red').save(ws/'red.png')
    Image.new('RGB',(10,10),'blue').save(ws/'blue.jpg')
    Image.new('RGB',(10,10)).save(ws.parent/'outside.png')
    (ws/'bad.png').write_text('invalid')
    for paths in [['../outside.png'],['red.png','bad.png'],[],['red.png']*9,['https://invalid'],['absent']]:
        images=[]
        assert not la.execute_tool('view_image',dict(paths=paths),str(ws),image_results=images)[0] and not images
    handler=object.__new__(la.AgentHandler)
    m=[dict(role='user',content='compare')]
    la.save_chat(dict(id='chat_test',messages=m))
    params=dict(chat_id='chat_test',workspace=str(ws),api_base='local',model='model',
                backend='polystrata',approval_mode='ask_write',allow_outside=False,web_enabled=False,
                auto_compact=True,auto_compact_pct=85,auto_restore_kv=False,max_steps=2,reasoning_mode='xhigh',
                temperature=.3,extra_sys='',live_max_ctx=262144,history=m,llm_history=m)
    calls=[dict(index=i,id='img'+str(i),type='function',function=dict(name='view_image',arguments=json.dumps(dict(paths=[f]))))
           for i,f in enumerate(['red.png','blue.jpg'])]
    run=la.AgentRun('test','chat_test',2)
    sent=[]
    replies=iter([response(dict(tool_calls=calls)),response(dict(content='ok'))])
    def post(url,**kw):
        sent.append(copy.deepcopy(kw['json']))
        return next(replies)
    with patch.object(handler,'_count_exact_tokens',return_value=(250,True,'test')),patch.object(la.requests,'post',post),patch.object(run,'emit',wraps=run.emit) as emit:
        handler._run_agent_background(run,params)
    saved=la.load_chat('chat_test')['messages']
    assert saved[-1]['content']=='ok',str(emit.call_args_list)[-400:]
    assert any(t['function']['name']=='view_image' for t in sent[0]['tools'])
    live=sent[1]['messages']
    assert [x['role'] for x in live[-3:]]==['tool','tool','user']
    assert sum(bool(c.args[0].get('images')) for c in emit.call_args_list if c.args[0]['type']=='tool_result')==2
    (ws/'red.png').unlink()
    parts=live[-1]['content']
    assert parts==handler._build_llm_messages(str(ws),'',saved)[-2]['content']
    assert [x['text'] for x in parts[1::2]]==['red.png','blue.jpg']
    assert Image.open(io.BytesIO(base64.b64decode(parts[2]['image_url']['url'].split(',')[1]))).size==(1536,768)
    print('PASS image validation, workspace, live stream, multi-tool order, resize and saved replay')
