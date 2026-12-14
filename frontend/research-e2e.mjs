import assert from "node:assert/strict";
import {mkdir,writeFile} from "node:fs/promises";
import {join} from "node:path";
import {randomUUID} from "node:crypto";
import {chromium} from "playwright";

const {ARGOISM_URL:api,ARGOISM_OWNER_TOKEN:token,ARGOISM_RESEARCH_EVIDENCE:out,
  ARGOISM_RESEARCH_MAIN:main,ARGOISM_RESEARCH_DIMENSION:dimension}=process.env;
const initial=JSON.parse(main);
await mkdir(out,{recursive:true});
const browser=await chromium.launch({channel:"chrome",headless:true});
const page=await browser.newPage({viewport:{width:1450,height:1050}});
const button=name=>page.getByRole("button",{name,exact:true});
const label=name=>page.getByLabel(name,{exact:true});
const go=name=>page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name,exact:true}).click();
const notice=text=>page.getByRole("status").filter({hasText:text}).waitFor();
const screenshot=name=>page.screenshot({path:join(out,name),fullPage:true,mask:[label("Owner 凭证")]});
const requests=[];
page.on("response",response=>{
  if(response.url().startsWith(api)) requests.push({path:response.url().slice(api.length),method:response.request().method(),code:response.status()});
});

async function enter(){
  await label("Owner 凭证").fill(token);
  await button("设置与备份").click();
  await go("研究主库");
}
async function post(path,data){
  const response=await page.request.post(api+path,{data,headers:{Authorization:"Bearer "+token,"Idempotency-Key":randomUUID()}});
  const value=await response.json();
  requests.push({path,method:"POST",code:response.status()});
  assert.equal(response.status(),200,JSON.stringify(value));
  return value;
}
async function publish(){
  await label("发布说明").fill("已审阅配方、冻结摘要和逐键差异");
  await button("Owner 确认发布主库").click();
  await notice("研究主库已发布");
  return label("查询快照 ID").inputValue();
}
try{
  await page.goto(api.replace(/\/api\/v1$/,"/ui/"));
  await enter();
  const revision=JSON.parse(process.env.ARGOISM_REVISION);
  async function reopen(id){
    await label("脚本候选 ID").fill(id);
    await button("重开脚本候选").click();
    await notice("已重开脚本候选");
  }
  await reopen(revision.candidate);
  await button("基于此版本修订配方").click();
  const change=JSON.parse(await label("配方及来源 JSON").inputValue());
  Object.assign(change.recipe.steps[1],{factor:"1",unit:"万元/人"});
  await label("配方及来源 JSON").fill(JSON.stringify(change,null,2));
  await button("保存脚本候选").click();
  await notice("已保存脚本候选");
  const unitCandidate=await label("脚本候选 ID").inputValue();
  await button("预演冻结配方").click();
  await notice("脚本预演完成");
  const impactPanel=page.getByTestId("candidate-impact");
  async function readImpact(){
    await impactPanel.getByText(revision.run,{exact:true}).waitFor();
    const text=await impactPanel.innerText();
    assert.match(text,/元\/人 → 万元\/人/);
    assert.match(text,/相关视图 1 份/);
    assert.match(text,/涉及取值或样本/);
    assert.match(text,/取值 gdp_pc/);
    assert.ok(await button("Owner 确认发布主库").isDisabled());
    assert.equal(JSON.parse(await page.getByTestId("research-diff").textContent()).cells.length,29);
    return text;
  }
  const unitImpact=await readImpact();
  await impactPanel.screenshot({path:join(out,"workbench-unit-preview.png")});
  await page.reload();
  await enter();
  await reopen(unitCandidate);
  assert.equal(await readImpact(),unitImpact);
  await impactPanel.screenshot({path:join(out,"workbench-unit-reopened.png")});
  const unitVersion=await publish();
  await button("载入 F2 拟面板配方").click();
  await label("研究主库名称").fill("F2 两波群组均值");
  await label("构造说明").fill("各波独立抽样");
  await button("查找来源资产").click();
  await notice("已读取来源资产");
  await label("当前来源快照").selectOption(process.env.ARGOISM_RESEARCH_SURVEY);
  await button("使用来源快照").click();
  await notice("已固定来源快照");
  await button("保存脚本候选").click();
  await notice("已保存脚本候选");
  await button("预演冻结配方").click();
  await notice("脚本预演完成");
  const samples=page.getByRole("table",{name:"构造结果样本"});
  const meanIndex=(await samples.locator("th").allTextContents()).indexOf("weighted_mean");
  assert.ok(meanIndex>=0);
  const cohort_means=(await samples.locator("tbody tr td:nth-child("+(meanIndex+1)+")").allTextContents())
    .map(text=>Number(text));
  assert.deepEqual(cohort_means,[17.5,27.5,7,9]);
  await screenshot("workbench-cohorts.png");
  await button("载入 F1 合并与滞后配方").click();
  await label("研究主库名称").fill("F1 工作台主库");
  await label("构造说明").fill("固定 F1 和维表版本");
  await button("查找来源资产").click();
  await notice("已读取来源资产");
  await label("当前来源快照").selectOption(initial.snapshot_id);
  await button("使用来源快照").click();
  await label("来源角色").fill("cities");
  await label("当前来源快照").selectOption(dimension);
  await button("使用来源快照").click();
  await notice("已固定来源快照");
  const recipe=JSON.parse(await label("配方及来源 JSON").inputValue());
  const invalid=structuredClone(recipe);
  invalid.recipe.steps[1].field="unknown_gdp";
  await label("配方及来源 JSON").fill(JSON.stringify(invalid,null,2));
  await button("保存脚本候选").click();
  await notice("已保存脚本候选");
  await button("预演冻结配方").click();
  await page.getByRole("alert").filter({hasText:"RESEARCH_INVALID"}).waitFor();
  await screenshot("workbench-invalid.png");
  await label("配方及来源 JSON").fill(JSON.stringify(recipe,null,2));
  await button("保存脚本候选").click();
  await notice("已保存脚本候选");
  const firstCandidate=await label("脚本候选 ID").inputValue();
  await button("预演冻结配方").click();
  await notice("脚本预演完成");
  await page.reload();
  await enter();
  await button("查找脚本候选").click();
  await notice("已读取候选列表");
  await page.getByRole("button",{name:new RegExp(firstCandidate)}).click();
  await notice("已重开脚本候选");
  assert.match(await page.getByTestId("research-status").textContent(),/validated/);
  assert.equal(await page.getByRole("table",{name:"构造结果样本"}).locator("tbody tr").count(),20);
  await screenshot("workbench-preview-reopened.png");
  const v1=await publish();
  await label("字段名").fill("lag_gdp");
  await button("查询变量血缘").click();
  await notice("已读取变量血缘");
  await label("变量血缘与重新分析").getByRole("cell",{name:"gdp",exact:true}).waitFor();
  await screenshot("workbench-lineage.png");

  const sourceChange=await post("/changes",{kind:"patch",dataset_id:initial.dataset_id,
    base_snapshot_id:initial.snapshot_id,reason:"reviewed statistical correction",
    patch_or_file_token:[{key:{city_id:"C02",year:2022},column:"gdp",value:220}]});
  const sourcePreview=await post("/changes/"+sourceChange.candidate_id+"/preview",{});
  assert.deepEqual(new Set(sourcePreview.research_impact.paths.map(x=>x.field)),new Set(["gdp","gdp_pc","lag_gdp"]));
  const sourceV2=await post("/changes/"+sourceChange.candidate_id+"/confirm",{
    expected_base:initial.snapshot_id,expected_hash:sourcePreview.bound_hash,reason:"补入 GDP"});
  await label("查询快照 ID").fill(initial.snapshot_id);
  await label("对照版本 ID").fill(sourceV2.snapshot_id);
  await button("比较版本影响").click();
  await notice("已读取版本影响");
  await page.getByText("gdp 业务值变化",{exact:true}).waitFor();
  await screenshot("workbench-impact.png");
  await button("用新来源重建当前配方").click();
  await notice("已在配方中替换权威来源");
  await button("保存脚本候选").click();
  await notice("已保存脚本候选");
  const secondCandidate=await label("脚本候选 ID").inputValue();
  await button("预演冻结配方").click();
  await notice("脚本预演完成");
  const diff=JSON.parse(await page.getByTestId("research-diff").textContent());
  assert.deepEqual(new Set(diff.cells.map(row=>row.field)),new Set(["gdp","gdp_pc","lag_gdp"]));
  assert.equal(diff.cells.length,3);
  const v2=await publish();
  assert.notEqual(v1,v2);

  await button("使用此主库创建分析会话").click();
  await notice("已打开分析会话");
  await label("研究用途").fill("批准的研究主库正式重跑");
  await button("创建会话").click();
  await notice("会话已建立");
  await label("所选列").fill("city_id,year,gdp,group_flag");
  await button("授权给 Owner").click();
  await notice("已授予 Owner 切片");
  await go("运行与回执");
  await label("因变量").selectOption("gdp");
  await label("解释变量").selectOption("group_flag");
  await label("聚类字段").selectOption("city_id");
  await label("Stata 运行模式").selectOption("formal");
  await button("预览 Stata do-file").click();
  await notice("Stata 预览已就绪");
  await button("提交 Stata 正式重跑").click();
  await page.getByTestId("run-state").filter({hasText:"awaiting_owner_confirmation"}).waitFor();
  await screenshot("workbench-formal-locks.png");
  await button("Owner 确认正式重跑").click();
  await page.getByTestId("run-state").filter({hasText:"succeeded"}).waitFor({timeout:90000});
  const formal=await label("运行 ID").inputValue();
  assert.match(await page.getByTestId("stata-result").textContent(),/30 项观测 · 5 簇/);
  await screenshot("workbench-receipt.png");
  await writeFile(join(out,"workbench.json"),JSON.stringify({browser:browser.version(),initial,dimension,
    unitCandidate,unitVersion,unitImpact,v1,v2,sourceV2,firstCandidate,secondCandidate,diff,formal,cohort_means,requests},null,2));
}finally{
  await browser.close();
}
