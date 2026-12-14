// Based on the independent V3 review's numbers/check.py. Measure both sides, including actual glyph visibility.
import {chromium} from "playwright";
import assert from "node:assert/strict";
import {writeFile} from "node:fs/promises";
import {join} from "node:path";

const {OUT_DIR:out,V3_URL:url,V3_TOKEN:token,V3_BASE:base,V3_LONG:long}=process.env;
const values=JSON.parse(process.env.V3_VALUES);
const browser=await chromium.launch({channel:"chrome",headless:true});
const page=await browser.newPage({viewport:{width:1280,height:800},locale:"zh-CN"});
page.setDefaultTimeout(7500);
const button=name=>page.getByRole("button",{name,exact:true});
const click=name=>button(name).click();
const save=(name,data)=>writeFile(join(out,name+".json"),JSON.stringify(data,null,2));
const shot=name=>page.screenshot({path:join(out,name+".png")});
const cell=row=>page.locator('[data-row="'+row+'"][data-field="gdp"]');
const data=[],errors=[],confirms=[];
page.on("pageerror",e=>errors.push(e.message));
page.on("request",r=>{if(r.url().endsWith("/confirm"))confirms.push(r.url().slice(url.length))});
async function open(name){
  await page.locator(".home-list button").filter({hasText:name}).click();
  await page.locator(".data-scroll").waitFor();
}
async function preview(value){
  const field=page.getByLabel("草稿值",{exact:true});
  if(!await field.count())await click("编辑草稿");
  await field.fill(value);await field.press("Enter");
  await click("查看变更预览");await button("确认发布为 V2").waitFor();
}
async function measure(old,value,w,mode,group){
  const pair=await page.locator(".delta span,.delta button").evaluateAll(elements=>elements.map(el=>{
    const r=document.createRange();
    r.selectNodeContents(el);
    const t=r.getBoundingClientRect(),s=el.getBoundingClientRect(),style=getComputedStyle(el);
    const lines=new Set(Array.from(r.getClientRects(),b=>b.top)).size;
    const clip=t.top<s.top-1||t.bottom>s.bottom+1||t.right>s.right+1||t.left<s.left-1;
    // The whole string, including sign, dot and final digit, must actually be exposed.
    const visible=[...el.textContent].every((_,i)=>{
      r.setStart(el.firstChild,i);r.setEnd(el.firstChild,i+1);
      const b=r.getBoundingClientRect();
      return b.width>0&&el.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2));
    });
    return {text:el.textContent,width:s.width,height:s.height,textHeight:t.height,textWidth:t.width,
      font:parseFloat(style.fontSize),overflow:style.overflow,lines,clip,visible,scroll:el.scrollWidth>el.clientWidth+1};
  }));
  data.push({group,w,mode,old,value,pair});
  assert.deepEqual(pair.map(m=>m.text),[old,value]);
  for(const m of pair){
    assert.ok(m.lines===1&&!m.clip&&m.visible&&!m.scroll&&m.font>=20,JSON.stringify(data.at(-1)));
  }
  if(value==="220")assert.ok(Math.abs(pair[1].font-(w<=1450?45:54)*1.1)<0.01);
}
async function checkWidths(group,old,value){
  for(const w of [1280,1440,1600,1920]){
    await page.setViewportSize({width:w,height:w===1280?800:1040});
    await page.waitForTimeout(240);
    for(const mode of ["原版","对照","草稿"]){
      await click(mode);
      await measure(old,value,w,mode,group);
      if(mode==="原版"&&(w===1280||w===1600)){
        await page.waitForTimeout(210);
        await shot(group+"-"+value+"-"+w);
      }
    }
  }
}
async function get(path){
  const res=await page.request.get(url+path,{headers:{Authorization:"Bearer "+token}});
  assert.equal(res.status(),200);
  return res.json();
}
try{
  await page.goto(url.replace("/api/v1","/ui/"));
  await page.getByLabel("Owner 凭证",{exact:true}).fill(token);
  await click("进入工作台");
  if(process.env.V3_MATRIX==="1"){
    await open("复审面板");await cell(3).click();
    for(const v of values){
      await preview(v);
      await checkWidths("number","缺失",v);
    }
    console.log("Missing to draft matrix passed");
    await click("工作台");await open("原值核对");
    for(const [i,old] of values.entries()){
      const value=values[(i+1)%values.length];
      await cell(i).click();await preview(value);
      await checkWidths("both",old,value);
    }
    console.log("Numeric originals and drafts passed");
  }else await open("原值核对");
  await page.setViewportSize({width:1280,height:800});
  await cell(5).click();await preview(long+"1");
  const windows=page.locator(".delta .scrollable");
  assert.equal(await windows.count(),2);
  for(const [i,value] of [long,long+"1"].entries()){
    const el=windows.nth(i);
    assert.equal(await el.textContent(),value);
    assert.equal(await el.getAttribute("tabindex"),"0");
    await el.focus();await page.keyboard.press("End");
    await page.waitForFunction(index=>{
      const box=document.querySelectorAll(".delta .scrollable")[index];
      return box.scrollLeft>0&&box.scrollLeft+box.clientWidth>=box.scrollWidth-1;
    },i);
  }
  await shot("long-end");
  await click("核对完整数值");
  const dialog=page.getByRole("dialog",{name:"核对完整数值"});
  assert.deepEqual(await dialog.locator("code").allTextContents(),[long,long+"1"]);
  assert.ok(await dialog.locator("code").evaluateAll(els=>els.every(el=>el.scrollWidth<=el.clientWidth)));
  await shot("full-values");await click("关闭核对");
  console.log("Scrollable full precision values and full comparison passed");
  await click("工作台");await open("整数发布");await cell(3).click();
  await preview("12345");await click("原版");await page.waitForTimeout(240);
  assert.equal(await button("核对完整数值").count(),0);
  await measure("缺失","12345",1280,"原版","integer");await shot("integer-before");
  const ack=page.waitForResponse(r=>r.url().endsWith("/confirm"));
  await click("确认发布为 V2");
  const response=await ack;assert.equal(response.status(),200);
  const receipt=await response.json();
  await page.getByText("已发布 V2",{exact:true}).waitFor();
  assert.equal(receipt.version,2);assert.equal(receipt.state,"published");
  assert.deepEqual(confirms,["/changes/"+receipt.candidate_id+"/confirm"]);
  assert.equal(await cell(3).textContent(),"12345");
  await shot("published");
  const v2=await get("/snapshots/"+receipt.snapshot_id+"/table");
  const v1=await get("/snapshots/"+base+"/table");
  const change=await get("/changes/"+receipt.candidate_id);
  const history=await get("/datasets/"+change.dataset_id+"/versions");
  assert.deepEqual(history.versions.map(v=>v.snapshot_id),[receipt.snapshot_id,base]);
  assert.deepEqual(v1.rows[3].values,["C02","2021",null,"21"]);
  assert.deepEqual(v2.rows[3].values,["C02","2021","12345","21"]);
  assert.deepEqual(v1.rows.slice(0,3),v2.rows.slice(0,3));
  await click("查看原版");await page.getByText("16 个单元格中有 15 个非空").waitFor();
  assert.equal(await cell(3).textContent(),"缺失");await shot("retained");
  await save("publication",{confirms,receipt,history,v1,v2});
  assert.deepEqual(errors,[]);
  console.log("One confirmation, V2 readback and V1 retention passed");
}catch(e){
  console.error(e.message.slice(0,800),e.stack?.split("\n").filter(s=>s.includes("review-values-e2e")));
  await shot("failure");process.exitCode=1;
}finally{
  await save("metrics",{browser:browser.version(),errors,data});
  await browser.close();
}
