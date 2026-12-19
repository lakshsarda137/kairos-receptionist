"""The sideband WebSocket: the second connection from the server to the GPT-Live session.

In a WebRTC session, OpenAI sends session events to the data channel of the page. The
server receives the same events only through the sideband WebSocket. The sideband
replays only the events of the 3 seconds before the connection opens, so the server opens
the sideband right after the creation of the session. docs/api_notes.md, question 1,
quotes the OpenAI documentation.
"""

import asyncio
import logging
import time
from types import ModuleType
from typing import Any

from receptionist.events import call_listeners, event_to_dict
from receptionist.typed_text import is_heard_typed_speech

log = logging.getLogger(__name__)

SIDEBAND_REPLAY_SECONDS = 3.0


class Call:
    """The state of one call. The server passes the Call object to every listener function."""

    def __init__(self, session_id: str, listeners: list[ModuleType]):
        self.session_id = session_id
        self.listeners = listeners
        self.created_at = time.monotonic()
        # The time of creation in milliseconds since 1 January 1970, the clock of the page messages.
        self.created_at_ms = time.time() * 1000.0
        self.sideband_opened_at: float | None = None
        # The open sideband connection from the OpenAI package. A listener sends updates to
        # GPT-Live through this connection, for example call.sideband.session.commentary.append(...).
        self.sideband: Any = None
        self.sideband_ready = asyncio.Event()
        self.page_sockets: set = set()
        self.ended = asyncio.Event()
        # The server sets end_call to a function that closes the session and waits for the end.
        self.end_call = None
        self._finishing = False
        self._close_requested = False

    async def send_to_page(self, message: dict) -> None:
        """Send one message, for example events.turn_delay(...), to every open page socket of the call."""
        for socket in list(self.page_sockets):
            if not socket.closed:
                await socket.send_json(message)

    async def close_session(self) -> None:
        """Send session.close to GPT-Live. GPT-Live replies with session.closed, which ends the call."""
        if self._close_requested or self.ended.is_set():
            return
        self._close_requested = True
        try:
            await asyncio.wait_for(self.sideband_ready.wait(), timeout=SIDEBAND_REPLAY_SECONDS)
        except asyncio.TimeoutError:
            pass
        if self.sideband is None:
            await self.finish()
            return
        log.info("Call %s: sending session.close", self.session_id)
        try:
            await self.sideband.session.close()
        except Exception as error:
            # GPT-Live can close the sideband first, for example after session.closed. The page
            # socket can close in the short time before finish() sets self.ended. The session is
            # then already closed, so the failed send needs no other action.
            log.info("Call %s: session.close was not sent, because the sideband is closed (%s)",
                     self.session_id, type(error).__name__)

    async def finish(self) -> None:
        """Run once at the end of the call: call on_call_end on every listener and close the page sockets."""
        if self._finishing:
            return
        self._finishing = True
        await call_listeners(self.listeners, "on_call_end", self)
        for socket in list(self.page_sockets):
            await socket.close()
        self.ended.set()
        log.info("Call %s ended after %.1f seconds", self.session_id, time.monotonic() - self.created_at)


async def run_sideband(client: Any, call: Call) -> None:
    """Open the sideband WebSocket and pass each session event to every listener, until session.closed."""
    try:
        async with client.live.sideband.connect(session_id=call.session_id) as connection:
            call.sideband = connection
            call.sideband_opened_at = time.monotonic()
            delay = call.sideband_opened_at - call.created_at
            if delay > SIDEBAND_REPLAY_SECONDS:
                log.warning("Call %s: the sideband opened after %.2f seconds. Early events are lost.", call.session_id, delay)
            else:
                log.info("Call %s: sideband opened %.2f seconds after session creation", call.session_id, delay)
            call.sideband_ready.set()
            async for raw_event in connection:
                event = event_to_dict(raw_event)
                if is_heard_typed_speech(call, event):
                    continue
                await call_listeners(call.listeners, "on_session_event", call, event)
                if event.get("type") == "session.closed":
                    log.info("Call %s: session.closed, reason %s", call.session_id, event.get("reason"))
                    break
    except asyncio.CancelledError:
        raise
    except Exception as error:
        log.error("Call %s: the sideband WebSocket failed: %s", call.session_id, type(error).__name__)
    finally:
        call.sideband = None
        await call.finish()
