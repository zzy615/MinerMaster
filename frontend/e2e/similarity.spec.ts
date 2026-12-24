import {expect,test} from '@playwright/test';

for(const count of [0,1,6])test('similarity factors '+count,async({page})=>{
  const items=Array.from({length:count},(_,i)=>({id:'item-'+i,expression:'close',pool:i===5?'B':'A'}));
  const matrix=items.map((_,i)=>items.map((_,j)=>i===j?1:Math.max(i,j)>=4?null:j===3||i===3?0:.8));
  await page.route('**/api/similarity/factors**',async route=>{
    const q=new URL(route.request().url()).searchParams;
    const i=items.findIndex(x=>x.id===q.get('anchor'));
    if(i===1)await new Promise(r=>setTimeout(r,400));
    await route.fulfill({json:q.has('snapshot')?{matrix:i<0?matrix:[matrix[i]]}:{items,snapshot:'v1'}});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'因子库',exact:true}).click();
  await page.getByRole('button',{name:'入库因子相关性',exact:true}).click();
  if(!count){await expect(page.getByText('暂无入库因子',{exact:true})).toBeVisible();return}
  const select=page.getByLabel('基准因子');
  if(count>1){
    await select.selectOption('item-1');
    await page.waitForRequest(r=>r.url().includes('anchor=item-1'));
  }
  await select.selectOption('item-0');
  if(count===1){await expect(page.getByText('暂无其他入库因子')).toBeVisible();return}
  const list=page.getByRole('table',{name:'主因子相关性长表'});
  await expect(list.locator('tbody td:nth-child(2)')).toHaveText(items.slice(1).map(x=>x.id));
  await expect(list.locator('tbody td:nth-child(4)')).toHaveText(['0.8000','0.8000','0.0000','—','—']);
  await expect(list.locator('tbody tr').last()).toContainText('跨池不可比');
  await page.waitForTimeout(450);
  await expect(list.locator('tbody tr').first()).toContainText('item-1');
});

test('similarity operators',async({page,request})=>{
  const catalog=(await (await request.get('/api/operators')).json()).catalog;
  const data=await (await request.get('/api/similarity/operators')).json();
  expect(data.items.map(x=>x.id).sort()).toEqual(catalog.map(x=>x.id).sort());
  await page.goto('/');
  await page.getByRole('button',{name:'算子库',exact:true}).click();
  const grid=page.getByRole('table',{name:'算子调用 AST 相似度热力图'});
  await expect(grid.locator('td').first()).toHaveText('1.00');
  expect(await grid.locator('td').count()).toBeLessThanOrEqual(256);
  await page.locator('.sim-scroll').evaluate(el=>el.scrollTo(el.scrollWidth,el.scrollHeight));
  await expect(grid.locator('tbody tr').last().locator('th')).toContainText(data.items.at(-1).name);
  await expect(grid.locator('td').last()).toHaveText('1.00');
});
