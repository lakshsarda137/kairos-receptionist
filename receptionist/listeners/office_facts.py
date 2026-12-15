"""Office facts listener: sends the office facts to GPT-Live once, at the start of each call.

GPT-Live then answers a question about the hours, the address, the prices or the accepted
insurance without a delegation, so the question has no tool delay. The facts still come from
the office tool: the listener calls the tool OFFICE_FACTS_TOOL of the tool adapter without a topic.

At session.started, the listener sends the facts and today's date with session.thinking.append.
The OpenAI Delegation guide, "Send the right kind of update", describes session.thinking.append as
"Information for internal reasoning, not spoken on append but usable for relevant user questions".
docs/api_notes.md, question 3, quotes the guide.

The listener sends nothing when the tool adapter has no tool named OFFICE_FACTS_TOOL. GPT-Live then
delegates office questions to the backend, as prompts/rules.md says.
"""

import logging
import time

from receptionist import clock
from receptionist.listeners.call_log import write_record
from receptionist.tool_text import result_text, split_content
from receptionist.tools import ToolSet, load_tools

log = logging.getLogger(__name__)

OFFICE_FACTS_TOOL = "get_office_info"
EVENT_ID_PREFIX = "office_facts_"
INTRO = "Office facts from the office system for this call. Answer office questions from these facts."

# The tool set of the adapter. The first call of the listener loads the tool set. Tests set a fake tool set here.
tools: ToolSet | None = None


def _tools() -> ToolSet:
    global tools
    if tools is None:
        tools = load_tools()
    return tools


async def on_session_event(call, event: dict) -> None:
    if event.get("type") == "session.started":
        await send_office_facts(call)


async def send_office_facts(call) -> bool:
    """Call the office facts tool and send the result to GPT-Live. Return True when every part was sent."""
    tool_set = _tools()
    if OFFICE_FACTS_TOOL not in tool_set or tool_set.get(OFFICE_FACTS_TOOL).is_write:
        log.info("Call %s: the tool adapter has no read tool %s. No office facts sent.", call.session_id, OFFICE_FACTS_TOOL)
        write_record(call, "office_facts", sent=False, reason=f"no read tool {OFFICE_FACTS_TOOL}")
        return False
    start = time.perf_counter()
    try:
        output = await tool_set.call(OFFICE_FACTS_TOOL, {})
    except Exception as error:
        log.error("Call %s: %s failed: %s", call.session_id, OFFICE_FACTS_TOOL, type(error).__name__)
        write_record(call, "office_facts", sent=False, reason=f"the tool failed: {type(error).__name__}")
        return False
    tool_duration_ms = round((time.perf_counter() - start) * 1000.0, 1)
    if not isinstance(output, dict) or output.get("ok") is False:
        write_record(call, "office_facts", sent=False, reason="the tool returned an error")
        return False

    text = f"{INTRO} {clock.date_line()} {result_text(OFFICE_FACTS_TOOL, output)}"
    parts = split_content(text)
    if call.sideband is None:
        write_record(call, "office_facts", sent=False, reason="the sideband is not open")
        return False
    for index, part in enumerate(parts, start=1):
        try:
            await call.sideband.session.thinking.append(content=part, delegation_id=None, event_id=f"{EVENT_ID_PREFIX}{index}")
        except Exception as error:
            log.error("Call %s: sending the office facts failed: %s", call.session_id, type(error).__name__)
            write_record(call, "office_facts", sent=False, reason=f"sending failed: {type(error).__name__}")
            return False
    write_record(call, "office_facts", sent=True, parts=len(parts), characters=len(text), tool_duration_ms=tool_duration_ms)
    log.info("Call %s: sent the office facts in %d parts", call.session_id, len(parts))
    return True
