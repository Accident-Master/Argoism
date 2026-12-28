"""Version 3 local client. Pass a single restricted delegate, never a service or owner secret."""
import hashlib
import json
import secrets
from pathlib import Path
from urllib.parse import urlsplit
import uuid

import requests


def credential():
    token=secrets.token_urlsafe(32)
    return token,hashlib.sha256(token.encode()).hexdigest()


def package(name,version,source,*,description="",author="",license=""):
    """Construct a data-only local Python adapter manifest. Host imports no Python from the package."""
    manifest=dict(api=3,name=name,version=version,engine="Python",dependencies=["CPython","numpy","scipy"],
                  capabilities=["prepare","validate","execute","query","cancel","collect","replay"],
                  permissions=["projection.read","result.write"],adapter=source)
    if description:
        manifest["description"]=description
    if author:
        manifest["author"]=author
    if license:
        manifest["license"]=license
    return manifest


def runtime_package(name,version,engine,*,dependencies,program_filename,args,probe_args=None,
                    probe_pattern=None,executable=None,executable_env=None,executable_name=None,
                    output_mode="stdout_json",output_file=None,writable_work=False,
                    preamble=None,postamble=None,watch_files=None,description="",author="",license=""):
    """Construct a data-only standalone runtime provider manifest for SDK 3."""
    runtime=dict(program_filename=program_filename,args=list(args),
                 probe_args=list(probe_args or ["--version"]),output_mode=output_mode,
                 writable_work=bool(writable_work))
    if executable is not None:
        runtime["executable"]=executable
    if executable_env is not None:
        runtime["executable_env"]=executable_env
    if executable_name is not None:
        runtime["executable_name"]=executable_name
    if probe_pattern is not None:
        runtime["probe_pattern"]=probe_pattern
    if output_file is not None:
        runtime["output_file"]=output_file
    if preamble is not None:
        runtime["preamble"]=preamble
    if postamble is not None:
        runtime["postamble"]=postamble
    if watch_files is not None:
        runtime["watch_files"]=list(watch_files)
    manifest=dict(api=3,kind="runtime",name=name,version=version,engine=engine,
                  dependencies=list(dependencies),
                  capabilities=["prepare","validate","execute","query","cancel","collect","replay"],
                  permissions=["projection.read","result.write"],runtime=runtime)
    if description:
        manifest["description"]=description
    if author:
        manifest["author"]=author
    if license:
        manifest["license"]=license
    return manifest


class ResearchClient:
    def __init__(self,base,token,run):
        u=urlsplit(base)
        if u.scheme!="http" or u.hostname!="127.0.0.1" or u.path!="/api/v1" or u.username or u.query or u.fragment:
            raise ValueError("Use the local Argoism API")
        self.url=base+"/research-v3"
        self.run=str(uuid.UUID(run))
        self.http=requests.Session()
        self.http.trust_env=False
        self.http.headers.update(Authorization="Bearer "+token)

    def query(self):
        res=self.http.get(self.url+"/"+self.run,timeout=15,allow_redirects=False)
        res.raise_for_status()
        data=res.json()
        if "nodes" not in data:
            raise PermissionError("Pass a V3 delegate only")
        return data

    def prepare(self,node,source):
        scope=self.query()
        self.validate(scope,node,source)
        return dict(action="submit",run=self.run,node=node,source=source,design=scope["design"],
                    parent=scope["nodes"][node]["parent"]),str(uuid.uuid4())

    @staticmethod
    def validate(scope,node,source):
        if scope["tools"][node]["api"]!=3 or scope["nodes"][node]["state"] not in ("external","failed"):
            raise ValueError("Not accepting a submission")
        if not isinstance(source,str) or not 0<len(source)<=64000:
            raise ValueError("Invalid program")

    def execute(self,request):
        body,key=request
        if body["run"]!=self.run:
            raise ValueError("Wrong run")
        res=self.http.post(self.url,json=body,headers={"Idempotency-Key":key},timeout=15,allow_redirects=False)
        res.raise_for_status()
        return res.json()

    def replay(self,request):
        return self.execute(request)

    def cancel(self):
        return self.execute((dict(action="cancel",run=self.run),str(uuid.uuid4())))

    def collect(self):
        result=self.query()
        return {k:result[k] for k in ("phase","nodes","aggregate") if k in result}
