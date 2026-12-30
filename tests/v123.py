"""Synthetic multi-page transcript. Run with --serve for the optional browser smoke test."""
import sys, tempfile, json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'local-agent'))
import local_agent as la

with tempfile.TemporaryDirectory() as td:
    la.CHATS_DIR = Path(td)/"chats"
    la.CONFIG_PATH = Path(td)/"config.json"
    la.CONFIG.update(workspace=td, api_base="http://127.0.0.1:1/v1")
    cid="chat_long123"
    img="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
    messages=[]
    for i in range(65):
        m=dict(role="user",content=f"Prompt {i}")
        if i==0:
            m.update(compacted=True,checkpoints=[dict(messages=[dict(role="user", content="archived text")],tokens=10)])
        if i in (46,64):
            m["images"]=[dict(name="test.png",dataUrl=img)]
        messages.extend([m,dict(role="assistant",content="",think="private steps",tool_calls=[
            dict(id=str(i),function=dict(name="read_file",arguments='{"path":"file.txt"}'))]),
            dict(role="tool",tool_call_id=str(i),name="read_file",content="tool payload"+"x"*16000),
            dict(role="assistant",content=f"Answer {i}",think="reasoning",replySuffix="\n[[NEXT: More]]")])
    la.save_chat(dict(id=cid,messages=messages))
    assert la.list_chats()[0]["message_count"]==260
    with patch.object(la,"load_chat_unlocked",side_effect=AssertionError):
        assert len(la.list_chats())==1
    view=la.chat_view(cid,{})
    assert la.chat_view(cid,dict(after=257))["messages"]==view["messages"][-3:]
    assert view["page"]["start"]==180 and len(view["messages"])==80
    text=json.dumps(view)
    assert all(v not in text for v in ("tool payload","private steps","archived text","base64"))
    for before,start in [(180,100),(100,20),(20,0)]:
        assert la.chat_view(cid,dict(before=before))["page"]["start"]==start
    assert la.chat_view(cid,dict(at=0,archive=0))["messages"][0]["content"]=="archived text"
    assert la.chat_view(cid,dict(at=256,image=0))["dataUrl"]==img
    assert la.chat_view(cid,dict(at=257,end=259))["messages"]==messages[257:259]
    ref=dict(id=cid,rev=view["page"]["rev"])
    for path in ("/api/agent/run","/api/count_tokens","/api/compact",f"/api/chats/{cid}/kv/save"):
        result=la._expand_history(dict(history_ref=ref,suggest_reply=True),path)
        assert len(result["messages"])==260
        if path=="/api/count_tokens":
            assert "checkpoints" not in result["messages"][0] and "dataUrl" not in result["messages"][256]["images"][0]
        else:
            assert result["messages"]==messages
        if path=="/api/agent/run":
            assert result["llm_messages"][-1]["content"].endswith("[[NEXT: More]]")
    print("PASS 65 turns, sidebar reuse, pages, steps, images, archive, count, KV and model inputs",
          len(json.dumps(messages)), "bytes to", len(text), "bytes",flush=True)
    if "--serve" in sys.argv:
        class Handler(la.AgentHandler):
            def _detect_live_max_ctx(self,*args): return 262144
            def _run_compaction(self,api,model,workspace,extra,history,**kwargs):
                assert len(history)==256 and history[0]==messages[0]
                summary=dict(role="user",content="Short summary",compacted=True,
                             checkpoints=[dict(messages=history,tokens=5000)])
                return dict(ok=True,messages=[summary,dict(role="assistant",content="Ready")],
                            tokens_before=5000,tokens_after=20,elapsed_s=1)
            def _run_agent_background(self,run,p):
                assert len(p["history"]) in (261,257) and p["history"][0]==messages[0]
                la._persist_chat_messages(cid,p["history"]+[dict(role="assistant",content="Synthetic response")])
                run.emit({"type":"run_done","chat_id":cid,"run_id":run.run_id})
                run.finish()
        with la.ThreadedHTTPServer((la.HOST,0),Handler) as server:
            la.PORT=server.server_port
            print(la.PORT,flush=True)
            import threading
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            sys.stdin.readline()
            server.shutdown()
            thread.join()
        sys.exit(0)
    la.save_chat(dict(id=cid,messages=messages[:10]))
    assert la.list_chats()[0]["message_count"]==10
    try: la._expand_history(dict(history_ref=ref),"/api/agent/run")
    except ValueError: pass
    else: raise AssertionError("Stale history accepted")
    la.delete_chat(cid)
    assert not list(la.CHATS_DIR.iterdir())
