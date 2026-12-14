import assert from "node:assert/strict";
import {writeFile,rename} from "node:fs/promises";
import {join} from "node:path";
import {randomUUID} from "node:crypto";
import {chromium} from "playwright";
const [out,...cases]=process.argv.slice(2);
const {V3_URL:url,V3_TOKEN:token}=process.env;
const browser=await chromium.launch({channel:"chrome",headless:true,args:["--disable-lcd-text"]});
const save=(name,data)=>writeFile(join(out,name+".json"),JSON.stringify(data,null,2));
const traces=[],errors=[],sizes=[];
const ui=url.replace("/api/v1","/ui/");
let page,ctx;
const by=name=>page.getByRole("button",{name,exact:true}), click=name=>by(name).click();
const wait=ms=>page.waitForTimeout(ms), shot=async name=>{
  await wait(260);await page.screenshot({path:join(out,name+".png")});
};
const api=async(path,body)=>{
  const res=await page.request.fetch(url+path,{method:body?"POST":"GET",data:body,
    headers:{Authorization:"Bearer "+token,"Idempotency-Key":randomUUID()}});
  const data=await res.json();assert.equal(res.status(),200,JSON.stringify(data));return data;
};
const cell=(row=3,f="gdp")=>page.locator('[data-row="'+row+'"][data-field="'+f+'"]');
const slider=()=>page.getByRole("slider");
const confirm=()=>page.getByRole("button",{name:/确认发布为 V/});
const start=async(video=false,dpr=1.2)=>{
  const size={width:1600,height:1040};
  ctx=await browser.newContext({viewport:size,deviceScaleFactor:dpr,locale:"zh-CN",...(video?{recordVideo:{dir:out,size}}:{})});
  page=await ctx.newPage();page.setDefaultTimeout(8500);
  page.on("request",r=>{
    if(r.url().startsWith(url))traces.push({method:r.method(),path:r.url().slice(url.length)});
  });
  page.on("pageerror",e=>errors.push(e.message));
};
const stop=async()=>{
  if(!ctx)return;
  const v=page.video();
  await ctx.close();ctx=null;
  if(v)await rename(await v.path(),join(out,"workflow.webm"));
};
async function login(name){
  await page.goto(ui);
  await page.getByLabel("Owner 凭证",{exact:true}).fill(token);
  await click("进入工作台");
  await page.locator(".home-list button").filter({hasText:name}).click();
  await page.locator(".data-scroll").waitFor();
}
async function edit(v){
  const input=page.getByLabel("草稿值",{exact:true});
  if(!await input.count())await click("编辑草稿");
  await input.fill(v);
  await input.press("Enter");
}
async function preview(){
  const result=page.waitForResponse(r=>r.url().endsWith("/preview")&&r.request().method()==="POST");
  await click("查看变更预览");
  const response=await result;
  assert.equal(response.status(),200);
  await confirm().waitFor();
  return response.json();
}
async function measure(name,width,height){
  await page.setViewportSize({width,height});await wait(240);
  const v=await page.evaluate(()=>{
    const rect=s=>document.querySelector(s).getBoundingClientRect().toJSON();
    const main=document.querySelector("main");
    return {css:[innerWidth,innerHeight],deviceScaleFactor:devicePixelRatio,overflow:Math.max(document.body.scrollWidth-innerWidth,main.scrollWidth-main.clientWidth),
      table:rect(".sheet"),review:rect(".review"),action:rect(".review-actions .primary")};
  });
  sizes.push({name,...v});assert.equal(v.overflow,0);assert.ok(v.action.bottom<=height);
  await shot(name);
}
async function drag(pcts){
  const handle=slider();
  const box=await handle.boundingBox(),viewport=await page.locator(".compare").boundingBox();
  const y=box.y+box.height/2;
  await page.mouse.move(box.x+16,y);await page.mouse.down();
  for(const p of pcts)await page.mouse.move(viewport.x+viewport.width*p/100,y,{steps:9});
  await page.mouse.up();
}
async function controls(){
  await wait(300);
  const requests=traces.length;
  const get=async()=>parseFloat(await slider().getAttribute("aria-valuenow"));
  await drag([86,25,74]);
  assert.ok(Math.abs(await get()-74)<.6);
  const box=await slider().boundingBox(),y=box.y+155;
  await page.mouse.move(box.x+16,y);await page.mouse.down();
  await page.mouse.move(box.x-115,y,{steps:6});
  await page.keyboard.press("Escape");await page.mouse.up();
  assert.equal(await get(),74);
  for(const type of ["pointercancel","lostpointercapture"]){
    await page.mouse.move(box.x+16,y);await page.mouse.down();
    await page.mouse.move(box.x-100,y,{steps:3});
    if(type==="pointercancel")await slider().dispatchEvent(type,{pointerId:1});
    else await slider().evaluate(el=>el.releasePointerCapture(1));
    await page.mouse.move(box.x-105,y);await page.mouse.up();assert.equal(await get(),74);
  }
  for(const [key,v] of [["Home",0],["ArrowRight",2],["Shift+ArrowRight",12],["End",100],["ArrowLeft",98]]){
    await slider().press(key);assert.equal(await get(),v);
  }
  await page.emulateMedia({reducedMotion:"reduce"});
  await click("对照");
  assert.equal(await slider().evaluate(el=>getComputedStyle(el).transitionDuration),"0s");
  await page.emulateMedia({reducedMotion:"no-preference"});
  await click("草稿");await shot("draft");await wait(1150);
  await click("原版");await wait(260);await click("对照");await wait(260);
  assert.equal(traces.length-requests,0);
}
async function flow(){
  await start(true);
  await login("城市年度面板");
  await page.getByText("16 个单元格中有 15 个非空").waitFor();
  await wait(1000);await page.locator(".locate").click();await wait(650);
  await page.getByLabel("草稿值",{exact:true}).pressSequentially("220",{delay:180});
  await page.keyboard.press("Enter");await wait(950);
  await shot("original");
  await click("对照");await wait(720);await drag([75,20,64,50]);await wait(750);
  await click("原版");await wait(300);
  const first=await preview();
  await page.getByText("原版 15/16 · 草稿 16/16").waitFor();
  await wait(1500);await edit("219");assert.equal(await confirm().count(),0);
  await page.getByText("内容已改",{exact:false}).waitFor();
  await wait(1200);await edit("220");await wait(700);const second=await preview();assert.notEqual(first.candidate_id,second.candidate_id);
  assert.equal(second.diff.cells.length,1);
  await slider().hover();await shot("compare");await wait(1500);await controls();
  assert.equal(await cell(3,"population").textContent(),"21");
  await wait(250);
  const post=page.waitForResponse(r=>r.url().endsWith("/confirm"));
  await wait(1000);await confirm().dblclick();
  const ack=await post;
  const receipt=await ack.json();
  await page.getByText("已发布 V2",{exact:true}).waitFor();
  await page.getByText("16 个单元格中有 16 个非空").waitFor();
  await shot("published");await wait(1250);
  assert.equal(receipt.candidate_id,second.candidate_id);
  const published=await api("/snapshots/"+receipt.snapshot_id+"/table");
  assert.deepEqual(published.rows[3].values,["C02","2021","220","21"]);
  await click("查看原版");
  await page.getByText("16 个单元格中有 15 个非空").waitFor();
  assert.equal(await cell().textContent(),"缺失");
  await shot("history");await wait(1000);
  const c=await api("/changes/"+second.candidate_id);
  const versions=await api("/datasets/"+c.dataset_id+"/versions");
  assert.equal(versions.versions.length,2);
  assert.equal(traces.filter(t=>t.path.endsWith("/confirm")).length,1);
  await save("publication",{first:first.candidate_id,revised:second.candidate_id,preview:second.diff,
    body:ack.request().postDataJSON(),receipt,versions,originalNonempty:15,afterNonempty:16,controlsRequests:0,confirmRequests:1});
  await stop();
}
async function faults(){
  const firstRequest=traces.length;
  await start(false,1.25);
  await login("并发验证");await cell().click();await edit("219");
  let release,seen;
  const paused=new Promise(r=>release=r),reached=new Promise(r=>seen=r);
  await page.route("**/changes/*/preview",async route=>{
    const response=await route.fetch();seen();await paused;await route.fulfill({response});
  },{times:1});
  await click("查看变更预览");await reached;
  await edit("221");const later=await preview();release();await wait(360);
  assert.equal(await page.locator(".delta button").textContent(),"221");
  const id=later.candidate_id;
  const candidate=await api("/changes/"+id);
  assert.equal(candidate.patch[0].value,"221");
  await measure("scale-125",1280,800);
  await page.reload();await page.getByLabel("Owner 凭证").fill(token);
  await click("设置与备份");await click("变更发布");await click("查找待审候选");
  await page.locator('[data-candidate-id="'+id+'"]').click();
  await click("在表格中核对");await confirm().waitFor();
  assert.equal(await page.locator(".delta button").textContent(),"221");
  const other=await api("/changes",{kind:"patch",dataset_id:candidate.dataset_id,base_snapshot_id:candidate.base_snapshot_id,
    reason:"并发更正",patch_or_file_token:[{key:{city_id:"C01",year:"2020"},column:"population",value:13}]});
  const p="/changes/"+other.candidate_id;
  const validated=await api(p+"/preview",{});
  const rival=await api(p+"/confirm",{expected_base:candidate.base_snapshot_id,expected_hash:validated.bound_hash,reason:"独立发布"});
  await confirm().click();await by("核对新基线").waitFor();await shot("conflict");
  await click("核对新基线");await page.getByText("已切换基线",{exact:false}).waitFor();
  const redone=await preview();
  let ack;
  await page.route("**/changes/*/confirm",async route=>{
    ack=await (await route.fetch()).json();await route.abort("connectionreset");
  },{times:1});
  await confirm().click();await page.getByText("已发布 V3",{exact:true}).waitFor();
  assert.equal(ack.candidate_id,redone.candidate_id);
  assert.equal(ack.version,3);
  const versions=await api("/datasets/"+candidate.dataset_id+"/versions");
  assert.equal(versions.versions.length,3);
  assert.deepEqual(traces.slice(firstRequest).filter(t=>t.path.endsWith("/confirm")).map(t=>t.path),["/changes/"+redone.candidate_id+"/confirm"]);
  assert.equal(await cell().textContent(),"221");assert.equal(await cell(0,"population").textContent(),"13");
  await page.locator(".asset-title button").click();await click("恢复 V1 为候选");
  await page.getByText("待确认差异",{exact:true}).waitFor();
  await page.getByText("无法按单格对齐",{exact:false}).waitFor();
  assert.equal((await api("/datasets/"+candidate.dataset_id+"/versions")).head_snapshot_id,ack.snapshot_id);
  await shot("restore-diff");
  await page.getByLabel("主键 JSON").fill('{"city_id":"C02","year":2021}');
  assert.equal(await by("Owner 确认并发布").count(),0);
  await save("faults",{lateResponseIgnored:true,reopened:id,conflicting:rival,recovered:ack,readBack:true,restoredAsCandidateOnly:true});
  await stop();
}
async function wideCase(){
  await start(false,1.5);
  await login("城市面板 · 宽表验证");
  const grid=page.locator(".data-scroll");
  const checks=[];
  // At fractional DPI, glyphs from the previous row used to peek above the
  // sticky header. Hiding the body must not change even one pixel of this strip.
  await page.setViewportSize({width:1707,height:932});
  await grid.evaluate(el=>{el.scrollTop=24*el.querySelector(".line").offsetHeight+13});
  await cell(24,"城市").waitFor({state:"attached"});
  await page.mouse.move(0,0);
  const box=await grid.boundingBox();
  const clip={x:Math.ceil(box.x)+3,y:Math.floor(box.y)-4,width:Math.floor(box.width)-23,height:11};
  const edge=await page.screenshot({clip});
  const masked=await page.screenshot({clip,style:".data-scroll .rows{visibility:hidden!important}"});
  assert.ok(edge.equals(masked),"Data visible above the sticky header");
  await page.setViewportSize({width:1280,height:800});
  await click("冻结主键");
  await grid.evaluate(el=>{el.scrollTop=el.scrollHeight;el.scrollLeft=el.scrollWidth});
  await cell(7449,"城市").getByText("示例城市").waitFor({state:"attached"});
  const checkPins=async()=>{
    await cell(7449,"城市").waitFor({state:"attached"});
    const pinned=await grid.evaluate(el=>{
      const row=el.querySelector('[data-row="7449"]').closest(".line");
      const rect=node=>node.getBoundingClientRect();
      const headers=[...el.querySelectorAll(".columns [data-pin]")];
      let left=rect(el).left;
      return [...row.querySelectorAll("[data-pin]")].map((node,i)=>{
        const r=rect(node),h=rect(headers[i]);
        const visible=node.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
        const aligned=Math.abs(r.x-left)<1&&Math.abs(h.x-r.x)<1;
        left=r.right;
        return [node.textContent,aligned,visible];
      });
    });
    assert.deepEqual(pinned,["7450","2024","示例城市","640497"].map(v=>[v,true,true]));
  };
  await checkPins();
  const settled=async expanded=>{
    await page.locator(expanded?".sheet.expanded":".sheet:not(.expanded)").waitFor();
    await page.waitForFunction(()=>!document.startViewTransition||!document.documentElement.matches(":active-view-transition"));
  };
  await click("全屏展开");
  await settled(true);
  assert.deepEqual(await page.locator(".sheet").boundingBox(),{x:0,y:0,width:1280,height:800});
  await checkPins();
  await cell(7449,"城市").hover();
  assert.equal(await page.locator(".columns [data-inspected]").textContent(),"城市");
  assert.equal(await page.locator(".cell-readout").textContent(),"城市　示例城市");
  await page.keyboard.press("Escape");
  await settled(false);
  await checkPins();
  await page.emulateMedia({reducedMotion:"reduce"});
  await click("全屏展开");
  assert.equal(await page.locator(".sheet.expanded").count(),1);
  assert.ok(await page.evaluate(()=>!document.getAnimations().some(a=>a.effect.pseudoElement?.includes("asset-preview"))));
  await click("退出全屏");
  await settled(false);
  await page.emulateMedia({reducedMotion:"no-preference"});
  await click("冻结主键");
  assert.equal(await grid.locator("[data-pin]").count(),0);
  assert.equal(await grid.locator(".columns>span").nth(2).textContent(),"省份");
  for(const [w,h] of [[1280,800],[1707,898],[2008,1056],[2560,1347]]){
    await page.setViewportSize({width:w,height:h});
    await wait(200);
    const extent=await grid.evaluate(el=>el.scrollWidth-el.clientWidth);
    if(w===1280)assert.ok(extent>0);
    for(const x of new Set([0,Math.min(100,extent),extent])){
      await grid.evaluate((el,x)=>{el.scrollLeft=x;el.scrollTop=el.scrollHeight},x);
      await cell(7449,"城市").waitFor({state:"attached"});
      await wait(100);
      const layout=await grid.evaluate(el=>{
        const rect=node=>node.getBoundingClientRect();
        const row=el.querySelector('[data-row="7449"]').closest(".line");
        const header=[...el.querySelector(".columns").children].map(rect);
        const cells=[...row.children].map(rect);
        const main=el.closest("main");
        const sheet=rect(el.closest(".sheet")),review=rect(main.querySelector(".review"));
        const visible=el.clientHeight-el.querySelector(".columns").offsetHeight;
        return {
          overlap:[header,cells].some(list=>list.some((b,i)=>i&&list[i-1].right>b.left+0.5)),
          aligned:cells.every((b,i)=>Math.abs(b.left-header[i].left)<0.5&&Math.abs(b.width-header[i].width)<0.5),
          first:header[0].left-rect(el).left,offset:el.scrollLeft,
          fillsWidth:Math.abs(rect(main).right-review.right-(sheet.left-rect(main).left))<15,
          visible,rows:el.querySelectorAll(".line").length,rowHeight:rect(row).height,
          font:getComputedStyle(row).fontSize,overflow:main.scrollWidth-main.clientWidth
        };
      });
      checks.push({w,h,...layout});
      assert.ok(!layout.overlap&&layout.aligned&&layout.fillsWidth&&layout.overflow===0,JSON.stringify(layout));
      assert.ok(Math.abs(layout.first+layout.offset)<1);
      assert.ok(layout.rows>=Math.ceil(layout.visible/layout.rowHeight));
      if(x===Math.min(100,extent))await shot("wide-"+w);
    }
    await grid.evaluate(el=>{el.scrollTop=0;el.scrollLeft=0});
    await cell(0,"城市").waitFor({state:"attached"});
  }
  await save("wide",checks);
  await stop();
}
async function performanceCase(){
  await start(false,1);
  await login("万行性能夹具");
  const grid=page.locator(".data-scroll");
  await grid.evaluate(el=>el.scrollTop=el.scrollHeight);
  await cell(9999).getByText("9999").waitFor();
  const visible=await grid.evaluate(el=>Math.ceil(el.clientHeight/el.querySelector(".line").offsetHeight));
  assert.ok(await page.locator(".line").count()<=visible+6);
  await grid.evaluate(el=>el.scrollTop=0);
  await cell(0).click();await edit("700");await click("对照");await wait(300);
  for(const [w,h] of [[1280,800],[1440,900],[1920,1080]])await measure("window-"+w,w,h);
  await page.setViewportSize({width:1600,height:1040});await wait(400);
  const box=await slider().boundingBox(),v=await page.locator(".compare").boundingBox();
  const y=box.y+105;
  await page.mouse.move(box.x+16,y);await wait(300);
  const n=traces.length;
  await page.evaluate(()=>{
    const marks=window.sample={raf:[],feedback:[],long:[],shifts:[]};
    const track=()=>{if(!marks.stop){marks.raf.push(performance.now());requestAnimationFrame(track)}};
    requestAnimationFrame(track);
    for(const [type,k] of [["longtask","long"],["layout-shift","shifts"]]){
      new PerformanceObserver(list=>list.getEntries().forEach(e=>{
        if(!marks.stop&&(type!=="layout-shift"||!e.hadRecentInput))marks[k].push(type==="longtask"?e.duration:e.value)
      })).observe({type});
    }
    const handle=document.querySelector(".divider");
    handle.addEventListener("pointermove",e=>{
      if(e.buttons!==1)return;
      const at=e.timeStamp;
      requestAnimationFrame(()=>requestAnimationFrame(()=>marks.feedback.push(performance.now()-at)));
    });
  });
  for(let i=0;i<10;i++){
    await page.mouse.down();
    for(const pos of [.89,.18,.50])await page.mouse.move(v.x+v.width*pos,y,{steps:9});
    await page.mouse.up();
  }
  await wait(90);
  const stats=await page.evaluate(()=>{
    const s=window.sample;s.stop=true;
    const gaps=s.raf.slice(1).map((t,i)=>t-s.raf[i]);
    const q=(a,f)=>[...a].sort((a,b)=>a-b)[Math.ceil(a.length*f)-1];
    return {median:q(gaps,.5),p95:q(gaps,.95),feedbackP95:q(s.feedback,.95),feedbackMax:Math.max(...s.feedback),
      threads:navigator.hardwareConcurrency,userAgent:navigator.userAgent,viewport:[innerWidth,innerHeight],...s};
  });
  assert.ok(stats.feedback.length>=250&&stats.raf.length>100);
  assert.equal(traces.length-n,0);
  await save("performance",{...stats,dragRounds:10,rows:10000,requests:0,windowRows:await page.locator(".line").count(),
    refreshEstimatedHz:1000/stats.median,browser:browser.version()});
  await stop();
}
try{
  for(const name of cases){
    await ({flow,fault:faults,perf:performanceCase,wide:wideCase})[name]();
    console.log(name,"passed");
  }
  assert.deepEqual(errors,[]);
} catch(e){
  console.error(e.message.slice(0,900),e.stack?.split("\n").filter(x=>x.includes("desktop-e2e")).slice(-3));
  if(ctx)await shot("failure");
  process.exitCode=1;
}finally{
  await stop();await save("checks",{browser:browser.version(),sizes,traces,errors});await browser.close();
}
