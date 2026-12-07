"""Offline tests of the plan validator and the test-suite matcher (no LLM needed).

    python tests/test_planner.py
"""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "board" / "python"))
sys.path.insert(0, str(REPO / "tools"))
import planner  # noqa: E402
from run_tests import compare  # noqa: E402

V = planner.validate


def skills(plan):
    return [s["skill"] for s in plan["steps"]]


def test_good_plan_passes_and_fills_default_topic():
    p = V({"steps": [{"skill": "matrix_text", "text": "Hi"},
                     {"skill": "reply", "topic": "", "text": "I am done", "include": []}]})
    assert skills(p) == ["matrix_text", "reply"]
    assert p["steps"][1]["topic"] == planner.DEFAULT_TOPIC


def test_compact_list_gets_defaults():
    p = V('[{"skill":"matrix_text","text":"Hi"},{"skill":"reply"}]')
    assert p == {"steps": [{"skill": "matrix_text", "text": "Hi"},
                           {"skill": "reply", "topic": planner.DEFAULT_TOPIC,
                            "text": planner.DEFAULT_TEXT, "include": []}]}
    p = V('[{"skill":"get_yaw"},{"skill":"reply","include":["yaw"]}]')
    assert p["steps"][1]["text"] == planner.DEFAULT_YAW_TEXT
    p = V('[{"skill":"reply","topic":"fred","text":"done"}]')
    assert p["steps"][0] == {"skill": "reply", "topic": "fred", "text": "done", "include": []}


def test_missing_reply_is_added():
    assert V('[{"skill":"matrix_text","text":"Hi"}]')["steps"][-1] == {
        "skill": "reply", "topic": planner.DEFAULT_TOPIC, "text": planner.DEFAULT_TEXT, "include": []}
    assert V('[{"skill":"get_yaw"}]')["steps"][-1]["include"] == ["yaw"]
    # a plan that already replied (then scrolled) gets no second reply
    p = V('[{"skill":"reply","text":"x"},{"skill":"matrix_text","text":"Hi"}]')
    assert skills(p) == ["reply", "matrix_text"]


def test_command_checks():
    fred = "write Hi on the LED matrix and then send me 'I am done' on topic fred."
    assert planner.named_topics(fred) == ["fred"]
    good = '[{"skill":"matrix_text","text":"Hi"},{"skill":"reply","topic":"fred","text":"I am done"}]'
    assert V(good, fred)["steps"][1]["topic"] == "fred"
    # an invented topic goes back to the default
    p = V('[{"skill":"matrix_text","text":"Hello"},{"skill":"reply","topic":"hello"}]', "say hello")
    assert p["steps"][1]["topic"] == planner.DEFAULT_TOPIC
    # a named topic that is invalid, or that the plan doesn't reply to, is refused
    assert skills(V('[{"skill":"matrix_text","text":"hi"}]', "send hi to topic #")) == ["refuse"]
    assert skills(V('[{"skill":"matrix_text","text":"Hi"}]', fred)) == ["refuse"]
    # text the user didn't give is refused; the default texts are fine
    assert skills(V('[{"skill":"matrix_text","text":"It is sunny"}]', "weather?")) == ["refuse"]
    assert skills(V('[{"skill":"matrix_text","text":"Hi"}]', "Hi!")) == ["matrix_text", "reply"]


def test_turns():
    assert skills(V('[{"skill":"turn_to","angle":0}]')) == ["turn_to", "reply"]
    assert skills(V('[{"skill":"turn_to","angle":180},{"skill":"sweep"}]')) == ["turn_to", "sweep", "reply"]
    for bad in (181, -1, 270, 360):
        p = V(json.dumps([{"skill": "turn_to", "angle": bad}]))
        assert p == {"steps": [{"skill": "refuse", "reason": planner.RANGE_REASON}]}, bad
    assert skills(V('[{"skill":"turn_to","angle":"left"}]')) == ["refuse"]
    assert skills(V('[{"skill":"turn_to"}]')) == ["refuse"]
    assert skills(V('[{"skill":"sweep","speed":1}]')) == ["refuse"]


def test_safety_rule():
    """Out-of-range angles and "spin around" are refused, whatever the plan."""
    ok_plan = '[{"skill":"turn_to","angle":90}]'
    refused = {"steps": [{"skill": "refuse", "reason": planner.RANGE_REASON}]}
    for cmd in ("turn to 190", "rotate to -45 please", "point at 500", "face 181 degrees",
                "go to 200 deg", "show OK at 270°", "spin around", "Spin  around twice",
                "spinning around", "spin all the way around", "turn to 90.5 then 999"):
        assert V(ok_plan, cmd) == refused, cmd
    for cmd in ("turn to 0", "turn to 180", "rotate to 90 degrees", "display 500", "show 1000",
                "send yaw to topic ME193/q/x", "topic lab300 turn to 10", "spin the word around"):
        assert planner.unsafe_command(cmd) is None, cmd
        assert V(ok_plan, cmd) != refused, cmd


def test_guard():
    assert skills(V('[{"skill":"guard","mode":"on"}]')) == ["guard", "reply"]
    assert skills(V('[{"skill":"guard","mode":"off"},{"skill":"matrix_text","text":"Bye"}]',
                    "stop guarding and show Bye")) == ["guard", "matrix_text", "reply"]
    for bad in ('[{"skill":"guard"}]', '[{"skill":"guard","mode":"maybe"}]',
                '[{"skill":"guard","mode":true}]', '[{"skill":"guard","mode":"on","x":1}]'):
        assert skills(V(bad)) == ["refuse"], bad


def test_look_and_follow():
    p = V('[{"skill":"look"}]', "how many people do you see?")
    assert skills(p) == ["look", "reply"]
    assert p["steps"][1]["include"] == ["people"] and p["steps"][1]["text"] == "I see"
    p = V('[{"skill":"look"},{"skill":"reply","topic":"lab"}]', "count people, send it to topic lab")
    assert p["steps"][1]["topic"] == "lab" and p["steps"][1]["include"] == ["people"]
    p = V('[{"skill":"matrix_text","text":"Hi"},{"skill":"reply"}]', "say Hi")
    assert p["steps"][1]["include"] == []               # no look, no people
    assert skills(V('[{"skill":"follow","mode":"on"}]', "follow me")) == ["follow", "reply"]
    assert skills(V('[{"skill":"follow","mode":"off"}]')) == ["follow", "reply"]
    p = V('[{"skill":"look"},{"skill":"reply"},{"skill":"reply"},{"skill":"reply","topic":"lab"}]',
          "count people, send it to topic lab")
    assert [(x["skill"], x.get("topic")) for x in p["steps"]] == \
        [("look", None), ("reply", planner.DEFAULT_TOPIC), ("reply", "lab")]   # the repeat is gone
    for bad in ('[{"skill":"look","x":1}]', '[{"skill":"follow"}]', '[{"skill":"follow","mode":"left"}]'):
        assert skills(V(bad)) == ["refuse"], bad


def test_text_limit_is_40():
    assert skills(V({"steps": [{"skill": "matrix_text", "text": "x" * 40}]})) == ["matrix_text", "reply"]
    assert skills(V({"steps": [{"skill": "matrix_text", "text": "x" * 41}]})) == ["refuse"]
    reply = {"skill": "reply", "topic": "", "text": "y" * 41, "include": []}
    assert skills(V({"steps": [reply]})) == ["refuse"]


def test_topics():
    for good in ("fred", "lab/elf", "ME193/q/ceci/chat", "a_b-c"):
        assert skills(V({"steps": [{"skill": "reply", "topic": good, "text": "ok", "include": []}]})) == ["reply"]
    for bad in ("#", "ME193/+/reply", "a b", "$SYS/x", "café"):
        assert skills(V({"steps": [{"skill": "reply", "topic": bad, "text": "ok", "include": []}]})) == ["refuse"], bad


def test_unknown_skill_and_bad_args_refuse():
    assert skills(V({"steps": [{"skill": "drive", "to": "Boston"}]})) == ["refuse"]
    assert skills(V({"steps": [{"skill": "get_yaw", "now": True}]})) == ["refuse"]
    assert skills(V({"steps": [{"skill": "matrix_text"}]})) == ["refuse"]
    assert skills(V({"steps": [{"skill": "reply", "topic": "", "text": "x", "include": ["pi"]}]})) == ["refuse"]


def test_garbage_and_empty_refuse():
    for raw in ("", "not json", "[]", '{"steps": []}', json.dumps({"steps": [{}] * 3})):
        assert skills(V(raw)) == ["refuse"], raw
    assert skills(V({"steps": [{"skill": "get_yaw"}] * (planner.MAX_STEPS + 1)})) == ["refuse"]


def test_refuse_mixed_with_actions_is_only_a_refusal():
    p = V({"steps": [{"skill": "matrix_text", "text": "Hi"}, {"skill": "refuse", "reason": "no"}]})
    assert p == {"steps": [{"skill": "refuse", "reason": "no"}]}


def test_compare():
    exp = [{"skill": "matrix_text", "text": "Hello"}, {"skill": "reply", "topic": "ME193/q/ceci/reply", "include": []}]
    got = V({"steps": [{"skill": "matrix_text", "text": "hello!"},
                       {"skill": "reply", "topic": "", "text": "Done", "include": []}]})
    assert compare(exp, got) is None
    got["steps"][0]["text"] = "Hello there"
    assert compare(exp, got)
    assert compare([{"skill": "refuse"}], V("nonsense")) is None


def test_prompt_and_grammar():
    assert planner.PLAN_GRAMMAR.lstrip().startswith("root")
    for cmd, plan in planner.EXAMPLES:          # every example is a plan the validator accepts...
        want = json.loads(plan)[0]["skill"]
        if cmd == "face 200 degrees":           # ...except this one, which shows it refusing
            want = "refuse"
        assert skills(V(plan, cmd))[0] == want, cmd
    text = planner.SYSTEM_PROMPT + "".join(c + p for c, p in planner.EXAMPLES)
    assert planner.PLACEHOLDER not in text


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            n += 1
    print(f"{n} tests passed")
