"""Training-only screening. Candidate records never read admission evidence."""
import random
import numpy as np
import pandas as pd

from .evaluation import forward_labels, row_correlations, finite, utc


def ratio(series):
    std = series.std()
    return finite(series.mean() / std) if std > 1e-12 else None


def blocks(signal, target, shift, count, minimum):
    out = []
    for dates in np.array_split(np.arange(len(signal)), count):
        if not len(dates):
            continue
        valid = dates[:-shift]
        ic = row_correlations(signal.iloc[valid], target.iloc[valid], minimum) if len(valid) else pd.Series(dtype=float)
        out.append(dict(start=str(signal.index[dates[0]]), end=str(signal.index[dates[-1]]),
                        ic=finite(ic.mean()), n=int(ic.count())))
    return out


def stability(parts, direction):
    return sum(p["ic"] is not None and p["ic"] * direction > 0 for p in parts) / len(parts)


def peers(store, dataset, config, db=None):
    return [x for x in store.list("training_candidate", db)
            if x["state"] == "active" and x["dataset"] == dataset["id"]
            and x.get("l1_scope") == dataset.get("l1_scope")
            and x["version"] == dataset["version"] and x["end"] <= str(utc(config.train_end))]


def sample(runtime, definition, fields, prices, strict, cfg, periods, task, library, history, guard):
    from .research_run import compute_signal
    columns = sorted(prices.columns)
    random.Random(task.get("seed", 0)).shuffle(columns)
    audit = {}
    for size in (500, 2000):
        guard()
        cols = columns[:size]
        quotes = prices[cols]
        signal = fields["_minute_value"][cols] if "_minute_value" in fields else compute_signal(runtime, definition, {k: fields[k][cols] for k in definition.fields}, quotes, strict)
        quotes = quotes.loc[quotes.index >= utc(task["input_start"])]
        signal = signal.loc[quotes.index].replace([np.inf, -np.inf], np.nan)
        coverage = float((signal.notna() & quotes.notna()).sum().sum() / max(1, quotes.count().sum()))
        trials = {}
        for h in periods:
            target, _ = forward_labels(quotes, h, delay=cfg.execution_delay,
                                       start=task["input_start"], end=cfg.train_end)
            ic = row_correlations(signal, target, cfg.min_samples)
            if ic.count() >= cfg.min_samples:
                trials[h] = float(ic.mean())
        stage = audit[str(size)] = dict(size=len(cols), coverage=coverage, ic={str(h): v for h,v in trials.items()})
        if not trials or coverage < .5 or max(map(abs, trials.values())) < .005:
            return audit, "覆盖率不足 50% 或有效周期 |IC| 不足 0.005"
        if size == 2000:
            h = max(trials, key=lambda k: abs(trials[k]))
            target, _ = forward_labels(quotes, h, delay=cfg.execution_delay,
                                       start=task["input_start"], end=cfg.train_end)
            parts = blocks(signal, target, h + cfg.execution_delay, task.get("screen_blocks", 4), cfg.min_samples)
            stage.update(horizon=h, blocks=parts, stability=stability(parts, np.sign(trials[h])), correlations={})
            for old in history:
                guard()
                shared = sorted(set(cols).intersection(old["symbols"]))
                if shared:
                    other = pd.read_parquet(library.store.path(old["values_path"]), columns=shared)
                    stage["correlations"][old["id"]] = library.similarity(signal, other, vars(cfg))
            if stage["stability"] < .5:
                return audit, "同向分段不足一半"
    return audit, None


def score(report, value, prices, node, count):
    cfg = report["config"]
    target, _ = forward_labels(prices, cfg["horizon"], delay=cfg["execution_delay"],
                               start=cfg["test_start"], end=cfg["test_end"])
    parts = blocks(value, target, cfg["horizon"] + cfg["execution_delay"], count, cfg["min_samples"])
    if report.get("training_choice"):
        parts = next(p["blocks"] for p in report["training_choice"]["points"] if p["h"] == cfg["horizon"])
    series = pd.Series([v["value"] for v in report["ic_series"]], dtype=float)
    direction = cfg["direction"]
    stage = node["screen"]["2000"]
    corr = max((x for x in stage["correlations"].values() if x is not None), default=0.)
    roles = (node.get("economic_hypothesis") or {}).get("field_roles", {})
    turn = report["strategy"].get("turnover")
    components = dict(ic=min(1., abs(report["ic"] or 0)/.05),
                      icir=min(1., max(0., direction*(ratio(series) or 0)/.5)),
                      stability=stability(parts, direction), novelty=1-corr,
                      economic=len(set(roles).intersection(node["fields"]))/max(1,len(node["fields"])),
                      turnover=1/(1+turn) if turn is not None else 0.,
                      coverage=float((value.notna() & prices.notna()).sum().sum()/max(1,prices.count().sum())))
    return dict(blocks=parts, components=components, direction=direction,
                score=sum(w*x for w,x in zip((.25,.15,.15,.15,.10,.10,.10),components.values())))


def improve(library, pool, new, conflicts, target, cfg):
    def standardized(row):
        v = library._values(row).reindex_like(target)
        return v.sub(v.mean(axis=1), axis=0).div(v.std(axis=1).replace(0,np.nan),axis=0)*row["direction"]
    before = after = 0
    for old in pool:
        x = standardized(old)
        before = before + x
        if old not in conflicts:
            after = after + x
    after = after + standardized(new)
    shared = target.where(before.notna() & after.notna())
    pair = pd.concat([row_correlations(v, shared, cfg["min_samples"]) for v in (before,after)],axis=1).dropna()
    a,b = [dict(ic=finite(s.mean()), icir=ratio(s)) for _,s in pair.items()]
    new.setdefault("increments", []).append(dict(before=a, after=b, dates=len(pair)))
    return (len(pair)>=cfg["min_samples"] and a["icir"] is not None and b["icir"] is not None
            and b["ic"] > a["ic"] and b["icir"] >= a["icir"])


def resolve(library, new, pool, prices):
    cfg = new["config"]
    conflicts = []
    for old in pool:
        corr = new["correlations"].get(old["id"])
        if corr is None:
            corr = library.similarity(library._values(new), library._values(old), cfg)
            new["correlations"][old["id"]] = corr
        if corr is None:
            new["undefined"] = True
            continue
        if corr > .7:
            conflicts.append(old)
    if new.get("undefined"):
        return None
    if len(conflicts)==1 and new["score"] <= conflicts[0]["score"]:
        return None
    if len(conflicts)>1:
        target, _ = forward_labels(prices, cfg["horizon"], delay=cfg["execution_delay"],
                                   start=cfg["test_start"], end=cfg["test_end"])
        if not improve(library,pool,new,conflicts,target,cfg):
            return None
    return conflicts


def finalize(library, ids, prices, dataset, cfg, guard):
    from .data_jobs import enqueue_frozen_test
    store = library.store
    batch = []
    for ident in ids:
        f = store.get("factor",ident)
        r = f["report"]
        batch.append(dict(id=ident, dataset=dataset["id"], l1_scope=dataset.get("l1_scope"), version=dataset["version"], end=str(utc(cfg.train_end)),
                          values_path=f["values_path"], symbols=f["symbols"], config=r["config"],
                          node=f["source_node_id"], ic=r["ic"], state="filtered", correlations={},
                          **r["screening"]))
    guard()
    history = peers(store,dataset,cfg)
    original_ids = {x["id"] for x in history}
    if batch:
        eligible = []
        for row in batch:
            guard()
            if abs(row["ic"] or 0)>=.015 and resolve(library,row,history,prices) is not None:
                eligible.append(row)
        pool = history.copy()
        for row in sorted(eligible,key=lambda x:-x["score"]):
            guard()
            conflicts = resolve(library,row,pool,prices)
            if conflicts is None:
                continue
            for old in conflicts:
                pool.remove(old)
                old.update(state="superseded",replaced_by=row["id"])
            row.update(state="active",replaces=[x["id"] for x in conflicts])
            pool.append(row)
    guard()
    with store.connect(immediate=True) as db:
        if original_ids != {x["id"] for x in peers(store,dataset,cfg,db)}:
            raise ValueError("候选库已变化，请重新执行筛选")
        for old in history:
            if old["state"] == "superseded":
                prior = store.get("node",old["node"],db)
                store.put("node",{**prior,"candidate_state":"superseded","candidate_replaced_by":row["id"]},db)
                store.put("training_candidate",old,db)
        selected = []
        from .patterns import decide
        for row in batch:
            decide(store, row, db)
            store.put("training_candidate",row,db)
            node = store.get("node",row["node"],db)
            store.put("node",{**node,"candidate_state":row["state"]},db)
            f = store.get("factor",row["id"],db)
            snapshot = f.pop("pending_snapshot")
            if row["state"]=="active":
                store.put("frozen_research", snapshot, db)
                f.update(freeze_id=row["id"])
                store.put("factor",f,db)
                selected.append(f)
            else:
                f.update(status="rejected",decision=dict(accepted=False,reason="training_screen"))
                f.pop("freeze_id",None)
                store.put("factor",f,db)
    for f in selected:
        enqueue_frozen_test(store,f,store.get("frozen_research",f["id"]),enqueue=True)
    return [f["id"] for f in selected]
