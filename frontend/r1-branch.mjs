import {chromium} from "playwright";
import assert from "node:assert/strict";
import {join} from "node:path";
const {V1_URL:url,V1_TOKEN:token,V1_OUT:out}=process.env;
const chrome=await chromium.launch({channel:"chrome"});
const page=await chrome.newPage({viewport:{width:1440,height:900},locale:"zh-CN"});
const button=name=>page.getByRole("button",{name,exact:true});
const task=id=>page.locator('[data-task="'+id+'"]');
const shot=name=>page.screenshot({path:join(out,name+".png"),mask:[page.getByLabel("Owner 凭证")]});
const errors=[];
page.on("pageerror",e=>errors.push(e.message));
page.setDefaultTimeout(20000);
try{
  await page.goto(url.replace("/api/v1","/ui/"));
  await page.getByLabel("Owner 凭证").fill(token);
  await button("进入工作台").click();
  await page.locator(".hd-row").first().click();
  await task("python").click();
  await button("追加全部顶点核验").click();
  await button("将核验全部返回顶点").waitFor();
  await shot("directed");
  await button("继续").click();
  await button("关闭详情").click();
  await task("report").locator("small",{hasText:"已完成"}).waitFor({timeout:60000});
  await page.getByText(/已逐项核对 3 个返回顶点/).first().waitFor();
  await shot("joined");
  assert.deepEqual(errors,[]);
} catch(error){
  await shot("failure");
  throw error
} finally {await chrome.close()}
