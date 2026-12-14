import assert from "node:assert/strict";
import {mkdir, readFile, writeFile} from "node:fs/promises";
import {join} from "node:path";
import {chromium} from "playwright";

const {ARGOISM_URL,ARGOISM_OWNER_TOKEN,ARGOISM_CDA_EVIDENCE:out} = process.env;
await mkdir(out,{recursive:true});
const browser = await chromium.launch({channel:"chrome",headless:true});
const page = await browser.newPage({viewport:{width:1280,height:960},acceptDownloads:true});
const button = name=>page.getByRole("button",{name,exact:true});
const label = name=>page.getByLabel(name,{exact:true});
const notice = text=>page.getByRole("status").filter({hasText:text}).waitFor();
const go = async name=>{
  const item=page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name,exact:true});
  await item.focus();
  await page.keyboard.press("Enter");
  await page.getByRole("heading",{name,exact:true}).waitFor();
};

async function importAsset(role,name) {
  await go("资产目录");
  if (role === "authority") {
    const source = await readFile("examples/cda/authority.csv", "utf8");
    assert.match(source, /C02,2022,,22,/);
    await label("CSV 或 DTA").setInputFiles({name:"authority.csv", mimeType:"text/csv",
      buffer:Buffer.from(source.replace("C02,2022,,22,", "C02,2022,,,"))});
  } else {
    await label("CSV 或 DTA").setInputFiles(`examples/cda/${role}.csv`);
  }
  await label("字典与导入设置 JSON（可选）").setInputFiles(`examples/cda/${role}.json`);
  await notice("导入设置已读取");
  await button("导入并封存").click();
  await notice("已登记并发布 V1");
  await page.getByRole("heading",{name:name+" · V1",exact:true}).waitFor();
  return page.getByTestId("snapshot-id").inputValue();
}

async function api(path, data) {
  const headers = {Authorization:"Bearer " + ARGOISM_OWNER_TOKEN};
  if (data !== undefined) headers["Idempotency-Key"] = crypto.randomUUID();
  const response = await page.request.fetch(ARGOISM_URL + path, {method:data === undefined ? "GET" : "POST", headers, data});
  assert.equal(response.status(),200, path);
  return response.headers()["content-type"].includes("text/csv") ? response.text() : response.json();
}

async function results() {
  for(let attempt=0;attempt<55;attempt++){
    const state=await page.getByTestId("run-state").textContent();
    if(state==="succeeded")return JSON.parse(await page.getByTestId("run-result").textContent());
    assert.ok(!["failed","cancelled","blocked"].includes(state),state);
    await button("读取运行").click();
    await new Promise(resolve=>setTimeout(resolve,170));
  }
  throw Error("CDA run did not complete");
}

try {
  await page.goto(ARGOISM_URL.replace(/\/api\/v1$/,"/ui/"));
  await label("Owner 凭证").fill(ARGOISM_OWNER_TOKEN);
  await button("初始化个人空间").click();
  await notice("个人空间已就绪");
  await button("设置与备份").click();
  const v1=await importAsset("authority","F1 权威城市面板");
  const external=await importAsset("external","F1 外部城市面板");
  await go("CDA 对齐");
  await button("查找已发布快照").click();
  await notice("快照列表已载入");
  await label("权威资产").selectOption({label:"F1 权威城市面板"});
  await notice("历史版本已载入");
  assert.equal(await label("权威快照").inputValue(),v1);
  await label("外部资产").selectOption({label:"F1 外部城市面板"});
  await notice("历史版本已载入");
  assert.equal(await label("外部快照").inputValue(),external);
  await button("授予两侧读取并提议映射").click();
  await notice("已生成映射候选");
  await page.getByRole("cell",{name:"名义与实际口径不同",exact:true}).waitFor();
  await page.getByRole("cell",{name:"常住与户籍口径不同",exact:true}).waitFor();
  await label("确认依据").fill("核对字典定义、单位和主键");
  await button("Owner 确认映射并比较").click();
  await notice("映射已确认，差异报告已生成");
  assert.match(await page.getByTestId("cda-summary").textContent(),/共同有效 29 \/ 权威有效 29/);
  const [download]=await Promise.all([page.waitForEvent("download"),button("导出差异报告").click()]);
  await download.saveAs(join(out,"cda-difference.json"));
  const difference=JSON.parse(await readFile(join(out,"cda-difference.json"),"utf8"));
  assert.equal(difference.summary.gdp.max_relative_difference,"0.1");
  await page.getByRole("heading",{name:"逐键差异",exact:true}).scrollIntoViewIfNeeded();
  await page.screenshot({path:join(out,"gui-differences.png")});
  await button("提交外部探索").click();
  await notice("探索计算已提交");
  const explored=await results();
  const explorationId=await label("运行 ID").inputValue();
  assert.equal(Number(explored.effect_yuan_per_person),-100);
  assert.equal(explored.observations,28);
  await go("CDA 对齐");
  await label("补缺 gdp C02 / 2022").check();
  await label("比较指标").selectOption("population");
  assert.equal(await label("补缺 population C02 / 2022").isChecked(),false);
  await page.getByText("已选 1 项 · 当前筛选外 1 项").waitFor();
  await label("补缺 population C02 / 2022").check();
  await page.getByText("已选 2 项 · 当前筛选外 1 项").waitFor();
  await label("比较指标").selectOption("gdp");
  await button("移除 population 补缺 C02 / 2022").click();
  await page.getByText("已选 1 项 · 当前筛选外 0 项").waitFor();
  for (const measure of ["gdp","population"]) {
    assert.equal(difference.rows.find(row=>row.measure===measure &&
      row.key.city_id==="C02" && row.key.year==="2022").state,"authority_missing");
  }
  await label("比较指标").selectOption("gdp");
  await label("新增观测 C01 / 2026").check();
  await label("比较指标").selectOption("population");
  assert.equal(await label("新增观测 C01 / 2026").isChecked(),true);
  await page.getByText("已选 2 项 · 当前筛选外 1 项").waitFor();
  await page.screenshot({path:join(out,"cross-metric.png")});
  await label("比较指标").selectOption("gdp");
  await label("修订理由").fill("采用已核对补缺与新增年份");
  const [adoption]=await Promise.all([
    page.waitForResponse(response=>/\/cda\/alignments\/[^/]+\/changes$/.test(response.url())
      && response.request().method()==="POST"),
    button("生成反向 Data PR").click(),
  ]);
  assert.equal(adoption.status(),200);
  const adoptionRequest=adoption.request().postDataJSON();
  assert.deepEqual(adoptionRequest.fill,[{key:{city_id:"C02",year:"2022"},measure:"gdp"}]);
  assert.deepEqual(adoptionRequest.add,[{city_id:"C01",year:"2026"}]);
  await notice("已生成候选，等待 Owner 确认");
  const candidateId=await page.getByTestId("candidate-id").textContent();
  const preview=await api("/changes/" + candidateId);
  const updated=preview.diff.cells.filter(cell=>cell.operation==="update");
  assert.deepEqual(updated,[{operation:"update",key:{city_id:"C02",year:2022},column:"gdp",old:null,new:220}]);
  await page.getByRole("cell",{name:"220",exact:true}).waitFor();
  await page.getByRole("cell",{name:"160",exact:true}).waitFor();
  await page.getByRole("heading",{name:"待确认差异",exact:true}).scrollIntoViewIfNeeded();
  await page.screenshot({path:join(out,"gui-gdp-only-preview.png")});
  await button("Owner 确认并发布").focus();
  await page.keyboard.press("Enter");
  await notice("Owner 已确认发布");
  await go("资产字典");
  await page.getByRole("heading",{name:"F1 权威城市面板 · V2",exact:true}).waitFor();
  const v2=await page.getByTestId("snapshot-id").inputValue();
  assert.notEqual(v1,v2);
  const manifest=await api("/snapshots/" + v2);
  const origin=manifest.source_refs.find(source=>source.locator==="cda:sha256:" + difference.report_hash);
  assert.deepEqual(JSON.parse(origin.rights_note),{
    filled:[{key:{city_id:"C02",year:"2022"},measure:"gdp"}],
    added:[{city_id:"C01",year:"2026"}],
  });
  const access=await api("/cda/access", {authority_snapshot_id:v2,external_snapshot_id:external});
  const {authority}=await api("/cda/suggest",access);
  const view=await api("/inputs/prepare",{session_id:access.session_id,snapshot_id:v2,
    grant_id:access.authority_grant_id,selector:authority.selector,mode:"exploration"});
  const csv=await api("/inputs/" + view.view_ref + "/download");
  const filledRow=csv.split(/\r?\n/).find(line=>line.startsWith("C02,2022,"));
  const addedRow=csv.split(/\r?\n/).find(line=>line.startsWith("C01,2026,"));
  assert.equal(filledRow,"C02,2022,220,,2014");
  assert.equal(addedRow,"C01,2026,160,16,2014");
  await go("CDA 对齐");
  await button("读取当前权威版本").click();
  await notice("已读取当前权威版本");
  await button("提交权威 V2 正式重跑").click();
  await notice("权威正式重跑待确认");
  assert.equal(await page.getByTestId("run-state").textContent(),"awaiting_owner_confirmation");
  await page.getByText("输入字段 gdp、population",{exact:true}).waitFor();
  await page.getByText("输入字段 gdp、population",{exact:true}).scrollIntoViewIfNeeded();
  await page.screenshot({path:join(out,"gui-formal-confirmation.png")});
  await button("Owner 确认正式重跑").focus();
  await page.keyboard.press("Enter");
  await notice("Owner 已确认正式重跑");
  const formal=await results();
  const formalId=await label("运行 ID").inputValue();
  assert.equal(formal.observations,30);
  assert.equal(formal.max_year,2026);
  assert.equal(Number(formal.effect_yuan_per_person),0);
  const proof={authority_v1:v1,external_v1:external,authority_v2:v2,candidate_id:candidateId,report_hash:difference.report_hash,
    adoption:{status:adoption.status(),request:adoptionRequest,response:await adoption.json()},
    preview,publication:{filledRow,addedRow,origin:JSON.parse(origin.rights_note)},
    exploration:{run_id:explorationId,result:explored},formal:{run_id:formalId,result:formal},browser:browser.version()};
  await writeFile(join(out,"gui-result.json"),JSON.stringify(proof,null,2)+"\n");
  console.log(JSON.stringify(proof));
} finally {
  await browser.close();
}
