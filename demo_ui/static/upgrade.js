'use strict';
let executionMode='offline';
const runKey=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),byte=>byte.toString(16).padStart(2,'0')).join('');
function modeDisplay(){
  $('mode-offline').classList.toggle('selected',executionMode==='offline');
  $('mode-local').classList.toggle('selected',executionMode==='local');
  $('mode-offline').setAttribute('aria-pressed',String(executionMode==='offline'));
  $('mode-local').setAttribute('aria-pressed',String(executionMode==='local'));
  $('mode-bar').classList.toggle('live',executionMode==='local');
  $('private-banner').hidden=executionMode!=='local';
  $('model-label').textContent=executionMode==='local'?'本地 Qwen4-35B 实时推理':'StrictDecimal';
  $('mode').textContent='L1 异构解析 → L2 硬规则短路 → L3 制度检索与原文回查 → L4 幂等账本与补件续审';
}
function useOffline(){executionMode='offline';modeDisplay();$('local-status').textContent='规则引擎模式已启用，可继续提交与回放审核。'}
async function detectLocal(switchMode){
  if(busy)return;setBusy(true);$('local-status').textContent='正在探测本地服务的 /health 与 /status…';
  try{const state=await api('/api/local-llm/status');$('local-status').textContent=`${state.model} · ${state.online?'在线':'离线'} · ${state.idle===true?'空闲':state.idle===false?'忙碌':'状态未知'}。${state.message}`;if(switchMode)executionMode=state.ready?'local':'offline';modeDisplay()}
  catch(error){$('local-status').textContent=error.message;if(switchMode){executionMode='offline';modeDisplay()}}
  finally{setBusy(false)}
}
function showInference(result){
  const metric=result.llm||{state:'offline',calls:0};const local=result.execution_mode==='local';
  $('runtime').hidden=false;
  const usage=metric.usage;
  $('runtime').innerHTML=`${local?'<div class="private-banner">数据不出内网 · 本地 Qwen4-35B 实时推理</div>':'<strong>规则引擎 · BM25 检索 · 幂等账本</strong>'}
    <div class="runtime-grid">${local?`<span>模型 <strong>${esc(metric.model)}</strong></span><span>${result.replayed?'原请求调用':'本次调用'} <strong>${esc(metric.calls)}</strong></span><span>${result.replayed?'原请求推理':'推理请求耗时'} <strong>${Number(metric.seconds||0).toFixed(3)}s</strong></span>`:''}
    ${usage?`<span>输入 <strong>${esc(usage.prompt_tokens??'未返回')}</strong> tokens</span><span>输出 <strong>${esc(usage.completion_tokens??'未返回')}</strong> tokens</span><span>合计 <strong>${esc(usage.total_tokens??'未返回')}</strong> tokens</span>`:''}
    ${metric.estimated_tokens_per_second!=null?`<span>端到端估算 <strong>${esc(metric.estimated_tokens_per_second)}</strong> token/s</span>`:''}
    ${metric.decode_tokens_per_second!=null?`<span>引擎解码 <strong>${esc(metric.decode_tokens_per_second)}</strong> token/s</span>`:''}</div>
    ${result.replayed?'<p class="caption">幂等回放命中 · 复用已保存结果与原请求指标。</p>':''}
    ${metric.state==='skipped_hard_block'?'<p class="caption">L2 已拦截，未探测或请求模型。</p>':''}
    ${metric.estimated_tokens_per_second!=null?'<p class="caption">端到端估算 = 输出 token / 整个请求耗时（含预填充），与历史纯解码基准分别展示。</p>':''}
    ${local&&metric.state==='completed'?`<p class="caption">原文回查闸：${result.stages.l3.candidates.filter(item=>item.accepted).length} 条放行 / ${result.stages.l3.candidates.filter(item=>!item.accepted).length} 条拦截。</p>`:''}
    ${['unavailable','degraded'].includes(metric.state)?`<p class="bad">${esc(metric.message)}</p><button id="fallback-offline">一键切回离线</button>`:''}`;
  if($('fallback-offline'))$('fallback-offline').onclick=useOffline;
}
function renderReports(data){
  const ev=data.evaluation,h=ev.G2_hard_rules,c=ev.G3_citation_grounding,x=ev.G1_extraction,t=data.pytest,b=data.benchmark;
  $('evaluation-date').textContent=`${new Date(ev.evaluated_at).toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'})} · ${ev.n_claims} 单合成开发集 · ${ev.llm_calls} 次模型调用`;
  const metrics=[['硬违规拦截召回',`${h.detected_blocks}/${h.gold_blocks}`,`${(100*h.hard_block_recall).toFixed(2)}%`],['干净单误拦',`${h.false_blocks}/${h.gold_cleans}`,'仅统计误判为 BLOCK'],['引用原文回查',`${c.verified_findings}/${c.total_findings}`,'程序生成的确定性引用'],['XML 字段精确匹配',`${x.exact_matches}/${x.n_samples}`,'发票号码与开票日期'],['自动化测试通过',`${t.passed} 通过`,`${t.collected} 项收集 · ${t.skipped} 跳过 · ${t.failed} 失败 · 独立盲测集已封存`],['四态与旧金标一致',`${h.status_exact_matches}/${ev.n_claims}`,`${(h.status_exact_accuracy*100).toFixed(2)}%`]];
  $('eval-metrics').innerHTML=metrics.map(([label,value,note])=>`<div class="report-metric"><small>${esc(label)}</small><strong>${esc(value)}</strong><small>${esc(note)}</small></div>`).join('');
  $('eval-review').innerHTML=`<strong>硬违规漏拦 ${h.gold_blocks-h.detected_blocks}/${h.gold_blocks} 单</strong><p>${esc(data.r5_review)}</p><p class="benchmark-note">${ev.pending_supplement_claims}/${ev.n_claims} 单缺酒店水单；旧金标 40 张 PASS 均转人工待补件，干净单自动通过 0/40。引用回查只验证原文出处。</p>`;
  const range=values=>values.join('–');
  $('benchmark-body').innerHTML=`<h3>${esc(b.model)}</h3><p class="benchmark-note">${esc(b.hardware)}<br>${esc(b.engine)} · ${esc(b.date)} 实测</p><div class="benchmark-grid"><div class="report-metric"><small>日常配置 · 短任务解码</small><strong>${range(b.short_tokens_per_second)}</strong><small>token/s · 对比默认 llama.cpp 约 3×</small></div><div class="report-metric"><small>llama.cpp 默认同类任务</small><strong>${range(b.llama_tokens_per_second)}</strong><small>token/s · 两引擎输出长度不同</small></div><div class="report-metric"><small>近满窗口输入 · 三针${b.three_needles_passed?'全通':'待核对'}</small><strong>${b.context_tokens.toLocaleString('en-US')}</strong><small>tokens · 首次完整回答 ${b.first_answer_seconds}s</small></div><div class="report-metric"><small>连续追问 · 前缀复用</small><strong>${b.followup_seconds.toFixed(2)} <span class="unit">秒</span></strong><small>复用长输入后的追问耗时</small></div></div><p class="benchmark-note">资料整理、代码与金额汇总实际任务为 ${range(b.actual_tokens_per_second)} token/s。短任务速度与近满窗口首答时间采用各自实测口径。</p><div class="review-note"><strong class="good">面向 ToB 财务：内网处理 + 复用消费级硬件</strong><p>本地部署时，报销数据 100% 留在内网；复用 6GB 显存笔记本，降低部署成本，无云模型按量费用。公网沙箱使用合成案例体验审核流程。</p></div>`;
  $('report-sources').innerHTML=data.sources.map(source=>`<a target="_blank" rel="noopener" href="${esc(source.url)}">${esc(source.name)}${source.bundled?'（随包副本）':''} ↗</a>`).join('');
}
$('mode-offline').onclick=useOffline;
$('mode-local').onclick=()=>detectLocal(true);
$('detect-local').onclick=()=>detectLocal(false);
$('reset-ledger').onclick=()=>action(async()=>{await api('/api/ledger/reset',{method:'POST',body:JSON.stringify({confirm:'RESET_DEMO_LEDGER'})});stopPlayback();current=null;lastRequest=null;faultChecks=null;$('result-title').textContent='演示账本已重置';$('result-badge').innerHTML='<span class="badge neutral">待试跑</span>';$('result-meta').textContent='选择左侧案例开始新演示';$('timing').textContent='等待输入';$('stage-content').innerHTML='<div class="empty"><h3>演示记录已清空</h3><p>案例、规则与实验报告保留，可继续试跑。</p></div>';$('ledger-content').innerHTML='<p class="muted">暂无审计记录</p>';$('runtime').hidden=true;$('reset-confirm').open=false;await refreshHistory();syncActions()});
modeDisplay();
