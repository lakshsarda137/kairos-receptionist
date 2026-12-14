"""Creation of the GPT-Live session.

The server sends the connection offer of the page and the session settings to OpenAI with
POST /v1/live/sessions. OpenAI returns the session ID and the connection answer.
docs/api_notes.md, question 1, quotes the OpenAI documentation for each step.
"""

from pathlib import Path
from typing import Any

from receptionist.settings import PROJECT_FOLDER

PROMPTS_FOLDER = PROJECT_FOLDER / "prompts"
GREETING_FILE = PROJECT_FOLDER / "startup" / "greeting.md"

# GPT-Live waits this many milliseconds after a delegation before GPT-Live requests a
# spoken acknowledgment. The OpenAI documentation allows 0 to 800. PRD latency requirement
# 2 asks for the acknowledgment within 800 milliseconds. 400 milliseconds leaves time for
# the speech to start before 800 milliseconds. A fast tool result sent within 400
# milliseconds cancels the acknowledgment, so the receptionist skips a needless "One moment".
ACKNOWLEDGEMENT_DELAY_MS = 400


def read_instructions(prompts_dir: Path = PROMPTS_FOLDER) -> str:
    """Join every .md file in prompts_dir, in name order, with one blank line between files."""
    parts = [path.read_text(encoding="utf-8").strip() for path in sorted(Path(prompts_dir).glob("*.md"))]
    return "\n\n".join(part for part in parts if part)


def read_greeting(greeting_file: Path = GREETING_FILE) -> str | None:
    path = Path(greeting_file)
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8").strip()
    return text or None


def build_session_config(model: str, prompts_dir: Path = PROMPTS_FOLDER, greeting_file: Path = GREETING_FILE) -> dict:
    """Return the "session" object for POST /v1/live/sessions."""
    config: dict[str, Any] = {
        "model": model,
        "instructions": read_instructions(prompts_dir),
        "delegation": {"type": "client", "acknowledgement_delay_ms": ACKNOWLEDGEMENT_DELAY_MS},
    }
    greeting = read_greeting(greeting_file)
    if greeting:
        # The OpenAI Sessions guide: "Add the message to session.input with role: "developer"
        # and one input_text content part."
        config["input"] = [
            {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": greeting}]}
        ]
    return config


async def create_session(client: Any, session_config: dict, offer_sdp: str) -> tuple[str, str]:
    """Send the offer to OpenAI. Return the session ID and the SDP answer."""
    result = await client.live.create(session=session_config, transport={"type": "webrtc", "sdp": offer_sdp})
    return result.session.id, result.transport.sdp
