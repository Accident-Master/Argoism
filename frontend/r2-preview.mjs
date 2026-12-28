// Only launched by verify_harness_r2_chrome.py against its private synthetic fixture.
import {chromium} from "playwright";
import assert from "node:assert/strict";
import {writeFile} from "node:fs/promises";
import {join} from "node:path";

const {V1_URL:url,V1_TOKEN:token,V1_OUT:out}=process.env;
assert.match(url,/^http:\/\/127\.0\.0\.1:\d+\/api\/v1$/);
assert.ok(token && out);
delete process.env.V1_TOKEN;
const chrome=await chromium.launch({channel:"chrome",headless:true,args:["--no-proxy-server"]});
const page=await chrome.newPage({viewport:{width:1440,height:960},locale:"zh-CN",serviceWorkers:"block"});
const button=name=>page.getByRole("button",{name,exact:true});
const label=name=>page.getByLabel(name,{exact:true});
const approve=button("批准整条路径");
const shot=name=>page.screenshot({path:join(out,name+".png"),mask:[label("Owner 凭证")],animations:"disabled"});
const errors=[],posts=[],checks=[];
page.setDefaultTimeout(12000);
page.on("pageerror",e=>errors.push(e.message));
await page.route("**/*",route=>{
  const request=route.request(),target=new URL(request.url());
  if(target.origin!==new URL(url).origin)return route.abort();
  if(request.method()==="POST"){
    posts.push(target.pathname);
    if(target.pathname!=="/api/v1/harness/preview")return route.abort();
  }
  return route.continue();
});

async function preview(goal,status){
  await label("研究目标").fill(goal);
  await approve.waitFor({state:"hidden"});
  const [resp]=await Promise.all([
    page.waitForResponse(r=>r.url()===url+"/harness/preview" && r.request().method()==="POST"),
    button("预演计划").click(),
  ]);
  assert.equal(resp.status(),status);
  const request=resp.request().postDataJSON();
  assert.equal(request.goal,goal);
  assert.equal(request.mode,"managed");
  const reply=await resp.json();
  checks.push({request,status,expected:reply.expected,reason:reply.message});
  return reply;
}

try{
  await page.goto(new URL("/ui/",url).href);
  await label("Owner 凭证").fill(token);
  await button("进入工作台").click();
  await button("试用虚构样例 · 地方政策组合").click();
  await label("执行方式").selectOption("managed");
  const {plan}=await preview("估计三目标权重，并且仅统计就业中位数",200);
  await approve.waitFor();
  assert.deepEqual(plan.intent.metric_fields,["就业"]);
  const regions={};
  for(const name of ["preference","metrics"]){
    const region=page.locator('.hd-plan [data-scope="'+name+'"]');
    await region.waitFor();
    regions[name]=await region.innerText();
  }
  assert.match(regions.preference,/减排、就业、可达性/);
  assert.match(regions.preference,/拟合/);
  assert.match(regions.preference,/反事实/);
  assert.match(regions.metrics,/就业/);
  assert.doesNotMatch(regions.metrics,/减排|可达性/);
  assert.match(regions.metrics,/8\s*行/);
  assert.match(regions.metrics,/含反事实/);
  assert.match(regions.metrics,/逐列略去空值/);
  assert.match(regions.metrics,/有效\s*8/);
  await shot("combined");
  for(const [goal,problem,name] of [
    ["只统计就业和财政收入的中位数","财政收入","missing"],
    ["仅统计减排中位数，不包含反事实行","反事实","row-scope"],
  ]){
    const reply=await preview(goal,409);
    assert.equal(reply.expected,undefined);
    const alert=page.getByRole("alert").filter({hasText:problem});
    await alert.waitFor();
    const visible=await alert.innerText();
    assert.ok(visible.includes(reply.message));
    assert.equal(await approve.count(),0);
    assert.equal(await page.locator(".hd-plan").count(),0);
    checks.at(-1).visible=visible;
    await shot(name);
  }
  assert.deepEqual(errors,[]);
  assert.deepEqual(posts,Array(3).fill("/api/v1/harness/preview"));
  await writeFile(join(out,"browser.json"),JSON.stringify({
    chrome:chrome.version(),regions,checks,posts,errors,
  },null,2));
}catch(error){
  await shot("failure");
  throw error;
}finally{
  await chrome.close();
}
