import {chromium} from "playwright";
import assert from "node:assert/strict";
import {writeFile} from "node:fs/promises";
import {join} from "node:path";

const {TEAM_URL:url,TEAM_OWNER:owner,TEAM_OUT:out}=process.env;
const browser=await chromium.launch({channel:"chrome",headless:true});
const page=await browser.newPage({viewport:{width:1420,height:1050}});
page.setDefaultTimeout(8500);
const button=name=>page.getByRole("button",{name,exact:true});
const field=name=>page.getByLabel(name,{exact:true});
const click=async name=>{await button(name).click();await page.locator(".team fieldset:enabled").waitFor();
  assert.equal(await page.getByRole("alert").count(),0)};
const credential=async token=>{
  await field("团队凭证").fill(token);await click("读取团队空间")
};
try {
  await page.goto(url);
  await button("设置与备份").click();
  await button("团队协作").click();
  await credential(owner);
  await field("新成员姓名").fill("城镇数据组");
  await field("成员角色").selectOption("assistant");
  await click("创建成员");
  const member=await field("本次签发凭证").inputValue();
  await click("收起凭证");
  await field("任务名称").fill("复核城市统计口径");
  await field("任务成员").selectOption({label:"城镇数据组 · 研究助理"});
  await field("会话用途").selectOption({index:1});
  await field("共享权限").selectOption("download");
  await page.getByRole("checkbox",{name:/允许助理/}).check();
  await click("分派任务");
  const study=page.locator(".team article").filter({hasText:"复核城市统计口径"});
  await study.getByRole("button",{name:"撤销任务"}).waitFor();
  await credential(member);
  await click("进入任务");
  await page.getByRole("button",{name:/查看获准版本/}).click();
  await page.locator(".team pre").filter({hasText:"地区生产总值"}).waitFor();
  await button("获准资料").click();
  await button("查看授权表格").click();
  await page.locator(".data-scroll").waitFor();
  assert.equal(await page.locator(".line").count(),4);
  assert.equal(await button("创建并预演").count(),0);
  await page.locator(".locate").click();
  const located=page.locator(".located-cell");
  assert.equal(await located.textContent(),"缺失");
  assert.ok(await located.isDisabled());
  await button("返回任务").click();
  await click("委托我的 Agent");
  await click("收起凭证");
  await field("提交类型").selectOption("access");
  await field("成果 ID 或申请范围").fill("增加上年观察");
  await field("提交说明或审核意见").fill("建立滞后量");
  await click("提交成果");
  await credential(owner);
  await field("提交说明或审核意见").fill("请单独选择新权限");
  await page.locator(".team article").filter({hasText:"增加上年观察"}).getByRole("button",{name:"审核同意"}).click();
  await page.locator(".team article").filter({hasText:"已同意"}).waitFor();
  await study.getByRole("button",{name:"完成任务"}).click();
  await page.locator(".team article").filter({hasText:"已完成"}).first().waitFor();
  await page.locator(".team").screenshot({path:join(out,"team.png"),mask:[field("团队凭证")]});
  const request=async (path,data,token=owner)=>{
    const response=await page.request.post(url.replace(/\/ui\/$/,"/api/v1")+path,{
      headers:{Authorization:"Bearer "+token,"Idempotency-Key":crypto.randomUUID()},data});
    assert.equal(response.status(),200);
    return response.json();
  };
  const api=url.replace(/\/ui\/$/,"/api/v1");
  const headers={Authorization:"Bearer "+owner};
  const sessions=await (await page.request.get(api+"/sessions",{headers})).json();
  const s=sessions.sessions[0],sid=s.bindings[0].snapshot_id;
  const author=await request("/team",{action:"invite",name:"城市研究员",role:"researcher"});
  const selector={columns:["city_id","year","gdp"],purpose:s.purpose,destination:"local",
    key_filters:[{field:"city_id",operator:"eq",value:"C01"}]};
  const task=await request("/team",{action:"assign",title:"复核城市年度指标",session:s.session_id,member:author.member,
    expires_at:new Date(Date.now()+3600000).toISOString(),shares:[{snapshot_id:sid,capability:"compute",selector}]});
  await credential(author.token);
  await click("进入任务");
  const taskToken=await field("本次签发凭证").inputValue();
  const grants=await (await page.request.get(api+"/team/mine",{headers:{Authorization:"Bearer "+taskToken}})).json();
  const denied=await page.request.get(api+"/snapshots/"+sid+"/table?grant_id="+grants.grants[0].id,
    {headers:{Authorization:"Bearer "+taskToken}});
  assert.equal(denied.status(),403);
  await click("收起凭证");
  await page.screenshot({path:join(out,"researcher.png"),mask:[field("团队凭证")]});
  await button("获准资料").click();
  await page.getByText("仅计算",{exact:false}).first().waitFor();
  assert.equal(await button("查看授权表格").count(),0);
  await button("运行与回执").click();
  await page.getByLabel("计算输入").selectOption({index:1});
  await page.getByLabel("分析脚本").setInputFiles("tests/p0a/fixtures/analyze.py");
  const sent=page.waitForResponse(r=>r.url().endsWith("/runs")&&r.request().method()==="POST");
  await button("提交正式运行").click();
  const submission=await sent;
  assert.equal(submission.status(),200);
  assert.equal(submission.request().headers()["idempotency-key"],submission.request().postDataJSON().idempotency_key);
  await page.getByText("已提交，等待负责人确认").waitFor();
  assert.equal(await button("Owner 确认正式重跑").count(),0);
  await page.screenshot({path:join(out,"task-run.png")});
  await button("我的任务").click();
  const auditor=await request("/team",{action:"invite",name:"复审人员",role:"reviewer"});
  await credential(auditor.token);
  await page.getByRole("heading",{name:"待审内容"}).waitFor();
  assert.equal(await button("变更发布").count(),0);
  assert.equal(await button("提交正式运行").count(),0);
  const restrictedTask=await request("/team",{action:"assign",title:"仅查看部分城市",session:s.session_id,member:author.member,
    expires_at:new Date(Date.now()+3600000).toISOString(),shares:[{snapshot_id:sid,capability:"download",selector}]});
  const person=await request("/team",{action:"human",task:restrictedTask.task},author.token);
  const subset=await page.request.get(api+"/snapshots/"+sid+"/table?limit=1&grant_id="+person.grants[0].grant_id,
    {headers:{Authorization:"Bearer "+person.token}});
  assert.equal(subset.status(),200);
  const part=await subset.json();
  assert.equal(part.total,2);assert.equal(part.rows.length,1);assert.equal(part.editable,false);
  assert.deepEqual(part.fields,selector.columns);assert.deepEqual(part.missing,[0,0,0]);
  assert.equal(part.rows[0].values[0],"C01");
  await writeFile(join(out,"granted-page.json"),JSON.stringify(part));
  await writeFile(join(out,"role-checks.json"),JSON.stringify({task:task.task,computeRows:denied.status(),
     fullDownloadRows:4,submitted:true,reviewerCanPublish:false}));
  await writeFile(join(out,"chrome.json"),JSON.stringify({version:browser.version(),reviewed:true,completed:true}));
}finally{await browser.close()}
