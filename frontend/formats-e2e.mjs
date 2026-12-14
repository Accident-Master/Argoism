import assert from "node:assert/strict";
import {mkdir, writeFile} from "node:fs/promises";
import {join} from "node:path";
import {chromium} from "playwright";

const {ARGOISM_URL:api, ARGOISM_OWNER_TOKEN:token, ARGOISM_FORMATS_EVIDENCE:out,
  ARGOISM_FORMATS_WORKBOOK:workbook, ARGOISM_LEGACY_DTA:legacyDta} = process.env;
const url = api.replace(/\/api\/v1$/, "/ui/");
await mkdir(out, {recursive:true});
const browser = await chromium.launch({channel:"chrome",headless:true});
const page = await browser.newPage({viewport:{width:1280,height:960}});
const requests = [];
page.on("response", response => {
  const path = new URL(response.url()).pathname;
  if (path.startsWith("/api/v1/")) requests.push([response.request().method(), path, response.status()]);
});
const button = name => page.getByRole("button", {name,exact:true});
const label = name => page.getByLabel(name, {exact:true});
const notice = text => page.getByRole("status").filter({hasText:text}).waitFor();
const go = name => page.getByRole("navigation", {name:"主导航"}).getByRole("button",{name,exact:true}).click();
const state = text => page.getByTestId("run-state").filter({hasText:text}).waitFor();
const snapshot = () => page.getByTestId("snapshot-id").inputValue();
const screenshot = name => page.screenshot({path:join(out, name),fullPage:true,mask:[label("Owner 凭证")]});
const openLegacy = async () => {
  await go("资产字典");
  await page.getByTestId("snapshot-id").fill(legacyDta);
  await button("打开快照").click();
  await button("从此原件生成分析表").click();
};

try {
  await page.goto(url);
  await label("Owner 凭证").fill(token);
  await go("多格式导入");
  await label("多格式源文件").setInputFiles(workbook);
  await label("分析表名称").fill("Table E Excel 工作台");
  await label("来源与使用权说明").fill("U.S. Census Bureau Table E public data");
  await label("虚构样本").uncheck();
  await label("主键字段（逗号分隔）").fill("area_id,year");
  await label("年度分区字段（可选）").fill("year");
  await button("读取导入预览").click();
  await notice("已读取导入预览");
  await label("工作表").selectOption("说明");
  await label("表头所在行").fill("3");
  await button("读取导入预览").click();
  const alert = page.getByRole("alert").filter({hasText:"FORMAT_INVALID"});
  await alert.waitFor();
  const wrongSheet = await alert.textContent();
  await screenshot("workbench-wrong-sheet.png");
  await label("工作表").selectOption("城市数据");
  await button("读取导入预览").click();
  await notice("已读取导入预览");
  await page.getByText(/102 行 · 预览摘要/).waitFor();
  await screenshot("workbench-import-preview.png");
  await button("Owner 确认并发布分析表").click();
  await notice("Owner 已封存原件并发布分析表");
  const census = await snapshot();

  await go("会话与委托");
  await label("研究用途").fill("Table E clustered OLS");
  await button("创建会话").click();
  await notice("会话已建立");
  await label("所选列").fill("area_id,year,resident_population,post2020");
  await button("授权给 Owner").click();
  await notice("已授予 Owner 切片");
  const {principal_id, ...input} = JSON.parse(await page.getByTestId("current-input").textContent());
  await go("运行与回执");
  await label("因变量").selectOption("resident_population");
  await label("解释变量").selectOption("post2020");
  await label("聚类字段").selectOption("area_id");
  await label("Stata 运行模式").selectOption("formal");
  await button("预览 Stata do-file").click();
  await notice("Stata 预览已就绪");
  await button("提交 Stata 正式重跑").click();
  await state("awaiting_owner_confirmation");
  const formal = await label("运行 ID").inputValue();
  await screenshot("workbench-formal-confirmation.png");
  await button("Owner 确认正式重跑").click();
  await state("succeeded");
  await button("接纳正式回执").click();
  await notice("Owner 已接纳正式回执");

  await page.reload();
  await label("Owner 凭证").fill(token);
  await go("运行与回执");
  await button("查找已有运行").click();
  await page.locator(`[data-run-id="${formal}"]`).click();
  await page.getByText("accepted",{exact:true}).waitFor();
  assert.match(await page.getByTestId("stata-result").textContent(), /102 项观测 · 51 簇/);
  await screenshot("workbench-refreshed-receipt.png");

  await openLegacy();
  await label("主键字段（逗号分隔）").fill("id");
  await label("来源与使用权说明").fill("F2 deterministic Stata semantics sample");
  await button("读取导入预览").click();
  await notice("已读取导入预览");
  await button("Owner 确认并发布分析表").click();
  await notice("Owner 已封存原件并发布分析表");
  const converted = await snapshot();
  await button("读取原生 Stata 往返报告").click();
  await page.getByLabel("Stata 往返证据").waitFor();
  await screenshot("workbench-dta-roundtrip.png");
  await writeFile(join(out,"workbench.json"),JSON.stringify({browser:browser.version(),wrongSheet,formal,census,converted,input},null,2));
} catch (error) {
  await screenshot("workbench-failure.png").catch(() => {});
  throw new Error(String(error) + "\n" + JSON.stringify(requests) + "\n" + await page.locator("main").innerText());
} finally {
  await browser.close();
}
