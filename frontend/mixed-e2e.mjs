import {chromium} from "playwright";
import {join,resolve} from "node:path";
import {writeFile} from "node:fs/promises";
import assert from "node:assert/strict";
const {MIXED_UI_URL:url,MIXED_UI_TOKEN:token,MIXED_UI_OUT:out}=process.env;
const browser=await chromium.launch({channel:"chrome",headless:true});
const page=await browser.newPage({viewport:{width:1400,height:970}});
page.on("pageerror",e=>console.error(e.message));
const button=(name,p=page)=>p.getByRole("button",{name,exact:true});
const label=(name,p=page)=>p.getByLabel(name,{exact:true});
const click=async(name,status)=>{
  await button(name).click();
  if(status){
    await page.getByRole("status").filter({hasText:status}).or(page.getByRole("alert")).first().waitFor({timeout:45000});
    assert.equal(await page.getByRole("alert").count(),0,await page.locator(".notice").first().textContent());
  }
};
const shot=name=>page.locator(".mix .panel").last().screenshot({path:join(out,name+".png"),
  mask:[label("一次性显示凭证 A"),label("一次性显示凭证 B")]});
const load=async()=>{
  await label("Owner 凭证").fill(token);
  await click("设置与备份");
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"混合研究"}).click();
  await click("读取研究记录","已读取研究记录");
};
const calls=[];
for (const p of [page])p.on("response",resp=>{
  if(resp.url().includes("/api/v1/"))calls.push([resp.request().method(),new URL(resp.url()).pathname,resp.status()]);
});
page.setDefaultTimeout(16000);
try{
  await page.goto(url);
  await load();
  await click("新建会话并绑定面板","已绑定面板");
  for(const city of ["C01","C02"]){
    await label("案例标题").fill(city+" 访谈");
    await label("受访者编号").fill(city+"-01");
    await click("登记案例","案例已登记");
    for(const ext of ["wav","txt","txt","txt"]){
      await label("资料文件").setInputFiles(resolve("examples/mixed/"+city+"."+ext));
      await click("封存资料版本","资料版本已封存");
      await button("封存资料版本").waitFor();
    }
    await label("分段搜索").fill(city==="C01"?"窗口":"意见稿");
    assert.equal(await page.locator(".mix-list button").count(),1);
    await page.locator(".mix-list button").first().click();
    await label("分段搜索").clear();
    await click("示例按行定位（每行 2 秒）","已按每行两秒");
  }
  await click("独立编码");
  await click("建立手册","手册已建立");
  await click("签发凭证 A","已签发编码凭证 A");
  await click("签发凭证 B","已签发编码凭证 B");
  await click("建立独立编码轮次","编码轮次已建立");
  const href=await page.getByText("打开独立编码页").getAttribute("href");
  for(const [role,votes] of [["A","1111000000"],["B","1110100000"]]){
    const desk=await browser.newPage();
    desk.on("pageerror",e=>console.error(e.message));
    await desk.goto(new URL(href,url).href);
    await label("编码凭证",desk).fill(await label("一次性显示凭证 "+role).inputValue());
    const loading=desk.waitForResponse(r=>r.url().includes("/mixed/tasks/"));
    await button("读取分配单元",desk).click();
    const loaded=await loading;
    assert.equal(loaded.status(),200,"编码任务读取");
    assert.equal((await loaded.json()).units.length,10);
    await desk.getByRole("status").filter({hasText:"请独立编码"}).waitFor({timeout:5000});
    for(let i=0;i<10;i++)await label("判断 "+(i+1),desk).selectOption(votes[i]==="1"?"yes":"no");
    await button("封存独立判断",desk).click();
    await desk.getByText("独立判断已封存").waitFor();
    await desk.close();
  }
  await click("读取双方判断","判断状态已更新");
  await page.getByText("0.583333",{exact:true}).waitFor();
  await page.getByText("0.604167",{exact:true}).waitFor();
  for(const i of [4,5])await label("最终判断 "+i).selectOption("no");
  await label("裁决理由").fill("只认定已经落实的具体行动");
  await shot("coding");
  await click("发布共识裁决","裁决已封存");
  await click("实体映射");
  for(const city of ["C01","C02"]){
    await label("稳定城市编号").fill(city);
    await label("城市名称").fill(city+" 市");
    await click("登记城市","区划版本已登记");
    await label("映射案例").selectOption({label:city+" 访谈 · 2022"});
    await click("确认城市映射","映射版本已保存");
  }
  await click("联合方案");
  for(const box of await page.locator(".mix-check input").all())await box.check();
  await label("抽样范围与选择依据").fill("虚构的两个城市案例，每个五个单元");
  await click("冻结联合方案","联合方案已冻结");
  assert.equal(await page.getByTestId("mix-coverage").count(),0);
  await label("本次审批意见").fill("只允许本次会话目的");
  await click("批准联合使用","已批准本次联合使用");
  await page.reload();
  await load();
  await click("联合方案");
  await label("本次审批意见").fill("仅向本人披露");
  await click("批准仅向 Owner 披露","披露已批准");
  assert.match(await page.getByTestId("mix-coverage").textContent(),/30 行 · 可判定 2 行 · 未知 28 行/);
  await click("预演混合主库","主库预演完成");
  await shot("joint");
  await click("Owner 确认发布混合主库","已发布混合主库");
  await click("分析与追溯");
  await click("按原锁重建混合主库","已核对原始输入锁");
  await label("定量指标").selectOption("population");
  await click("授权计算并准备正式分析","运行已冻结");
  await shot("locks");
  await click("Owner 确认运行混合分析","已提交正式分析确认");
  const result=await page.getByTestId("mixed-result").textContent();
  assert.match(result,/总行数 30 · 已知 2 · 未知 28 · 肯定数 1/);
  await page.reload();
  await load();
  await click("分析与追溯");
  await page.getByRole("button",{name:/读取运行 .*succeeded/}).click();
  await click("回查 C01 引文","已完成");
  const trace=page.getByTestId("mixed-trace");
  await trace.getByText("本月已开通政策服务窗口。",{exact:true}).waitFor();
  await click("试听 2000–3900 ms","已完成");
  await page.waitForFunction(()=>document.querySelector(".mix-card audio")?.currentTime>=2);
  await shot("trace");
  assert.ok(calls.every(row=>row[2]===200));
  await writeFile(join(out,"browser.json"),JSON.stringify({version:browser.version(),result,calls},null,2));
}catch(error){
  console.error(await page.locator(".notice").first().textContent({timeout:1500}).catch(()=>""));
  console.error("Last calls",calls.slice(-4));
  throw error;
}finally{await browser.close();}
