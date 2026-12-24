import {test,expect} from '@playwright/test';

test('候选库评分与历史',async({page})=>{
 const open=async()=>{
   await page.goto(process.env.PLAYWRIGHT_TEST_BASE_URL||'/');
   await page.getByRole('button',{name:'因子表现',exact:true}).click();
   await page.getByRole('button',{name:'候选因子库',exact:true}).click();
 };
 await open();
 if(process.env.PLAYWRIGHT_TEST_BASE_URL) await expect(page.getByText('暂无候选记录',{exact:false})).toBeVisible();
 const base={dataset:'demo',version:'1',config:{horizon:5},state:'active',score:.73,ic:.04,
   blocks:[{start:'2024-01-01',end:'2024-02-01',ic:-.021,n:19}],components:{ic:.8},
   direction:1,end:'2024-03-01',correlations:{}};
 await page.route('**/api/training-candidates',r=>r.fulfill({json:[
   {...base,id:'a',expression:'rank(volume)',replaces:['c'],correlations:{b:.32,c:.88}},
   {...base,id:'b',expression:'rank(close)',score:.62},
   {...base,id:'c',expression:'rank(amount)',state:'superseded',replaced_by:'a',score:.43}
 ]}));
 await page.getByRole('button',{name:'刷新',exact:true}).last().click();
 await expect(page.getByText('综合评分 0.7300')).toBeVisible();
 await expect(page.getByText('-0.0210')).toBeVisible();
 await expect(page.getByText('0.32',{exact:true})).toHaveCount(2);
 await page.getByRole('button',{name:/rank\(amount\)/}).click();
 await expect(page.getByText('综合评分 0.4300')).toBeVisible();
 await expect(page.getByText(/分段 Pearson IC · 已替换版本/)).toBeVisible();
});

