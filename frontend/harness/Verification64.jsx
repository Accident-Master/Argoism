import React from "react";

export function EvidenceCheck({result}){
  const pass=result.ok===true;
  const fields=[["文件",result.files_ok],["数值",result.numeric_ok],["冻结身份",result.identity_ok],["备忘录",result.memo_ok]];
  return <div role={pass?"status":"alert"}>
    <strong>总体核验{pass?"通过":"未通过"}</strong>
    <span>　{fields.map(([label,value])=>label+(value===true?"通过":"未通过")).join(" · ")}</span>
    <details>
      <summary>核对范围</summary>
      <p>{result.verified_files}/{result.total_manifest_files} 文件 · 矩阵 {result.matrix_items}/50 项 · 未重新估计</p>
      {result.error&&<p>{result.error}</p>}
      {result.limitations?.map(text=><p key={text}>{text}</p>)}
    </details>
  </div>;
}
