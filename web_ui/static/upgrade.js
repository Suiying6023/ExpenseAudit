'use strict';

const $ = id => document.getElementById(id);
if (window.location.port === '8790' && $('portal-link')) $('portal-link').href = 'http://127.0.0.1:8782/#/portal';
const basePrefix = window.location.pathname.startsWith('/audit') ? '/audit' : '';
const apiUrl = path => basePrefix + (path.startsWith('/') ? path : '/' + path);
const wsUrl = path => (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + apiUrl(path);
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, character => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[character]));
const jsonHtml = value => escapeHtml(JSON.stringify(value, null, 2));
const statusNames = {PASS: '通过', WARN: '需审批', BLOCK: '已驳回', HUMAN_REVIEW: '待人工复核', NA: '不适用', APPROVED: '通过', REJECTED: '已驳回'};
const statusClasses = {PASS: 'pass', WARN: 'warn', BLOCK: 'block', HUMAN_REVIEW: 'review', APPROVED: 'pass', REJECTED: 'block'};
const fieldNames = {
  invoice_number: '发票号码', invoice_type: '发票类型', issue_date: '开票 / 结账日期',
  buyer_name: '购买方抬头', buyer_tax_id: '购买方税号', seller_name: '销售方名称',
  seller_tax_id: '销售方税号', items: '开票项目', amount_without_tax: '不含税金额',
  tax_amount: '税额', total_amount: '价税合计 / 实付金额', total_in_words: '金额大写',
  merchant: '酒店名称', amount: '费用明细金额', claimed_total: '申报总额', purpose: '出差事由'
};
let cases = [];
let runs = [];
let jobs = [];
let selected = null;
let selectedRun = null;
let selectionVersion = 0;
let jobPoll = null;
let jobsReading = false;
let jobsRefreshPending = false;
let jobSocket = null;
let ingestIndex = 0;
const stageStatuses = {pending: '等待中', running: '进行中', done: '已完成', skipped: '已跳过'};
let current = null;
let activeTab = 'materials';
let busy = false;
let busyTimer = null;
let recentModel = null;
let authRole = 'owner';

function badge(status) {
  return '<span class="badge ' + (statusClasses[status] || 'neutral') + '">' + escapeHtml(statusNames[status] || status) + '</span>';
}
function money(value) {
  return Number(value).toLocaleString('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
}
function timestamp(value) {
  return value ? new Date(value).toLocaleString('zh-CN', {hour12: false}) : '—';
}
function feedback(message, error = false) {
  $('feedback').hidden = !message;
  $('feedback').textContent = message;
  $('feedback').classList.toggle('error', error);
}
async function api(path, options = {}) {
  const response = await fetch(apiUrl(path), {...options, headers: {'Content-Type': 'application/json', ...options.headers}});
  if (response.status === 401) {
    window.location.assign('/?next=/audit/');
    const error = new Error('需要重新登录');
    error.status = 401;
    throw error;
  }
  const data = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map(item => item.msg).join('；') : data.detail;
    const error = new Error(detail || '请求未完成（' + response.status + '）');
    error.status = response.status;
    throw error;
  }
  return data;
}
function syncControls() {
  const running = jobs.some(job => job.run_id === selectedRun && job.state === 'RUNNING');
  document.querySelectorAll('#claim-form input, #claim-form textarea, #review-form input, #review-form textarea, #fake-quote, #idempotency, #reset-ledger').forEach(element => { element.disabled = busy; });
  $('save-claim').disabled = busy || !selected || running;
  $('rerun-claim').disabled = busy || running;
  $('rerun-claim').hidden = !selected || running;
  $('ingest-claim').disabled = busy;
  const latest = current && current.ledger.is_latest;
  $('approve').disabled = busy || !latest;
  $('reject').disabled = busy || !latest;
  $('supplement').disabled = busy || !latest;
}
async function perform(operation, {button = null, label = '处理中…', detail = false} = {}) {
  if (busy) return;
  busy = true;
  feedback('');
  const oldLabel = button?.innerHTML;
  if (button) { button.innerHTML = '<span class="live-pulse" aria-hidden="true"></span> ' + escapeHtml(label); button.disabled = true; }
  $('claim-detail').setAttribute('aria-busy', String(detail));
  if (detail) {
    const started = performance.now();
    $('loading-state').hidden = false;
    $('loading-text').textContent = label;
    $('loading-time').textContent = '0 秒';
    busyTimer = setInterval(() => { $('loading-time').textContent = ((performance.now() - started) / 1000).toFixed(1) + ' 秒'; }, 100);
  }
  syncControls();
  try {
    await operation();
  } catch (error) {
    feedback(error.message, true);
    if (detail && !current) {
      $('result-status').innerHTML = badge('预审未完成');
      $('detail-content').innerHTML = '<div class="notice block">预审未完成：' + escapeHtml(error.message) + '。请重新选择单据或保存后重审。</div>';
    }
    if (error.status === 409 && current) {
      try {
        current = await api('/api/runs/' + encodeURIComponent(current.run_id));
        renderReview();
      } catch (refreshError) {
        feedback(error.message + '；' + refreshError.message, true);
      }
    }
  } finally {
    busy = false;
    clearInterval(busyTimer);
    $('loading-state').hidden = true;
    $('claim-detail').setAttribute('aria-busy', String(jobs.some(job => job.run_id === selectedRun && job.state === 'RUNNING')));
    if (button) { button.innerHTML = oldLabel; button.disabled = false; }
    syncControls();
  }
}
function setPage(page) {
  $('workbench').hidden = page !== 'workbench';
  $('monitor').hidden = page !== 'monitor';
  document.querySelectorAll('[data-page]').forEach(button => {
    const active = button.dataset.page === page;
    button.classList.toggle('active', active);
    if (active) button.setAttribute('aria-current', 'page'); else button.removeAttribute('aria-current');
  });
}
function renderQueue() {
  const records = [...jobs.filter(job => !job.maintenance && !job.result?.maintenance), ...runs.filter(run => !jobs.some(job => job.run_id === run.run_id))]
    .filter((record, index, records) => records.findIndex(item => item.claim_number === record.claim_number) === index);
  const entries = [...records.map(record => ({item: cases.find(item => item.id === record.case_id), record})), ...cases.filter(item => !records.some(record => record.case_id === item.id)).map(item => ({item, record: null}))].filter(entry => entry.item);
  $('queue-count').textContent = entries.length + ' 张';
  const focused = document.activeElement?.dataset.queue;
  $('claim-list').innerHTML = entries.map(({item, record}) => {
    const key = record?.run_id || 'case:' + item.id;
    const active = selectedRun ? selectedRun === key : selected === item.id && !record;
    const label = record?.state === 'RUNNING' ? '<span class="job-label"><span class="live-pulse" aria-hidden="true"></span>' + escapeHtml(jobLabel(record)) + ' ' + record.elapsed_seconds.toFixed(1) + 's</span>' : record?.state === 'FAILED' ? badge('预审未完成') : record ? badge(record.result?.verdict.status || record.status) : '<span class="muted small">待接入</span>';
    return '<button type="button" class="claim-row ' + (active ? 'active ' : '') + (record?.state === 'RUNNING' ? 'running' : '') + '" data-queue="' + escapeHtml(key) + '" data-case="' + escapeHtml(item.id) + '" aria-pressed="' + active + '">' +
      '<div class="claim-row-top"><span class="claim-no numeric">' + escapeHtml(record?.claim_number || item.number) + '</span>' + label + '</div>' +
      '<span class="claim-person">' + escapeHtml(item.employee.name) + '</span><div class="claim-department">' + escapeHtml(item.employee.department) + ' · ' + escapeHtml(item.employee.employee_id) + '</div>' +
      '<div class="claim-row-bottom"><span class="claim-route">' + escapeHtml(item.trip.origin_city) + ' → ' + escapeHtml(item.trip.destination_city) + '</span><span class="amount">¥' + money(record?.result?.claim.claimed_total ?? record?.claimed_total ?? item.defaults.claimed_total) + '</span></div></button>';
  }).join('');
  $('claim-list').querySelectorAll('[data-case]').forEach(button => {
    button.onclick = () => selectClaim(button.dataset.case, button.dataset.queue).catch(error => feedback(error.message, true));
    if (button.dataset.queue === focused) button.focus({preventScroll: true});
  });
  syncControls();
}
function fillForm(values) {
  for (const [name, value] of Object.entries(values)) {
    const input = $('claim-form').elements.namedItem(name);
    if (input) input.value = value;
  }
}
function renderFacts(claim, version, elapsed) {
  $('claim-facts').innerHTML = [
    ['申报总额', '¥' + money(claim.claimed_total)],
    ['行程起止', claim.trip.start_date + ' — ' + claim.trip.end_date],
    ['材料版本', version],
    ['预审耗时', elapsed]
  ].map(([label, value]) => '<div><span>' + label + '</span><strong class="numeric">' + escapeHtml(value) + '</strong></div>').join('');
}
function prepareCase(caseId, runId = null) {
  selectionVersion += 1;
  selected = caseId;
  selectedRun = runId;
  current = null;
  const item = cases.find(record => record.id === caseId);
  fillForm(item.defaults);
  $('edit-caption').textContent = item.name;
  $('claim-number').textContent = item.number;
  $('result-title').textContent = item.name;
  $('employee-meta').textContent = item.employee.department + ' · ' + item.employee.employee_id + ' · ' + item.trip.origin_city + ' → ' + item.trip.destination_city;
  $('result-status').innerHTML = badge('预审中');
  renderFacts({claimed_total: item.defaults.claimed_total, trip: item.trip}, 'v1', '计时中');
  $('detail-content').innerHTML = '<div class="empty-state"><h3>预审正在后台执行</h3><p>可切换查看其他单据，阶段进度将在上方更新。</p></div>';
  $('job-progress').hidden = true;
  $('review-comment').value = '';
  renderQueue();
  renderReview();
}
async function auditCase(caseId, overrides = {}) {
  prepareCase(caseId);
  fillForm({...cases.find(item => item.id === caseId).defaults, ...overrides});
  const version = selectionVersion;
  const job = await api('/api/claims/ingest', {method: 'POST', body: JSON.stringify({case_id: caseId, overrides, mode: $('engine').value})});
  jobs = [job, ...jobs.filter(item => item.run_id !== job.run_id)];
  if (version === selectionVersion) { selectedRun = job.run_id; showJob(job); }
  renderQueue();
  await refreshJobs();
}
function jobLabel(job) {
  const stage = job.stages.find(stage => stage.status === 'running');
  return stage ? ({l1: '票据解析中', l2: '规则校验中', l3: '条款复核中', l4: '结论入账中'})[stage.id] : '预审启动中';
}
function showJob(job) {
  $('claim-number').textContent = job.claim_number;
  $('result-status').innerHTML = badge(job.state === 'FAILED' ? '预审未完成' : '预审中');
  $('claim-detail').setAttribute('aria-busy', String(job.state === 'RUNNING'));
  const active = job.stages.find(stage => stage.status === 'running');
  $('job-progress').hidden = false;
  $('job-progress').innerHTML = (job.state === 'RUNNING' ? '<div class="scan-progress" aria-hidden="true"></div>' : '') +
    '<div class="job-progress-header"><span>' + (job.state === 'RUNNING' ? '<span class="live-pulse" aria-hidden="true"></span> 自动预审进行中' : '预审未完成') + '</span><span class="numeric">已耗时 ' + job.elapsed_seconds.toFixed(1) + ' 秒</span></div>' +
    '<ol class="stage-steps">' + job.stages.map((stage, index) => '<li class="stage-step ' + stage.status + '"><strong>' + (index + 1) + '. ' + escapeHtml(stage.name) + '</strong><span>' + stageStatuses[stage.status] + '</span></li>').join('') + '</ol>' +
    '<p class="stage-note">' + escapeHtml(job.error || active?.note || '收单已接入，正在启动预审…') + '</p>';
  syncControls();
}
async function selectClaim(caseId, key) {
  const job = jobs.find(job => job.run_id === key);
  if (job?.state === 'RUNNING' || job?.state === 'FAILED') {
    prepareCase(caseId, key);
    showJob(job);
  } else if (!key.startsWith('case:')) {
    await loadRun(key);
  } else {
    await auditCase(caseId);
  }
}
async function ingestClaim() {
  const item = cases.find(item => item.id === selected) || cases[ingestIndex++ % cases.length];
  if (item) await auditCase(item.id);
}
async function refreshJobs() {
  if (jobsReading) { jobsRefreshPending = true; return; }
  jobsReading = true;
  clearTimeout(jobPoll);
  jobPoll = null;
  let failed = false;
  try {
    jobs = (await api('/api/jobs')).jobs;
    const job = jobs.find(job => job.run_id === selectedRun);
    if (job?.state === 'DONE' && current?.run_id !== job.run_id) {
      const version = selectionVersion;
      const result = await api('/api/runs/' + encodeURIComponent(job.run_id));
      if (version === selectionVersion && selectedRun === job.run_id) {
        showResult(result);
        $('detail-content').classList.add('result-arrival');
      }
    } else if (job && job.state !== 'DONE') {
      showJob(job);
    } else if (!selected && jobs.length) {
      const latest = jobs[0];
      if (latest.state === 'DONE') await loadRun(latest.run_id);
      else { prepareCase(latest.case_id, latest.run_id); showJob(latest); }
    }
    const completed = jobs.some(job => job.state === 'DONE' && !runs.some(run => run.run_id === job.run_id));
    if (completed) await refreshHistory();
    renderQueue();
  } catch (error) {
    failed = true;
    feedback(error.message, true);
  } finally {
    jobsReading = false;
    if (jobsRefreshPending) { jobsRefreshPending = false; await refreshJobs(); }
    else if (!failed && jobs.some(job => job.state === 'RUNNING')) jobPoll = setTimeout(refreshJobs, 400);
  }
}
function connectJobNotifications() {
  if (jobSocket && [WebSocket.OPEN, WebSocket.CONNECTING].includes(jobSocket.readyState)) return;
  jobSocket = new WebSocket(wsUrl('/api/jobs/notifications'));
  jobSocket.onmessage = () => { refreshJobs(); };
  jobSocket.onerror = () => { feedback('收单通知连接未建立，可点击刷新读取任务。', true); };
}
function showResult(result) {
  current = result;
  selected = result.case_id;
  selectedRun = result.run_id;
  $('loading-state').hidden = true;
  $('job-progress').hidden = true;
  $('claim-detail').setAttribute('aria-busy', 'false');
  const claim = result.claim;
  $('claim-number').textContent = result.claim_number || cases.find(item => item.id === selected)?.number || result.claim_id;
  $('result-title').textContent = result.case_name;
  $('employee-meta').textContent = claim.employee.department + ' · ' + claim.employee.employee_id + ' · ' + claim.trip.origin_city + ' → ' + claim.trip.destination_city;
  $('result-status').innerHTML = badge(result.verdict.status);
  renderFacts(claim, 'v' + result.verdict.material_version, result.replayed ? '复用历史结果' : result.elapsed_ms.toLocaleString('zh-CN') + ' ms');
  if (['local', 'cloud'].includes(result.execution_mode) && result.llm.calls > 0) {
    recentModel = result;
    renderModelUsage();
  }
  fillForm({
    amount: claim.expense_lines[0].amount, claimed_total: claim.claimed_total,
    days: Math.round((Date.parse(claim.trip.end_date) - Date.parse(claim.trip.start_date)) / 86400000) + 1,
    company_name: claim.company.name, tax_id: claim.company.tax_id, purpose: claim.trip.purpose,
    submitted_at: claim.submitted_at
  });
  $('edit-caption').textContent = result.case_name;
  renderDetail();
  renderReview();
  renderQueue();
}
function fieldGrid(fields) {
  return '<dl class="field-grid">' + Object.entries(fields).map(([name, value]) => '<dt>' + escapeHtml(fieldNames[name] || name) + '</dt><dd class="numeric ' + (['amount', 'claimed_total', 'total_amount', 'tax_amount', 'amount_without_tax'].includes(name) ? 'money' : '') + '">' + escapeHtml(value) + '</dd>').join('') + '</dl>';
}
function rawDetails(label, value) {
  return '<details class="raw-record"><summary>' + escapeHtml(label) + '</summary><pre>' + (typeof value === 'string' ? escapeHtml(value) : jsonHtml(value)) + '</pre></details>';
}
function materialsView() {
  const pending = current.verdict.pending_materials || [];
  let html = pending.length ? '<div class="notice warn">待补材料：' + escapeHtml(pending.map(item => item.description).join('、')) + '。请在右侧补充酒店水单并续审。</div>' : '';
  html += '<section class="section-block"><h3>报销申请</h3>' + fieldGrid({
    buyer_name: current.claim.company.name, buyer_tax_id: current.claim.company.tax_id,
    purpose: current.claim.trip.purpose, amount: current.claim.expense_lines[0].amount,
    claimed_total: current.claim.claimed_total
  }) + '</section>';
  html += current.stages.l1.documents.map(document => {
    const title = document.source_kind === 'einvoice_xml' ? '住宿费电子发票' : document.source_kind === 'receipt_ocr' ? '酒店结账水单' : '伙食补助申请';
    return '<section class="section-block"><div class="document-heading"><h3>' + title + '</h3><span class="muted small">' + escapeHtml(document.source) + '</span></div>' +
      fieldGrid(document.fields) + '<h3 style="margin-top:16px">原文核对项</h3><div class="table-scroll"><table><thead><tr><th>核对字段</th><th>原文内容</th><th>结果</th></tr></thead><tbody>' +
      document.anchors.map(anchor => '<tr><td>' + escapeHtml(fieldNames[anchor.field] || anchor.field) + '</td><td class="numeric">' + escapeHtml(anchor.text) + '</td><td>' + badge(anchor.matched ? '已匹配' : '需核对') + '</td></tr>').join('') +
      '</tbody></table></div>' + rawDetails(document.source_kind === 'einvoice_xml' ? '查看原始 XML' : document.source_kind === 'receipt_ocr' ? '查看原始 OCR 文本' : '查看报销申请原文', document.raw_text) +
      (document.source_kind === 'receipt_ocr' ? '<p class="small muted">水单字段来自配套本地材料的 OCR 文本核对。</p><a href="' + apiUrl('/static/statement.svg') + '" target="_blank" rel="noopener">查看酒店水单原件</a>' : '') + '</section>';
  }).join('');
  return html;
}
function rulesView() {
  const priority = {BLOCK: 4, HUMAN_REVIEW: 3, WARN: 2, PASS: 1, NA: 0};
  const rules = [...current.stages.l2.rules].sort((a, b) => (b.findings.length ? priority[b.status] : 0) - (a.findings.length ? priority[a.status] : 0));
  return (current.stages.l2.short_circuited ? '<div class="notice block">已发现明确违规，单据已驳回。条款复核未执行。</div>' : '') +
    '<div class="table-scroll"><table class="rules-table"><thead><tr><th>规则项</th><th>核查说明与制度依据</th><th>结果</th></tr></thead><tbody>' +
    rules.map(rule => '<tr class="' + (rule.findings.length ? 'hit-' + statusClasses[rule.status] : '') + '"><td><span class="rule-id">' + escapeHtml(rule.id) + '</span><span class="rule-name">' + escapeHtml(rule.name) + '</span></td><td>' +
      escapeHtml(rule.detail) + rule.findings.map(finding => '<blockquote>§' + escapeHtml(finding.policy_clause_id) + '：' + escapeHtml(finding.policy_body || finding.policy_quote) + '</blockquote>').join('') +
      '</td><td>' + badge(rule.status) + '</td></tr>').join('') +
    '</tbody></table></div><div class="calculation-list">' + current.stages.l2.calculations.map(item => '<div><span>' + escapeHtml(item.label) + '</span><span class="numeric">' + escapeHtml(item.expression) + ' = ' + escapeHtml(item.result) + '</span></div>').join('') + '</div>';
}
function policyView() {
  const stage = current.stages.l3;
  if (stage.skipped) return '<div class="notice block">规则校验已驳回此单，条款复核未执行。</div>';
  const candidates = stage.candidates;
  const rejected = candidates.some(candidate => !candidate.accepted);
  const unavailable = ['local', 'cloud'].includes(current.execution_mode) && current.llm.state !== 'completed';
  let html = '<div class="document-heading"><h3>条款复核结论</h3>' + badge(rejected || unavailable ? 'HUMAN_REVIEW' : stage.findings.length ? current.verdict.status : 'PASS') + '</div>';
  html += '<div class="notice ' + (rejected || unavailable ? 'review' : '') + '"><p>制度原文核对：' + (rejected ? '已拦截转人工。引用未通过原文或审核权限核对。' : unavailable ? '已转人工。本次模型复核未完成。' : '通过。' + (candidates.length ? '引用均与制度原文匹配。' : '本次无新增条款问题。')) + '</p>';
  if (unavailable) html += '<p>' + escapeHtml(current.llm.message) + '</p>';
  html += '</div>';
  html += candidates.length ? candidates.map(candidate => '<article class="policy-finding"><div class="record-top"><strong>§' + escapeHtml(candidate.policy_clause_id) + '</strong>' + badge(candidate.accepted ? candidate.severity : 'HUMAN_REVIEW') + '</div><p>' + escapeHtml(candidate.message) + '</p><blockquote>' + escapeHtml(candidate.policy_quote) + '</blockquote><p class="muted small">' + (candidate.accepted ? '制度原文已匹配' : '已拦截转人工') + '</p><details><summary>查看制度条款全文</summary><p>' + escapeHtml(candidate.policy_body || '未找到对应制度条款。') + '</p></details></article>').join('') : '<p class="muted">未发现需补充的软规则事项。</p>';
  if (['local', 'cloud'].includes(current.execution_mode)) {
    html += '<section class="section-block"><h3>本次推理消耗</h3>' + modelUsageTable(current.llm) + '</section>';
  }
  return html;
}
function recordsView() {
  const ledger = current.ledger;
  let html = '<div class="notice"><p>当前材料版本：v' + current.verdict.material_version + (ledger.is_latest ? '（最新版本）' : '（历史版本）') + '</p><p>' +
    (current.replayed ? '本次复用了已保存的历史预审结果。' : '本次执行了单据预审并保存结果。') + '</p></div>';
  if (current.parent_run_id) html += '<div class="record-row"><span>从上一材料版本补件续审</span> <button type="button" class="text-button" data-history="' + escapeHtml(current.parent_run_id) + '">查看上一版本</button></div>';
  html += '<div class="record-row"><div class="record-top"><strong>预审结论 · v' + current.verdict.material_version + '</strong>' + badge(current.verdict.status) + '</div></div>';
  html += ledger.human_reviews.map(review => '<div class="record-row"><div class="record-top"><strong>' + escapeHtml(review.reviewer) + '</strong>' + badge(review.decision) + '</div><p>' + escapeHtml(review.comment) + '</p><p class="muted small numeric">' + escapeHtml(timestamp(review.reviewed_at)) + '</p></div>').join('');
  html += ledger.supplements.map(item => '<div class="record-row"><div class="record-top"><button type="button" class="text-button" data-history="' + escapeHtml(item.child_run_id) + '">' + escapeHtml(item.label) + ' · 查看续审结果</button>' + badge(item.status) + '</div><p class="muted small numeric">' + escapeHtml(timestamp(item.created_at)) + '</p></div>').join('');
  if (!ledger.human_reviews.length) html += '<p class="muted small" style="margin-top:12px">该材料版本暂无人工复核意见。</p>';
  return html + rawDetails('查看完整 JSON 留档', current);
}
function renderDetail() {
  document.querySelectorAll('[data-tab]').forEach(button => {
    const active = button.dataset.tab === activeTab;
    button.classList.toggle('active', active);
    button.setAttribute('aria-selected', String(active));
  });
  $('detail-content').setAttribute('aria-labelledby', 'tab-' + activeTab);
  if (!current) return;
  $('detail-content').innerHTML = ({materials: materialsView, rules: rulesView, policy: policyView, records: recordsView})[activeTab]();
  bindHistoryLinks($('detail-content'));
}
function renderReview() {
  const notice = $('version-notice');
  notice.hidden = !current || current.ledger.is_latest;
  if (current && !current.ledger.is_latest) {
    notice.innerHTML = '<p>当前为 v' + current.verdict.material_version + ' 历史材料。请在最新版本复核。</p><button type="button" class="text-button" data-latest="' + escapeHtml(current.ledger.latest_run_id) + '">跳到最新版本</button>';
    notice.querySelector('[data-latest]').onclick = event => perform(() => loadRun(event.currentTarget.dataset.latest), {detail: true, label: '正在读取最新版本…'});
  }
  $('review-context').textContent = current ? current.ledger.human_resolution ? '已记录人工复核：' + statusNames[current.ledger.human_resolution] + '。原始预审结论保留在审批记录中。' : '请填写审核依据与处理意见，提交后追加到审批记录。' : '选择单据并完成预审后，可填写书面意见。';
  $('supplement').hidden = !current || !(current.verdict.pending_materials || []).length;
  syncControls();
}
function bindHistoryLinks(container) {
  container.querySelectorAll('[data-history]').forEach(button => {
    button.onclick = () => perform(() => loadRun(button.dataset.history), {detail: true, label: '正在读取审核记录…'});
  });
}
async function refreshHistory() {
  runs = (await api('/api/runs')).runs.filter(run => !run.maintenance && run.claim_number);
  $('history').innerHTML = runs.length ? runs.map(run => '<button type="button" class="history-row ' + (run.run_id === current?.run_id ? 'active' : '') + '" data-history="' + escapeHtml(run.run_id) + '"><span class="history-title">' +
    escapeHtml(run.case_name) + '</span><span class="history-meta"><span class="numeric">' + escapeHtml(timestamp(run.created_at)) + ' · v' + (run.material_version || 1) + '</span>' + badge(run.status) + '</span></button>').join('') : '<p class="placeholder">暂无审核记录。</p>';
  bindHistoryLinks($('history'));
  renderQueue();
}
async function loadRun(runId) {
  const version = ++selectionVersion;
  selectedRun = runId;
  const result = await api('/api/runs/' + encodeURIComponent(runId));
  if (version !== selectionVersion) return;
  result.replayed = true;
  $('review-comment').value = '';
  showResult(result);
  await refreshHistory();
}
function modelUsageTable(metrics) {
  const usage = metrics.usage || {};
  const rows = [
    ['模型', metrics.model || '—'], ['调用次数', metrics.calls],
    ['耗时', metrics.seconds + ' 秒'], ['输入 Token', usage.prompt_tokens ?? '—'],
    ['输出 Token', usage.completion_tokens ?? '—'], ['总 Token', usage.total_tokens ?? '—']
  ];
  if (metrics.decode_tokens_per_second != null) rows.push(['生成速度', metrics.decode_tokens_per_second + ' Token/秒']);
  if (metrics.quota_remaining != null) rows.push(['剩余云端额度', metrics.quota_remaining]);
  return '<div class="usage-grid">' + rows.map(([label, value]) => '<div><span>' + label + '</span><strong class="numeric">' + escapeHtml(value) + '</strong></div>').join('') + '</div>';
}
function renderModelUsage() {
  $('last-model').innerHTML = recentModel ? '<p class="muted small" style="margin-bottom:10px">' + escapeHtml(recentModel.case_name) + '</p>' + modelUsageTable(recentModel.llm) : '<p class="muted small">暂无模型调用记录。</p>';
}
async function probeModel() {
  if ($('engine').value !== 'local') return probeCloud();
  $('model-status').textContent = '正在探测本地模型服务…';
  const data = await api('/api/local-llm/status');
  $('model-status').innerHTML = '<p>' + badge(data.ready ? '已就绪' : data.online ? '未就绪' : '不可达') + ' ' + escapeHtml(data.message) + '</p>';
  if ($('engine').value === 'local') {
    $('service').className = 'service ' + (data.ready ? 'online' : 'offline');
    $('service-text').textContent = data.ready ? '模型就绪' : '模型未就绪';
  }
}
async function probeCloud(selectDefault = false) {
  const data = await api('/api/cloud-llm/status');
  if (selectDefault && data.configured) $('engine').value = 'cloud';
  $('engine').querySelector('[value="cloud"]').textContent = data.configured ? '云端模型' : '云端模型（未配置）';
  $('model-status').innerHTML = '<p>' + badge(data.configured ? '已配置' : '未配置') + ' ' + escapeHtml(data.model || '云端模型') + '</p><p>' + escapeHtml(data.message) + '</p>' + (data.base_host ? '<p class="muted small">服务域名：' + escapeHtml(data.base_host) + '</p>' : '');
  if ($('engine').value === 'cloud') {
    $('service').className = 'service ' + (data.configured ? 'online' : 'offline');
    $('service-text').textContent = data.configured ? data.model : '云端未配置';
  }
}
function sourceLinks(sources) {
  return '<div class="source-links">' + sources.map(source => '<a href="' + escapeHtml(apiUrl(source.url)) + '" target="_blank" rel="noopener">' + escapeHtml(source.name) + '</a>').join('') + '</div>';
}
async function refreshReports() {
  const [reports, experiments] = await Promise.all([api('/api/reports'), api('/api/experiments')]);
  const evaluation = reports.evaluation;
  const hard = evaluation.G2_hard_rules;
  const grounding = evaluation.G3_citation_grounding;
  const extraction = evaluation.G1_extraction;
  const rows = [
    ['评测单据', evaluation.n_claims + ' 张'],
    ['硬违规召回', hard.detected_blocks + ' / ' + hard.gold_blocks],
    ['干净单误拦', hard.false_blocks + ' / ' + hard.gold_cleans],
    ['引用逐字回查', grounding.verified_findings + ' / ' + grounding.total_findings],
    ['票据字段精确匹配', extraction.exact_matches + ' / ' + extraction.n_samples],
    ['自动化检查', reports.pytest.passed + ' 通过 / ' + reports.pytest.skipped + ' 跳过 / ' + reports.pytest.failed + ' 失败']
  ];
  let html = '<section class="report-subsection"><h3>离线门禁</h3><p class="report-date numeric">数据集：' + escapeHtml(evaluation.dataset) + ' · ' + escapeHtml(timestamp(evaluation.evaluated_at)) + '</p><div class="table-scroll"><table><thead><tr><th>核查指标</th><th>结果</th></tr></thead><tbody>' +
    rows.map(([label, value]) => '<tr><td>' + label + '</td><td class="numeric">' + escapeHtml(value) + '</td></tr>').join('') + '</tbody></table></div>' + sourceLinks(reports.sources) + '</section>';
  html += '<section class="report-subsection"><h3>历史方案对比</h3><p class="report-date">' + escapeHtml(experiments.date) + ' · ' + escapeHtml(experiments.model) + '</p><div class="table-scroll"><table><thead><tr><th>方案</th><th>状态匹配</th><th>模型请求</th><th>总 Token</th><th>累计耗时</th></tr></thead><tbody>' +
    [['直接模型审核', experiments.direct], ['硬规则与条款复核', experiments.layered]].map(([name, metric]) => '<tr><td>' + name + '</td><td class="numeric">' + metric.matched + ' / ' + metric.cases + '</td><td class="numeric">' + metric.calls + '</td><td class="numeric">' + metric.total_tokens.toLocaleString('zh-CN') + '</td><td class="numeric">' + metric.seconds.toFixed(1) + ' 秒</td></tr>').join('') + '</tbody></table></div>' +
    '<details><summary>查看逐例结果与检索对比</summary><div class="table-scroll"><table><thead><tr><th>历史案例</th><th>预期</th><th>直接模型</th><th>规则与条款复核</th></tr></thead><tbody>' +
    experiments.rows.map(row => '<tr><td>' + escapeHtml(row.case) + '</td><td>' + badge(row.expected) + '</td><td>' + badge(row.direct.status) + '</td><td>' + badge(row.layered.status) + '</td></tr>').join('') +
    '</tbody></table></div><p class="small muted" style="margin-top:12px">检索对比：补入 ENT-08 条款后，复测由' + escapeHtml(statusNames[experiments.ablation.before]) + '变为' + escapeHtml(statusNames[experiments.ablation.after.status]) + '。</p>' +
    rawDetails('查看历史原始结果', experiments.rows) + '</details>' + sourceLinks(experiments.sources) + '</section>';
  const benchmark = reports.benchmark;
  html += '<section class="report-subsection"><h3>本地模型历史运行记录</h3><p class="report-date">' + escapeHtml(benchmark.date) + ' · ' + escapeHtml(benchmark.model) + '</p><div class="table-scroll"><table><thead><tr><th>运行项目</th><th>结果</th></tr></thead><tbody>' +
    [['短请求生成速度', benchmark.short_tokens_per_second.join(' — ') + ' Token/秒'], ['实测输入长度', benchmark.context_tokens.toLocaleString('zh-CN') + ' Token'], ['连续追问耗时', benchmark.followup_seconds + ' 秒']].map(([label, value]) => '<tr><td>' + label + '</td><td class="numeric">' + escapeHtml(value) + '</td></tr>').join('') +
    '</tbody></table></div></section>';
  $('reports-content').innerHTML = html;
}
async function checkFakeQuote() {
  const result = await api('/api/audit', {method: 'POST', body: JSON.stringify({case_id: 'meal-pass', fault: 'fake-quote', mode: 'offline'})});
  const candidate = result.stages.l3.candidates.find(item => !item.accepted);
  $('maintenance-result').innerHTML = '<h3>伪造引用拦截结果</h3>' + badge(result.verdict.status) + '<p style="margin-top:8px">' + (candidate ? '引用未通过原文核对，已拦截并转人工复核。' : '未发现被拦截的引用。') + '</p>' + rawDetails('查看完整校验结果', result);
  await refreshHistory();
}
async function checkIdempotency() {
  const result = await api('/api/faults/idempotency', {method: 'POST', body: '{}'});
  $('maintenance-result').innerHTML = '<h3>幂等与并发锁校验结果</h3><p class="small">结果复用：' + (result.same_verdict ? '通过' : '失败') + '；票据登记数：' + result.invoice_count_before + ' → ' + result.invoice_count_after + '</p><div class="table-scroll"><table><thead><tr><th>校验项目</th><th>HTTP 状态</th><th>说明</th></tr></thead><tbody>' +
    result.checks.map(item => '<tr><td>' + escapeHtml(item.label) + '</td><td class="numeric">' + item.http_status + '</td><td>' + escapeHtml(item.detail) + '</td></tr>').join('') + '</tbody></table></div>' + rawDetails('查看完整校验结果', result);
  await refreshHistory();
}
async function resetLedger() {
  await api('/api/ledger/reset', {method: 'POST', body: JSON.stringify({confirm: 'RESET_AUDIT_LEDGER'})});
  current = null;
  selected = null;
  selectedRun = null;
  jobs = [];
  clearTimeout(jobPoll);
  jobPoll = null;
  $('job-progress').hidden = true;
  recentModel = null;
  $('claim-form').reset();
  $('review-comment').value = '';
  $('claim-number').textContent = '待选择单据';
  $('result-title').textContent = '选择一张单据开始预审';
  $('employee-meta').textContent = '审核记录已清空，请选择单据重新预审。';
  $('result-status').innerHTML = badge('待预审');
  $('claim-facts').innerHTML = ['申报总额', '行程起止', '材料版本', '预审耗时'].map(label => '<div><span>' + label + '</span><strong>—</strong></div>').join('');
  $('detail-content').innerHTML = '<div class="empty-state"><h3>暂无预审结果</h3><p>选择左侧单据开始预审。</p></div>';
  $('maintenance-result').innerHTML = '<p>审核记录已清空。</p>';
  document.querySelector('.reset-section').open = false;
  renderReview();
  renderModelUsage();
  await refreshHistory();
}
document.querySelectorAll('[data-page]').forEach(button => { button.onclick = () => setPage(button.dataset.page); });
document.querySelectorAll('[data-tab]').forEach(button => { button.onclick = () => { activeTab = button.dataset.tab; renderDetail(); }; });
$('claim-form').onsubmit = event => {
  event.preventDefault();
  if (!selected) return;
  const overrides = Object.fromEntries(new FormData(event.currentTarget));
  overrides.days = Number(overrides.days);
  perform(() => auditCase(selected, overrides), {button: $('save-claim'), label: '正在重新预审…', detail: true});
};
$('review-form').onsubmit = event => {
  event.preventDefault();
  if (!current) return;
  const reviewer = $('reviewer').value.trim();
  const comment = $('review-comment').value.trim();
  if (!reviewer || !comment) { feedback('请填写复核人和书面意见。', true); return; }
  const decision = event.submitter.value;
  perform(async () => {
    const data = await api('/api/runs/' + encodeURIComponent(current.run_id) + '/review', {method: 'POST', body: JSON.stringify({decision, reviewer, comment})});
    current.ledger = data.ledger;
    $('review-comment').value = '';
    activeTab = 'records';
    renderDetail();
    renderReview();
    await refreshHistory();
    feedback('人工复核意见已保存。');
  }, {button: event.submitter, label: '正在保存…', detail: true});
};
$('supplement').onclick = () => perform(async () => {
  const result = await api('/api/runs/' + encodeURIComponent(current.run_id) + '/supplement', {method: 'POST', body: JSON.stringify({mode: $('engine').value})});
  showResult(result);
  await refreshHistory();
  feedback('酒店水单已补充，续审结果已保存。');
}, {button: $('supplement'), label: '正在补件续审…', detail: true});
$('ingest-claim').onclick = () => perform(ingestClaim, {button: $('ingest-claim'), label: '正在接入…'});
$('rerun-claim').onclick = () => perform(() => auditCase(selected), {button: $('rerun-claim'), label: '正在接入…'});
$('refresh-history').onclick = () => perform(async () => { connectJobNotifications(); await refreshHistory(); await refreshJobs(); }, {button: $('refresh-history'), label: '读取中…'});
$('search-form').onsubmit = event => {
  event.preventDefault();
  const query = $('query').value.trim();
  if (!query) return;
  perform(async () => {
    const result = await api('/api/retrieval?q=' + encodeURIComponent(query));
    $('search-hits').innerHTML = result.hits.length ? result.hits.map(hit => '<article class="search-hit"><h3>§' + escapeHtml(hit.clause_id) + '</h3><p>' + escapeHtml(hit.body) + '</p></article>').join('') : '<p class="muted small">未检索到匹配条款。</p>';
  }, {button: event.currentTarget.querySelector('button'), label: '检索中…'});
};
$('probe-model').onclick = () => perform(probeModel, {button: $('probe-model'), label: '探测中…'});
$('refresh-reports').onclick = () => perform(refreshReports, {button: $('refresh-reports'), label: '读取中…'});
$('fake-quote').onclick = () => perform(checkFakeQuote, {button: $('fake-quote'), label: '校验中…'});
$('idempotency').onclick = () => perform(checkIdempotency, {button: $('idempotency'), label: '校验中…'});
$('reset-ledger').onclick = () => perform(resetLedger, {button: $('reset-ledger'), label: '清空中…'});
$('theme').onclick = () => {
  const dark = document.documentElement.dataset.theme !== 'dark';
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  $('theme').textContent = dark ? '浅色' : '深色';
  $('theme').setAttribute('aria-label', dark ? '切换浅色主题' : '切换深色主题');
};
$('engine').onchange = () => {
  if (['local', 'cloud'].includes($('engine').value)) {
    perform(probeModel, {button: $('probe-model'), label: '探测中…'});
  } else {
    $('service').className = 'service online';
    $('service-text').textContent = '服务正常';
    feedback('已切换规则模式，下次预审使用规则模式。');
  }
};
async function init() {
  await perform(async () => {
    const [caseData, health, auth] = await Promise.all([api('/api/cases'), api('/api/health'), api('/api/auth/context')]);
    cases = caseData.cases;
    authRole = auth.auth_role;
    $('reset-ledger').closest('.reset-section').hidden = authRole === 'guest';
    connectJobNotifications();
    $('service').className = 'service ' + (health.ok ? 'online' : 'offline');
    $('service-text').textContent = health.ok ? '服务正常' : '服务异常';
    renderQueue();
    await refreshHistory();
    const loaded = await Promise.allSettled([probeCloud(true), api('/api/local-llm/status').then(data => {
      $('engine').querySelector('[value="local"]').textContent = data.ready ? '本地模型' : '本地模型（未连接·容灾备用）';
    }), refreshReports(), (async () => {
      const latest = runs.find(run => ['local', 'cloud'].includes(run.execution_mode));
      if (!latest) return;
      const result = await api('/api/runs/' + encodeURIComponent(latest.run_id));
      if (['local', 'cloud'].includes(result.execution_mode) && result.llm.calls > 0) { recentModel = result; renderModelUsage(); }
    })()]);
    const errors = loaded.filter(result => result.status === 'rejected');
    if (errors.length) feedback('部分运行监控数据未读取：' + errors.map(result => result.reason.message).join('；'), true);
    await refreshJobs();
    $('engine').disabled = false;
    const firstCase = cases[0];
    if (!selected && firstCase && !runs.length && !jobs.length) {
      selected = firstCase.id;
      fillForm(firstCase.defaults);
      $('edit-caption').textContent = firstCase.name;
      $('claim-number').textContent = firstCase.number;
      $('result-title').textContent = firstCase.name;
      $('employee-meta').textContent = firstCase.employee.department + ' · ' + firstCase.employee.employee_id + ' · ' + firstCase.trip.origin_city + ' → ' + firstCase.trip.destination_city;
      $('result-status').innerHTML = badge('待预审');
      renderFacts({claimed_total: firstCase.defaults.claimed_total, trip: firstCase.trip}, '—', '—');
      $('detail-content').innerHTML = '<div class="empty-state"><h3>待发起预审</h3><p>可从左侧选择单据，或调整金额后发起预审。</p></div>';
      renderQueue();
    }
  });
}
window.addEventListener('focus', () => { connectJobNotifications(); refreshJobs(); });
document.addEventListener('visibilitychange', () => { if (!document.hidden) { connectJobNotifications(); refreshJobs(); } });
init();
