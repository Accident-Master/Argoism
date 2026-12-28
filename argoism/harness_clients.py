"""Explicit client boundaries. Only the provider adapter reads its own credential."""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit

import requests
from argoism.core import canonical, sha
from argoism.study_service import require

# Consume the service credential once so it cannot be inherited by child tools.
_PROVIDER_KEY=os.environ.pop("DEEPSEEK_API_KEY",None)


def configured():
    return bool(_PROVIDER_KEY)


CAPS={
    "local":"本机规则调度 · 纯计算可重启",
    "model":"离线 Qwen · 三个模型子代理从获准诊断工具中各选一项。仅本机匿名计数。",
    "managed":"托管进程 · 本地策略客户端，可观察启动、工具、退出及取消",
    "external":"外部 MCP · 只观察授权工具请求，不控制客户端或读取其内部活动",
    "deepseek":"DeepSeek · 可见回复和工具事件，发出后停止不能保证免计费",
}


def pricing():
    model=os.getenv("ARGOISM_DS_MODEL","deepseek-flash")
    url=os.getenv("ARGOISM_DS_URL","https://api.deepseek.com/chat/completions")
    parsed=urlsplit(url)
    require(parsed.scheme=="https" and parsed.netloc=="api.deepseek.com" and
            parsed.path in ("/chat/completions","/v1/chat/completions") and not parsed.query and not parsed.fragment,"服务地址不受信")
    rates={"deepseek-flash":[0.3,1.2],"deepseek-v4-pro":[1.32,3.96]}
    require(model in rates,"模型未登记，无法核定费用")
    base=rates[model]
    costs=[max(v,float(os.getenv(k,v))) for k,v in zip(["ARGOISM_DS_INPUT","ARGOISM_DS_OUTPUT"],base)]
    import math
    return dict(model=model,url=url,rates=costs,max_tokens=512,per_call=math.ceil(12000*costs[0]+512*costs[1]))


def deepseek(plan,previous,summary,emit,cancel):
    rate=plan["provider"]
    require(rate==pricing(),"模型或费率变化")
    key=_PROVIDER_KEY
    require(key,"尚未在服务环境配置 DEEPSEEK_API_KEY")
    messages=[dict(role="user",content="虚构 A0。请调用 run_plan 一次执行已批准的有限选择与目标权重分析。收到结果后用中文简述识别局限，不臆测因果。")]
    tools=[dict(type="function",function=dict(name="run_plan",description="Execute the frozen DAG",
            parameters=dict(type="object",properties={},additionalProperties=False)))]
    if previous:
        messages.extend([previous["message"],dict(role="tool",tool_call_id=previous["message"]["tool_calls"][0]["id"],content=canonical(summary))])
    body=dict(model=rate["model"],messages=messages,tools=tools,tool_choice="none" if previous else "required",
              stream=True,stream_options={"include_usage":True},thinking={"type":"disabled"},max_tokens=rate["max_tokens"])
    require(len(canonical(body).encode())<=8192,"上下文超过预算")
    response=""
    tool={"id":"","type":"function","function":{"name":"","arguments":""}}
    usage=None
    model=None
    published=0
    finish=None
    with requests.Session() as client:
        client.trust_env=False
        with client.post(rate["url"],headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"},data=canonical(body).encode(),
                stream=True,timeout=(7,15),allow_redirects=False) as stream:
            if stream.status_code!=200:
                raise ValueError(f"供应商 HTTP {stream.status_code}，请核对授权、余额及模型。未自动重试")
            for line in stream.iter_lines(chunk_size=1):
                if cancel():
                    raise InterruptedError()
                if not line.startswith(b"data:"):
                    continue
                data=line[5:].strip()
                if data==b"[DONE]":
                    break
                pkt=json.loads(data)
                model=pkt.get("model") or model
                usage=pkt.get("usage") or usage
                for choice in pkt.get("choices",[]):
                    finish=choice.get("finish_reason") or finish
                    delta=choice.get("delta",{})
                    response+=delta.get("content") or ""
                    if len(response)-published>=12:
                        emit("stream",response[published:].replace(key,"[已隐藏]"))
                        published=len(response)
                    for fragment in delta.get("tool_calls") or []:
                        require(fragment["index"]==0,"重复工具请求已拦截")
                        tool["id"]+=fragment.get("id") or ""
                        for k in tool["function"]:
                            tool["function"][k]+=fragment.get("function",{}).get(k) or ""
    require(usage and model,"计量未知，停止并对账")
    if len(response)>published:
        emit("stream",response[published:].replace(key,"[已隐藏]"))
    message=dict(role="assistant",content=response.replace(key,"[已隐藏]"))
    if not previous:
        require(finish=="tool_calls" and tool["id"] and tool["function"]["name"]=="run_plan"
                and json.loads(tool["function"]["arguments"])=={},"模型未正确请求授权工具")
        message["tool_calls"]=[tool]
    else:
        require(finish=="stop" and response,"未收到完整报告摘要")
    estimate=(usage["prompt_tokens"]*rate["rates"][0]+usage["completion_tokens"]*rate["rates"][1])/1e6
    require(estimate<=rate["per_call"]/1e6,"供应商用量异常，请对账")
    return dict(message=message,model=model,usage=usage,estimated_usd_upper=estimate,billed_usd=None,
                request_sha256=sha(canonical(body).encode()),feedback=summary)


def isolated(script,payload,cancel,emit):
    env={k:v for k,v in os.environ.items() if k.upper() in {"SYSTEMROOT","TEMP","TMP","WINDIR","ARGOISM_LEAN","PATH","USERPROFILE","APPDATA","LOCALAPPDATA","PROGRAMFILES"}}
    with tempfile.TemporaryDirectory() as folder:
        proc=subprocess.Popen([sys.executable,"-I","-X","utf8",str(Path(__file__).with_name(script))],
            env=env,cwd=folder,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        lines=queue.Queue()
        def listen():
            for line in proc.stdout:
                lines.put(json.loads(line))
        reader=threading.Thread(target=listen,daemon=True)
        reader.start()
        result=None
        try:
            emit("spawn",str(proc.pid))
            proc.stdin.write(canonical(payload).encode()+b"\n")
            proc.stdin.flush()
            if script!="harness_client.py":
                proc.stdin.close()
            while reader.is_alive() or not lines.empty():
                if cancel():
                    raise InterruptedError()
                try:
                    obj=lines.get(timeout=.05)
                except queue.Empty:
                    continue
                if "event" in obj:
                    emit("client",obj["event"])
                    if obj["event"]=="tools.call run_plan":
                        if cancel():
                            raise InterruptedError()
                        proc.stdin.write(b'{"accepted":true}\n')
                        proc.stdin.close()
                else:
                    result=obj
            require(proc.wait(2)==0 and result,"客户端无有效返回")
            if "failure" in result:
                raise ValueError(result["failure"])
            return dict(result,pid=proc.pid,exit_code=0)
        finally:
            if proc.poll() is None:
                import psutil
                try:
                    for child in psutil.Process(proc.pid).children(recursive=True):
                        try:
                            child.kill()
                        except psutil.NoSuchProcess:
                            pass
                except psutil.NoSuchProcess:
                    pass
                proc.kill()
                proc.wait()
            reader.join(2)
            emit("exit",str(proc.returncode))
