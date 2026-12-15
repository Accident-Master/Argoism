import {chromium} from "playwright";
import assert from "node:assert/strict";
import {join} from "node:path";
import {writeFile} from "node:fs/promises";
const {V1_URL,V1_TOKEN,V1_OUT}=process.env;
const browser=await chromium.launch({channel:"chrome",headless:true});
const page=await browser.newPage({viewport:{width:1440,height:940}});
const errors=[];
page.on("pageerror",e=>errors.push(e.message));
page.setDefaultTimeout(15000);
const button=name=>page.getByRole("button",{name,exact:true});
const click=name=>button(name).click();
async function shot(name,locator){
  await locator.evaluate(el=>el.scrollIntoView({block:"center"}));
  await page.screenshot({path:join(V1_OUT,name+".png"),mask:[page.getByLabel("Owner 凭证")]});
}
try{
  await page.goto(V1_URL.replace(/\/api\/v1$/,"/ui/"));
  await page.getByLabel("Owner 凭证").fill(V1_TOKEN);
  await click("进入工作台");
  await click("研究项目");
  await click("双目标 · 基准");
  const file=page.getByLabel("导入决策 CSV");
  await file.setInputFiles(join(V1_OUT,"same.csv"));
  await click("预演研究计划");
  const alert=page.getByRole("alert").filter({hasText:/T1b.*T1.*重叠/});
  await alert.waitFor();
  await shot("same",alert);
  assert.equal(await button("冻结为新修订").count(),0);
  await file.setInputFiles(join(V1_OUT,"history.csv"));
  await click("预演研究计划");
  await shot("history",page.getByText(/整批不能计分/));
  await page.getByText(/曾参与拟合/).first().waitFor();
  await click("冻结为新修订");
  await click("负责人批准计划");
  await click("执行冻结计划");
  await page.locator(".study-title .badge",{hasText:"完成"}).waitFor({timeout:40000});
  assert.equal(await button("提交首次揭示").count(),0);
  await shot("tolerance",page.getByText(/拟合容差 0。/));
  const pending=page.waitForEvent("download");
  await click("导出最新证据包");
  await (await pending).saveAs(join(V1_OUT,"blocked.zip"));
  if(process.env.V1_CHECK_DECIMAL){
    await click("十进制核对 · R1");
    await page.getByText(/Stata 回归无法将输入转换/).waitFor();
    await page.getByText("全部尝试与错误",{exact:true}).click();
    await page.getByText(/ConversionSyntax/).first().waitFor();
    await shot("decimal",page.getByText(/Stata 回归无法将输入转换/));
  }
  assert.deepEqual(errors,[]);
  await writeFile(join(V1_OUT,"chrome.json"),JSON.stringify({version:browser.version(),errors,completed:true}));
}finally{await browser.close()}
