"""Fixture writers for this test only: python-docx, openpyxl, python-pptx."""
import sys, tempfile, zipfile, io, base64
from pathlib import Path
from PIL import Image
from docx import Document
from pptx import Presentation
from pptx.util import Inches
from openpyxl import Workbook
from openpyxl.drawing.image import Image as SheetImage
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'local-agent'))
import local_agent as la

with tempfile.TemporaryDirectory() as td:
    ws=Path(td)/'work'
    ws.mkdir()
    pic=str(ws/'pic.png')
    Image.new('RGB',(42,28),'red').save(pic)
    doc=Document()
    doc.add_paragraph('Hello world')
    doc.add_picture(pic)
    doc.add_table(rows=1,cols=1).cell(0,0).text='Table data'
    doc.save(ws/'test.docx')
    book=Workbook()
    book.active['A1']='First sheet'
    second=book.create_sheet('My data')
    second['A3']='Book text'
    second['B3']='=SUM(A1:A2)'
    second.add_image(SheetImage(pic),'C3')
    book.save(ws/'test.xlsx')
    deck=Presentation()
    for i in [1,2]:
        slide=deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text=f'Title {i}'
        if i==2:
            slide.shapes.add_picture(pic,Inches(1),Inches(2))
    order=deck.slides._sldIdLst
    order.insert(0,order[1])
    deck.save(ws/'test.pptx')
    if "--attachments" in sys.argv:
        import json
        for ext in ["png","jpg","webp","gif","bmp","tiff","avif","ico"]:
            try:
                Image.new("RGB",(32,32),"red").save(ws/("format."+ext))
            except (KeyError,OSError,ValueError):
                continue
        Image.new("RGB",(80,80),"blue").save(ws/"test.pdf")
        print(json.dumps({f.name:base64.b64encode(f.read_bytes()).decode() for f in ws.iterdir()}))
        sys.exit(0)
    many=Document()
    for _ in range(10):
        many.add_picture(pic)
    for i in range(85):
        many.add_paragraph('Item '+str(i))
    stream=io.BytesIO()
    many.save(stream)
    def upload(**opts):
        return la._office_parts(io.BytesIO(stream.getvalue()),'sample.docx','.docx',opts,attachment=True)
    data=upload()
    assert data['total']==95 and data['end']==80 and len(data['images'])==10
    for i,pos in enumerate(data['positions']):
        assert data['images'][i]['name'] in data['lines'][pos]
    assert upload(start=1,end=95)['lines'][-1].endswith('Item 84')
    assert not upload(start=1,end=10,mode='text')['images']
    try: upload(start=10,end=96)
    except ValueError: pass
    else: raise AssertionError('Oversized range accepted')
    print("PASS attachment pagination, expanded range, ten embedded images, markers and bounds")
    Path(pic).unlink()

    def call(path,**opts):
        imgs=[]
        ok,out=la.execute_tool('view_document',dict(path=path,**opts),str(ws),image_results=imgs)
        return ok,out,imgs
    for ext,words,ref,opts in [
        ('docx',['Hello world','Table data'],'Paragraph 2',{}),
        ('xlsx',['A3: Book text','B3: =SUM(A1:A2)'],'My data row 3',{'sheet':'My data'}),
        ('pptx',['Title 2','Title 1'],'Slide 1',{})]:
        path='test.'+ext
        ok,out,imgs=call(path,**opts)
        assert ok and len(imgs)==1 and ref in imgs[0]['name'],out
        assert out.index(words[0])<out.index(words[1])
        assert Image.open(io.BytesIO(base64.b64decode(imgs[0]['dataUrl'].split(',')[1]))).size==(42,28)
        assert call(path,mode='text',**opts)[1].find(words[0])>=0 and not call(path,mode='text',**opts)[2]
        handler=object.__new__(la.AgentHandler)
        tool=dict(role='tool',name='view_document',content=out,images=imgs,tool_call_id='t')
        msgs=handler._build_llm_messages(str(ws),'',[tool])
        assert msgs[-1]['content'][2]['image_url']['url']==imgs[0]['dataUrl']
    assert 'First sheet' in call('test.xlsx')[1]
    assert not call('test.xlsx',sheet='My data',end=2)[2]
    assert not call('test.pptx',start=2)[2]
    assert not call('test.docx',end=1)[2]
    assert not call('test.docx',start=0)[0]
    assert not call('test.xlsx',sheet='oops')[0]
    (ws.parent/'outside.docx').write_bytes((ws/'test.docx').read_bytes())
    assert not call('../outside.docx')[0]
    with zipfile.ZipFile(ws/'invalid.docx','w') as f:
        f.writestr('word/document.xml','<!DOCTYPE x><x/>')
    assert not call('invalid.docx')[0]
    print('PASS DOCX table, XLSX formulas and sheet selection, reordered PPTX, pictures, text mode, replay, ranges and invalid files')
