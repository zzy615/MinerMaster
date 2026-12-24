import {expect, test} from '@playwright/test';

test('fundamental selection, eligibility and period catalog', async ({page}) => {
  const price = {id:'market', name:'沪深日线', version:'v1', data_type:'bars', frequency:'1d',
    fields:[{name:'close', mapped_to:'close'}]};
  await page.route('**/api/datasets', route => route.fulfill({json:[price]}));
  await page.goto('/');
  await page.getByRole('button',{name:'挖掘任务工作台',exact:true}).click();
  await page.getByLabel('研究引擎').selectOption('minermaster');
  await page.getByLabel('主数据集 / 固定版本').selectOption('market');
  await page.getByRole('checkbox',{name:'基本面估值',exact:true}).check();
  await expect(page.getByLabel('基本面估值预测周期')).toHaveValue('10, 20, 40, 60');
  await page.getByLabel('基本面估值预测周期').fill('5, 20');
  const id = 'b'.repeat(32);
  await page.route('**/api/data-jobs', route => {
    const params = route.request().postDataJSON().params;
    expect(params.fundamental).toEqual({valuation:{weight:25,horizons:[5,20]}});
    return route.fulfill({json:{id,operation:'input_plan',status:'queued'}});
  });
  await page.route('**/api/data-jobs/'+id, route => route.fulfill({json:{id,operation:'input_plan',
    status:'completed',result:{rows:20,symbols:['A'],estimated_bytes:2000,auxiliary_sources:[],
      fundamental:{enabled:{},unavailable:{valuation:'缺少当日总市值'}}}}}));
  await page.getByRole('button',{name:'预检输入预算'}).click();
  await expect(page.getByText('缺少当日总市值',{exact:true})).toBeVisible();
  await page.getByRole('checkbox',{name:'close',exact:true}).check();
  await page.getByRole('button',{name:/启动挖掘任务/}).click();
  await expect(page.getByText(/没有可用的基本面方向/)).toBeVisible();
  await page.getByRole('button',{name:'算子库',exact:true}).click();
  await page.getByRole('combobox',{name:'类别',exact:true}).selectOption('financial');
  await expect(page.getByText(/fin_ttm\(revenue\)/)).toBeVisible();
});

test('frozen financial evidence and return to direction list', async ({page}) => {
  const task = {id:'pit-replay', engine:'minermaster', status:'completed', nodes:[], result_ids:['pit-result'],
    input_plan:{fundamental:{enabled:{fusion:{weight:1,horizons:[5,20]}}, unavailable:{}}},
    direction_attempts:{fusion:{count:1,reason:'已试算'}}};
  const report = {purpose:'validation', config:{test_start:'2024-02-01',test_end:'2024-02-28',horizon:5,currency:'CNY'},
    strategy:{pnl:[], daily_turnover:[]},group_summary:{},attribution:{status:'unavailable'},ic_series:[]};
  const factor = {id:'pit-result',freeze_id:'pit-result',expression:'mul(roe,close)',test_status:'available',
    status:'candidate',admission_mode:'test',report, fundamental:{title:'基本面量价融合'},
    formula_display:{status:'available',math:'F = (roe × close)'},explanation:{source:'mechanical'}};
  await page.route('**/api/tasks?summary=true', route => route.fulfill({json:[task]}));
  await page.route('**/api/tasks/pit-replay', route => route.fulfill({json:task}));
  await page.route('**/api/tasks/pit-replay/results', route => route.fulfill({json:[factor]}));
  await page.route('**/api/factors/pit-result', route => route.fulfill({json:factor}));
  await page.route('**/api/factors/pit-result/holdout', route => route.fulfill({json:{report:{
    id:factor.id,independence:'selection',report:{...report,purpose:'admission_test',
      financial_trace:{phase:'test',events:4,first_symbol:'000001.SZ',first_day:'2024-02-02',history:{roe:0}},
      comparison:['financial','market','fusion'].map(name=>({name,ic:0.05,group_returns:{1:0.003},net_return:0.1,turnover:0.2}))}}}}));
  await page.route('**/api/factors/pit-result/financial-sample?*', route => route.fulfill({json:{
    symbol:'000001.SZ',day:'2024-02-02',valid:true,details:[{field:'roe',period:'2023Q3',age:65}]}}));
  await page.goto('/');
  await page.locator('tbody tr').filter({hasText:task.id}).getByRole('button',{name:'查看过程'}).click();
  await expect(page.getByText(/1 次 · 已试算/)).toBeVisible();
  await page.getByRole('button',{name:'查看因子报告'}).click();
  await expect(page.getByText('融合增量对照')).toBeVisible();
  await page.getByRole('button',{name:'查询披露记录'}).click();
  await expect(page.getByText(/2023Q3.*65 个交易日/)).toBeVisible();
  await page.getByRole('button',{name:/返回任务结果/}).click();
  await expect(page.getByText('方向探索')).toBeVisible();
});
