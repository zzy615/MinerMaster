from scripts import live_daily_full as a
import time,sys,threading,json,sqlite3,shutil,tempfile,os,traceback
from pathlib import Path
from minermaster import training_choice as tc,l1_signals as l
from minermaster.config import Settings
from minermaster.api import JobInput
mode=sys.argv[1]
daily=mode=='bars'
minute=mode=='intraday'
assert mode in ['bars','factor_daily','intraday'] and Settings.load().llm_url.rstrip('/')=='https://api.deepseek.com'
a.path=Path('reports/freeze_live_'+mode+'.json')
o=a.out
o.update(mode=mode,status='started')
a.windows_memory_limit(8192)
start=time.monotonic()
threading.Thread(target=a.monitor,daemon=True).start()
def run(root):
 store=a.Workspace(root)
 with sqlite3.connect('file:workspace/catalog.sqlite?mode=ro',uri=True) as db:
  rec=json.loads(db.execute("select body from records where kind='dataset' and id=?",('176743c1799c4bd28086c5f71cd85e7f' if daily else '4e22854bf84f4787bb97f9abf7aefb5e',)).fetchone()[0])
 if daily:
  with a.stage('isolate'):
   shutil.copytree(Path('workspace')/rec['path'],store.path(rec['path']))
 store.put('dataset',rec)
 price='close' if daily else 'last_px'
 job=JobInput(dataset_id=rec['id'],dataset_version=rec['version'],engine='minermaster',all_symbols=True,
   fields=['close','openPrice','turnoverRate','turnoverVol'] if daily else ['last_px','bid_sz_1','ask_sz_1','delta_volume','spread_1','book_imbalance_1'],
   idea=('研究短期日内反转与换手拥挤的交互，结合开收盘价差与成交量变化，使用2至10日窗口。' if daily else '研究分钟买卖挂单失衡与成交量变化对短期收益的影响，使用2至5分钟窗口，比较流动性与订单压力。')+'明确经济假设中的预期方向。',
   input_start='2021-01-01' if daily else '2025-01-01',warmup_bars=20,rounds=1,max_candidates=2,max_calls=5,time_budget=86400,memory_mb=8192,
   research=dict(version=5,selection_version=1,horizons=[1,60 if minute else 20],tune_parameters=True),
   evaluation=dict(train_end=('2024' if daily else '2025')+'-12-31T23:59:59.999Z',test_start='2025-01-01' if daily else '2026-01-01',test_end='2026-10-19T23:59:59.999Z',reference_price=price,execution_price=price,cost_mode='net',commission_bps=5,slippage_bps=3),
   l1=None if daily else dict(version=2,mode=mode,stamp='end',minutes=237,parallelism='balanced',windows=['all','open','tail'],methods=['mean','last'],unit=sys.argv[2])).model_dump(exclude_none=True)
 o['job']=job
 for mod,key in [(a.tasks,'prepare'),(a.tasks,'research_panels'),(a.tasks.DeepSeek,'propose'),(a.screening,'sample'),(a.tasks,'validate_candidates'),(a.research_run,'evaluate'),(a.research_run,'stage_panels'),(tc,'select_daily'),(l,'minute_selection'),(l,'daily')]:
  a.trace(mod,key)
 orig=l.stream
 def stream(*args,**kw):
  item=dict(phase=args[4],days=0)
  o.setdefault('streams',[]).append(item)
  for day,frame in orig(*args,**kw):
   item.update(days=item['days']+1,last=str(day))
   if item['days']%10==0:print(item,round(time.monotonic()-start),flush=True)
   yield day,frame
 l.stream=stream
 with a.stage('preflight'):
  plan,_=a.research_input.prepare(store,job,materialize=False)
  o['plan']={k:plan.get(k) for k in ('rows','timestamps','effective_range')}
  o['plan']['symbols']=len(plan['symbols'])
 coord=a.tasks.Coordinator(store,resource_pool=a.ResourcePool(limit_mb=8192))
 coord.close()
 t=coord.submit(job)
 with a.stage('mining'):a.tasks.run_job(root,t['id'])
 t=store.get('task',t['id'])
 o['task']={k:t.get(k) for k in ('status','error','error_type','stage_seconds','llm_tokens','llm_calls','result_ids')}
 o['calls']=[{k:r.get(k) for k in ('served_model','status','error_code','phase')} for r in store.list('llm_call')]
 o['nodes']=[{k:n.get(k) for k in ('expression','selected_expression','score','screen','error','screen_error','validation_error','candidate_state','training_choice','l1_choice')} for n in store.list('node')]
 o['training']=[dict(expression=f['expression'],metrics=a.summary(f['report']),choice=f.get('training_choice')) for f in store.list('factor')]
 o['intraday']=t.get('intraday')
 a.save()
 if t['status']!='completed':raise RuntimeError(t.get('error'))
 for ident in t['result_ids']:
  with a.stage('frozen_test'):
   result=a.research_run.independent_report(store,ident,a.Meter(a.Budget(memory_mb=8192,seconds=None,scan_bytes=None)))
   o['tests'].append(dict(expression=store.get('factor',ident)['expression'],metrics=a.summary(result['report']),config=result['report']['config'],groups=result['report'].get('group_summary'),rows=result['input_plan']['rows']))
 o['status']='completed'
try:
 with tempfile.TemporaryDirectory(dir='.',prefix='iso-') as root:run(Path(root).resolve())
except BaseException as exc:
 o.update(status='failed',error=str(exc),error_type=type(exc).__name__)
 raise
finally:
 a.done.set()
 o.update(seconds=time.monotonic()-start,peak=a.proc.memory_info().peak_wset)
 a.save()
