"""Exercise path-based PDF inspection without any browser attachment."""
import sys, tempfile, io, base64
from pathlib import Path
from unittest.mock import patch
from PIL import Image, JpegImagePlugin
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'local-agent'))
import local_agent as la

def fixture():
    # Minimal standalone PDF with text and a vector graphic.
    stream=b'BT /F1 14 Tf 10 100 Td (Test document) Tj ET'
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',
             b'<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>']
    for i in [5,6]:
        objects.append(b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 300] /Resources << /Font << /F1 7 0 R >> >> /Contents %d 0 R >>'%i)
    for data in [stream,b'10 10 80 80 re f']:
        objects.append(b'<< /Length %d >>\nstream\n'%len(data)+data+b'\nendstream')
    objects.append(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>')
    data=b'%PDF-1.4\n'
    offsets=[]
    for i,obj in enumerate(objects,1):
        offsets.append(len(data))
        data+=b'%d 0 obj\n'%i+obj+b'\nendobj\n'
    size=len(data)
    data+=b'xref\n0 8\n0000000000 65535 f \n'
    for pos in offsets:
        data+=b'%010d 00000 n \n'%pos
    return data+b'trailer\n<< /Size 8 /Root 1 0 R >>\nstartxref\n%d\n'%size+b'%%EOF\n'

with tempfile.TemporaryDirectory() as td:
    ws=Path(td)/'files'
    ws.mkdir()
    (ws/'book.pdf').write_bytes(fixture())
    (ws.parent/'outside.pdf').write_bytes(fixture())
    (ws/'bad.pdf').write_bytes(b'broken')
    Image.new('RGB',(800,900),'blue').save(ws/'scan.pdf',save_all=True,append_images=[Image.new('RGB',(40,40))]*8)
    def call(path='book.pdf',**args):
        images=[]
        ok,out=la.execute_tool('view_pdf',dict(path=path,**args),str(ws),image_results=images)
        return ok,out,images
    assert 'book.pdf' in la.execute_tool('list_dir',dict(path='.'),str(ws))[1]
    ok,out,images=call()
    assert ok and 'Test document' in out and len(images)==1 and 'page 2' in images[0]['name'],out
    assert call(mode='text')[2]==[] and len(call(mode='all')[2])==2
    assert len(call('scan.pdf')[2])==4
    ok,out,images=call('scan.pdf',start_page=8)
    assert ok and len(images)==2 and 'pages 8–9 of 9' in out
    assert Image.open(io.BytesIO(base64.b64decode(images[0]['dataUrl'].split(',')[1]))).format=='JPEG'
    handler=object.__new__(la.AgentHandler)
    m=dict(role='tool',name='view_pdf',tool_call_id='t',images=images,content=out)
    assert handler._build_llm_messages(str(ws),'',[m])[-1]['content'][2]['image_url']['url']==images[0]['dataUrl']
    for path in ['../outside.pdf','bad.pdf','https://invalid','missing.pdf']:
        assert not call(path)[0]
    assert not call(start_page=0)[0] and not call('scan.pdf',end_page=9)[0]
    with patch.object(la,'limits',return_value=dict(pdf_mib=0,rendered_mib=1)):
        assert not call()[0]
    print('PASS PDF discovery, text, vector, scans, model payload, ranges, workspace and limits')
