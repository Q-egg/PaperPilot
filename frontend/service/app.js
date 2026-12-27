'use strict';
const $ = (id) => document.getElementById(id);
const esc = (v) =>
  String(v ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const paths = {
  chat: 'M12 3l2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5L12 3zM4 3v4m-2-2h4',
  tasks: 'M4 5h16v15H4zM8 3v4m8-4v4M4 10h16m-12 5 2 2 5-4',
  books: 'M4 4h4v16H4zM8 6h4v14H8zM14 5l4-1 3 15-4 1z',
  memory: 'M3 7l9-4 9 4-9 4zM3 12l9 4 9-4M3 17l9 4 9-4',
  stats: 'M4 4v16h16M8 16v-5m5 5V6m5 10V9',
  folder: 'M3 5h7l2 3h9v11H3z',
  plus: 'M12 4v16M4 12h16',
  arrow: 'M5 12h14m-6-6 6 6-6 6',
  down: 'm6 9 6 6 6-6',
  back: 'M20 12H4m6 6-6-6 6-6',
};
const icon = (s) =>
  `<svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"><path d="${paths[s]}"/></svg>`;
const pages = {
  chat: '科研助手',
  tasks: '任务与审批',
  books: '论文库',
  memory: '长期记忆',
  stats: '运行看板',
};
const actions = {
  paper: '全文撰写',
  section: '单章修订',
  search: '文献检索',
  verify: '事实核查',
  plot: '生成数据图',
  clarify: '需要澄清',
};
const states = {
  queued: '排队中',
  running: '执行中',
  paused: '已暂停',
  waiting: '等待审批',
  completed: '已定稿',
  draft: '草稿',
  rejected: '已驳回',
  failed: '执行失败',
  expired: '已过期',
  cancelled: '已取消',
  manual: '手工保护',
  cached: '命中缓存',
  skipped: '已跳过',
  degraded: '部分降级',
};
const gates = { plan: '研究计划', outline: '大纲', evidence: '关键证据', final: '最终稿' };
const sections = {
  abstract: '摘要',
  introduction: '引言',
  related: '相关工作',
  method: '方法',
  experiments: '实验',
  conclusion: '结论',
};
const nodes = {
  outline: '规划大纲',
  search: '检索文献',
  plot: '生成图表',
  write: '撰写',
  compile: '编译核验',
  review: '事实核查',
  supplement: '补充检索',
  revise: '局部修订',
  ...sections,
};
const files = {
  pdf: '论文 PDF',
  archive: '源文件包',
  draft: '草稿',
  tex: '论文源码',
  bib: '文献目录',
  log: '编译日志',
};
const tag = (s) => `<span class="tag ${esc(s)}">${esc(states[s] ?? s)}</span>`;
const fmt = (n) => new Date(n * 1000).toLocaleString('zh-CN', { hour12: false });
const detail = (label, data) =>
  `<details><summary>${esc(label)}</summary><pre>${esc(JSON.stringify(data, null, 2))}</pre></details>`;
const title = (label, desc, extra = '') =>
  `<div class="title"><div><h1>${esc(label)}</h1><p>${esc(desc)}</p></div>${extra}</div>`;
const empty = (msg) => `<div class="ghost">${esc(msg)}</div>`;
const authEvents = 'BroadcastChannel' in window ? new BroadcastChannel('paperpilot-access') : null;
let project = localStorage.getItem('paper-project') || 'default';
let me = {},
  controller,
  noticeTimer,
  thread = 'main',
  epoch = 0;
function flash(message) {
  $('toast').textContent = message;
  $('toast').hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => ($('toast').hidden = true), 4200);
}
function signOut(message = '登录已过期，请重新运行 app.py 自动登录。') {
  controller?.abort();
  epoch++;
  me = {};
  $('opening').hidden = true;
  $('workspace').hidden = true;
  $('loginHint').textContent = message;
  $('connect').reset();
  $('login').querySelector('details').open = false;
  $('login').hidden = false;
  $('view').replaceChildren();
}
async function api(path, options = {}) {
  const { method = 'GET', data, headers = {}, signal, raw = false, projectId = project } = options;
  signal?.throwIfAborted();
  const h = { 'X-Project': encodeURIComponent(projectId), 'X-PaperPilot-Client': 'workbench', ...headers };
  const config = { method, headers: h, signal };
  if (data instanceof FormData) config.body = data;
  else if (data !== undefined) {
    h['Content-Type'] = 'application/json';
    config.body = JSON.stringify(data);
  }
  const res = await fetch('/api' + path, config);
  signal?.throwIfAborted();
  if (!res.ok) {
    let msg = '服务未能完成请求';
    try {
      msg = (await res.json()).detail || msg;
    } catch {}
    signal?.throwIfAborted();
    if (res.status === 401 && !$('workspace').hidden) signOut();
    throw Object.assign(Error(msg), { status: res.status });
  }
  const value = raw ? res : await res.json();
  signal?.throwIfAborted();
  return value;
}
const post = (path, data = {}) => api(path, { method: 'POST', data });
function on(id, fn, kind = 'click') {
  const el = $(id);
  if (!el) return;
  el.addEventListener(kind, async (e) => {
    e.preventDefault();
    const button = kind === 'submit' ? e.submitter : el;
    if (button?.tagName === 'BUTTON') button.disabled = true;
    try {
      await fn(e);
    } catch (err) {
      if (err.name !== 'AbortError') flash(err.message);
    } finally {
      if (button) button.disabled = false;
    }
  });
}
$('nav').innerHTML = Object.entries(pages)
  .map(([k, v]) => `<button id="nav-${k}">${icon(k)}${v}</button>`)
  .join('');
for (const key in pages) on('nav-' + key, () => go(key));
on('logout', async () => {
  await api('/access', { method: 'DELETE' });
  authEvents?.postMessage({ type: 'logout' });
  signOut('已退出工作台。重新运行 app.py 即可自动登录。');
});
on('project', () => {
  $('switch').elements.project.value = project;
  $('switcher').showModal();
});
on('dismiss', () => $('switcher').close());
on(
  'switch',
  async () => {
    const next = $('switch').elements.project.value.trim();
    await api('/me', { projectId: next, signal: controller?.signal });
    project = next;
    localStorage.setItem('paper-project', project);
    thread = 'main';
    $('switcher').close();
    await go('chat');
  },
  'submit',
);
async function connect(ticket) {
  if (ticket) await post('/connect', { ticket });
  me = await api('/me');
  if (ticket) authEvents?.postMessage({ type: 'login', user: me.user });
  $('opening').hidden = true;
  $('login').hidden = true;
  $('workspace').hidden = false;
  $('connect').reset();
  await go('chat');
}
on(
  'connect',
  async () => {
    const key = $('connect').elements.token.value.trim();
    $('connect').reset();
    const { ticket } = await api('/access', {
      method: 'POST',
      headers: { Authorization: 'Bearer ' + key },
    });
    await connect(ticket);
  },
  'submit',
);
// Keep every step (including multiple uploads) bound to the initiating page.
function pageClient(projectId, signal) {
  const request = (path, options) => api(path, { ...options, projectId, signal });
  return { api: request, post: (path, data = {}) => request(path, { method: 'POST', data }), signal };
}
async function go(next, arg) {
  controller?.abort();
  controller = new AbortController();
  const revision = ++epoch;
  $('project').innerHTML = icon('folder') + `<span>${esc(project)}</span>` + icon('down');
  const active = ['task', 'new'].includes(next) ? 'tasks' : next;
  for (const k in pages) $('nav-' + k).classList.toggle('active', k === active);
  $('breadcrumb').innerHTML =
    `<span class='projName'>${esc(project)}</span>　/　<strong>${pages[active]}</strong>`;
  $('headerControls').innerHTML =
    `<button class="primary" id="create">${icon('plus')}新建任务</button>`;
  on('create', () => go('new'));
  $('view').innerHTML = '<div class="ghost">正在读取项目…</div>';
  window.scrollTo(0, 0);
  try {
    const render = await { chat, books, memory, tasks: list, task: showTask, stats, new: newTask }[
      next
    ](arg, pageClient(project, controller.signal));
    if (revision !== epoch) return;
    $('view').innerHTML = render.html;
    render.bind?.();
  } catch (e) {
    if (revision === epoch) $('view').innerHTML = empty(e.message);
  }
}
const sampleButton = '<button id="sample">运行演示任务</button>';
function sample(post) {
  on('sample', async () => {
    const result = await post('/tasks', {
      provider: 'demo',
      language: 'en',
      demo_scenario: 'wrong_number',
    });
    await go('task', result.task_id);
  });
}
function taskRows(items) {
  if (!items.length) return empty('暂无任务。可运行演示体验完整流程，不调用付费模型。');
  return items
    .map(
      (
        t,
      ) => `<div class="row"><div><button class="link" data-task="${esc(t.task_id)}">${esc(t.task_id)}</button>
    <p class="hint">${t.provider === 'demo' ? '离线演示' : '真实模型'} · v${t.plan_version} · ${fmt(t.updated_at)}</p></div>
    <div class="actions">${t.waiting ? esc(gates[t.waiting]) : ''} ${tag(t.status)}</div></div>`,
    )
    .join('');
}
function taskLinks() {
  document
    .querySelectorAll('[data-task]')
    .forEach((btn) => (btn.onclick = () => go('task', btn.dataset.task)));
}
async function list(_, { api, post }) {
  let rows = (await api('/tasks')).tasks;
  return {
    html:
      title('任务与审批', '查看执行进度、处理审批和下载论文。', sampleButton) +
      `<div class="card"><div class="sub"><h2>项目任务 · ${rows.length}</h2><button class="plain" id="refresh">刷新</button></div>${taskRows(rows)}</div>`,
    bind() {
      taskLinks();
      sample(post);
      on('refresh', () => go('tasks'));
    },
  };
}
const hints = [
  '找一下稀疏路由对推理效率的影响有哪些论文',
  '请帮我改写摘要，保留所有引用和实验数字',
  '核对结果章节的数值和文献依据',
  '根据实验日志生成分组柱状图',
];
async function chat(_, { api, post }) {
  const [recent, history] = await Promise.all([
    api('/tasks'),
    api('/sessions/' + encodeURIComponent(thread)),
  ]);
  const tasks = recent.tasks;
  return {
    html:
      title('今天想研究什么？', '描述你的需求，先检查意图和改写结果，再决定是否执行。', sampleButton) +
      `<form class="card composer" id="ask"><textarea id="prompt" rows="4" maxlength="2000" required aria-label="研究需求" placeholder="例如，帮我整理这次实验，写成一篇中文论文，重点解释不同方法的差异。"></textarea>
    <div class="bar"><div class="actions"><span id="threadLabel">会话<input id="thread" type="text" aria-label="会话标识" maxlength="96" value="${esc(thread)}"></span>
    <label class="check"><input id="useModel" type="checkbox" ${me.allow_live ? '' : 'disabled'}>调用模型改写</label></div>
    <button class="primary">识别并改写 ${icon('arrow')}</button></div></form>
    <div class="chips">${['检索文献', '润色摘要', '核查事实', '制作图表'].map((n, i) => `<button id="idea-${i}">${n}</button>`).join('')}</div>
    <div id="resolution"></div>
    <div class="card"><div class="sub"><h2>会话记录 · ${history.turns.length}</h2><div class="actions"><button class="plain" id="switchThread">切换会话</button>${history.turns.length ? '<button class="plain danger" id="clearChat">清空</button>' : ''}</div></div>
    ${
      history.turns.length
        ? [...history.turns]
            .reverse()
            .map(
              (a) =>
                `<details><summary>${esc(actions[a.intent])}　${esc(a.original)}</summary><div class="note">${esc(a.prompt || a.question)}</div></details>`,
            )
            .join('')
        : '<p class="hint">默认使用本地规则。会话保留最近 8 轮，24 小时内可继续追问。</p>'
    }</div>
    <div class="card"><div class="sub"><h2>最近任务</h2><button class="plain" id="all">全部任务 →</button></div>${taskRows(tasks.slice(0, 4))}</div>`,
    bind() {
      sample(post);
      taskLinks();
      on('all', () => go('tasks'));
      hints.forEach((v, i) =>
        on('idea-' + i, () => {
          $('prompt').value = v;
          $('prompt').focus();
        }),
      );
      on('switchThread', () => {
        const next = $('thread').value.trim();
        if (next) {
          thread = next;
          return go('chat');
        }
      });
      on('clearChat', async () => {
        if (confirm('清除当前短期会话的所有消息？')) {
          await api('/sessions/' + encodeURIComponent(thread), { method: 'DELETE' });
          await go('chat');
        }
      });
      on(
        'ask',
        async (e) => {
          const use_model = $('useModel').checked;
          const text = $('prompt').value;
          if (use_model && !confirm('将本轮及近期请求发送给已配置的文本模型，可能产生费用。继续吗？'))
            return;
          thread = $('thread').value.trim() || 'main';
          const before = epoch;
          $('resolution').innerHTML = empty('正在识别需求和整理提示词…');
          try {
            await post('/chat', { text, thread, use_model, confirm_cost: use_model });
            if (before === epoch) await go('chat');
          } catch (err) {
            if (before === epoch) $('resolution').innerHTML = '';
            throw err;
          }
        },
        'submit',
      );
      if (history.turns.length) showProposal(history, tasks, post);
    },
  };
}
function showProposal(history, items, post) {
  const { version, instruction } = history;
  const t = history.turns.at(-1);
  const previewThread = thread;
  const action = {
    paper: '带入写作任务',
    section: '应用到计划并暂停',
    verify: '核对证据',
    plot: '生成数据图',
    search: '检索本地论文库',
  };
  const choose = ['section', 'verify'].includes(t.intent);
  const options = items
    .map((x) => `<option value="${esc(x.task_id)}">${esc(x.task_id)} · v${x.plan_version}</option>`)
    .join('');
  $('resolution').innerHTML =
    `<div class="card"><div class="sub"><h2>${actions[t.intent]} ${sections[t.section] || ''}</h2>
    <span class="tag">${t.source === 'rule' ? '规则判断' : '模型判断'} · ${Math.round(t.confidence * 100)}%</span></div>
    <p>${esc(t.original)}</p><div class="note">${esc(t.prompt || t.question)}</div>
    ${t.model && (t.source === 'rule' || t.rewrite_source === 'template') ? '<div class="notice warn">模型步骤已降级，请重点检查任务目标和限制条件。</div>' : ''}
    ${choose ? `<label>选择任务<select id="selectedTask">${t.intent === 'verify' ? '<option value="">仅找候选证据</option>' : ''}${options}</select></label>` : ''}
    ${t.intent === 'plot' ? '<label>绘图实验记录<textarea id="plotLog" rows="3"></textarea></label>' : ''}
    ${t.intent === 'section' && !items.length ? empty('请先创建带有正文的任务。') : action[t.intent] ? `<button class="primary" id="apply">${action[t.intent]}</button>` : ''}
    <div id="outcome"></div>${detail('调用与降级记录', { intent_source: t.source, rewrite_source: t.rewrite_source, reason: t.reason, rewrite_reason: t.rewrite_reason, usage: t.usage })}</div>`;
  on('apply', async () => {
    if (t.intent === 'paper')
      return go('new', { goal: instruction, thread: previewThread, version });
    const value = $('selectedTask')?.value;
    const selected = items.find((x) => x.task_id === value);
    const plot = t.intent === 'plot';
    if (plot && !confirm('将实验数据和相关项目记忆发送给模型进行数值提取，可能计费。是否继续？'))
      return;
    const data = await post('/chat/dispatch', {
      thread: previewThread,
      version,
      task_id: value || null,
      plan_version: selected?.plan_version || null,
      experimental_log: $('plotLog')?.value || '',
      confirm_cost: plot,
    });
    if (data.task_id) return go('task', data.task_id);
    if (data.hits || data.candidates) {
      $('outcome').innerHTML =
        hits(data.hits || data.candidates) + (data.notice ? `<p>${esc(data.notice)}</p>` : '');
      return;
    }
    if (data.figures?.length) {
      $('outcome').innerHTML = data.figures
        .map(
          (fig) =>
            `<img alt="${esc(fig.caption)}" style="max-width:100%" src="data:image/png;base64,${esc(fig.png)}">`,
        )
        .join('');
      return;
    }
    $('outcome').innerHTML = `<pre>${esc(JSON.stringify(data, null, 2))}</pre>`;
  });
}
async function newTask(arg = {}, { api, post }) {
  return {
    html:
      title('新建写作任务', '可先在论文库导入原文，便于逐条核验引用。', sampleButton) +
      `<form class="card" id="submitTask">
    <div class="pair"><label>任务标识<input name="task_id" placeholder="留空自动生成"></label>
    <label>论文语言<select name="language"><option value="zh">中文</option><option value="en">English</option></select></label></div>
    <label>研究目标<textarea name="goal" rows="4" required placeholder="阐明研究问题、方法与预期贡献">${esc(arg.goal)}</textarea></label>
    <label>实验记录<textarea name="log" rows="5" required placeholder="请提供方法、数据集、评价指标和实验结果。"></textarea></label>
    <label>写作约束<textarea name="constraints" rows="2" placeholder="每行一个要求"></textarea></label>
    <div class="pair"><label>模板<select name="template"><option value="cvpr2025">CVPR</option><option value="iclr2025">ICLR</option></select></label>
    <label>自带配图（可选）<input type="file" name="figures" multiple accept=".pdf,.png,.jpg,.jpeg"></label></div>
    <h3>需要人工审批的步骤</h3><div class="actions" style="margin:12px 0 22px">
    ${Object.entries(gates)
      .map(
        ([k, v]) =>
          `<label class="check"><input type="checkbox" name="gate" value="${k}" ${k === 'plan' ? 'checked' : ''}>${v}</label>`,
      )
      .join('')}</div>
    <div class="actions"><label class="check"><input type="checkbox" name="online">允许在线检索学术文献</label>
    <label class="check"><input type="checkbox" name="auto" checked>没有配图时自动绘图</label></div><hr>
    <div class="notice warn">正式任务会把研究材料、记忆和证据发送给配置的模型，可能产生费用。演示任务只使用固定合成材料。</div>
    <div class="bar"><label class="check"><input type="checkbox" name="confirm" required>确认材料可发送并同意可能产生的费用</label>
    <button class="primary" ${me.allow_live ? '' : 'disabled'}>提交任务</button></div></form>`,
    bind() {
      sample(post);
      const id = crypto.randomUUID();
      const initialGoal = $('submitTask').elements.goal.value;
      on(
        'submitTask',
        async () => {
          const f = new FormData($('submitTask'));
          const figures = [];
          for (const file of f.getAll('figures')) {
            if (!file.size) continue;
            const b = new FormData();
            b.append('file', file);
            b.append('caption', file.name);
            figures.push(await post('/figures/upload', b));
          }
          const t = await api('/tasks', {
            method: 'POST',
            headers: { 'Idempotency-Key': id },
            data: {
              task_id: f.get('task_id').trim() || null,
              ...(arg.version != null && f.get('goal') === initialGoal
                ? { thread: arg.thread, version: arg.version }
                : { goal: f.get('goal') }),
              experimental_log: f.get('log'),
              constraints: f
                .get('constraints')
                .split('\n')
                .map((s) => s.trim())
                .filter(Boolean),
              figures,
              language: f.get('language'),
              template: f.get('template'),
              approvals: f.getAll('gate'),
              provider: 'live',
              online_search: f.has('online'),
              use_plotting: f.has('auto'),
              confirm_cost: f.has('confirm'),
            },
          });
          await go('task', t.task_id);
        },
        'submit',
      );
    },
  };
}
function hits(rows) {
  return rows.length
    ? rows
        .map(
          (row) =>
            `<div class="row"><div><h3>${esc(row.title)} · 第 ${row.page} 页</h3><p class="hint">${esc(row.section)}　${esc(row.doc_id)}</p><div class="note">${esc(row.text)}</div></div></div>`,
        )
        .join('')
    : empty('未找到结果，请尝试其他关键词或导入原文。');
}
async function books(_, { api, post }) {
  const { documents } = await api('/knowledge');
  return {
    html:
      title('论文库', '原文分段保留页码和证据标识，向量由本地 E5 模型生成。') +
      `<div class="two"><div><form id="upload" class="card"><h2>导入论文</h2>
    <label>带文字层的 PDF<input type="file" accept=".pdf" name="file" required></label>
    <label>文献标识<input name="doc_id" placeholder="例如 Lin2026" required maxlength="160"></label>
    <label>题名<input name="title" placeholder="留空读取 PDF 元数据"></label>
    <div class="pair"><label>作者<input name="author"></label><label>年份<input type="number" name="year" min="1000" max="2999"></label></div>
    <button class="primary wide">导入并建立索引</button></form>
    <div class="card"><div class="sub"><h2>已导入 · ${documents.length}</h2><button id="rebuild" class="plain">重建索引</button></div>
    ${documents.map((d, i) => `<div class="row"><div><strong>${esc(d.title)}</strong><p class="hint">${esc(d.doc_id)} · ${d.pages} 页 · ${d.vector_state === 'ready' ? '已索引' : '待同步'}</p></div><button class="plain danger" id="removeDoc-${i}">移除</button></div>`).join('') || empty('尚未导入论文。')}</div></div>
    <div class="card"><form id="find"><div class="sub"><h2>检索证据</h2><select name="mode" aria-label="检索模式">
    <option value="hybrid">混合检索</option><option value="dense">语义向量</option><option value="lexical">词项检索</option></select></div>
    <label><textarea required name="query" aria-label="检索问题" placeholder="输入问题或关键词" rows="3"></textarea></label>
    <button class="primary">查找相关段落</button></form><hr><div id="matches">${empty('检索结果会在这里显示原文与出处。')}</div></div></div>`,
    bind() {
      on(
        'upload',
        async () => {
          const f = new FormData($('upload'));
          if (
            documents.some((d) => d.doc_id === f.get('doc_id').trim()) &&
            !confirm('已有同名文献，确认用新版替换？')
          )
            return;
          for (const name of ['year', 'title', 'author']) if (!f.get(name)) f.delete(name);
          const r = await post('/knowledge/upload', f);
          flash(r.vector_state === 'ready' ? '文献已导入' : '已保存原文，等待向量同步。');
          await go('books');
        },
        'submit',
      );
      on(
        'find',
        async () => {
          const r = await post('/knowledge/search', Object.fromEntries(new FormData($('find'))));
          $('matches').innerHTML =
            (r.degraded ? '<p>向量暂不可用，已回退词项检索。</p>' : '') + hits(r.hits);
        },
        'submit',
      );
      documents.forEach((d, i) =>
        on('removeDoc-' + i, async () => {
          if (confirm('确认移除 ' + d.title + ' 的所有片段？')) {
            await api('/knowledge?doc_id=' + encodeURIComponent(d.doc_id), { method: 'DELETE' });
            await go('books');
          }
        }),
      );
      on('rebuild', async () => {
        if (confirm('重新生成当前项目全部向量？')) {
          const r = await post('/knowledge/rebuild');
          flash('待同步 ' + r.pending + ' 篇');
          await go('books');
        }
      });
    },
  };
}
async function memory(_, { api, post }) {
  const { memories } = await api('/memory?inactive=true');
  return {
    html:
      title('长期记忆', '在同一项目的会话和写作任务间复用确认过的要求。') +
      `<div class="two"><div><form class="card" id="save"><h2 id="editorTitle">新增记忆</h2>
    <label>记忆内容<textarea required maxlength="2000" rows="5" name="text" placeholder="例如，模型选型只参考验证集指标。"></textarea></label>
    <label>来源<input name="source" required value="作者确认"></label>
    <label>来源版本（选填）<input name="source_version"></label>
    <label id="expireField">有效期至（选填）<input type="datetime-local" name="expiry"></label>
    <div class="actions"><button class="primary">保存记忆</button><button type="reset">重置</button></div></form>
    <div class="notice">如果执行中修改记忆，工作流会保留本次草稿。重新运行可使用新版本。</div></div>
    <div class="card"><h2>项目记忆 · ${memories.length}</h2>${
      memories
        .map(
          (r, i) => `<div class="row"><div>
      <p class="hint">${esc(r.source)} · v${r.version} · ${fmt(r.updated_at)} ${r.active ? '' : ' · 已失效'}</p>
      <div class="note">${esc(r.text)}</div>
      <div class="actions"><button id="edit-${i}">修改</button><button class="danger plain" id="delete-${i}">删除</button></div></div></div>`,
        )
        .join('') || empty('暂无项目记忆。')
    }</div></div>`,
    bind() {
      let edit = null;
      const form = $('save');
      form.onreset = () => {
        edit = null;
        $('editorTitle').textContent = '新增记忆';
        $('expireField').hidden = false;
      };
      memories.forEach((r, i) => {
        on('edit-' + i, () => {
          edit = r;
          $('editorTitle').textContent = '修改记忆';
          $('expireField').hidden = true;
          for (const field of ['source', 'source_version', 'text'])
            form.elements[field].value = r[field] || '';
          form.elements.text.focus();
        });
        on('delete-' + i, async () => {
          if (confirm('删除这条记忆？')) {
            await api('/memory/' + encodeURIComponent(r.key) + '?version=' + r.version, {
              method: 'DELETE',
            });
            await go('memory');
          }
        });
      });
      on(
        'save',
        async () => {
          const f = new FormData(form);
          const data = {
            text: f.get('text'),
            source: f.get('source'),
            source_version: f.get('source_version') || null,
          };
          if (edit)
            await api('/memory/' + encodeURIComponent(edit.key), {
              method: 'PATCH',
              data: { ...data, version: edit.version },
            });
          else
            await post('/memory', {
              ...data,
              expires_at: f.get('expiry') ? +new Date(f.get('expiry')) / 1000 : null,
            });
          await go('memory');
        },
        'submit',
      );
    },
  };
}
function metrics(rows) {
  return `<div class="metrics">${rows.map(([name, n]) => `<div class="metric">${esc(name)}<b>${esc(n)}</b></div>`).join('')}</div>`;
}
async function stats(_, { api }) {
  const d = await api('/dashboard');
  const pct = (n) => (n * 100).toFixed(1) + '%';
  return {
    html:
      title('运行看板', '当前项目最近一小时内的运行情况。', '<button id="refresh">刷新</button>') +
      metrics([
        ['已定稿 / 终态任务', d.completed + ' / ' + d.tasks],
        ['定稿率', pct(d.success_rate)],
        ['P95 执行耗时', (d.p95_ms / 1000).toFixed(2) + 's'],
        ['降级率', pct(d.degradation_rate)],
      ]) +
      `<div class="card"><h2>调用情况</h2>${[
        ['等待配额', d.queue_length],
        ['限流次数', d.throttles],
        ['熔断次数', d.circuits_opened],
        ['降级草稿', d.drafts],
        ['调用 P95', d.attempt_p95_ms + ' ms'],
      ]
        .map(([n, v]) => `<div class="row"><span>${n}</span><b>${v}</b></div>`)
        .join('')}</div>
      <div class="card"><h2>告警</h2>${d.alerts.map((msg) => `<div class="notice warn">${esc(msg)}</div>`).join('') || empty('当前没有告警。')}</div>`,
    bind() {
      on('refresh', () => go('stats'));
    },
  };
}
function eventText(type, d) {
  const node = (d.node || '')
    .split(':')
    .map((s) => nodes[s] || s)
    .join(' · ');
  switch (type) {
    case 'status':
      return '任务' + (states[d.status] || d.status) + (d.waiting ? ' · ' + gates[d.waiting] : '');
    case 'section':
      return sections[d.section] + ' · ' + d.preview.slice(0, 90);
    case 'tool':
    case 'call':
      return (
        node +
        ' · ' +
        d.operation +
        ' · ' +
        ({ started: '开始', ok: '完成' }[d.call_status] || d.call_status)
      );
    case 'recovery':
      return '工作进程中断，已重新调度';
    case 'result':
      return '交付文件 · ' + d.files.map((k) => files[k] || k).join('、');
    default:
      return (
        node +
        ' ' +
        ({
          node_started: '开始',
          node_completed: '完成',
          node_reused: '复用检查点',
          node_failed: '失败',
          assigned: '分配执行者',
          plan_extended: '追加任务',
          workflow_started: '工作流已启动',
          plan_updated: '计划已更新',
        }[d.event] || d.event)
      );
  }
}
const active = (s) => ['queued', 'running'].includes(s);
async function events(path, initial, { api, signal }) {
  const log = $('events');
  let last = 0,
    retry = 0;
  while (!signal.aborted) {
    try {
      const res = await api(path + '/stream', {
        headers: { 'Last-Event-ID': String(last) },
        signal,
        raw: true,
      });
      const reader = res.body.getReader(),
        decoder = new TextDecoder();
      let buffer = '';
      while (true) {
        const chunk = await reader.read();
        if (chunk.done || signal.aborted) break;
        buffer += decoder.decode(chunk.value, { stream: true }).replace(/\r/g, '');
        while (buffer.includes('\n\n')) {
          const end = buffer.indexOf('\n\n'),
            raw = buffer.slice(0, end);
          buffer = buffer.slice(end + 2);
          const id = Number(raw.match(/^id: (\d+)/m)?.[1]);
          if (!id || id <= last) continue;
          const type = raw.match(/^event: (.+)/m)[1],
            value = JSON.parse(raw.match(/^data: (.+)/m)[1]);
          const msg = esc(eventText(type, value));
          const entry = document.createElement('div');
          entry.className = 'event';
          entry.innerHTML = `<i>#${id}</i>${type === 'status' ? '<strong>' + msg + '</strong>' : '<span>' + msg + '</span>'}`;
          log.prepend(entry);
          if (log.children.length > 150) log.lastElementChild.remove();
          last = id;
          retry = 0;
          if (type === 'status' && active(initial.status) && !signal.aborted)
            $('status').innerHTML = tag(value.status);
        }
      }
      if (signal.aborted) return;
      if (!active(initial.status)) return;
      const current = await api(path, { signal });
      if (!active(current.status)) {
        await go('task', initial.task_id);
        return;
      }
    } catch (error) {
      if (signal.aborted) return;
      if (++retry > 5) {
        flash('进度暂时断开，请刷新任务。');
        return;
      }
    }
    await new Promise((done) => setTimeout(done, Math.min(5000, 500 * (1 + retry))));
  }
}
async function showTask(id, client) {
  const { api, post, signal } = client;
  const path = '/tasks/' + encodeURIComponent(id);
  const t = await api(path),
    r = await api(path + '/result'),
    buttons = [];
  if (active(t.status)) buttons.push(['pause', '暂停']);
  if (t.status === 'waiting') buttons.push(['approve', '通过并继续'], ['reject', '驳回']);
  if (['paused', 'draft', 'failed'].includes(t.status)) buttons.push(['resume', '继续执行']);
  if (!['completed', 'expired', 'cancelled'].includes(t.status)) buttons.push(['cancel', '取消任务']);
  const summary = metrics([
    ['执行节点', Object.keys(t.nodes).length],
    ['依赖调用', t.budget.attempts],
    ['重试', t.budget.retries],
    ['断点复用', t.budget.resumed],
  ]);
  const skills = Object.entries(t.nodes).flatMap(([key, item]) =>
    (item.skills || []).map((call) => ({
      节点: key.split(':').map((s) => nodes[s] || s).join(' · '),
      场景: call.operation,
      技能: call.applied.map((s) => s.name + ' v' + s.version).join('、') || '—',
      预算不足跳过: call.skipped_budget.join('、') || '—',
      参考材料数: call.resources,
      指令用量: call.units,
      缓存命中: item.status === 'cached',
    })),
  );
  const canEdit = !active(t.status) && !['expired', 'cancelled'].includes(t.status);
  const heading =
    t.provider === 'demo'
      ? '稀疏路由实验 · 演示样稿'
      : r.outline.title || r.plan.goal.slice(0, 50) || id;
  return {
    html:
      title(
        heading,
        `${id} · 计划 v${t.plan_version} · ${fmt(t.updated_at)}`,
        `<div class="actions"><span id="status">${tag(t.status)}</span><button id="back">${icon('back')}任务列表</button></div>`,
      ) +
      summary +
      (r.pending_recheck ? '<div class="notice warn">稿件已更改，请续跑以重新核验引文和实验结果。</div>' : '') +
      `<div class="card">${t.reason || t.waiting ? `<div class="notice">${esc(t.waiting ? '请审批' + gates[t.waiting] : t.reason)}</div>` : ''}
      ${[...t.gaps, ...r.notices].map((g) => `<div class="notice warn">${esc(g)}</div>`).join('')}
      <div class="actions">${buttons.map(([k, l]) => `<button id="do-${k}" class="${k === 'cancel' ? 'danger' : k === 'approve' || k === 'resume' ? 'primary' : ''}">${l}</button>`).join('')}
      ${r.files
        .filter(() => !active(t.status))
        .sort((a, b) => Number(b === 'pdf') - Number(a === 'pdf'))
        .map(
          (k) =>
            `<button id="file-${k}" class="${k === 'pdf' ? 'primary' : ''}">下载${files[k]}</button>`,
        )
        .join('')}
      <button class="plain" id="reload">刷新任务</button></div></div>
      <div class="two"><div class="card"><div class="sub"><h2>执行记录</h2><span class="tag">SSE</span></div><div class="feed" id="events"></div></div>
      <div class="card"><h2>研究材料与正文</h2>
      ${r.outline.title ? `<h3>${esc(r.outline.title)}</h3>` : ''}
      ${skills.length ? detail('技能使用记录 · 默认按 UTF-8 字节计量', skills) : ''}
      ${detail('研究计划与输入', r.plan)}${detail('章节大纲', r.outline)}
      ${Object.entries(r.sections)
        .map(
          ([k, text]) =>
            `<details><summary>${esc(sections[k] || k)}</summary><div class="note">${esc(text)}</div></details>`,
        )
        .join('')}
      ${r.evidence?.length ? detail('检索到的原文', r.evidence) : ''}
      ${r.derivations?.length ? detail('派生统计核验 · 由实验日志复算', r.derivations.map((d) => ({
        图表: d.figure, 指标: d.metric, 统计量: d.statistic === 'mean' ? '算术平均值' : '中位数',
        结果: d.value + d.unit, 公式: d.formula, 标签: d.labels, 原始数值: d.operands, 依据: d.sources,
      }))) : ''}
      ${
        r.audit.length
          ? `<details ${r.audit.some((x) => !x.supported) ? 'open' : ''}><summary>引文核验 · ${r.audit.length} 条</summary>
        ${r.audit
          .map(
            (x) => `<div class="notice ${x.supported ? '' : 'warn'}">
          <strong>${esc(sections[x.section] || x.section)} · ${esc(x.cite_key)} · ${x.supported ? '已核验' : '待复核'}</strong>
          <p>正文　${esc(x.claim)}</p><p>原文　${esc(x.evidence?.text || '没有可定位的原文')}</p>
          ${x.quote_supported && !x.supported ? `<p>引文原句已匹配，仍需核对外围解释　${esc(x.context)}</p>` : ''}
          <small>${esc(x.evidence?.title || '')}${x.evidence?.page ? ' · 第 ' + esc(x.evidence.page) + ' 页' : ''}</small></div>`,
          )
          .join('')}</details>`
          : ''
      }
      ${
        r.issues.length
          ? `<details open><summary>待处理问题 · ${r.issues.length} 项</summary>
         ${r.issues.map((x) => `<div class="note"><strong>${esc(['title', '@title'].includes(x.section) ? '标题' : sections[x.section] || x.section)}${x.scope === 'section' ? ' · 整章' : x.paragraph ? ' · 第 ' + esc(x.paragraph) + ' 段' : ''}</strong><p>${esc(x.suggestion)}</p></div>`).join('')}
         ${detail('核查详情', r.issues)}</details>`
          : ''
      }
      ${
        canEdit && Object.keys(r.sections).length
          ? `<details><summary>手工修正正文</summary>
        <form id="manual"><label>修订章节<select id="manualKey">
        ${Object.keys(r.sections)
          .map(
            (k) =>
              `<option value="${esc(k)}">${esc(sections[k] || k)}${r.protected.includes(k) ? ' · 已保护' : ''}</option>`,
          )
          .join('')}
        </select></label><label>正文<textarea id="manualText" rows="7" maxlength="80000" required></textarea></label>
        <p class="hint">只修改当前章节。保存后自动保护手工正文，续跑时会重新核验。</p>
        <div class="actions"><button class="primary" id="saveManual">保存并暂停</button>
        <button type="button" id="unlock">解除保护</button></div></form></details>`
          : ''
      }
      ${
        canEdit
          ? `<details><summary>修改计划与核准证据</summary>
        <form id="editPlan"><label>研究目标<textarea name="goal" rows="3" placeholder="留空不修改"></textarea></label>
        <label>实验记录<textarea name="experimental_log" rows="3" placeholder="留空不修改"></textarea></label>
        <label>章节<select name="section">${Object.entries(sections)
          .map(([k, v]) => `<option value="${k}">${v}</option>`)
          .join('')}</select></label>
        <label>修订要求<textarea name="scope" placeholder="仅重写此章，留空不修改"></textarea></label>
        ${r.audit
          .filter((x) => x.approval_id && !x.supported)
          .map(
            (x) =>
              `<p>${esc(x.claim)}</p><div class="note">${esc(x.evidence?.text)}</div><label class="check"><input name="evidence" type="checkbox" value="${esc(x.approval_id)}">已人工核对本条原文</label><br>`,
          )
          .join('')}
        <button>应用修改并暂停</button></form></details>`
          : ''
      }
      <div class="actions"><button id="trace">查看调用明细</button></div><div id="traceOut"></div></div></div>`,
    bind() {
      events(path, t, client);
      on('back', () => go('tasks'));
      on('reload', () => go('task', id));
      const revision = { version: t.plan_version, expected_epoch: t.epoch };
      if ($('manual')) {
        const fillManual = () => {
          const k = $('manualKey').value;
          $('manualText').value = r.sections[k];
          $('unlock').hidden = !r.protected.includes(k);
        };
        fillManual();
        $('manualKey').onchange = fillManual;
        const updateManual = async (text) => {
          await post(path + '/edit', { ...revision, manual: { [$('manualKey').value]: text } });
          await go('task', id);
        };
        on('manual', () => updateManual($('manualText').value), 'submit');
        on('unlock', () => {
          if (confirm('确认解除手工保护并允许重新生成该章节？')) return updateManual(null);
        });
      }
      buttons.forEach(([name, label]) =>
        on('do-' + name, async () => {
          if (['cancel', 'reject'].includes(name) && !confirm('确认' + label + '？')) return;
          if (
            t.provider === 'live' &&
            ['resume', 'approve'].includes(name) &&
            !confirm('继续调用已配置的模型，会发送相关材料并可能计费。确定继续？')
          )
            return;
          await post(path + '/' + name, revision);
          await go('task', id);
        }),
      );
      on('trace', async () => {
        const d = await api(path + '/trace');
        $('traceOut').innerHTML = `<pre>${esc(JSON.stringify(d, null, 2))}</pre>`;
      });
      on(
        'editPlan',
        async () => {
          const f = new FormData($('editPlan')),
            body = { ...revision };
          for (const k of ['goal', 'experimental_log']) if (f.get(k).trim()) body[k] = f.get(k);
          if (f.get('scope').trim()) body.sections = { [f.get('section')]: f.get('scope') };
          if (f.has('evidence'))
            body.evidence_approvals = [...new Set([...(r.approvals || []), ...f.getAll('evidence')])];
          await post(path + '/edit', body);
          await go('task', id);
        },
        'submit',
      );
      for (const k of r.files)
        on('file-' + k, async () => {
          const b = await (await api(path + '/files/' + k, { raw: true })).blob();
          signal.throwIfAborted();
          const a = document.createElement('a');
          a.href = URL.createObjectURL(b);
          a.download = id + '.' + ({ archive: 'zip', draft: 'tex' }[k] || k);
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href), 60000);
        });
    },
  };
}
let loginNotifications = 0;
async function startSession() {
  const before = loginNotifications;
  const ticket = new URLSearchParams(location.hash.slice(1)).get('ticket');
  if (ticket) history.replaceState(null, '', location.pathname);
  $('login').hidden = true;
  $('opening').hidden = false;
  try {
    await connect(ticket);
  } catch (e) {
    // Another tab may have signed in while this tab was awaiting an older 401.
    if (e.status === 401 && before !== loginNotifications) return startSession();
    signOut(e.status === 401
      ? '请运行项目根目录的 app.py 自动登录工作台。'
      : '未能连接工作台，请确认服务已启动后重新连接。');
  }
}
on('reconnect', startSession);
window.addEventListener('hashchange', () => {
  if (new URLSearchParams(location.hash.slice(1)).has('ticket')) startSession();
});
authEvents?.addEventListener('message', ({ data }) => {
  if (data.type === 'logout') signOut('已退出工作台。重新运行 app.py 即可自动登录。');
  if (data.type === 'login') {
    loginNotifications++;
    if (!$('login').hidden || (me.user && me.user !== data.user)) startSession();
  }
});
async function init() {
  // Discard credentials left in this tab by the previous launcher.
  sessionStorage.removeItem('paper-access');
  await startSession();
  try {
    const result = await (await fetch('/health/ready')).json();
    $('service').innerHTML = result.status === 'ok' ? '<i class="dot"></i>服务在线' : '服务已降级';
  } catch {
    $('service').textContent = '服务未连接';
  }
}
init();
