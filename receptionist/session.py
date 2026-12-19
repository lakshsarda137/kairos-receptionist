"""Creation of the GPT-Live session.

The server sends the connection offer of the page and the session settings to OpenAI with
POST /v1/live/sessions. OpenAI returns the session ID and the connection answer.
docs/api_notes.md, question 1, quotes the OpenAI documentation for each step.
"""

from pathlib import Path
from typing import Any

from receptionist.settings import PROJECT_FOLDER

# The prompt files that every sector uses. The sector prompt files are in sectors/<sector>/prompts/.
PROMPTS_FOLDER = PROJECT_FOLDER / "prompts"

# GPT-Live waits this many milliseconds after a delegation before GPT-Live requests a
# spoken acknowledgment. The OpenAI documentation allows 0 to 800. 0 requests the
# acknowledgment at once, so the caller hears the acknowledgment as early as possible
# (PRD latency requirement 2: an acknowledgment within 800 milliseconds).
ACKNOWLEDGEMENT_DELAY_MS = 0


def read_instructions(prompts_dir: Path = PROMPTS_FOLDER) -> str:
    """Join every .md file in prompts_dir, in name order, with one blank line between files."""
    parts = [path.read_text(encoding="utf-8").strip() for path in sorted(Path(prompts_dir).glob("*.md"))]
    return "\n\n".join(part for part in parts if part)


def read_greeting(greeting_file: Path) -> str | None:
    path = Path(greeting_file)
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8").strip()
    return text or None


def build_session_config(
    model: str,
    prompts_dir: Path = PROMPTS_FOLDER,
    greeting_file: Path | None = None,
    sector_instructions: str = "",
    voice: str = "",
) -> dict:
    """Return the "session" object for POST /v1/live/sessions.

    The instructions are the shared prompt files in prompts_dir, then sector_instructions.
    sector_instructions is the text from Sector.instructions(): the sector prompt files and the emergency rules.
    voice is the name of the GPT-Live voice. With an empty voice, the session uses the default voice of OpenAI.
    The voice cannot change after the start of the session.
    greeting_file is the greeting file of the sector. With no greeting file, the session has no startup message.
    """
    shared = read_instructions(prompts_dir)
    instructions = "\n\n".join(part for part in (shared, sector_instructions.strip()) if part)
    config: dict[str, Any] = {
        "model": model,
        "instructions": instructions,
        "delegation": {"type": "client", "acknowledgement_delay_ms": ACKNOWLEDGEMENT_DELAY_MS},
    }
    if voice:
        config["audio"] = {"output": {"voice": voice}}
    greeting = read_greeting(greeting_file) if greeting_file is not None else None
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
