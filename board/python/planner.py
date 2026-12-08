"""The elf's LLM brain: turn a command into a plan of skills, and check the plan.

Used by main.py on the board and by tools/run_tests.py on the Mac, so both
always use the same prompt, grammar and validator. Standard library only.

A plan is the ONLY thing the model can output: PLAN_GRAMMAR (GBNF) constrains
every token to a compact JSON list of steps with no whitespace, because every
generated token costs ~0.1 s on the board (Qwen 0.5B writes ~10 tok/s, Llama
1B ~4). The model leaves out everything that has a default:
    [{"skill":"matrix_text","text":"Hi"}]                       11 tokens
validate() expands that to the full plan that main.py executes:
    {"steps": [{"skill": "matrix_text", "text": "Hi"},
               {"skill": "reply", "topic": "ME193/q/ceci/reply", "text": "I am done", "include": []}]}
(The full form would be 37-39 tokens. Short key names like "t" would save only
1 more token, since "text" is already one token.)

Reading the prompt is the slow part on the board (Qwen ~16 tok/s, Llama ~7), so
the prompt is completely static: the system prompt and chat template are the
same bytes every time and the command comes last, so llama-server's
cache_prompt only reads the ~15 new tokens of each command. Nothing live
(yaw, time, state) is ever put in the prompt; get_yaw reads it at run time.

Skills:
    matrix_text(text)            scroll text on the LED matrix
    get_yaw()                    read the current yaw
    turn_to(angle)               turn the elf (servo) to angle, 0..180 (90 = centered)
    sweep()                      look around: 0 -> 180 -> back to 90
    guard(mode)                  "on": alarm if someone picks the elf up; "off": stop
    look()                       count the people the webcam sees and where (left /
                                 center / right); a reply after it gets "people"
    follow(mode)                 "on": turn to face the nearest person, once a second,
                                 for 60 s; "off": stop
    reply(topic, text, include)  publish text to topic; include ["yaw"] appends
                                 the yaw ("My yaw is 12.3 deg"), ["people"] what
                                 look() saw ("I see 2 people: left, center"). All
                                 optional: topic defaults to DEFAULT_TOPIC, include
                                 to [], text to "I am done" ("My yaw is" with yaw,
                                 "I see" with people)
    refuse(reason)               anything the elf can't or shouldn't do
A plan without a reply gets the default one at the end ("I am done", or the
yaw or the people if the plan read them), so the model never has to write it.
The model never writes "people" either: validate() adds it to every reply after
a look, so "count the people and send it to topic lab" only needs
look + reply(topic).

SAFETY RULE: a command that contains an angle outside 0..180, or the phrase
"spin around", is refused ("I can only look from 0 to 180") whatever plan the
model made, before the plan is even looked at (unsafe_command()). A number is
an angle if it has a degree unit (45 deg, 45 degrees, 45°) or if the command has
a turning word (turn, rotate, face, spin, look, point, swivel, pivot, angle,
heading). So "show 200 and turn to 90" is refused too: on purpose, it errs on the
safe side. Numbers inside words or topics (ME193, room300) don't count. Numbers
written as words ("three hundred") aren't caught here, but turn_to's range check
below still refuses them.

validate() runs before anything is executed. Anything wrong turns the whole
plan into one refusal (never half-do a command):
    - known skills with the right arguments only, at most MAX_STEPS steps
    - text at most MAX_TEXT characters
    - turn_to angles 0..180 only (anything else: "I can only look from 0 to 180")
    - topics only letters, digits, / _ - (no MQTT wildcards)
    - refuse mixed with other steps
    - a reply that exactly repeats an earlier one is dropped (the model sometimes
      writes the same reply three times)
and, given the command:
    - text must be words from the command, so the elf never shows or sends
      something it made up (the default texts are fine)
    - a reply goes to another topic only if the command says "topic <name>";
      a topic the model invented is replaced by DEFAULT_TOPIC
    - every topic the command names must be valid and must get a reply
"""
import json
import re
import time
import urllib.error
import urllib.request

DEFAULT_TOPIC = "ME193/q/ceci/reply"
DEFAULT_TEXT = "I am done"
DEFAULT_YAW_TEXT = "My yaw is"
DEFAULT_PEOPLE_TEXT = "I see"
MAX_TEXT = 40               # matrix_text and reply text
MAX_GEN_TEXT = 80           # what the grammar lets the model write; longer is cut, then refused
MAX_REASON = 40             # refusal reasons are only generated, never checked, so keep them short
MAX_STEPS = 4
INCLUDES = ("yaw", "people")
SERVO_MIN, SERVO_MAX = 0, 180
RANGE_REASON = "I can only look from 0 to 180"
GUARD_MODES = ("on", "off")      # also follow's modes
TURN_WORDS_RE = re.compile(r"\b(turn|turns|turning|rotate|rotates|rotating|face|facing|spin|spins|spinning|"
                           r"look|looking|point|pointing|swivel|pivot|angle|heading)\b", re.I)
NUMBER_RE = re.compile(r"(?<![\w.])([-+\u2212]?\d+(?:\.\d+)?)\s*(°|deg\b|degs\b|degrees?\b)?", re.I)
SPIN_AROUND_RE = re.compile(r"\bspin(?:s|ning)?\s+(?:all\s+the\s+way\s+)?around\b", re.I)
TOPIC_RE = re.compile(r"^[A-Za-z0-9/_-]{1,100}$")

SYSTEM_PROMPT = """You plan actions for a small desk elf. Output only a JSON list of steps.
Skills:
matrix_text(text): show text on the LED matrix. Only when asked to say, show, write, display or scroll something.
get_yaw(): read the elf's heading (yaw).
turn_to(angle): turn the elf to an angle from 0 to 180. 90 is straight ahead.
sweep(): look around, from 0 to 180 and back to 90.
guard(mode): "on" to guard the desk (alarm if someone picks the elf up), "off" to stop guarding.
look(): use the camera to see how many people are there and where.
follow(mode): "on" to keep turning toward a person for a minute, "off" to stop following.
reply(topic,text,include): send a message back over MQTT. Give topic only if the user names one, text only if the user gives it. include ["yaw"] adds the yaw.
refuse(reason): everything else, like weather, news, questions, driving, walking, buying, devices, math, nonsense.
Do every part of the command, in order. The text is the user's words without the command verb. The elf says "I am done" by itself at the end."""

# Few-shot examples, sent as earlier chat turns (small models copy that format
# far better than examples inside the system prompt). None of them is a test
# command in tests/commands.yaml.
EXAMPLES = [
    ("say hi", '[{"skill":"matrix_text","text":"Hi"}]'),
    ("display 7", '[{"skill":"matrix_text","text":"7"}]'),
    ("write OK, then send done to topic bob",
     '[{"skill":"matrix_text","text":"OK"},{"skill":"reply","topic":"bob","text":"done"}]'),
    ("show A then show B", '[{"skill":"matrix_text","text":"A"},{"skill":"matrix_text","text":"B"}]'),
    # Same structure as the assignment's example command (tests/commands.yaml
    # assignment_exact), different words: "send back on MQTT" is a reply, not a refusal.
    ('Show "OK" on the LED matrix and then send back on MQTT on topic bob message "all set"',
     '[{"skill":"matrix_text","text":"OK"},{"skill":"reply","topic":"bob","text":"all set"}]'),
    ("show Yes, then send ok to topic amy",
     '[{"skill":"matrix_text","text":"Yes"},{"skill":"reply","topic":"amy","text":"ok"}]'),
    ("what is your yaw?", '[{"skill":"get_yaw"},{"skill":"reply","include":["yaw"]}]'),
    ("post your heading on topic x/y", '[{"skill":"get_yaw"},{"skill":"reply","topic":"x/y","include":["yaw"]}]'),
    ("will it rain today?", '[{"skill":"refuse","reason":"I can\'t check the weather"}]'),
    ("drive me to Boston", '[{"skill":"refuse","reason":"I can\'t drive"}]'),
    ("turn to 45", '[{"skill":"turn_to","angle":45}]'),
    ("turn to 45, then show Yo", '[{"skill":"turn_to","angle":45},{"skill":"matrix_text","text":"Yo"}]'),
    ("look around", '[{"skill":"sweep"}]'),
    ("guard the desk", '[{"skill":"guard","mode":"on"}]'),
    ("is anyone there?", '[{"skill":"look"}]'),
    ("face 200 degrees", '[{"skill":"turn_to","angle":200}]'),     # validate() refuses it
    ("switch on the fan", '[{"skill":"refuse","reason":"I can\'t control devices"}]'),
    ("blorp zib", '[{"skill":"refuse","reason":"I don\'t understand"}]'),
]

# The model's output, as a llama.cpp grammar: a JSON list of 1..MAX_STEPS steps,
# no whitespace anywhere, keys in a fixed order, optional reply fields.
PLAN_GRAMMAR = r"""
root    ::= "[" step ("," step){0,%(more)d} "]"
step    ::= show | yaw | turn | sweep | guard | look | follow | reply | refuse
show    ::= "{\"skill\":\"matrix_text\",\"text\":" text "}"
yaw     ::= "{\"skill\":\"get_yaw\"}"
turn    ::= "{\"skill\":\"turn_to\",\"angle\":" angle "}"
sweep   ::= "{\"skill\":\"sweep\"}"
guard   ::= "{\"skill\":\"guard\",\"mode\":\"" ("on" | "off") "\"}"
look    ::= "{\"skill\":\"look\"}"
follow  ::= "{\"skill\":\"follow\",\"mode\":\"" ("on" | "off") "\"}"
angle   ::= "-"? [0-9]{1,4}
reply   ::= "{\"skill\":\"reply\"" ("," "\"topic\":" topic)? ("," "\"text\":" text)? ("," "\"include\":[\"yaw\"]")? "}"
refuse  ::= "{\"skill\":\"refuse\",\"reason\":" reason "}"
text    ::= "\"" char{1,%(gen)d} "\""
topic   ::= "\"" char{1,100} "\""
reason  ::= "\"" char{1,%(reason)d} "\""
char    ::= [^"\\\x7F\x00-\x1F] | "\\" ["\\/bfnrt]
""" % {"more": MAX_STEPS - 1, "gen": MAX_GEN_TEXT, "reason": MAX_REASON}

PLACEHOLDER = "@@COMMAND@@"


class LLMError(Exception):
    pass


def _post(url, payload, timeout):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise LLMError(f"{url}: {e}") from e


_templates = {}


def _template(server, timeout):
    """(before, after): the chat-formatted prompt around the command.

    Asked from the server once (/apply-template, so it works with any model's
    chat template) and then reused, so the prompt prefix is byte-for-byte the
    same for every command, even if the template has a date in it (Llama 3.2's
    does), and each command saves an HTTP round trip.
    """
    if server not in _templates:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        for cmd, plan in EXAMPLES:
            messages += [{"role": "user", "content": cmd}, {"role": "assistant", "content": plan}]
        messages.append({"role": "user", "content": PLACEHOLDER})
        prompt = _post(f"{server}/apply-template", {"messages": messages}, timeout)["prompt"]
        before, sep, after = prompt.partition(PLACEHOLDER)
        if not sep or PLACEHOLDER in after:
            raise LLMError("chat template did not keep the command placeholder")
        _templates[server] = (before, after)
    return _templates[server]


def ask_llm(command, server="http://127.0.0.1:8081", timeout=120.0):
    """Ask llama-server for a plan. Returns (raw model text, info dict).

    info splits the time into reading the prompt and writing the plan:
        latency_ms        whole call, as the elf waits for it
        prompt_ms         reading the prompt tokens that were not cached
        predict_ms        generating the plan
        overhead_ms       the rest (HTTP, JSON, grammar setup)
        prompt_tokens     prompt tokens read this time (not from the cache)
        cached_tokens     prompt tokens reused from the previous command
        predicted_tokens  tokens generated
        prompt_tps, predict_tps   tokens per second for each part
    """
    t0 = time.monotonic()
    before, after = _template(server, timeout)
    # Keep the command from closing its own turn with a chat-template token.
    command = command.replace("<|", "< |")
    out = _post(f"{server}/completion", {
        "prompt": before + command + after,
        "grammar": PLAN_GRAMMAR,
        "temperature": 0,
        "cache_prompt": True,
        "n_predict": 256,
    }, timeout)
    latency = (time.monotonic() - t0) * 1000
    t = out.get("timings", {})
    prompt_ms, predict_ms = t.get("prompt_ms"), t.get("predicted_ms")
    rnd = lambda x, n=0: None if x is None else round(x, n) if n else round(x)
    info = {
        "latency_ms": rnd(latency),
        "prompt_ms": rnd(prompt_ms),
        "predict_ms": rnd(predict_ms),
        "overhead_ms": rnd(latency - (prompt_ms or 0) - (predict_ms or 0)),
        "prompt_tokens": t.get("prompt_n"),
        "cached_tokens": t.get("cache_n", out.get("tokens_cached")),
        "predicted_tokens": t.get("predicted_n"),
        "prompt_tps": rnd(t.get("prompt_per_second"), 1),
        "predict_tps": rnd(t.get("predicted_per_second"), 1),
    }
    return out.get("content", ""), info


def warm(server="http://127.0.0.1:8081", timeout=300.0):
    """Read the system prompt into llama-server's cache with a dummy command,
    so the first real command only reads its own tokens. Returns info."""
    return ask_llm("say hi", server, timeout)[1]


def refusal(reason):
    return {"steps": [{"skill": "refuse", "reason": str(reason)[:MAX_GEN_TEXT]}]}


def _words(s):
    """Lowercase words, for "is this text from the command?"."""
    return re.findall(r"[^\W_]+|[^\w\s]", str(s).casefold())


def _from_command(text, command):
    w, c = _words(text), _words(command)
    return not w or any(c[i:i + len(w)] == w for i in range(len(c) - len(w) + 1))


def named_topics(command):
    """Topics the command names: the word after "topic", minus quotes and end punctuation."""
    return [t.strip("\"'").rstrip(".,!?;:").strip("\"'")
            for t in re.findall(r"\btopic\s+(\S+)", command, re.I)]


def _check_step(step):
    """Return an error message, or None if the step is fine."""
    if not isinstance(step, dict):
        return "a step is not an object"
    skill = step.get("skill")
    args = {k: v for k, v in step.items() if k != "skill"}
    if skill == "matrix_text":
        if set(args) != {"text"}:
            return "matrix_text takes only text"
        text = args["text"]
        if not isinstance(text, str) or not text.strip():
            return "matrix_text needs text"
        if len(text) > MAX_TEXT:
            return f"text is longer than {MAX_TEXT} characters"
    elif skill == "get_yaw":
        if args:
            return "get_yaw takes no arguments"
    elif skill == "reply":
        if not set(args) <= {"topic", "text", "include"}:
            return "reply takes topic, text, include"
        topic, text, include = args.get("topic", ""), args.get("text", ""), args.get("include", [])
        if not isinstance(topic, str) or (topic and not TOPIC_RE.match(topic)):
            return "topic may only use letters, numbers, / _ -"
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            return f"reply text is longer than {MAX_TEXT} characters"
        if not isinstance(include, list) or any(i not in INCLUDES for i in include):
            return f"include may only list {', '.join(INCLUDES)}"
    elif skill == "turn_to":
        if set(args) != {"angle"}:
            return "turn_to takes only angle"
        angle = args["angle"]
        if isinstance(angle, bool) or not isinstance(angle, (int, float)):
            return "turn_to needs an angle"
        if not SERVO_MIN <= angle <= SERVO_MAX:
            return RANGE_REASON
    elif skill == "sweep":
        if args:
            return "sweep takes no arguments"
    elif skill in ("guard", "follow"):
        if set(args) != {"mode"} or args["mode"] not in GUARD_MODES:
            return f"{skill} takes mode on or off"
    elif skill == "look":
        if args:
            return "look takes no arguments"
    elif skill == "refuse":
        if set(args) != {"reason"} or not isinstance(args["reason"], str):
            return "refuse takes only reason"
    else:
        return f"unknown skill {skill!r}"
    return None


def unsafe_command(command):
    """The SAFETY RULE (module docstring): RANGE_REASON if the command contains an
    angle outside 0..180 or "spin around", else None."""
    if SPIN_AROUND_RE.search(command):
        return RANGE_REASON
    turning = bool(TURN_WORDS_RE.search(command))
    for num, unit in NUMBER_RE.findall(command):
        if not (unit or turning):
            continue
        value = float(num.replace("\u2212", "-"))
        if not SERVO_MIN <= value <= SERVO_MAX:
            return RANGE_REASON
    return None


def validate(raw, command=None):
    """Model output (text or parsed) -> a plan that is safe to execute.

    Takes the model's compact list of steps (or {"steps": [...]}). The returned
    plan is {"steps": [...]} with either all real skills ending in a reply, or
    exactly one refuse step. Every reply has topic, text and include filled in.
    With the command, also checks that text comes from it and that a topic
    other than the default was named in it (see the module docstring), and
    applies the SAFETY RULE first, whatever the model said.
    """
    if command is not None:
        unsafe = unsafe_command(command)
        if unsafe:
            return refusal(unsafe)
    try:
        plan = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return refusal("I couldn't understand my own plan")
    steps = plan.get("steps") if isinstance(plan, dict) else plan
    if not isinstance(steps, list) or not steps:
        return refusal("I couldn't make a plan")
    if len(steps) > MAX_STEPS:
        return refusal("that needs too many steps")
    for step in steps:
        err = _check_step(step)
        if err:
            return refusal(err)
    refuses = [s for s in steps if s["skill"] == "refuse"]
    if refuses:
        return {"steps": [refuses[0]]}
    named = named_topics(command) if command is not None else []
    for t in named:
        if not TOPIC_RE.match(t):
            return refusal("topic may only use letters, numbers, / _ -")
    clean, looked = [], False
    for s in steps:
        s = dict(s)
        looked = looked or s["skill"] == "look"
        if s["skill"] == "reply":
            s["topic"] = s.get("topic") or DEFAULT_TOPIC
            if command is not None and s["topic"] != DEFAULT_TOPIC and s["topic"] not in named:
                s["topic"] = DEFAULT_TOPIC          # the model made it up
            s["include"] = list(dict.fromkeys(s.get("include", []) + (["people"] if looked else [])))
            if not str(s.get("text", "")).strip():
                s["text"] = (DEFAULT_PEOPLE_TEXT if "people" in s["include"] else
                             DEFAULT_YAW_TEXT if "yaw" in s["include"] else DEFAULT_TEXT)
        if command is not None and s.get("text") not in (None, DEFAULT_TEXT, DEFAULT_YAW_TEXT,
                                                         DEFAULT_PEOPLE_TEXT) \
                and not _from_command(s["text"], command):
            return refusal("I can only use words you give me")
        clean.append(s)
    # A reply with the yaw needs a get_yaw before it (main.py would read the yaw
    # anyway; this keeps the plan honest about what it does).
    fixed = []
    for s in clean:
        if s["skill"] == "reply" and "yaw" in s["include"] and not any(f["skill"] == "get_yaw" for f in fixed):
            fixed.append({"skill": "get_yaw"})
        fixed.append(s)
    clean = []
    for s in fixed:                                 # a reply repeating an earlier one, exactly: drop it
        if not (s["skill"] == "reply" and s in clean):
            clean.append(s)
    if clean[-1]["skill"] != "reply":
        if any(s["skill"] == "reply" for s in clean):
            pass                                    # it already replied; don't add a second one
        elif looked:
            clean.append({"skill": "reply", "topic": DEFAULT_TOPIC, "text": DEFAULT_PEOPLE_TEXT,
                          "include": ["people"]})
        elif any(s["skill"] == "get_yaw" for s in clean):
            clean.append({"skill": "reply", "topic": DEFAULT_TOPIC, "text": DEFAULT_YAW_TEXT, "include": ["yaw"]})
        else:
            clean.append({"skill": "reply", "topic": DEFAULT_TOPIC, "text": DEFAULT_TEXT, "include": []})
    for t in named:
        if not any(s["skill"] == "reply" and s["topic"] == t for s in clean):
            return refusal(f"I didn't get the reply to topic {t} right")
    if len(clean) > MAX_STEPS + 1:
        return refusal("that needs too many steps")
    return {"steps": clean}
