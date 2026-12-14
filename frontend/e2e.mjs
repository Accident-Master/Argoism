import assert from "node:assert/strict";
import { chromium } from "playwright";
import { copyFile, mkdir, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { join } from "node:path";
import { performance } from "node:perf_hooks";
import { randomUUID } from "node:crypto";

const {ARGOISM_URL, ARGOISM_OWNER_TOKEN, ARGOISM_ROOT, ARGOISM_PYTHON, ARGOISM_UI_EVIDENCE} = process.env;
const out = ARGOISM_UI_EVIDENCE;
await mkdir(out, {recursive: true});
const browser = await chromium.launch({channel:"chrome", headless:true});
const page = await browser.newPage({viewport:{width:1280,height:910}});
const timings = {};
const byButton = name => page.getByRole("button", {name, exact:true});
const label = name => page.getByLabel(name, {exact:true});
const go = async title => {
  const nav = page.getByRole("navigation", {name:"主导航"}).getByRole("button", {name:title,exact:true});
  await nav.focus();
  await page.keyboard.press("Enter");
  await page.getByRole("heading",{name:title,exact:true}).waitFor();
  assert.equal(await nav.getAttribute("aria-current"),"page");
};
const notice = async value => {
  await page.getByRole("status").filter({hasText:value}).waitFor();
};
const current = async identifier => page.getByTestId(identifier).textContent();

async function readRun(runId) {
  await label("运行 ID").fill(runId);
  const start = performance.now();
  await byButton("读取运行").click();
  await page.getByTestId("run-state").waitFor();
  for (let attempt=0; attempt<50; attempt++) {
    if (await current("run-state") === "succeeded") {
      return {state:"succeeded", result:JSON.parse(await current("run-result")), ms:Math.round(performance.now()-start)};
    }
    assert.ok(!["failed","cancelled","blocked"].includes(await current("run-state")));
    await new Promise(resolve => setTimeout(resolve,180));
    await byButton("读取运行").click();
  }
  throw Error("Run did not complete");
}

try {
  const initial = performance.now();
  await page.goto(ARGOISM_URL.replace(/\/api\/v1$/, "/ui/"));
  await page.getByRole("heading",{name:"资产目录",exact:true}).waitFor();
  timings.first_page_ms = Math.round(performance.now()-initial);
  await page.keyboard.press("Tab");
  assert.equal(await page.evaluate(() => document.activeElement.textContent.trim()), "跳到正文");
  await page.keyboard.press("Enter");
  assert.equal(await page.evaluate(() => document.activeElement.id), "main");
  await label("Owner 凭证").fill(ARGOISM_OWNER_TOKEN);
  await label("Owner 凭证").press("Tab");
  assert.equal(await page.evaluate(() => document.activeElement.textContent.trim()), "初始化个人空间");
  await page.keyboard.press("Enter");
  await notice("个人空间已就绪");
  await byButton("设置与备份").click();

  await label("资产名称").fill("F1 release");
  await label("CSV 或 DTA").setInputFiles("tests/p0a/fixtures/cities.csv");
  const imported = performance.now();
  await byButton("导入并封存").click();
  await notice("已登记并发布 V1");
  await page.getByRole("heading",{name:"F1 release · V1",exact:true}).waitFor();
  timings.import_ms = Math.round(performance.now()-imported);
  const v1 = await page.getByTestId("snapshot-id").inputValue();
  await page.screenshot({path:join(out,"gui-dictionary.png")});

  await go("会话与委托");
  await label("研究用途").fill("Evidence demo");
  await byButton("创建会话").click();
  await notice("会话已建立");
  const work = await current("workspace-root");
  await copyFile("tests/p0a/fixtures/analyze.py",join(ARGOISM_ROOT,work,"analysis.py"));
  await label("限定城市").fill("C01");
  await label("读取并下载原始切片").check();
  await byButton("签发委托").click();
  await notice("委托令牌已签发");
  const delegate = await page.getByTestId("delegate-token").inputValue();
  await byButton("授权给委托").click();
  await notice("已授予委托切片");
  const {principal_id:principal, ...input} = JSON.parse(await current("current-input"));
  const {principal_id:downloadPrincipal, ...download} = JSON.parse(await current("download-input"));
  assert.equal(principal,downloadPrincipal);
  assert.notEqual(input.grant_id,download.grant_id);
  await go("运行与回执");
  await byButton("冻结工作区").click();
  await notice("检查点已冻结");
  const checkpoint = JSON.parse(await current("checkpoint-info"));
  const lockRequest = await page.request.post(ARGOISM_URL + "/inputs/prepare", {
    headers:{Authorization:"Bearer " + delegate, "Idempotency-Key":randomUUID()},
    data:{...input,mode:"exploration"}});
  assert.equal(lockRequest.status(),200);
  const lock = await lockRequest.json();
  assert.equal(lock.capability,"compute");
  assert.equal(lock.row_count,2);
  assert.equal(lock.csv,undefined);
  const childEnv = {...process.env,ARGOISM_DELEGATE_TOKEN:delegate, PYTHONUTF8:"1"};
  delete childEnv.ARGOISM_OWNER_TOKEN;
  const turn = spawnSync(ARGOISM_PYTHON, ["tools/codex_ui_turn.py",join(out,"codex"),JSON.stringify({
    download:{...download,mode:"exploration"},
    run:{schema_version:1,session_id:input.session_id,checkpoint_id:checkpoint.checkpoint_id,
      code_bundle_hash:checkpoint.code_bundle_hash,environment_lock:checkpoint.environment_lock,
      entrypoint_script:"analysis.py",requested_purpose:"Evidence demo",mode:"exploration",output_paths:["result.json"],
      seed:null,idempotency_key:"ui-codex-run",inputs:[{name:"table",grant_id:input.grant_id,snapshot_id:input.snapshot_id,
        selector:input.selector,view_hash:lock.view_hash,dictionary_hash:lock.dictionary_hash}]}
  })], {env:childEnv,encoding:"utf-8",timeout:330000});
  if (turn.status !== 0) throw Error("Codex end-to-end failed: " + turn.stderr.replaceAll(delegate,"[REDACTED]"));
  const exploration = JSON.parse(turn.stdout.trim());
  const explored = await readRun(exploration.run_id);
  assert.deepEqual(explored.result,{count:2,sum:210});
  timings.exploration_result_poll_ms = explored.ms;

  await go("变更发布");
  await label("主键 JSON").fill(JSON.stringify({city_id:"C02",year:2021}));
  await label("字段").fill("gdp");
  await label("新值 JSON").fill("220");
  await byButton("创建并预演").click();
  await notice("预演已绑定候选哈希");
  await page.getByRole("cell",{name:"220",exact:true}).waitFor();
  const candidateId = await current("candidate-id");
  await page.reload();
  await label("Owner 凭证").fill(ARGOISM_OWNER_TOKEN);
  await byButton("设置与备份").click();
  await go("变更发布");
  await byButton("查找待审候选").click();
  await notice("待审候选已载入");
  await page.locator(`button[data-candidate-id="${candidateId}"]`).click();
  await notice("候选已载入");
  assert.equal(await current("candidate-id"),candidateId);
  await page.getByRole("cell",{name:"220",exact:true}).waitFor();
  await page.screenshot({path:join(out,"gui-refreshed-preview.png")});
  await byButton("Owner 确认并发布").focus();
  await page.keyboard.press("Enter");
  await notice("Owner 已确认发布");
  await go("资产字典");
  await page.getByRole("heading",{name:"F1 release · V2",exact:true}).waitFor();
  const v2 = await page.getByTestId("snapshot-id").inputValue();
  assert.notEqual(v1,v2);

  await go("会话与委托");
  await byButton("查找已有会话").click();
  await notice("研究会话已载入");
  await byButton("打开会话 Evidence demo").click();
  await notice("研究会话已打开");
  const activeCSV = await page.request.get(ARGOISM_URL + "/inputs/" + exploration.download_view_ref + "/download",
    {headers:{Authorization:"Bearer " + delegate}});
  assert.equal(activeCSV.status(),200);
  await byButton("撤销委托").click();
  await notice("委托已撤销");
  const revokedCSV = await page.request.get(ARGOISM_URL + "/inputs/" + exploration.download_view_ref + "/download",
    {headers:{Authorization:"Bearer " + delegate}});
  assert.equal(revokedCSV.status(),401);
  await page.screenshot({path:join(out,"gui-revoked-delegate.png")});
  await byButton("改绑当前快照").click();
  await notice("会话已绑定当前快照");
  await label("限定城市").fill("");
  await byButton("授权给 Owner").click();
  await notice("已授予 Owner 切片");
  await go("运行与回执");
  await byButton("冻结工作区").click();
  await notice("检查点已冻结");
  await byButton("提交正式重跑").click();
  await notice("正式运行待 Owner 确认");
  assert.equal(await current("run-state"),"awaiting_owner_confirmation");
  for (const title of ["输入清单 SHA-256","冻结代码 SHA-256","环境 SHA-256"]) {
    await page.getByText(title,{exact:true}).waitFor();
  }
  await page.locator('dl[aria-label="运行锁定摘要"]').scrollIntoViewIfNeeded();
  await page.screenshot({path:join(out,"gui-formal-locks.png")});
  const formalId = await label("运行 ID").inputValue();
  await byButton("Owner 确认正式重跑").focus();
  await page.keyboard.press("Enter");
  await notice("Owner 已确认正式重跑");
  const formal = await readRun(formalId);
  assert.deepEqual(formal.result,{count:4,sum:630});
  assert.ok(await byButton("接纳正式回执").isDisabled());
  timings.formal_result_poll_ms = formal.ms;
  await page.screenshot({path:join(out,"gui-formal.png")});
  await byButton("查找已有运行").click();
  await notice("运行列表已载入");
  await page.locator(`button[data-run-id="${exploration.run_id}"]`).click();
  await page.waitForFunction(() => document.querySelector('[data-testid="run-result"]')?.textContent.includes('210'));

  await go("资产字典");
  await byButton("恢复 V1 为候选").click();
  await notice("恢复候选已建立");
  const restoreCandidate = await current("candidate-id");
  assert.notEqual(candidateId,restoreCandidate);
  await page.getByRole("cell",{name:"220",exact:true}).waitFor();
  await page.screenshot({path:join(out,"gui-restore-candidate.png")});
  await go("资产字典");
  await page.getByRole("heading",{name:"F1 release · V2",exact:true}).waitFor();
  await byButton("设置与备份").click();
  await byButton("创建一致备份").click();
  await notice("备份完成");
  assert.match(await page.getByLabel("设置与备份").locator("code").textContent(),/^backups\//);
  const evidence={browser:browser.version(), keyboard:"Tab, skip link, nav and both owner confirmations", snapshot_v1:v1,
    snapshot_v2:v2, exploration:{run_id:exploration.run_id,...explored.result},
    authorization:{download_grant_id:exploration.download_grant_id,compute_grant_id:exploration.compute_grant_id,
      compute_prepared_without_csv:true, download_before_revoke:activeCSV.status(), download_after_revoke:revokedCSV.status()},
    candidate_reload:{candidate_id:candidateId,reopened:true}, restore_candidate:{candidate_id:restoreCandidate,unchanged_head:v2},
    formal:{run_id:formalId,...formal.result,lock_summary_visible:true}, server_run_reopened:true,
    gui_backup_created:true, timings};
  await writeFile(join(out,"ui-result.json"),JSON.stringify(evidence,null,2)+"\n");
  console.log(JSON.stringify(evidence));
} finally {
  await browser.close();
}
