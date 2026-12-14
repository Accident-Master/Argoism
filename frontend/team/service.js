// Separate from the personal console. Never persist membership or task credentials.
export function service(token) {
  return async function request(path="/team",body,key) {
    const headers={Authorization:"Bearer "+token.trim()};
    const options={headers};
    if(body!==undefined){
      options.method="POST";
      options.body=JSON.stringify(body);
      headers["Content-Type"]="application/json";
      headers["Idempotency-Key"]=key||body?.idempotency_key||crypto.randomUUID();
    }
    const response=await fetch("/api/v1"+path,options);
    const result=await response.json();
    if(!response.ok) throw Error(result.error_code+" · "+result.message);
    return result;
  }
}
export const roles={owner:"负责人",researcher:"研究成员",assistant:"研究助理",reviewer:"审核人员",human:"成员任务",agent:"受托 Agent"};
export const states={open:"进行中",submitted:"已提交",completed:"已完成",cancelled:"已撤销",approved:"已同意",rejected:"已退回"};
