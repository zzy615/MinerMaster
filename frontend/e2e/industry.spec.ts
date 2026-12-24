import {expect, test} from '@playwright/test';

test('industry import and research workspace expose timing controls and operator mappings', async ({page}) => {
  const source = {id: 'industry', version: 'industry-version', name: '一级行业', data_type: 'industry',
    fields: [{name: 'industryID1', mapped_to: 'industryID1'}]};
  const price = {id: 'price', version: 'price-version', name: '沪深日线', data_type: 'bars',
    fields: [{name: 'close', mapped_to: 'close'}]};
  await page.route('**/api/datasets', route => route.fulfill({json: [price, source]}));
  await page.goto('/');
  await page.getByRole('button', {name: '数据获取', exact: true}).click();
  await page.getByLabel('文件或目录').fill('F:\\daily_data\\04_industry\\01_local_industry_dummies');
  await expect(page.getByLabel('证券主表路径')).toHaveValue(/security_master\.csv/);
  await expect(page.getByLabel('行业时点证据 CSV（可选）')).toBeVisible();

  await page.getByRole('button', {name: '挖掘任务工作台', exact: true}).click();
  await page.getByRole('button', {name: '添加辅助数据集'}).click();
  await page.getByLabel('数据集与版本').selectOption(source.id);
  const mode = page.getByLabel('行业数据用途');
  await expect(mode).toHaveValue('strict');
  await expect(page.getByLabel('上海信号时点')).toHaveValue('15:00');
  await mode.selectOption('exploration');
  await expect(page.getByText(/探索结果不能进入正式因子库/)).toBeVisible();
  const preflightId = '1'.repeat(32);
  await page.route('**/api/data-jobs', route => {
    const {params} = route.request().postDataJSON();
    expect(params.auxiliary_sources[0]).toMatchObject({
      dataset_id: source.id, industry_mode: 'exploration', signal_time: '15:00', fields: {industryID1:'industry_group'},
    });
    return route.fulfill({json: {id: preflightId, operation: 'input_plan', status: 'queued'}});
  });
  await page.route('**/api/data-jobs/' + preflightId, route => route.fulfill({json: {
    id: preflightId, operation: 'input_plan', status: 'completed', result: {
      rows: 12, symbols: ['000001.SZ'], estimated_bytes: 1048576, start:'2024-01-01', end:'2024-01-03',
      auxiliary_sources: [{dataset_id: source.id, version: source.version, name:'一级行业',
        industry_mode:'exploration', time_match:'asof', matched_rows:10, unmatched_rows:2, coverage:10/12,
        rows_read: 10, structural_rows:10, verified_rows:0, total_rows:12, unmapped_rows:2, conflict_rows:0,
        fields: {industryID1:'industry_group'}}],
    },
  }}));
  await page.getByRole('button', {name: '预检输入预算'}).click();
  await expect(page.getByText(/行业结构匹配 10\/12.*时点已验证 0\/12/)).toBeVisible();

  await page.getByRole('button', {name: '算子库', exact: true}).click();
  const search = page.getByLabel('名称或版本');
  await search.fill('indneutralize');
  await expect(page.getByText('需要行业分类参数 group')).toBeVisible();
  await page.getByText(/公开来源映射/).click();
  await expect(page.getByRole('cell', {name:'INDNEUTRALIZE', exact:true})).toBeVisible();
});
