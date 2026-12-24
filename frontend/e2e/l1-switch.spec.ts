import {test,expect} from '@playwright/test';
test('L1 source version, frequency, and price selection', async({page})=>{
 const rows=['bars','orderbook'].map((data_type,i)=>({data_type,adapter:i?'l1':'daily_data',book_kind:'snapshot',
   id:'source'+i,version:'source'+i,frequency:i?'1min':'1d',market:'cn',asset_class:'equity',
   fields:(i?['last_px','bid_sz_1','ask_sz_1','delta_volume','spread_1','book_imbalance_1','ask_sz_5']:['close']).map(name=>({name,mapped_to:name,dtype:'float64'}))}));
 await page.route('**/api/datasets',r=>r.fulfill({json:rows}));
 await page.goto('/');
 const open=()=>page.getByRole('button',{name:'挖掘任务工作台',exact:true}).click();
 await open();
 const source=page.getByLabel('主数据集 / 固定版本');
 await source.selectOption('source1');
 await page.getByLabel('标签与执行参考价').selectOption('last_px');
 await page.getByLabel('bid_sz_1',{exact:true}).check();
 await page.getByLabel('L1 研究模式').selectOption('daily');
 await expect(page.getByText(/交易日，收盘后/)).toBeVisible();
 await page.getByLabel('日频批处理').selectOption('fast');
 await page.getByRole('button',{name:'应用全市场六字段配置'}).click();
 await expect(page.getByLabel('日频批处理')).toHaveValue('fast');
 await expect(page.getByLabel('spread_1',{exact:true})).toBeChecked();
 await page.getByRole('button',{name:/全市场全部字段/}).click();
 await expect(page.getByLabel('ask_sz_5',{exact:true})).toBeChecked();
 await page.reload();await open();
 await expect(source).toHaveValue('source1');
 await source.selectOption('source0');
 await expect(page.getByLabel('L1 研究模式')).toHaveCount(0);
});
