// Run only against the loopback deployment. No real inference or private research.
const { chromium } = require('playwright');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const path = require('node:path');
const home = path.resolve(__dirname, '../..');
const env = fs.readFileSync(path.join(home, '.paper.env'), 'utf8');
const evaluate = JSON.parse(env.match(/^PAPER_EXTRA_USERS='(.*)'$/m)[1]).verification;
const url = 'http://127.0.0.1:' + Number(env.match(/^PAPER_HTTP_PORT=(\d+)$/m)[1]);
const out = process.argv[2] || path.join(home, 'local-results', 'browser');
fs.mkdirSync(out, { recursive: true });

// All API requests in this fresh context are fixtures, including submit and upload.
async function checkProjectSwitch(browser) {
  const page = await browser.newPage();
  const submits = [], uploads = [];
  let releaseUpload;
  const wait = new Promise((resolve) => { releaseUpload = resolve; });
  try {
    await page.route(url + '/api/**', async (route) => {
      const req = route.request(), api = new URL(req.url()).pathname;
      if (api === '/api/me') return route.fulfill({ json: { user: 'fixture', allow_live: true } });
      if (api === '/api/sessions/main') return route.fulfill({ json: {
        version: 7, instruction: '服务端生成的完整要求',
        turns: [{ intent: 'paper', prompt: '写论文', original: '要求', confidence: 1 }],
      } });
      if (api === '/api/tasks' && req.method() === 'GET') return route.fulfill({ json: { tasks: [] } });
      if (api === '/api/tasks') {
        submits.push(req.postDataJSON());
        return route.fulfill({ status: 422, json: { detail: '仅检查请求' } });
      }
      if (api === '/api/figures/upload') {
        uploads.push(req.headers()['x-project']);
        await wait;
        return route.fulfill({ json: { asset: 'fixture.png', caption: 'fixture' } });
      }
      return route.abort();
    });
    await page.goto(url);
    await page.click('#apply');
    const goal = page.locator('#submitTask [name=goal]');
    assert.equal(await goal.inputValue(), '服务端生成的完整要求');
    await page.fill('#submitTask [name=log]', 'Synthetic experiment');
    await page.check('#submitTask [name=confirm]');
    const submit = () => page.click('#submitTask button.primary');
    for (const edited of [false, true]) {
      if (edited) await goal.fill('手动改写的要求');
      await Promise.all([page.waitForResponse(url + '/api/tasks'), submit()]);
    }
    assert.equal(submits[0].thread, 'main');
    assert.equal(submits[0].version, 7);
    assert.equal(submits[0].goal, undefined);
    assert.equal(submits[1].goal, '手动改写的要求');
    assert.equal(submits[1].thread, undefined);
    await page.setInputFiles('#submitTask [name=figures]', ['one', 'two'].map((id) => ({
      name: id + '.png', mimeType: 'image/png', buffer: Buffer.from('fixture'),
    })));
    await Promise.all([page.waitForRequest(url + '/api/figures/upload'), submit()]);
    await page.click('#project');
    await page.fill('#switch input', 'project-b');
    await page.click('#switch .primary');
    await page.locator('#prompt').waitFor();
    releaseUpload();
    await page.waitForLoadState('networkidle');
    assert.deepEqual(uploads, ['default']);
    assert.equal(submits.length, 2);
    assert.equal(await page.locator('#project span').innerText(), 'project-b');
  } finally {
    releaseUpload();
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  const errors = [];
  const context = await browser.newContext({
    viewport: { width: 1390, height: 910 },
    locale: 'zh-CN',
    acceptDownloads: true,
  });
  const p = await context.newPage();
  const click = async (s) => p.locator(s).click({ timeout: 12000 });
  const shot = async (s) => p.screenshot({ path: path.join(out, s + '.png'), fullPage: true });
  p.on('pageerror', (e) => errors.push(e.message));
  p.on('dialog', (d) => d.accept());
  try {
    await checkProjectSwitch(browser);
    const project = 'browser-' + Date.now();
    await p.goto(url);
    await p.locator('#login').waitFor();
    await shot('login');
    const ticket = await context.request.post(url + '/api/access', {
      headers: { Authorization: 'Bearer ' + evaluate },
    });
    assert.equal(ticket.status(), 200);
    const code = (await ticket.json()).ticket;
    await p.goto(url + '/?test=1#ticket=' + code);
    await p.locator('#prompt').waitFor({ timeout: 8000 });
    assert.equal(p.url(), url + '/');
    assert.equal(
      (await context.request.post(url + '/api/connect', { data: { ticket: code } })).status(),
      401,
    );
    await click('#project');
    await p.fill('#switch input', project);
    await click('#switch .primary');
    await p.getByText(project, { exact: true }).first().waitFor();
    await p.locator('#prompt').waitFor();
    await shot('desktop');
    await p.fill('#prompt', '找一下太阳能电池的文献');
    await click('#ask button');
    await p.locator('#apply').waitFor({ timeout: 8000 });
    await click('#apply');
    await p.locator('#outcome .ghost').waitFor({ timeout: 8000 });
    await click('#clearChat');
    await p.locator('#clearChat').waitFor({ state: 'detached' });
    await click('#nav-memory');
    await p.fill('#save textarea', '保留基线指标');
    await click('#save .primary');
    await p.locator('#edit-0').waitFor();
    await click('#edit-0');
    await p.fill('#save textarea', '保留原始基线指标');
    await click('#save .primary');
    await p.getByText('保留原始基线指标', { exact: true }).waitFor();
    await click('#delete-0');
    await p.locator('#delete-0').waitFor({ state: 'detached' });
    await click('#nav-books');
    await p.locator('#upload').waitFor();
    await shot('books');
    await click('#nav-stats');
    await p.locator('.metrics').waitFor();
    await click('#create');
    await p.locator('#submitTask').waitFor();
    await click('#sample');
    await p.locator('#events .event').first().waitFor({ timeout: 15000 });
    await p.locator('#file-pdf').waitFor({ timeout: 45000 });
    await p.locator('#events .event').first().waitFor();
    const [download] = await Promise.all([p.waitForEvent('download'), click('#file-pdf')]);
    assert.equal(
      fs
        .readFileSync(await download.path())
        .subarray(0, 5)
        .toString(),
      '%PDF-',
    );
    await shot('result');
    await click('#trace');
    await p.locator('#traceOut pre').waitFor();
    await p.getByText('手工修正正文', { exact: true }).click();
    await p.selectOption('#manualKey', 'conclusion');
    await p.fill('#manualText', 'This evaluation uses synthetic data.');
    await click('#saveManual');
    await p.locator('#do-resume').waitFor({ timeout: 10000 });
    await p.getByText('稿件已更改，请续跑以重新核验引文和实验结果。').waitFor();
    await p.getByText('手工修正正文', { exact: true }).click();
    await p.selectOption('#manualKey', 'conclusion');
    assert.equal(await p.inputValue('#manualText'), 'This evaluation uses synthetic data.');
    assert.ok(await p.locator('#unlock').isVisible());
    await click('#do-resume');
    await p.locator('#file-pdf').waitFor({ timeout: 30000 });
    await p.getByText('结论', { exact: true }).first().click();
    await p
      .getByText('This evaluation uses synthetic data.', { exact: true })
      .first()
      .waitFor({ timeout: 5000 });
    await p.setViewportSize({ width: 393, height: 852 });
    for (const id of ['chat', 'books', 'memory', 'tasks', 'stats']) {
      await click('#nav-' + id);
      await p.locator('#view h1').waitFor();
      if (id === 'chat') await shot('mobile');
      const extra = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      assert.ok(extra <= 1, 'overflow ' + id + ' ' + extra);
    }
    await click('#logout');
    await p.locator('#login').waitFor();
    assert.equal(await p.locator('#workspace').isVisible(), false);
    assert.deepEqual(errors, []);
    console.log(
      JSON.stringify({
        login: true,
        project_switch: true,
        preview_version: true,
        one_use_ticket: true,
        session: true,
        memory: true,
        library: true,
        dashboard: true,
        stream: true,
        pdf: true,
        manual_edit_preserved: true,
        mobile_overflow: false,
        page_errors: errors.length,
        project,
      }),
    );
  } catch (err) {
    await shot('failure').catch(() => {});
    console.error(
      String(err)
        .replace(/ticket=[a-z0-9]+/g, 'ticket=[hidden]')
        .slice(0, 700),
      errors.slice(0, 3),
    );
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
