import {expect, test} from '@playwright/test';

test('training preflight, validation, frozen independent test, group metrics and operator publishing', async ({page, request}) => {
  await page.goto('/');
  await page.getByRole('button', {name:'创建合成样例'}).click();
  await expect(page.getByLabel('验证开始')).toHaveCount(0);
  await page.getByLabel('研究区间', {exact:true}).selectOption('three');
  await page.getByLabel('研究引擎').selectOption('random');
  await page.getByLabel('候选数量上限').fill('2');
  await page.getByLabel('候选预测周期 / bar').fill('1,3,5');
  await page.getByLabel('固定主周期 / bar').fill('3');
  await expect(page.getByText(/标签从 t\+1 到 t\+1\+H/)).toBeVisible();
  await expect(page.getByRole('button', {name:'运行独立测试'})).toHaveCount(0);
  await page.getByRole('button', {name:'预检输入预算'}).click();
  await expect(page.getByText(/预计 .*2024-01-01 至 2024-02-01/)).toBeVisible({timeout:30000});
  const submit = page.waitForResponse(response => response.url().endsWith('/api/tasks') && response.request().method() === 'POST');
  await page.getByRole('button', {name:/启动挖掘任务/}).click();
  const response = await submit;
  expect(response.ok(), await response.text()).toBeTruthy();
  const {id} = await response.json();
  const taskRow = page.locator('tbody tr').filter({hasText:id.slice(0,10)});
  await expect(taskRow.getByText('已完成',{exact:true})).toBeVisible({timeout:45000});
  const task = await (await request.get('/api/tasks/' + id)).json();
  expect(task.input_plan.phase).toBe('training');
  expect(task.validation_plan.phase).toBe('validation');
  const factorId = task.result_ids[0];
  expect(factorId).toBeTruthy();
  const openResult = async () => {
    const factor = await (await request.get('/api/factors/' + factorId)).json();
    const admitted = factor.status === 'active';
    await page.getByRole('button', {name: admitted ? '因子库' : '因子表现', exact: true}).click();
    await page.getByRole('textbox', {name: admitted ? '搜索入库因子' : '搜索因子', exact: true}).fill(factorId);
    await page.locator('tbody tr').getByRole('button', {name: /查看/}).click();
  };
  await openResult();
  await expect(page.getByRole('heading', {name:'测试集因子表现'})).toBeVisible();
  await expect(page.getByText('验证区间 · 参数择优')).toHaveCount(0);
  const icChart = page.getByRole('img', {name:'多周期累计 Pearson IC'});
  await expect(icChart).toBeVisible({timeout:30000});
  const saved = (await (await request.get('/api/factors/' + factorId + '/holdout')).json()).report;
  expect(saved.report.purpose).toBe('admission_test');
  const legend = page.getByRole('group', {name:'预测周期图例'});
  await expect(legend.getByRole('button', {name:'3 bar',exact:true}).locator('line')).toHaveAttribute('stroke', /#/);
  const periods = saved.report.horizon_statistics.periods;
  const validPositions = (points: {value: number | null}[]) =>
    points.flatMap((point, index) => point.value == null ? [] : [index]);
  const shortPositions = validPositions(periods['1'].cumulative_ic);
  const longPositions = validPositions(periods['5'].cumulative_ic);
  expect(shortPositions.at(-1)).toBeGreaterThan(longPositions.at(-1)!);
  expect(shortPositions.length).toBeGreaterThan(validPositions(periods['1'].common_cumulative_ic).length);
  for (const [period, positions] of [['1', shortPositions], ['5', longPositions]] as const) {
    const color = await legend.getByRole('button', {name: period + ' bar', exact: true}).locator('line').getAttribute('stroke');
    const path = await icChart.locator('path[stroke="' + color + '"]').getAttribute('d');
    expect(path?.match(/[ML]/g)).toHaveLength(positions.length);
  }
  await expect(page.getByText(/横轴为信号日期/)).toBeVisible();
  await page.getByRole('button',{name:'3 bar',exact:true}).click();
  await expect(page.getByRole('button',{name:'3 bar',exact:true})).toHaveAttribute('aria-pressed','false');
  await page.getByRole('button',{name:'计算分位数净值'}).click();
  await expect(page.getByRole('img', {name:'分位数组合净值'})).toBeVisible({timeout:30000});
  const groupUrl = '/api/factors/' + factorId + '/group-report-job?holdout_id=' + saved.id;
  const groupJob = await (await request.get(groupUrl)).json();
  await page.reload();
  await openResult();
  await expect(page.getByRole('img', {name:'分位数组合净值'})).toBeVisible();
  expect((await (await request.get(groupUrl)).json()).id).toBe(groupJob.id);
  await page.getByText('验证集参数与试算证据',{exact:true}).click();
  await expect(page.getByText('验证区间 · 参数择优')).toBeVisible();
  await expect(page.getByRole('heading',{name:'累计 Pearson IC'})).toHaveCount(2,{timeout:30000});
  await page.getByRole('button',{name:/算子库/}).click();
  await page.getByText('试算并发布基础算子').click();
  await page.getByLabel('算子名称').fill('local_mad');
  await page.getByLabel('算子版本').fill('v' + Date.now());
  await page.getByRole('button',{name:'合成样本试算'}).click();
  await expect(page.getByText(/试算通过 · 历史 window − 1 bar/)).toBeVisible();
  await page.getByRole('button',{name:'发布算子版本'}).click();
  await expect(page.getByText(/已发布 local_mad@/)).toBeVisible();

  const node = task.nodes.find((item: any) => item.factor_id === factorId);
  const roundId = id + ':round:1';
  await page.route('**/api/tasks/' + id, route => route.fulfill({json: {...task,
    schedule: [
      {id: 'old', round: 1, branch_id: 'old', reward: -.05, observed_cost: 6, calls: 1, tokens: 1400, arms: {}},
      {id: 'new', round: 1, branch_id: 'new', reward: .009, training_abs_ic: .01, cost_penalty: .001,
        attempt_seconds: 3.2, attempt_tokens: 0, calls: 1, tokens: 1400, reward_version: 2, arms: {}},
    ],
    rounds: [{id: roundId, number: 1, operators: [], rejected_operators: [], memory_count: 1,
      research_summary: {status: 'available', proposals: [{economic_basis: '近期波动反转', hypothesis: '存在短期反转'}]}}],
    experience: [{id: 'experience', round_id: roundId, summary: '保留窗口较短的试算', node_id: node.id}],
  }}));
  await page.getByRole('button',{name:/挖掘任务工作台/}).click();
  await taskRow.getByRole('button',{name:'查看过程'}).click();
  await expect(page.getByRole('columnheader',{name:'成本扣分'})).toBeVisible();
  const old = page.getByRole('row').filter({hasText:'历史口径'});
  await expect(old.getByRole('cell',{name:'0.06',exact:true})).toBeVisible();
  await expect(page.getByRole('cell',{name:'0.009',exact:true})).toBeVisible();
  await page.getByText('研究提议摘要',{exact:true}).click();
  await expect(page.getByText('经济依据 近期波动反转')).toBeVisible();
  await page.getByText('挖掘经验',{exact:true}).click();
  await page.getByRole('button',{name:'查看试算节点'}).click();
  await expect(page.locator('.subpanel .mono').filter({hasText:node.expression})).toBeVisible();

  await page.route('**/api/factors/' + factorId + '/holdout', route => route.fulfill({
    json: {report: null, job: {status: 'failed', error: '测试输入缺失'}},
  }));
  await openResult();
  await expect(page.getByRole('alert').filter({hasText:'测试输入缺失'})).toBeVisible();
  await expect(page.getByRole('button',{name:'重试测试评估'})).toBeVisible();
});
test('replayed agent results show frozen formula and linked research events', async ({page}) => {
  const id = process.env.MINERMASTER_REPLAY_TASK_ID || 'replayed-agent';
  if (!process.env.MINERMASTER_REPLAY_TASK_ID) {
    const version = id + ':round:1';
    const operator = 'up_run@' + version;
    const node = {id:'trial-node', task_id:id, round:2, status:'completed', expression:'cs_rank(up_run(close, 3))',
                  operator_versions:{up_run:version}};
    const factor = {id:'frozen-result', status:'candidate', test_status:'available', expression:node.expression,
      operator_versions:node.operator_versions, formula_display:{status:'available',math:'F = Rank截面(up_run(close, 3 bar))'},
      explanation:{hypothesis:{mechanism:'连续性的经济解释'},final_direction:1}};
    const fallback = {...factor,id:'old-result',expression:'legacy(close)', formula_display:{status:'unavailable'},
      explanation:{source:'mechanical'}};
    const task = {id, engine:'minermaster', status:'completed', result_ids:[factor.id,fallback.id], nodes:[node],
      branch_events:['added','paused','resumed','continued'].map((action,i)=>({
        id:action, action, attempts:i, total_reward:0, reason:'回放', node_id:node.id, branch_id:'2', round:2,
      })),
      rounds:[{id:'1', number:1, operators:[operator], memory_count:0,
        operator_exploration:{proposals:['up_run'], supplemental:true}}]};
    await page.route(/\/api\/tasks\?summary=true$/, route=>route.fulfill({json:[task]}));
    await page.route('**/api/tasks/'+id, route=>route.fulfill({json:task}));
    await page.route('**/api/tasks/'+id+'/results', route=>route.fulfill({json:[factor,fallback]}));
  }
  await page.goto('/');
  await page.locator('tbody tr').filter({hasText:id.slice(0,10)}).getByRole('button',{name:'查看过程'}).click();
  await expect(page.getByRole('heading',{name:'任务结果'})).toBeVisible();
  const explained = page.locator('article').filter({hasText:'连续性的经济解释'});
  await expect(explained.locator('.formula-math')).toContainText('Rank截面');
  await explained.getByText('原始表达式与版本',{exact:true}).click();
  await expect(explained.getByText('cs_rank(up_run(close, 3))',{exact:true})).toBeVisible();
  await expect(page.getByText('新增方向',{exact:true}).first()).toBeVisible();
  await expect(page.getByText('暂停分支',{exact:true}).first()).toBeVisible();
  await expect(page.getByText('恢复分支',{exact:true}).first()).toBeVisible();
  await page.getByRole('button',{name:'查看后续试算节点'}).first().click();
  await expect(page.locator('.tree-scroll + .subpanel .mono').first()).toHaveText('cs_rank(up_run(close, 3))');
  if (process.env.MINERMASTER_REPLAY_TASK_ID) {
    await expect(explained).toContainText('测试报告已就绪');
    await explained.getByRole('button',{name:'查看因子报告'}).click();
    await expect(page.locator('.formula-math').first()).toContainText('Rank截面');
    await expect(page.getByText('连续性的经济解释',{exact:true})).toBeVisible();
  } else {
    await expect(page.getByText('数学表示暂不可用',{exact:true})).toBeVisible();
    await expect(page.getByText('没有可追溯的经济假设。',{exact:true})).toBeVisible();
  }
});

