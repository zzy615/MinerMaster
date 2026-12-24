import {expect, test} from '@playwright/test';
import {writeFile} from 'node:fs/promises';

test('admitted factor matrix and non-admitted results have distinct, navigable lists', async ({page}) => {
  const config = {horizon: 5, rebalance_interval: 5, direction: 1,
    test_start: '2025-01-01', test_end: '2025-12-31', currency: 'CNY'};
  const strategy = {sharpe: 1.4, calmar: 2.1, pnl: [], drawdown: [], winning_rate: .6};
  const factors = ['12345678-first', '87654321-second', '24681357-rejected'].map((id, index) => ({
    id, freeze_id: id, expression: ['close', 'volume', 'ts_mean(close, 5)'][index], status: index === 2 ? 'rejected' : 'active',
    admission_mode: 'test', mode: 'cross_sectional', engine: 'random', task_id: 'matrix-task',
    dataset_id: 'synthetic', dataset_version: 'v1', fields: ['close'],
    test_metrics: {ic: .04, sharpe: 1.4}, report: {config, strategy, purpose: 'validation', attribution: {}},
  }));
  await page.route('**/api/factors?summary=true', route => route.fulfill({json: factors}));
  for (const factor of factors) {
    const base = '**/api/factors/' + factor.id;
    await page.route(base, route => route.fulfill({json: factor}));
    await page.route(base + '/holdout', route => route.fulfill({json: {decision: {rule_version: '4'}, report: {
      id: factor.id, independence: 'selection', report: {config, strategy, purpose: 'admission_test', ic: .04},
    }}}));
    await page.route(base + '/portfolio-comparison?holdout_id=' + factor.id, route => route.fulfill({json: {
      report: {position_mode: 'long_only', strategy: {...strategy, sharpe: .8}},
    }}));
  }
  await page.route('**/api/similarity/factors**',route=>{
    const q=new URL(route.request().url()).searchParams;
    return route.fulfill({json:q.has('snapshot')?{matrix:q.has('anchor')?[[.5,1]]:[[1,.5],[.5,1]]}:
      {snapshot:'v',items:factors.slice(0,2).map(f=>({...f,pool:'A'}))}});
  });
  await page.goto('/');
  await page.getByRole('button', {name: '因子库', exact: true}).click();
  await expect(page.getByRole('heading', {name: '已入库因子'})).toBeVisible();
  await expect(page.getByText('收盘价 · 滚动均值 · 5', {exact: true})).toHaveCount(0);
  await page.getByRole('button', {name: '入库因子相关性', exact: true}).click();
  const heatmap = page.getByRole('table', {name: '全库因子相关性热力图'});
  await expect(heatmap.getByRole('cell', {name: '0.50', exact: true})).toHaveCount(2);
  await page.getByLabel('基准因子').selectOption(factors[1].id);
  const second = heatmap.getByRole('button', {name: '成交量'});
  await expect(second).toHaveAttribute('aria-current', 'true');
  await second.click();
  await expect(page.getByRole('heading', {name: '成交量'})).toBeVisible();
  await expect(page.getByText('因子基本信息', {exact: true})).toBeVisible();
  await expect(page.getByRole('heading', {name: '测试集因子表现'})).toBeVisible();
  const verdict = page.getByRole('region', {name: '测试准入裁决'});
  await expect(verdict.getByRole('heading', {name: '测试准入裁决 · 规则 4'})).toBeVisible();
  await expect(verdict.getByRole('row', {name: 'Sharpe 0.8 1.4'})).toBeVisible();
  await expect(heatmap).toHaveCount(0);
  await page.getByRole('button', {name: /返回因子库/}).click();
  await expect(second).toHaveAttribute('aria-current', 'true');
  await page.getByRole('button', {name: '因子表现', exact: true}).click();
  await expect(page.getByRole('heading', {name: '未入库因子'})).toBeVisible();
  await expect(page.getByText('成交量', {exact: true})).toHaveCount(0);
  const search = page.getByRole('textbox', {name: '搜索因子'});
  await search.fill('滚动均值');
  await page.getByRole('row').filter({hasText: '收盘价 · 滚动均值 · 5'}).getByRole('button', {name: /查看/}).click();
  await expect(page.getByRole('heading', {name: '收盘价 · 滚动均值 · 5'})).toBeVisible();
  await page.getByRole('button', {name: /返回因子列表/}).click();
  await expect(search).toHaveValue('滚动均值');
});

test('workspace initializes source defaults and returns to task list', async ({page}) => {
  const defaults = {train_end: '2021-12-31', validation_start: '2022-01-01',
    validation_end: '2022-12-31', test_start: '2023-01-01', test_end: '2023-12-31',
    commission_bps: 4.5, slippage_bps: 2, cost_mode: 'net'};
  const latest = {id: 'latest', engine: 'minermaster', idea: '低波动反转', input_start: '2020-01-01',
    created_at: 1750000000, status: 'completed', form_defaults: defaults};
  await page.route('**/api/tasks?summary=true', route => route.fulfill({json: [
    {...latest, id: 'older', idea: '旧任务', created_at: latest.created_at - 1,
      form_defaults: {...defaults, commission_bps: 9}},
    latest,
  ]}));
  await page.route('**/api/tasks/latest',r=>r.fulfill({json:{...latest,nodes:[],rounds:[],schedule:[],result_ids:[]}}));
  await page.goto('/');

  for (const [label, value] of [
    ['研究起点（UTC）', '2021-01-01'], ['训练结束', '2024-12-31'],

    ['准入测试开始', '2025-01-01'], ['准入测试结束', '2026-10-19'],
    ['佣金 / bp', '5'], ['滑点 / bp', '3'], ['收益模式', 'net'],
  ]) await expect(page.getByLabel(label, {exact: true})).toHaveValue(value);
  await page.getByRole('button', {name: '挖掘过程与结果', exact: true}).click();
  await expect(page.getByLabel('选择研究任务').getByRole('option', {name: /低波动反转 · MinerMaster/})).toHaveCount(1);
  await page.getByLabel('选择研究任务').selectOption('latest');
  await page.getByRole('button',{name:/返回任务列表/}).click();
  await expect(page.getByRole('button',{name:'查看过程'})).toHaveCount(2);
  await page.getByRole('button', {name: '挖掘任务工作台', exact: true}).click();
  await page.getByLabel('佣金 / bp').fill('0');
  await page.getByRole('button', {name: '刷新', exact: true}).click();
  await expect(page.getByLabel('佣金 / bp')).toHaveValue('0');
});

test('multisource research, admission evidence, operator catalog and group charts', async ({page, request}) => {
  page.setDefaultTimeout(12000);
  const started = Date.now();
  const csv = 'timestamp,available_date,period_end,ticker,profit\n' + Array.from({length: 10}, (_, i) =>
    '2024-01-05,2024-01-05,2023-12-31,SYN0' + i + ',' + (20 + i * 2)).join('\n') +
    '\n2024-02-15,2024-02-15,2023-12-31,SYN00,43\n';
  const upload = await request.post('/api/uploads?filename=workflow-financials.csv', {data: Buffer.from(csv)});
  expect(upload.ok()).toBeTruthy();
  const financial = await request.post('/api/datasets/import', {data: {
    upload_id: (await upload.json()).upload_id,
    metadata: {name: '多源验收财务样例', asset_class: 'equity', market: 'SYNTHETIC', data_type: 'financials',
      frequency: '1d', source: 'synthetic-test', timezone: 'UTC'},
    mapping: {timestamp: 'timestamp', available_date: 'available_at', period_end: 'period_end', ticker: 'symbol'},
  }});
  expect(financial.ok(), await financial.text()).toBeTruthy();
  const financialId = (await financial.json()).id;

  await page.goto('/');
  await page.getByRole('button', {name: '创建合成样例'}).click();

  await page.getByLabel('研究引擎').selectOption('random');
  await page.getByRole('checkbox', {name: 'volume', exact: true}).check();
  await page.getByLabel('研究起点（UTC）').fill('2024-01-01');
  await page.getByLabel('候选数量上限').fill('2');
  await page.getByRole('button', {name: '添加辅助数据集'}).click();
  await page.getByLabel('数据集与版本').selectOption(financialId);
  await page.getByRole('checkbox', {name: 'profit', exact: true}).check();
  await expect(page.getByLabel('公式别名')).toHaveValue('aux1_profit');
  await page.getByRole('button', {name: '预检输入预算'}).click();
  await expect(page.getByRole('heading', {name: '数据对齐结果'})).toBeVisible({timeout: 30000});
  await expect(page.getByText(/匹配 87\.5%/)).toBeVisible();

  const submitted = page.waitForResponse(r => r.url().endsWith('/api/tasks') && r.request().method() === 'POST');
  await page.getByRole('button', {name: /启动挖掘任务/}).click();
  const response = await submitted;
  expect(response.ok(), await response.text()).toBeTruthy();
  const taskId = (await response.json()).id;
  const taskRow = page.locator('tbody tr').filter({hasText: taskId.slice(0, 10)});
  await expect(taskRow.getByText('已完成', {exact: true})).toBeVisible({timeout: 45000});
  const task = await (await request.get('/api/tasks/' + taskId)).json();
  expect(task.input_plan.auxiliary_sources[0].dataset_id).toBe(financialId);
  expect(task.peak_rss).toBeGreaterThan(0);
  await taskRow.getByRole('button', {name: '查看过程'}).click();
  await expect(page.getByRole('heading', {name: '研究轨迹'})).toBeVisible();
  await expect(page.getByRole('heading', {name: '数据对齐结果'})).toBeVisible();

  const complex = task.nodes.find((node: any) => node.expression?.includes('ts_decay_linear') && node.factor_id);
  expect(complex?.expression).toContain('aux1_profit');
  const complexFactor = await (await request.get('/api/factors/' + complex.factor_id)).json();
  const admitted = complexFactor.status === 'active';
  await page.getByRole('button', {name: admitted ? '因子库' : '因子表现', exact: true}).click();
  await page.getByRole('textbox', {name: admitted ? '搜索入库因子' : '搜索因子', exact: true}).fill(complex.factor_id);
  const factorRow = page.locator('tbody tr').filter({hasText: 'ts_decay_linear'}).first();
  await factorRow.getByRole('button', {name: /查看|表现/}).first().click();
  const validation = page.getByText('验证集参数与试算证据',{exact:true});
  await validation.click();
  await expect(page.getByText('验证区间 · 参数择优', {exact:true})).toBeVisible();
  await validation.click();

  const chart = page.getByRole('img', {name: '多空组合累计损益和最大回撤'});
  await expect(chart).toBeVisible({timeout:30000});
  const verdict = page.getByRole('region', {name: '测试准入裁决'});
  const comparison = verdict.getByRole('table', {name: '纯做多与多空回测指标'});
  await expect(comparison.getByRole('columnheader', {name: '纯做多'})).toBeVisible();
  await expect(comparison.getByRole('columnheader', {name: '多空组合 · 准入组合'})).toBeVisible();
  const longOnly = page.getByRole('img', {name: '纯做多累计损益和最大回撤'});
  await expect(longOnly.locator('path[stroke="#168364"]')).toBeVisible({timeout: 30000});
  await expect(chart.locator('path[stroke="#435caa"]')).toBeVisible();
  await expect(verdict).toHaveCount(1);
  await expect(chart).toHaveCount(1);
  await expect(longOnly).toHaveCount(1);
  await expect(page.getByRole('heading', {name: '纯做多与多空表现', exact: true})).toHaveCount(0);
  await expect(page.getByRole('heading', {name: /准入检查/})).toBeVisible();
  const saved = (await (await request.get('/api/factors/' + complex.factor_id + '/holdout')).json()).report;
  expect(saved.report.purpose).toBe('admission_test');
  const chartSize = await chart.boundingBox();
  expect(chartSize?.width).toBeGreaterThan(900);
  expect(chartSize?.height).toBeGreaterThan(300);
  await page.getByRole('button', {name: '放大图表 · 多空组合', exact: true}).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('p').filter({hasText: /峰值.*谷底/})).toBeVisible();
  await dialog.getByRole('img', {name: '多空组合累计损益和最大回撤'}).press('ArrowRight');
  await expect(dialog.locator('.chart-note')).toContainText(saved.report.strategy.pnl[0].timestamp.slice(0,10));
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);

  const queued = page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/group-report') && r.request().method() === 'POST');
  await page.getByRole('button', {name: '计算分位数净值'}).click();
  const navJob = await (await queued).json();
  await expect(page.getByRole('img', {name: '分位数组合净值'})).toBeVisible({timeout: 30000});
  const legend = page.getByRole('button', {name: '第 1 组', exact: true});
  await expect(legend).toHaveAttribute('aria-pressed', 'true');
  await legend.click();
  await expect(legend).toHaveAttribute('aria-pressed', 'false');
  await page.setViewportSize({width: 820, height: 900});
  await expect(chart).toBeVisible();
  expect((await chart.boundingBox())?.width).toBeGreaterThan(450);

  await page.getByRole('button', {name: /算子库/}).click();
  await page.getByRole('textbox', {name: '名称或版本'}).fill('ts_decay_linear');
  await expect(page.getByRole('cell', {name: /ts_decay_linear@1/})).toBeVisible();
  const navDetails = await (await request.get('/api/data-jobs/' + navJob.id)).json();
  const rerun = await request.post('/api/tasks/' + taskId + '/rerun');
  expect(rerun.ok()).toBeTruthy();
  expect((await rerun.json()).auxiliary_sources[0].version).toBe(task.auxiliary_sources[0].version);
  await writeFile('../reports/factor-research-workflow.json', JSON.stringify({
    status: 'passed', fixture: 'synthetic daily bars and financial announcements',
    rows: task.input_plan.rows, symbols: task.input_plan.symbols.length,
    financialCoverage: task.input_plan.auxiliary_sources[0].coverage,
    estimatedInputBytes: task.input_plan.estimated_bytes, researchPeakRssBytes: task.peak_rss,
    researchSeconds: task.elapsed_seconds, groupReportPeakRssBytes: navDetails.sampled_peak_rss || navDetails.progress?.peak_rss,
    groupReportSeconds: navDetails.progress?.seconds, endToEndSeconds: (Date.now() - started) / 1000,
    expression: complex.expression,
  }, null, 2), 'utf8');
});
