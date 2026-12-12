"""Build a standalone local viewer from the recorded experiment; no model calls."""
import json
from pathlib import Path

root = Path(__file__).resolve().parent
result = json.loads((root / "results.json").read_text(encoding="utf-8"))
ablation = root / "retrieval-ablation.json"
if ablation.exists():
    result["retrieval_ablation"] = json.loads(ablation.read_text(encoding="utf-8"))
page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>差旅审核 · 架构实验</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f4f5f7;color:#172333;font:16px/1.7 system-ui,sans-serif}main{max-width:1120px;margin:32px auto;padding:0 20px}h1{font-size:30px;margin:0}h2{font-size:20px;margin:0 0 12px}.sub{color:#5b6675}.cards,.columns{display:grid;grid-template-columns:1fr 1fr;gap:16px}.card,article{background:white;padding:20px;border-radius:12px;border:1px solid #dce1e8;margin:16px 0}nav{display:flex;flex-wrap:wrap;gap:8px;margin:20px 0}button{border:1px solid #ccd4e0;background:white;color:#22334b;padding:10px 14px;cursor:pointer;border-radius:8px;font:inherit}button.active{background:#173e68;color:white}.badge{display:inline-block;background:#edf2f7;border-radius:6px;padding:2px 10px;font-weight:650}.BLOCK{background:#ffe5e3;color:#9a2424}.PASS{background:#ddf3e4;color:#246139}.WARN{background:#fff0c9;color:#866100}.HUMAN_REVIEW{background:#e5e5ff;color:#4a3886}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.5 ui-monospace,monospace;background:#f2f4f7;padding:12px;max-height:440px;overflow:auto}.finding{border-top:1px solid #e0e5eb;padding-top:10px;margin-top:12px}blockquote{margin:8px 0;border-left:3px solid #8aa5c4;padding-left:10px;color:#526274}details{margin-top:16px}small{color:#586679}#ablation{border-left:4px solid #bc8132}@media(max-width:750px){.cards,.columns{grid-template-columns:1fr}main{margin:20px auto}h1{font-size:25px}}
</style><main><h1>差旅审核 · 让规则与模型各做擅长的事</h1>
<p class="sub">6个公开自造案例，同一模型、同一检索上下文。点击案例，比较控制流程、依据与真实返回。</p>
<div class="cards" id="metrics"></div><article id="ablation"></article>
<nav id="cases"></nav><p id="expected"></p><div class="columns" id="comparison"></div>
<article><h2>从这个实验学什么</h2><p>固定金额规则可以直接计算；需要解释的事由交给模型；每个结论引用材料。检索遗漏会让模型缺少判断条件，逐字引用存在也不保证论证正确。</p><p>这6例只用于找设计缺口，未使用独立盲测集。网页展示保存的真实运行结果，浏览本页不会调用模型。</p></article></main>
<script>
const data=__DATA__;
const escape=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const names={direct:'一次模型直审',layered:'规则先审＋局部模型'};
document.getElementById('metrics').innerHTML=Object.entries(names).map(([arm,name])=>{const m=data[arm];return `<div class="card"><h2>${name}</h2><b>${m.matched}/${m.cases} 状态匹配</b><br>${m.calls} 次模型请求 · ${m.total_tokens.toLocaleString()} tokens · ${m.seconds} 秒累计</div>`}).join('');
document.getElementById('cases').innerHTML=data.rows.map((r,i)=>`<button onclick="selectCase(${i})">${escape(r.case)}</button>`).join('');
function selectCase(i){
 const r=data.rows[i];document.querySelectorAll('nav button').forEach((b,j)=>b.classList.toggle('active',i===j));
 document.getElementById('expected').innerHTML=`预先写定的期望：<span class="badge ${r.expected}">${r.expected}</span>`;
 document.getElementById('comparison').innerHTML=Object.entries(names).map(([arm,name])=>{const v=r[arm];return `<article><h2>${name}</h2><span class="badge ${v.status}">${v.status}</span><p><small>${v.calls} 次请求 · ${v.seconds} 秒${v.calls===0?' · 硬规则短路':''}</small></p>${v.error?`<p>${escape(v.error)}</p>`:''}${v.findings.map(f=>`<div class="finding"><b>${escape(f.rule_id)} · ${escape(f.policy_clause_id)}</b><p>${escape(f.message)}</p><blockquote>${escape(f.policy_quote)}</blockquote></div>`).join('')}${v.response?`<details><summary>查看模型原始回答与用量</summary><pre>${escape(JSON.stringify(v.response,null,2))}</pre></details><details><summary>查看本次输入</summary><pre>${escape(JSON.stringify(v.messages,null,2))}</pre></details>`:''}</article>`}).join('');
}
const a=data.retrieval_ablation;document.getElementById('ablation').innerHTML=a?`<h2>一个值得讲的失败：检索到“包干”，却漏了金额标准</h2><p>包干超额案例最初模型输出 ${escape(a.before)}；补入 ENT-08 原文后，同模型输出 ${escape(a.after.status)}。这次复测单独保存，不计入上方原始对照。</p><details><summary>复测记录</summary><pre>${escape(JSON.stringify(a,null,2))}</pre></details>`:'<h2>检索与判断分别检查</h2><p>复测记录尚未生成。</p>';
selectCase(0);
</script></html>"""
(root / "report.html").write_text(page.replace("__DATA__", json.dumps(result, ensure_ascii=False).replace("<", "\\u003c")), encoding="utf-8")
print(root / "report.html")
