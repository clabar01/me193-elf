"""The elf's LLM brain: turn a command into a plan of skills, and check the plan.

Used by main.py on the board and by tools/run_tests.py on the Mac, so both
always use the same prompt, schema and validator. Standard library only.

A plan is the ONLY thing the model can output (a JSON schema, which
llama-server turns into a grammar, constrains every token). The model writes it
compactly, leaving out anything that has a default, because every generated
token costs ~0.1 s on the board (Qwen 0.5B writes ~10 tok/s, Llama 1B ~4):
    [{"skill":"matrix_text","text":"Hi"},{"skill":"reply"}]                16 tokens
validate() expands that to the full plan that main.py executes:
    {"steps": [{"skill": "matrix_text", "text": "Hi"},
               {"skill": "reply", "topic": "ME193/q/ceci/reply", "text": "I am done", "include": []}]}
(Writing the full form would be 37-39 tokens. Short key names like "t" would
save only 1 more token, since "text" is already one token.)

Reading the prompt is the slow part on the board (Qwen ~16 tok/s, Llama ~7), so
the prompt is completely static: the system prompt and chat template are the
same bytes every time and the command comes last, so llama-server's
cache_prompt only reads the ~15 new tokens of each command. Nothing live
(yaw, time, state) is ever put in the prompt; get_yaw reads it at run time.

Skills:
    matrix_text(text)            scroll text on the LED matrix
    get_yaw()                    read the current yaw
    reply(topic, text, include)  publish text to topic; include lists values to
                                 append, e.g. ["yaw"] -> "My yaw is 12.3 deg".
                                 All three are optional for the model: topic
                                 defaults to DEFAULT_TOPIC, include to [], text
                                 to "I am done" ("My yaw is" with include yaw)
    refuse(reason)               anything the elf can't or shouldn't do

validate() runs before anything is executed: text at most MAX_TEXT chars,
topics only letters, digits, / _ - (no MQTT wildcards), known skills with the
right arguments only. Anything wrong turns the whole plan into one refusal, and
so does a plan that mixes refuse with other steps (never half-do a command).
"""
import json
import re
import time
import urllib.error
import urllib.request

DEFAULT_TOPIC = "ME193/q/ceci/reply"
DEFAULT_TEXT = "I am done"
DEFAULT_YAW_TEXT = "My yaw is"
MAX_TEXT = 40               # matrix_text and reply text
MAX_GEN_TEXT = 80           # what the grammar lets the model write; longer is cut, then refused
MAX_REASON = 40             # refusal reasons are only generated, never checked, so keep them short
MAX_STEPS = 4
INCLUDES = ("yaw",)
TOPIC_RE = re.compile(r"^[A-Za-z0-9/_-]{1,100}$")

SYSTEM_PROMPT = """You plan actions for a small desk elf. Output only a JSON list of steps.
Skills:
matrix_text(text): scroll short text on the elf's LED matrix.
get_yaw(): read the elf's heading in degrees.
reply(topic,text,include): send a message. All optional: topic defaults to my reply topic, text to "I am done". include ["yaw"] appends the yaw.
refuse(reason): for anything else, like weather, news, driving, moving, buying, math.
Copy text exactly as asked. End with a reply unless you refuse. Leave out reply arguments you don't need.
Examples:
say hi -> [{"skill":"matrix_text","text":"Hi"},{"skill":"reply"}]
show OK, then send done to topic fred -> [{"skill":"matrix_text","text":"OK"},{"skill":"reply","topic":"fred","text":"done"}]
what is your yaw? -> [{"skill":"get_yaw"},{"skill":"reply","include":["yaw"]}]
will it rain today? -> [{"skill":"refuse","reason":"I can't check the weather"}]
drive me to Boston -> [{"skill":"refuse","reason":"I can't drive"}]"""


def _str(max_len):
    return {"type": "string", "maxLength": max_len}


def _step(skill, optional=(), **props):
    return {"type": "object",
            "properties": {"skill": {"const": skill}, **props},
            "required": ["skill", *(k for k in props if k not in optional)],
            "additionalProperties": False}


# What the model may write: a JSON list of steps (see the module docstring).
PLAN_SCHEMA = {
    "type": "array", "minItems": 1, "maxItems": MAX_STEPS,
    "items": {"anyOf": [
        _step("matrix_text", text=_str(MAX_GEN_TEXT)),
        _step("get_yaw"),
        _step("reply", optional=("topic", "text", "include"),
              topic=_str(100), text=_str(MAX_GEN_TEXT),
              include={"type": "array", "maxItems": len(INCLUDES),
                       "items": {"enum": list(INCLUDES)}}),
        _step("refuse", reason=_str(MAX_REASON)),
    ]},
}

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
        messages = [{"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": PLACEHOLDER}]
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
        "json_schema": PLAN_SCHEMA,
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
    elif skill == "refuse":
        if set(args) != {"reason"} or not isinstance(args["reason"], str):
            return "refuse takes only reason"
    else:
        return f"unknown skill {skill!r}"
    return None


def validate(raw):
    """Model output (text or parsed) -> a plan that is safe to execute.

    Takes the model's compact list of steps (or {"steps": [...]}). The returned
    plan is {"steps": [...]} with either all real skills, or exactly one refuse
    step. Every reply has topic, text and include filled in.
    """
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
    clean = []
    for s in steps:
        s = dict(s)
        if s["skill"] == "reply":
            s["topic"] = s.get("topic") or DEFAULT_TOPIC
            s["include"] = list(dict.fromkeys(s.get("include", [])))
            if not str(s.get("text", "")).strip():
                s["text"] = DEFAULT_YAW_TEXT if "yaw" in s["include"] else DEFAULT_TEXT
        clean.append(s)
    return {"steps": clean}
