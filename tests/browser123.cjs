// Optional integration test. Requires Playwright, Python and Chrome.
const {chromium}=require('playwright'),assert=require('node:assert/strict'),cp=require('node:child_process');
(async()=>{
const proc=cp.spawn('python',['-B',require('node:path').join(__dirname,'v123.py'),'--serve'],{windowsHide:true,stdio:['pipe','pipe','inherit']});
let browser;
try{
const lines=require('node:readline').createInterface({input:proc.stdout});
let port;
for await(const line of lines){if(/^\d+$/.test(line)){port=line;break}}
assert(port);
browser=await chromium.launch({channel:'chrome',headless:true});
const p=await browser.newPage({viewport:{width:1360,height:840}});
const errors=[],requests=[];
p.setDefaultTimeout(4500);
p.on('pageerror',e=>{errors.push(e.message);console.error(e.message)});
p.on('console',m=>{if(m.type()==='error')console.log(m.text().slice(0,120))});
p.on('dialog',d=>d.accept());
p.on('request',r=>requests.push(r.url()));
p.on('response',r=>{if(r.status()>=400)errors.push([r.status(),r.url().slice(0,100)])});
const counted=[];
await p.route('**/api/count_tokens',r=>{
 const last=r.request().postDataJSON().messages.at(-1);
 if(last?.content?.includes?.("[Office 1:"))counted.push(last);
 return r.fulfill({json:{tokens:2000,exact:!last?.images?.length}});
});
await p.route('**/api/backend/status',r=>r.fulfill({json:{}}));
await p.goto('http://127.0.0.1:'+port+'/?stock=1');
await p.waitForSelector('#chat .msg.user');
const count=()=>p.locator('#chat .msg.user').count();
assert.equal(await count(),20);
assert.equal(await p.locator('.step-list .tool-card').count(),0);
await p.waitForFunction(()=>document.querySelectorAll('#chat img[src]').length===1);
assert.equal(requests.filter(x=>x.includes('image=')).length,1);
await p.locator('.step-history summary').last().click();
await p.waitForSelector('.step-list .tool-card');
assert.equal(await p.locator('.step-list .tool-card').count(),1);
await p.evaluate(()=>{window.first=document.querySelector('#chat .msg.user');window.last=document.querySelector('.step-history[open]')});
for(const n of [40,60,64]){
 await p.evaluate(()=>{const c=document.querySelector('#chat');c.scrollTop=0;window.anchor=c.querySelector('.older').nextElementSibling;window.top0=anchor.getBoundingClientRect().top});
 await p.waitForFunction(n=>document.querySelectorAll('#chat .msg.user').length===n,n);
 const delta=await p.evaluate(()=>anchor.getBoundingClientRect().top-top0);
 assert(Math.abs(delta)<3,'scroll delta '+delta);
}
assert(!requests.some(x=>x.includes('archive=')));
await p.locator('#chat > details.tool-card > summary').first().click();
await p.waitForSelector('#chat > details.tool-card .tool-body');
await p.click('#jump-latest');
await p.waitForSelector('#jump-latest',{state:'hidden'});
if(process.argv.includes("--office")){
 const fixtures=JSON.parse(cp.execFileSync("python",["-B",require("node:path").join(__dirname,"v127.py"),"--attachments"]));
 const formats=await p.evaluate(async files=>{
   const results={};
   for(const [name,b64] of Object.entries(files)){
     if(!name.startsWith("format."))continue;
     const img=new Image(), ext=name.split(".")[1];
     img.src="data:image/"+({jpg:"jpeg",ico:"x-icon"}[ext]||ext)+";base64,"+b64;
     try{await img.decode();results[ext]=true;}catch{results[ext]=false;}
   }
   return results;
 },fixtures);
 console.log("Chrome image decoders",formats);
 const picker=p.waitForEvent("filechooser");
 await p.locator('button[title^="Attach DOCX"]').click();
 await (await picker).setFiles(["test.docx","test.xlsx"].map(name=>({name,mimeType:"application/octet-stream",buffer:Buffer.from(fixtures[name],"base64")})));
 await p.waitForFunction(()=>pendingPdfs.length===2 && !pdfLoading);
 await p.waitForFunction(()=>document.querySelector(".office-pictures img")?.naturalWidth===42);
 await p.getByLabel("Worksheet",{exact:true}).selectOption("My data");
 await p.waitForFunction(()=>pendingPdfs[1]?.ready && pendingPdfs[1].images.length===1);
 await p.getByLabel("start row",{exact:true}).fill("3");
 await p.waitForFunction(()=>pendingPdfs[1].ready && pendingPdfs[1].start===3);
 await p.evaluate(files=>{
   const dt=new DataTransfer();
   for(const name of ["test.pptx","test.pdf"])dt.items.add(new File([Uint8Array.from(atob(files[name]),c=>c.charCodeAt(0))],name));
   window.dispatchEvent(new DragEvent("drop",{dataTransfer:dt}));
 },fixtures);
 await p.waitForFunction(()=>pendingPdfs.length===4 && !pdfLoading);
 await p.getByLabel("end slide",{exact:true}).fill("0");
 assert(await p.evaluate(()=>{try{pdfMessage("bad");return false;}catch{return true;}}));
 await p.getByLabel("end slide",{exact:true}).fill("1");
 await p.waitForFunction(()=>pendingPdfs[2].ready && pendingPdfs[2].end===1);
 await p.getByLabel("Document content",{exact:true}).first().selectOption("text");
 await p.waitForFunction(()=>pendingPdfs[0].ready && !pendingPdfs[0].images.length);
 await p.waitForFunction(()=>document.querySelector(".pdf-status").textContent.includes("2,000"));
 assert.equal(await p.locator(".office-pictures img").count(),2);
 const draft=await p.evaluate(()=>pdfMessage("Next"));
 assert(draft.content.includes("Hello world") && draft.content.includes("Book text") && draft.content.includes("Title 2"));
 assert(!draft.content.includes("Title 1") && !draft.content.includes("First sheet"));
 assert.equal(draft.images.length,3);
 console.log("PASS paperclip, drop, preview, sheet and range selection, text mode and counts");
}
await p.fill('#user-input','Next');
await p.evaluate(()=>sendMessage());
await p.getByText('Synthetic response',{exact:true}).first().waitFor();
assert(await p.evaluate(()=>first.isConnected && last.isConnected && last.open));
const dl=p.waitForEvent('download');await p.evaluate(()=>exportSession());
const data=JSON.parse(require('fs').readFileSync(await (await dl).path()));
if(process.argv.includes("--office")){
 const sent=data.messages[260];
 assert.equal(sent.images.length,3);
 const checked=counted.find(m=>m.content===sent.content);
 assert(checked,"Sent message was never counted");
 assert.deepEqual(checked.images,sent.images.map(({name})=>({name})));
 for(const im of sent.images)assert(im.dataUrl && sent.content.includes(im.pdfMarker));
 assert(!sent.content.includes("Title 1"));
 console.log("PASS sent Office and PDF selection, ordered markers and persisted images");
}
assert.equal(data.messages.length,262);assert(data.messages[256].images[0].dataUrl);
await p.reload();await p.waitForSelector('#chat .msg.user');assert.equal(await count(),20);
await p.evaluate(()=>retryLastReply());
assert.equal(await p.evaluate(()=>historyMessages.length),262);
await p.evaluate(()=>startEditUser(256));
await p.fill('#inline-edit-ta','Edited 64');
await p.evaluate(()=>commitEditUser(256));
assert.equal(await p.evaluate(()=>historyMessages.length),258);
await p.evaluate(()=>rewindToUser(256));
assert.equal(await p.inputValue('#user-input'),'Edited 64');
assert(await p.evaluate(()=>pendingImages[0].dataUrl.startsWith('data:image/')));
assert.equal(await p.evaluate(()=>historyMessages.length),256);
await p.evaluate(()=>compactChat());
assert.equal(await p.evaluate(()=>historyMessages.length),2);
assert.equal(await p.evaluate(()=>historyMessages[0].checkpoints[0].count),256);
assert.equal(await p.locator('#chat > details.tool-card .tool-body').count(),0);
await p.locator('#chat > details.tool-card > summary').first().click();
await p.waitForFunction(()=>document.querySelectorAll('#chat > details.tool-card .tool-body').length===256);
await p.evaluate(()=>{
 const card=makeToolResultCard("view_document","Slide 1",true,false,{path:"one.pptx"},null,
   [{name:"one",dataUrl:"data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="}]);
 card.id="preview-test";
 const pdf=makeToolResultCard("view_pdf","book.pdf pages 1–2 of 2",true,false,{path:"book.pdf"});
 if(!pdf.textContent.includes("book.pdf") || !pdf.textContent.includes("of 2")) throw Error("PDF card");
 document.querySelector("#chat").append(card);
 card.scrollIntoView();
 if(card.querySelector("details").open) throw Error("Expanded by default");
 card.querySelector("summary").click();
});
await p.waitForFunction(()=>document.querySelector("#preview-test img").naturalWidth===1);
assert.deepEqual(errors,[]);
console.log("PASS Chrome initial page, lazy tool/image/archive, scroll anchors, jump, send, prior DOM, export, reload, retry, edit, rewind and compact");
}finally{await browser?.close();proc.stdin.end()}
})().catch(e=>{console.error(e);process.exitCode=1})
