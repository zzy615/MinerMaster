import pytest
from minermaster.llm import normalize_hypothesis, economic_hypothesis


def test_five_parts():
    fields = dict(observation="放量后可能反转", knowledge="过度反应", justification="暂时价格冲击消退",
                  specification="过去五日衡量一周变化", formula="cs_rank(ts_delta(close,5))")
    item = dict(economic_hypothesis=fields.copy())
    normalize_hypothesis(item)
    result = economic_hypothesis(item)
    assert result["formula"] == item["expression"]
    assert result["mechanism"] == fields["justification"]
    for key in fields:
        assert result[key] == fields[key]
        with pytest.raises(ValueError):
            normalize_hypothesis(dict(economic_hypothesis={**fields,key:" "}))
    with pytest.raises(ValueError):
        normalize_hypothesis(dict(item,expression="volume"))
