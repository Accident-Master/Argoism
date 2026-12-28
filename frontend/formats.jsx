import React, {useState} from "react";

const types = ["string", "integer", "decimal", "boolean", "float", "date"];

function display(value) {
  return JSON.stringify(value);
}

export function Formats({Field, api, act, busy, original, openSnapshot}) {
  const [file, setFile] = useState(null);
  const [staged, setStaged] = useState(null);
  const [name, setName] = useState(original ? original.name + " · 分析表" : "");
  const [note, setNote] = useState("");
  const [synthetic, setSynthetic] = useState(original?.synthetic ?? true);
  const [keys, setKeys] = useState("");
  const [sheet, setSheet] = useState("");
  const [header, setHeader] = useState(1);
  const [partition, setPartition] = useState("");
  const [overrides, setOverrides] = useState({});
  const [description, setDescription] = useState(null);
  const [preview, setPreview] = useState(null);
  const isWorkbook = file?.name.toLowerCase().endsWith(".xlsx");
  const isJSONL = file?.name.toLowerCase().endsWith(".jsonl");

  function update(set, value) {
    set(value);
    setPreview(null);
  }

  async function inspect() {
    let source = original ? {d0_snapshot_id: original.snapshot_id} : {file_token: staged};
    if (!original && !staged) {
      const form = new FormData();
      form.append("file", file);
      const {file_token} = await api("/uploads/stage?access_tier=A0&synthetic=" + synthetic, form);
      setStaged(file_token);
      source = {file_token};
    }
    const body = {...source, name: name.trim(), source_note: note.trim(), synthetic,
      options: {key_fields: keys.split(",").map(key => key.trim()).filter(Boolean),
        ...(sheet ? {sheet} : {}), ...(isWorkbook ? {header_row: Number(header)} : {}),
        ...(partition.trim() ? {partition_by: partition.trim()} : {}),
        types: Object.fromEntries(Object.entries(overrides).filter(([,type]) => type))}};
    const result = await api("/formats/import/preview", body);
    setDescription(result);
    setPreview(result.state === "ready" ? {body, hash:result.expected_hash} : null);
  }

  return <section className="panel" aria-label="多格式导入向导">
    <h2>{original ? "从 DTA 原件生成分析表" : "Excel、Parquet、JSONL 或 Stata"}</h2>
    {original ? <p>{original.name} · 原件 <code>{original.snapshot_id}</code></p> :
      <Field label="多格式源文件"><input type="file" accept=".xlsx,.parquet,.jsonl,.dta" disabled={busy}
        onChange={event => {
          setFile(event.target.files[0] || null); setStaged(null); setDescription(null); setPreview(null);
          setSheet(""); setHeader(1); setOverrides({});
        }}/></Field>}
    <div className="grid">
      <Field label="分析表名称"><input value={name} onChange={event => update(setName,event.target.value)}/></Field>
      <Field label="来源与使用权说明"><input value={note} onChange={event => update(setNote,event.target.value)}/></Field>
      <Field label="主键字段（逗号分隔）"><input value={keys} onChange={event => update(setKeys,event.target.value)}/></Field>
      <Field label="年度分区字段（可选）"><input value={partition} onChange={event => update(setPartition,event.target.value)}/></Field>
      <Field label="虚构样本"><input type="checkbox" checked={synthetic} disabled={busy || !!original}
        onChange={event => {update(setSynthetic,event.target.checked); setStaged(null);}}/></Field>
      {isWorkbook && <>
        <Field label="工作表"><select aria-label="工作表" value={sheet} onChange={event => update(setSheet,event.target.value)}>
          <option value="">请先读取工作表列表</option>
          {(description?.details?.sheets || []).map(value => <option key={value}>{value}</option>)}
        </select></Field>
        <Field label="表头所在行"><input type="number" min="1" max="50000" value={header}
          onChange={event => update(setHeader,event.target.value)}/></Field>
      </>}
    </div>
    <button disabled={busy || !(original || file) || !name.trim() || !note.trim() || (isWorkbook && !header)}
      onClick={() => act(inspect, "已读取导入预览")}>读取导入预览</button>
    {description && <div className="preview">
      <h3>导入预览</h3>
      <p>来源 {description.source.format} · SHA-256 <code>{description.source.sha256}</code></p>
      {description.state === "selection_required" && <p>选择工作表并填写主键后，再读取预览。</p>}
      {description.columns.length > 0 && <table><thead><tr>
        <th>字段</th><th>物理类型</th><th>空值数</th>{(isWorkbook || isJSONL) && <th>指定类型</th>}
      </tr></thead><tbody>{description.columns.map(column => <tr key={column.name}>
        <th scope="row">{column.name}</th><td>{column.encoding}</td><td>{column.null_count ?? "—"}</td>
        {(isWorkbook || isJSONL) && <td><select aria-label={column.name + " 类型"} value={overrides[column.name] || ""}
          onChange={event => update(setOverrides,{...overrides,[column.name]:event.target.value})}>
          <option value="">自动识别</option>{types.map(type => <option key={type}>{type}</option>)}
        </select></td>}
      </tr>)}</tbody></table>}
      {description.sample && <>
        <p>{description.row_count} 行 · 预览摘要 <code>{description.expected_hash}</code></p>
        <table><thead><tr><th>源行</th>{description.columns.map(col => <th key={col.name}>{col.name}</th>)}</tr></thead>
          <tbody>{description.sample.map(row => <tr key={row.row}><th scope="row">{row.row}</th>
            {description.columns.map(col => <td key={col.name}>{display(row.values[col.name])}</td>)}</tr>)}</tbody>
        </table>
        {!preview && <p>设置已更改，请重新读取预览。</p>}
      </>}
      <button className="primary" disabled={busy || !preview} onClick={() => act(async () => {
        const result = await api("/formats/import/confirm", {...preview.body, expected_hash:preview.hash},
          "POST", "format-confirm-" + preview.hash);
        await openSnapshot(result.snapshot_id);
      }, "Owner 已封存原件并发布分析表")}>Owner 确认并发布分析表</button>
    </div>}
  </section>;
}

export function FormatObjects({dictionary, result, inspect, busy}) {
  return <>
    <h3>分析表与原件</h3>
    <p>{dictionary.source_format} → Parquet · {dictionary.row_count} 行
      {dictionary.partition_by && " · 年度分区 " + dictionary.partition_by}</p>
    <p>原件快照 <code>{dictionary.input_snapshot_refs[0]?.snapshot_id}</code></p>
    <table><thead><tr><th>对象</th><th>年度</th><th>SHA-256</th></tr></thead><tbody>
      {dictionary.files.map(file => <tr key={file.logical_path}><td>{file.logical_path}</td>
        <td>{file.partition_value ?? "—"}</td><td><code>{file.sha256}</code></td></tr>)}
    </tbody></table>
    {dictionary.source_format === "dta" && <>
      <button disabled={busy} onClick={inspect}>读取原生 Stata 往返报告</button>
      {result && <pre aria-label="Stata 往返证据">{JSON.stringify(result,null,2)}</pre>}
    </>}
  </>;
}
