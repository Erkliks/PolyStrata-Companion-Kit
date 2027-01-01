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
await p.route('**/api/count_tokens',r=>r.fulfill({json:{tokens:2000,exact:true}}));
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
await p.fill('#user-input','Next');
await p.evaluate(()=>sendMessage());
await p.getByText('Synthetic response',{exact:true}).first().waitFor();
assert(await p.evaluate(()=>first.isConnected && last.isConnected && last.open));
const dl=p.waitForEvent('download');await p.evaluate(()=>exportSession());
const data=JSON.parse(require('fs').readFileSync(await (await dl).path()));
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
