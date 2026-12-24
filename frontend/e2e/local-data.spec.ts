import {test, expect} from '@playwright/test';
import {mkdir, mkdtemp, rm, writeFile} from 'node:fs/promises';
import {resolve, join} from 'node:path';

test('Tushare root previews tables and registers selected versions', async ({page, request}) => {
  const directory = await mkdtemp(resolve(process.env.MINERMASTER_TEST_FIXTURES || '../reports', 'financial-browser-'));
  const root = join(directory, '14_financials');
  const featureFields = 'assets_to_eqt,assets_turn,ca_turn,cash_ratio,current_ratio,currentdebt_to_debt,debt_to_assets,fa_turn,grossprofit_margin,int_to_talcap,netprofit_margin,op_of_gr,quick_ratio,roa,roe,roic';
  const tables: Record<string,string> = {
    '01_tushare_income': 'ts_code,end_date,ann_date,f_ann_date,report_type,revenue\n000001.SZ,20240331,20240426,20240426,1,120\n',
    '02_tushare_balancesheet': 'ts_code,end_date,ann_date,f_ann_date,report_type,comp_type\n000001.SZ,20240331,20240426,20240426,1,1\n',
    '04_tushare_fina_indicator': 'ts_code,end_date,ann_date,' + featureFields + '\n000001.SZ,20240331,20240426,' +
      featureFields.split(',').map(name => name === 'roe' ? '' : '1').join(',') + '\n',
    '06_tushare_fina_mainbz': 'ts_code,end_date\n000001.SZ,20240331\n',
  };
  for (const [name, content] of Object.entries(tables)) {
    const folder = join(root, name);
    await mkdir(folder, {recursive: true});
    await writeFile(join(folder, 'data.csv'), content);
  }
  await page.goto('/');
  await page.getByRole('button', {name: /数据获取/}).click();
  await page.getByLabel('文件或目录').fill(root);
  await page.getByRole('button', {name: '预览财务目录'}).click();
  await expect(page.getByText(/主营构成.*源行缺少实际披露时点/)).toBeVisible({timeout: 30000});
  await page.getByText(/利润表.*1 行/).click();
  const income = page.locator('details').filter({has: page.getByText(/利润表.*1 行/)});
  await expect(income.getByText(/报表类型 1（1）/)).toBeVisible();
  await income.getByLabel('研究字段（逗号分隔，留空登记全部字段）').fill('revenue');
  await page.getByText(/资产负债表.*1 行/).click();
  await page.getByText(/财务指标.*1 行/).click();
  await page.getByLabel('登记资产负债表', {exact:true}).uncheck();
  await page.getByLabel('确认日期精度的公告按上海时区次自然日可用').check();
  await page.getByRole('button', {name: '登记所选财务子表'}).click();
  await expect(page.getByText(/01_tushare_income · 已完成/)).toBeVisible({timeout: 30000});
  await expect(page.getByText(/04_tushare_fina_indicator · 已完成/)).toBeVisible({timeout: 30000});
  await expect(page.getByText('等待同一目录的资产负债表后自动填补')).toBeVisible();
  await page.getByLabel('登记利润表', {exact:true}).uncheck();
  await page.getByLabel('登记财务指标', {exact:true}).uncheck();
  await page.getByLabel('登记资产负债表', {exact:true}).check();
  await page.getByRole('button', {name: '登记所选财务子表'}).click();
  await expect(page.getByText('财务比率自动填补 · 已完成')).toBeVisible({timeout: 30000});
  await expect(page.getByText(/已估算 0 个缺失值/)).toBeVisible();
  await page.reload();
  await page.getByRole('button', {name: /数据获取/}).click();
  await expect(page.getByText('财务比率自动填补 · 已完成')).toBeVisible();
  const records = (await (await request.get('/api/datasets')).json()).filter((item: any) =>
    item.source_files?.some((file: any) => file.path.startsWith(directory)));
  expect(records.map((item: any) => item.financial_profile).sort()).toEqual(
    ['01_tushare_income', '02_tushare_balancesheet', '04_tushare_fina_indicator']);
  expect(records.every((item: any) => item.financial_evidence === null)).toBeTruthy();
  for (const name of Object.keys(tables)) await rm(join(root, name, 'data.csv'), {force: true});
});

test('local data directory publishes a named Feather shard', async ({page}) => {
  const folder = await mkdtemp(resolve(process.env.MINERMASTER_TEST_FIXTURES || '../reports', 'local-browser-'));
  try {
    const file = join(folder, 'daily.csv');
    const days = Array.from({length: 16}, (_, i) => '2025-01-' + String(i + 2).padStart(2, '0'));
    await writeFile(file, 'date,symbol,close\n' + days.map((day, i) => `${day},000001,${20 + i % 5 + i * 0.2}\n`).join(''));
    await page.goto('/');
    await page.getByRole('button', {name: /数据获取/}).click();
    await page.getByLabel('文件或目录').fill(folder);
    await page.getByRole('button', {name: '查找文件'}).click();
    await page.getByRole('checkbox', {name: file, exact: true}).check();
    await page.getByText('高级设置', {exact:true}).click();
    await page.getByLabel('字段映射 JSON').fill('{"date":"timestamp","symbol":"symbol"}');
    await page.getByLabel('分批参数 JSON').fill('{"scan_bytes":1,"output_bytes":1}');
    await page.getByLabel('登记方式').selectOption('managed');
    await page.getByLabel('输出格式').selectOption('feather');
    await page.getByRole('button', {name: '开始分片转换'}).click();
    const status = page.getByRole('status').filter({hasText: '已完成'});
    await expect(status).toContainText('datasets/equity/cn/bars/1d/local/daily_stock--');
    const datasets = await (await page.request.get('/api/datasets')).json();
    const record = datasets.find((item: any) => item.source_files?.[0]?.path === file);
    expect(record.shards.map((item: any) => item.path)).toEqual(days.map(day => `date=${day}/part-000000.feather`));
    await page.getByLabel('登记方式').selectOption('external');
    const registering = page.waitForResponse(response => response.url().endsWith('/api/data-jobs') && response.request().method() === 'POST');
    await page.getByRole('button', {name: '登记只读引用'}).click();
    const referenceJob = await (await registering).json();
    await expect(status).toContainText('v-' + referenceJob.id, {timeout:30000});
    const updated = await (await page.request.get('/api/datasets')).json();
    const reference = updated.find((item: any) => item.storage_mode === 'external' && item.id === referenceJob.id);
    expect(reference.shards).toEqual([]);
    await page.reload();
    await page.getByRole('button', {name: /数据获取/}).click();
    await expect(status).toContainText(reference.path);
    await page.getByRole('button', {name: /挖掘任务工作台/}).click();
    await page.getByLabel('数据集 / 固定版本').selectOption(record.id);
    await page.getByLabel('研究引擎').selectOption('random');
    await page.getByLabel('研究起点（UTC）').fill('2025-01-01');
    await page.getByLabel('标的范围确认').selectOption('all');
    await page.getByLabel('训练结束').fill('2025-01-08');
    await page.getByLabel('研究区间', {exact:true}).selectOption('three');
    await page.getByLabel('验证开始').fill('2025-01-09');
    await page.getByLabel('验证结束').fill('2025-01-13');
    await page.getByLabel('准入测试开始').fill('2025-01-14');
    await page.getByLabel('准入测试结束').fill('2025-01-17');
    await page.getByLabel('候选预测周期 / bar').fill('1');
    await page.getByRole('button', {name: '预检输入预算'}).click();
    await expect(page.getByText(/预计 .* MiB · .* 行 · 1 个标的/)).toBeVisible();
    await page.locator('details').filter({hasText: '更多任务参数'}).locator('summary').click();
    await page.locator('details').filter({hasText: '更多任务参数'}).locator('textarea').fill('{"memory_mb":999999}');
    await page.getByRole('button', {name: /启动挖掘任务/}).click();
    await expect(page.getByRole('alert')).toContainText('申请内存超过本机共享额度');
    await page.locator('details').filter({hasText: '更多任务参数'}).locator('textarea').fill('{}');
    await page.getByLabel('候选数量上限').fill('1');
    const submitted = page.waitForResponse(response => response.url().endsWith('/api/tasks') && response.request().method() === 'POST');
    await page.getByRole('button', {name: /启动挖掘任务/}).click();
    const task = await (await submitted).json();
    expect(task.dataset_id).toBe(record.id);
    await expect(page.locator('tbody tr').filter({hasText: task.id.slice(0, 10)}).getByText('已完成', {exact: true}))
      .toBeVisible({timeout: 40000});
  } finally {
    await rm(join(folder, 'daily.csv'), {force: true});
  }
});

test('cancelling a local conversion leaves no available version', async ({page}) => {
  const folder = await mkdtemp(resolve(process.env.MINERMASTER_TEST_FIXTURES || '../reports', 'local-cancel-'));
  const file = join(folder, 'long.csv');
  try {
    await writeFile(file, 'date,ticker,close\n' + '2025-01-02,000001,20\n'.repeat(350000));
    await page.goto('/');
    await page.getByRole('button', {name: /数据获取/}).click();
    await page.getByLabel('文件或目录').fill(folder);
    await page.getByRole('button', {name: '查找文件'}).click();
    await page.getByRole('checkbox', {name: file, exact: true}).check();
    await page.getByLabel('登记方式').selectOption('managed');
    const submitted = page.waitForResponse(response => response.url().endsWith('/api/data-jobs') && response.request().method() === 'POST');
    await page.getByRole('button', {name: '开始分片转换'}).click();
    const job = await (await submitted).json();
    await page.getByRole('button', {name: '取消作业'}).click();
    await expect(page.getByRole('status').filter({hasText: '已取消'})).toBeVisible();
    const datasets = await (await page.request.get('/api/datasets')).json();
    expect(datasets.some((item: any) => item.id === job.id)).toBeFalsy();
  } finally {
    await rm(file, {force: true});
  }
});
test('imports a whole nested folder without selecting a preview page', async ({page}) => {
  const folder = await mkdtemp(resolve(process.env.MINERMASTER_TEST_FIXTURES || '../reports', 'local-folder-'));
  const nested = join(folder, 'sub');
  await mkdir(nested);
  const paths = [join(folder, 'one.csv'), join(nested, 'two.csv'), join(nested, 'three.csv')];
  try {
    for (const [index, file] of paths.entries()) {
      await writeFile(file, `tradeDate,ticker,close\n2025-01-0${index + 2},000001,${20 + index}\n`);
    }
    await page.goto('/');
    await page.getByRole('button', {name: /数据获取/}).click();
    await page.setViewportSize({width:375,height:780});
    await expect(page.getByRole('heading', {name:'从本机导入'})).toBeVisible();
    await expect(page.locator('footer')).toHaveCount(0);
    await expect(page.getByRole('heading', {name:'在线行情获取'})).toHaveCount(0);
    await page.getByRole('button', {name:'在线获取', exact:true}).click();
    await expect(page.getByRole('heading', {name:'在线行情获取'})).toBeVisible();
    await page.getByRole('button', {name:'本地导入', exact:true}).click();
    await expect(page.getByRole('heading', {name:'数据目录'})).toBeVisible();
    const panel = page.locator('.import-workspace');
    expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
    await page.getByLabel('文件或目录').fill('"' + folder + '"');
    await page.getByText('高级设置', {exact:true}).click();
    await page.getByLabel('分批参数 JSON').fill('{"page_size":1,"discovery_entries":2,"seconds":1,"memory_mb":1,"scan_bytes":1,"output_bytes":1}');
    const submitted = page.waitForResponse(response => response.url().endsWith('/api/data-jobs') && response.request().method() === 'POST');
    await page.getByRole('button', {name: '导入整个文件夹'}).click();
    const job = await (await submitted).json();
    expect(job.budget.seconds).toBeNull();
    expect(job.budget.memory_mb).toBeNull();
    expect(job.budget.scan_bytes).toBeNull();
    expect(job.budget.output_bytes).toBeNull();
    const status = page.getByRole('status').filter({hasText: 'v-' + job.id});
    await expect(status).toContainText('找到 3 个文件');
    const details = await (await page.request.get('/api/datasets/' + job.id + '/storage')).json();
    expect(details.total_sources).toBe(3);
    expect(details.total_shards).toBe(0);
    const row = page.locator('tbody tr').filter({hasText: job.id.slice(0, 10)});
    page.once('dialog', dialog => dialog.accept());
    await row.getByRole('button', {name:'删除数据集'}).click();
    await expect(row).toHaveCount(0);
    expect((await page.request.get('/api/datasets/' + job.id + '/storage')).status()).toBe(404);
    await expect(page.getByRole('button', {name:'查找文件'})).toBeEnabled();
    await page.getByRole('button', {name:'查找文件'}).click();
    await expect(page.getByRole('checkbox', {name:paths[0], exact:true})).toBeVisible();
  } finally {
    for (const file of paths) await rm(file, {force: true});
  }
});
