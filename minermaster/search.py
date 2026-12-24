"""Three independent search implementations sharing the formula runtime."""
import random

import numpy as np
import pandas as pd

from .evaluation import clean_signal, correlation, row_correlations
from .formula import RANDOM_OPERATORS, Runtime


def random_formula(fields, rng, depth=3, operators=RANDOM_OPERATORS):
    if depth <= 0 or rng.random() < .3:
        return rng.choice(fields)
    name = rng.choice(operators)
    x = random_formula(fields, rng, depth-1, operators)
    if name in ("add", "sub", "mul", "div"):
        return f"{name}({x},{random_formula(fields, rng, depth-1, operators)})"
    if name.startswith("ts_"):
        return f"{name}({x},{rng.choice([2,5,10,20])})"
    return f"{name}({x})"


def random_search(fields, count, seed=0, depth=3, operators=RANDOM_OPERATORS):
    rng, seen = random.Random(seed), set()
    for _ in range(count * 50):
        expression = random_formula(fields, rng, depth, operators)
        definition = Runtime().parse(expression, fields)
        if definition.id not in seen:
            seen.add(definition.id)
            yield expression
            if len(seen) >= count:
                return


def panel_score(predicted, target, mode, min_samples=3):
    predicted = clean_signal(predicted)
    if mode == "cross_sectional":
        result = row_correlations(predicted, target, min_samples).mean(skipna=True)
        return abs(float(result)) if np.isfinite(result) else 0.
    else:
        values = [correlation(predicted[c], target[c], min_samples=min_samples) for c in predicted]
    values = [v for v in values if v is not None]
    return abs(float(np.mean(values))) if values else 0.


def genetic_search(fields, target, count, mode, seed=0, population=30, generations=2):
    from gplearn.fitness import make_fitness
    from gplearn.genetic import SymbolicTransformer
    from gplearn.functions import make_function
    names = list(fields)
    shape = target.shape
    x = np.column_stack([fields[n].reindex_like(target).fillna(0).to_numpy().reshape(-1) for n in names])
    y = target.to_numpy().reshape(-1)
    valid = np.isfinite(y)
    def objective(y_true, predicted, weights):
        if len(predicted) != np.prod(shape):
            return 0.
        pred = pd.DataFrame(predicted.reshape(shape), index=target.index, columns=target.columns)
        labels = pd.DataFrame(np.where(weights > 0, y_true, np.nan).reshape(shape), index=target.index, columns=target.columns)
        return panel_score(pred, labels, mode)
    metric = make_fitness(function=objective, greater_is_better=True, wrap=False)
    def divide(a, b):
        return np.divide(a, b, out=np.zeros_like(a), where=b != 0)
    protected_divide = make_function(function=divide, name="div", arity=2, wrap=False)
    model = SymbolicTransformer(population_size=max(population, count), generations=generations,
                                hall_of_fame=min(max(population, count), max(count, 5)), n_components=count,
                                metric=metric, feature_names=names, random_state=seed,
                                function_set=("add", "sub", "mul", protected_divide, "abs", "neg"), n_jobs=1)
    model.fit(np.nan_to_num(x, nan=0, posinf=0, neginf=0), np.nan_to_num(y), sample_weight=valid.astype(float))
    for program in model._best_programs:
        position = 0
        def render():
            nonlocal position
            node = program.program[position]
            position += 1
            if hasattr(node, "arity"):
                return node.name + "(" + ",".join(render() for _ in range(node.arity)) + ")"
            if isinstance(node, (int, np.integer)):
                return names[int(node)]
            return repr(float(node))
        yield render()


def alphaforge_search(fields, score, values, count, seed=0, epochs=10, sequence_length=9, batch_size=16, trace=None):
    """Independent paper-based RPN generator/predictor with grammar masks.

    Uses small MLPs and cosine diversity penalties rather than claiming original
    architecture/hyperparameters or the paper's dynamic combination stage.
    """
    import torch
    from torch import nn
    from torch.nn import functional as F
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    torch.set_num_threads(1)
    tokens = list(fields) + ["add", "sub", "mul", "div", "neg", "abs", "mean5", "delta5", "PAD"]
    arity = [0] * len(fields) + [2, 2, 2, 2, 1, 1, 1, 1, -1]
    vocabulary = len(tokens)
    length = sequence_length
    if not fields or length < 3 or count < 1:
        raise ValueError("AlphaForge 字段或搜索配置无效")
    class Predictor(nn.Module):
        def __init__(self):
            super().__init__()
            self.hidden = nn.Sequential(nn.Flatten(), nn.Linear(length*vocabulary, 64), nn.ReLU())
            self.output = nn.Linear(64, 1)
        def forward(self, x):
            h = self.hidden(x)
            return self.output(h).squeeze(-1), h
    generator = nn.Sequential(nn.Linear(16, 64), nn.ReLU(), nn.Linear(64, length*vocabulary))
    predictor = Predictor()
    opt_p = torch.optim.Adam(predictor.parameters(), lr=.003)
    opt_g = torch.optim.Adam(generator.parameters(), lr=.003)

    def sample(logits):
        logits = logits.reshape(-1, length, vocabulary)
        depth = np.zeros(len(logits), dtype=int)
        finished = np.zeros(len(logits), dtype=bool)
        outputs = []
        for position in range(length):
            mask = np.zeros((len(logits), vocabulary), dtype=bool)
            slots_after = length-position-1
            for row in range(len(logits)):
                for token, n in enumerate(arity):
                    if finished[row]:
                        mask[row, token] = n == -1
                    elif n == -1:
                        mask[row, token] = depth[row] == 1
                    elif n == 0:
                        mask[row, token] = depth[row] + 1 <= slots_after + 1
                    else:
                        after = depth[row] - n + 1
                        mask[row, token] = depth[row] >= n and 1 <= after <= slots_after + 1
            hard = F.gumbel_softmax(logits[:, position].masked_fill(~torch.tensor(mask), -1e9), tau=1, hard=True, dim=-1)
            selected = hard.detach().argmax(-1).numpy()
            for row, token in enumerate(selected):
                if arity[token] == -1:
                    finished[row] = True
                elif not finished[row]:
                    depth[row] += 1 - arity[token]
            outputs.append(hard)
        return torch.stack(outputs, dim=1)

    def decode(onehot):
        stack = []
        for index in onehot.argmax(-1).tolist():
            token, n = tokens[index], arity[index]
            if n == -1:
                break
            if n == 0:
                stack.append(token)
            elif n == 1:
                x = stack.pop()
                stack.append(f"ts_mean({x},5)" if token == "mean5" else f"ts_delta({x},5)" if token == "delta5" else f"{token}({x})")
            else:
                right, left = stack.pop(), stack.pop()
                stack.append(f"{token}({left},{right})")
        if len(stack) != 1:
            raise ValueError("生成器输出无效 RPN")
        return stack[0]

    samples, qualities, seen, zoo = [], [], set(), []
    emitted = 0
    for iteration in range(max(epochs, count*2)):
        pending = []
        with torch.no_grad():
            encoded = sample(generator(torch.randn(batch_size, 16)))
        for encoded_formula in encoded:
            expression = decode(encoded_formula)
            definition = Runtime().parse(expression, fields)
            quality = float(score(expression))
            factor = values(expression)
            for old in zoo:
                a, b = factor.align(old, join="inner")
                c = correlation(a.stack(), b.stack(), "spearman")
                if c is None or abs(c) > .7:
                    quality = 0.
                    break
            samples.append(encoded_formula)
            qualities.append(quality)
            if quality > 0 and definition.id not in seen:
                seen.add(definition.id)
                zoo.append(factor)
                pending.append(expression)
        data = torch.stack(samples[-512:])
        labels = torch.tensor(qualities[-512:], dtype=torch.float32)
        for parameter in predictor.parameters(): parameter.requires_grad_(True)
        for _ in range(5):
            opt_p.zero_grad()
            prediction, _ = predictor(data)
            loss_p = F.mse_loss(prediction, labels)
            loss_p.backward()
            opt_p.step()
        for parameter in predictor.parameters(): parameter.requires_grad_(False)
        for _ in range(3):
            opt_g.zero_grad()
            a = sample(generator(torch.randn(batch_size, 16)))
            b = sample(generator(torch.randn(batch_size, 16)))
            quality_a, hidden_a = predictor(a)
            _, hidden_b = predictor(b)
            diversity = F.cosine_similarity(a.flatten(1), b.flatten(1)).mean() + F.cosine_similarity(hidden_a, hidden_b).mean()
            loss_g = -quality_a.mean() + .05 * diversity
            loss_g.backward()
            opt_g.step()
        if trace:
            trace({"iteration": iteration, "predictor_loss": float(loss_p.detach()), "generator_loss": float(loss_g.detach()),
                   "samples": len(samples), "zoo_size": len(zoo)})
        for expression in pending:
            yield expression
            emitted += 1
            if emitted >= count:
                return
