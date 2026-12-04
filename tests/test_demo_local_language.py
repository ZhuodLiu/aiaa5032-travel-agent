import pytest

from modules.a_constraints.rule_parser import RuleParser
from ui.model_demo.local_language import adapt_local_request


@pytest.mark.parametrize(
    ("text", "cities", "dates", "people", "budget"),
    [
        (
            "我想从华盛顿去默特尔比奇，2022年3月13日到3月15日，1人，预算1400美元。",
            ("Washington", "Myrtle Beach"),
            ("2022-03-13", "2022-03-15"),
            1,
            1400,
        ),
        (
            "2022-03-01 至 2022-03-03，从圣安娜出发前往休斯敦，两个人，总预算为 $2,200。",
            ("Santa Ana", "Houston"),
            ("2022-03-01", "2022-03-03"),
            2,
            2200,
        ),
        (
            "阿什维尔到明尼阿波利斯，2022年3月1日至3日，三人，预算2200美元",
            ("Asheville", "Minneapolis"),
            ("2022-03-01", "2022-03-03"),
            3,
            2200,
        ),
        (
            "从New York去San Francisco，2022年12月31日至2023年1月2日，12人，预算$9900",
            ("New York", "San Francisco"),
            ("2022-12-31", "2023-01-02"),
            12,
            9900,
        ),
    ],
)
def test_chinese_trip_passes_normal_rule_parser(text, cities, dates, people, budget):
    english, problem = adapt_local_request(text)
    assert problem is None
    trip, money = RuleParser().initial(english)
    assert (trip["org"], trip["dest"]) == cities
    assert (trip["dates"][0], trip["dates"][-1]) == dates
    assert trip["people_number"] == people
    assert int(money["value"].replace(",", "")) == budget


def test_chinese_revision_passes_normal_rule_parser(spec, plan):
    english, problem = adapt_local_request("预算减少25%，保留酒店。")
    assert problem is None
    budget, hotel = RuleParser().revision(english, spec, plan)
    assert (budget["op"], budget["factor"]) == ("scale_budget", 0.75)
    assert (hotel["op"], hotel["field"]) == ("lock", "accommodation")
    for meal, field in [("早餐", "breakfast"), ("午饭", "lunch"), ("晚餐", "dinner")]:
        english, problem = adapt_local_request(f"换掉第2天的{meal}。")
        assert problem is None
        (op,) = RuleParser().revision(english, spec, plan)
        assert (op["op"], op["field"], op["day"]) == ("exclude", field, 2)
    english, _ = adapt_local_request("请把第三天的晚饭换掉。")
    (op,) = RuleParser().revision(english, spec, plan)
    assert (op["op"], op["field"], op["day"]) == ("exclude", "dinner", 3)
    english, _ = adapt_local_request("再便宜一点")
    assert RuleParser().revision(english, spec, plan)[0]["op"] == "clarify"


@pytest.mark.parametrize(
    "text",
    [
        "从纽约到洛杉矶，2022年3月1日至3月3日，预算1000美元",
        "从纽约到洛杉矶，3月1日至3月3日，2人，预算1000美元",
        "从纽约到洛杉矶，2022年2月30日至3月3日，2人，预算1000美元",
        "从纽约到洛杉矶，2022年3月1日至3月3日，2人，预算1000元",
        "从纽约到洛杉矶，2022年3月1日至3月3日，2人，预算1000美元，带宠物",
        "预算减少25%，住海景房",
        "不要把预算减少25%",
        "换一下那个",
    ],
)
def test_missing_or_uncovered_requirement_gets_a_question(text):
    english, question = adapt_local_request(text)
    assert english is None and question


def test_english_passes_through_unchanged():
    text = "I would like Italian cuisine. Keep this hotel."
    assert adapt_local_request(text) == (text, None)
