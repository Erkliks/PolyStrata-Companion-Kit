// Files are opened by the browser. Only the selected text and page images enter the chat.
let pendingPdfs = [], pdfLoading = 0, checkingPdf = false;
const pdfTray = document.getElementById("pdf-tray");
function clearPdfs() {
  for (const doc of pendingPdfs) doc.task.destroy().catch(()=>{});
  pendingPdfs = [];
  renderPdfs();
}
function imagePages(doc) {
  const {start,end,pages,mode} = doc;
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start || end > pages.length)
    throw Error("Choose a valid PDF page range.");
  const list=[];
  for (let n=start; n<=end; n++) {
    if (mode==="all" || (mode==="auto" && pages[n-1].visual)) list.push(n);
  }
  if (mode==="pick") {
    const unique=new Set();
    for (const item of doc.pick.split(",")) {
      const match=item.trim().match(/^(\d+)(?:\s*-\s*(\d+))?$/);
      if (!match) throw Error("Enter image pages like 3, 5-7.");
      const lo=Number(match[1]),hi=Number(match[2]||lo);
      if (lo<start || hi>end || hi<lo) throw Error("Image pages must be inside the selected range.");
      for(let n=lo;n<=hi;n++) unique.add(n);
    }
    return [...unique].sort((a,b)=>a-b);
  }
  return list;
}
function pdfMessage(text) {
  const blocks=[], images=pendingImages.slice();
  if (text) blocks.push(text);
  pendingPdfs.forEach((doc,i)=>{
    const selected=new Set(imagePages(doc));
    const title="PDF "+(i+1);
    blocks.push("["+title+": "+JSON.stringify(doc.name)+" · pages "+doc.start+"–"+doc.end+" of "+doc.pages.length+"]");
    for(let n=doc.start;n<=doc.end;n++){
      const label="["+title+" · page "+n+"]";
      if (selected.has(n)) images.push({name:doc.name+" · PDF page "+n,pdfMarker:label,docIndex:i,page:n});
      blocks.push(label+"\n"+(doc.pages[n-1].text||"[No selectable text]"));
    }
    blocks.push("[End "+title+"]");
  });
  const result={role:"user",content:blocks.join("\n\n")};
  if(images.length) result.images=images;
  return result;
}
function renderPdfs() {
  pdfTray.replaceChildren();
  for(const doc of pendingPdfs){
    const row=document.createElement("div");
    row.className="pdf-row";
    const title=document.createElement("strong");
    title.textContent=title.title=doc.name;
    row.append(title,"Pages ");
    const note=document.createElement("span");
    note.className="pdf-note";
    function changed(){
      try {
        const list=imagePages(doc);
        const blank=doc.pages.slice(doc.start-1,doc.end).filter(p=>!p.text).length;
        note.textContent=list.length+" page images"+(list.length ? " · "+list.slice(0,10).join(", ")+(list.length>10?"…":""):"")+(blank?" · "+blank+" pages without text":"")+(list.length>12?" · Many images may slow prefill.":"");
      } catch(e){note.textContent=e.message;}
      const status=pdfTray.querySelector(".pdf-status");
      if(status)status.textContent="Counting tokens…";
      if(!checkingPdf)scheduleTokenCount(500);
    }
    for(const key of ["start","end"]){
      const f=document.createElement("input");
      f.type="number";f.min=1;f.max=doc.pages.length;f.value=doc[key];
      f.setAttribute("aria-label",key+" page");
      f.oninput=()=>{doc[key]=f.valueAsNumber;changed();};
      if(key==="end")row.append("–");
      row.append(f);
    }
    row.append("of "+doc.pages.length);
    const select=document.createElement("select"),pick=document.createElement("input");
    for(const [key,value] of [["auto","Auto · text + visuals"],["text","Text only"],["all","Text + every page image"],["pick","Text + picked images"]])
      select.add(new Option(value,key));
    select.value=doc.mode;
    pick.type="text";pick.placeholder="e.g. 3, 5-7";pick.value=doc.pick;
    pick.style.display=doc.mode==="pick"?"":"none";
    select.onchange=()=>{doc.mode=select.value;pick.style.display=doc.mode==="pick"?"":"none";changed();};
    pick.oninput=()=>{doc.pick=pick.value;changed();};
    const remove=document.createElement("button");
    remove.className="xs ghost";remove.textContent="✕";remove.title="Remove PDF";
    remove.onclick=()=>{pendingPdfs=pendingPdfs.filter(p=>p!==doc);doc.task.destroy();renderPdfs();scheduleTokenCount();};
    row.append(select,pick,remove,note);
    pdfTray.append(row);changed();
  }
  const status=document.createElement("span");
  status.className="pdf-status";
  status.textContent=pdfLoading?"Reading PDF…":checkingPdf?"Checking context and preparing pages…":"";
  if(!pdfLoading && !checkingPdf && pendingPdfs.length)status.textContent="Counting tokens…";
  pdfTray.append(status);
}
async function loadPdf(file,chat) {
  const cap=appConfig.limits?.pdf_mib||128;
  if(file.size>cap*1048576)throw Error("PDF exceeds "+cap+" MiB. Adjust Model & KV or split the file.");
  pdfLoading++;
  renderPdfs();
  let pdf,task;
  try {
    const lib=await import("/pdfjs/pdf.min.mjs");
    lib.GlobalWorkerOptions.workerSrc="/pdfjs/pdf.worker.min.mjs";
    const base=location.origin+"/pdfjs/";
    task=lib.getDocument({data:new Uint8Array(await file.arrayBuffer()),isEvalSupported:false,
      cMapUrl:base+"cmaps/",cMapPacked:true,standardFontDataUrl:base+"standard_fonts/",
      wasmUrl:base+"wasm/",iccUrl:base+"iccs/",maxImageSize:48000000});
    pdf=await task.promise;
    if(pdf.numPages>3000)throw Error("Split documents over 3,000 pages.");
    const pages=[];
    const images=new Set(Object.entries(lib.OPS).filter(([k])=>/^paint.*Image|^shadingFill/.test(k)).map(([,v])=>v));
    let chars=0;
    for(let n=1;n<=pdf.numPages;n++){
      if(chat!==currentChatId)throw Error("Chat changed. Attach the PDF again.");
      pdfTray.querySelector(".pdf-status").textContent="Reading PDF · "+n+" / "+pdf.numPages;
      const page=await pdf.getPage(n);
      try {
        const items=(await page.getTextContent()).items;
        const text=items.map(it=>typeof it.str==="string"?it.str+(it.hasEOL?"\n":""):"").join("").trim();
        chars+=text.length;
        if(chars>12000000)throw Error("Too much text. Split this PDF into sections.");
        const ops=(await page.getOperatorList()).fnArray;
        const visual=text.length<40 || ops.some(op=>images.has(op)) || ops.filter(op=>op===lib.OPS.constructPath).length>=4;
        pages.push({text,visual});
      } finally {page.cleanup();}
    }
    if(chat!==currentChatId)throw Error("Chat changed. Attach the PDF again.");
    pendingPdfs.push({pdf,task,name:file.name,pages,start:1,end:pages.length,mode:"auto",pick:""});
    task=null;
  } finally {
    if(task)task.destroy().catch(()=>{});
    pdfLoading--;
    renderPdfs();
  }
}
async function preparePdf(text) {
  const msg=pdfMessage(text);
  const pictures=(msg.images||[]).filter(im=>im.pdfMarker);
  let bytes=0;
  const cap=appConfig.limits?.rendered_mib||224;
  for(const [i,doc] of pendingPdfs.entries()){
    if(!pictures.some(im=>im.docIndex===i) && !doc.pages.slice(doc.start-1,doc.end).some(p=>p.text))
      throw Error("No text on these pages. Choose page images or use OCR.");
  }
  const result=await refreshTokenCount(msg);
  if(!result?.tokens) throw Error("Cannot check PDF context. Check the backend and retry.");
  const max=serverMaxCtx || (llamaMode()?8192:262144);
  if(result.tokens+1024>max)throw Error("About "+result.tokens.toLocaleString()+" tokens for "+max.toLocaleString()+" context. Reduce the page range to leave room for the reply.");
  if(!confirm((result.exact?"":"Estimated ")+result.tokens.toLocaleString()+" / "+max.toLocaleString()+" prompt tokens, including chat and tools. "+pictures.length+" PDF page images. "+(pictures.length?"Vision token costs vary. ":"")+"Send now?"))return null;
  let index=0;
  for(const im of pictures){
    pdfTray.querySelector(".pdf-status").textContent="Rendering image "+(++index)+" / "+pictures.length+" · "+(bytes/1048576).toFixed(1)+" / "+cap+" MiB";
    const page=await pendingPdfs[im.docIndex].pdf.getPage(im.page);
    const canvas=document.createElement("canvas");
    try {
      const size=page.getViewport({scale:1});
      const viewport=page.getViewport({scale:1600/Math.max(size.width,size.height)});
      canvas.width=Math.ceil(viewport.width);canvas.height=Math.ceil(viewport.height);
      await page.render({canvasContext:canvas.getContext("2d"),viewport}).promise;
      im.dataUrl=canvas.toDataURL("image/jpeg",.91);
      bytes+=im.dataUrl.length;
      if(bytes>cap*1048576)throw Error("Rendered images exceed "+cap+" MiB. Adjust Model & KV or select fewer pages.");
      delete im.docIndex;delete im.page;
    }finally{canvas.width=canvas.height=0;page.cleanup();}
  }
  return msg;
}


