import {expect, test} from '@playwright/test';

test('two-stage research freezes on training and plots marginal test IC', async ({page, request}) => {
  await page.goto('/');
  await page.getByRole('button', {name:'创建合成样例'}).click();
  await expect(page.getByLabel('研究区间',{exact:true})).toHaveValue('two');
  await expect(page.getByLabel('验证开始')).toHaveCount(0);
  await page.getByLabel('研究引擎').selectOption('random');
  await page.getByLabel('训练结束').fill('2024-03-11');
  await page.getByLabel('候选数量上限').fill('2');
  await page.getByLabel('候选预测周期 / bar').fill('1,3,5');
  const submit = page.waitForResponse(r => r.url().endsWith('/api/tasks') && r.request().method() === 'POST');
  await page.getByRole('button',{name:/启动挖掘任务/}).click();
  const task = await (await submit).json();
  expect(task.research.version).toBe(5);
  expect(task.evaluation.train_end).toBe('2024-03-11');
  expect(task.evaluation.validation_start).toBe('');
  const row = page.locator('tbody tr').filter({hasText:task.id.slice(0,10)});
  await expect(row.getByText('已完成',{exact:true})).toBeVisible({timeout:45000});
  await row.getByRole('button',{name:'查看过程'}).click();
  await expect(page.getByRole('img',{name:'测试集因子衰减'}).first()).toBeVisible({timeout:45000});
  const results = await (await request.get('/api/tasks/'+task.id+'/results')).json();
  expect(results[0].ic_decay.points).toHaveLength(20);
  await page.getByRole('button',{name:'查看因子报告'}).first().click();
  await expect(page.getByRole('img',{name:'测试集因子衰减'})).toBeVisible();
  await page.getByText('训练集参数与试算证据',{exact:true}).click();
  await expect(page.getByText('训练区间 · 样本内择参')).toBeVisible();
});
