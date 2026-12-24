import numpy as np
import pandas as pd
from minermaster.formula import Runtime
from minermaster.search import random_search, alphaforge_search, panel_score


def test_random_reproducible_unique_and_valid():
    a = list(random_search(["close", "volume"], 20, seed=5))
    assert a == list(random_search(["close", "volume"], 20, seed=5))
    assert len(a) == len(set(a)) == 20
    for expression in a:
        Runtime().parse(expression, {"close", "volume"})


def test_alphaforge_actual_neural_search():
    frame = pd.DataFrame(np.arange(60.).reshape(20, 3)+1, columns=list("ABC"))
    runtime = Runtime()
    def values(expression):
        return runtime.compute(expression, {"close": frame}).fillna(0)
    def score(expression):
        return panel_score(values(expression), frame, "cross_sectional")
    traces = []
    formulas = list(alphaforge_search(["close"], score, values, 2, seed=3, epochs=2, batch_size=4, sequence_length=5, trace=traces.append))
    assert formulas
    assert traces and all("generator_loss" in record for record in traces)
    for expression in formulas:
        runtime.parse(expression, {"close"})
