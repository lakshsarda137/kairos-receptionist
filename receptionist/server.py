"""The Python server of the receptionist.

Start the server with:  uv run python -m receptionist.server
Then open http://127.0.0.1:8000 in a browser on the same computer.

The server restarts by itself after a change to a code, prompt, workflow or data file
(receptionist/reloader.py). The restart waits until no call is active. A change that does
not load leaves the old server running. --no-reload turns the restart off.

Routes:
    GET  /, /app.js, /style.css        the browser page, from the web/ folder
    POST /api/session                  body {"sdp": <offer>}; reply 201 {"session_id", "sdp": <answer>}
    GET  /api/calls/{session_id}/page  WebSocket for audio measurements and turn delays (receptionist/events.py)

The API key stays on the server. No reply from the server contains the API key.
"""

import argparse
import asyncio
import logging
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from receptionist import speech, typed_text
from receptionist.events import CALLER_TEXT, CALLER_TYPING, PageMessageError, call_listeners, parse_page_message
from receptionist.listeners import load_listeners
from receptionist.sector import Sector, current_sector
from receptionist.session import PROMPTS_FOLDER, build_session_config, create_session
from receptionist.settings import PROJECT_FOLDER, Settings, get_settings
from receptionist.sideband import Call, run_sideband

log = logging.getLogger("receptionist.server")

WEB_FOLDER = PROJECT_FOLDER / "web"
PAGE_FILES = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}
# OpenAI charges for every minute that a session is open. The server closes a call after
# this many seconds, so a forgotten browser tab does not run up a bill.
MAX_CALL_SECONDS = 600
# The server waits this long for session.closed after the server sends session.close.
CLOSE_WAIT_SECONDS = 10
MAX_OFFER_BYTES = 200_000

STATE = web.AppKey("state", dict)
RELOADER = web.AppKey("reloader", asyncio.Task)
VOICES = web.AppKey("voices", asyncio.Task)


def _same_origin(request: web.Request) -> bool:
    """Refuse requests that a page from another web site sends to the server."""
    origin = request.headers.get("Origin")
    if origin is None:
        return True
    return urlsplit(origin).netloc == request.host


def _error(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


def create_app(
    settings: Settings,
    *,
    client: Any = None,
    listeners: list[ModuleType] | None = None,
    sector: Sector | None = None,
    prompts_dir: Path = PROMPTS_FOLDER,
    greeting_file: Path | None = None,
    web_dir: Path = WEB_FOLDER,
    max_call_seconds: float = MAX_CALL_SECONDS,
) -> web.Application:
    if client is None:
        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=settings.openai_api_key)
    # The sector is read before load_listeners(). The delegation listener reads the workflows of the sector
    # when load_listeners() imports the listener, so a wrong SECTOR value stops the server with "Sector error:" first.
    if sector is None:
        sector = current_sector()
    if greeting_file is None:
        greeting_file = sector.greeting_file
    sector_instructions = sector.instructions()
    log.info("Sector: %s (%s)", sector.name, sector.folder)
    if listeners is None:
        listeners = load_listeners()

    calls: dict[str, Call] = {}
    tasks: set[asyncio.Task] = set()

    def start_task(coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return task

    async def page_file(request: web.Request) -> web.StreamResponse:
        path = Path(web_dir) / PAGE_FILES[request.path]
        if not path.exists():
            return web.Response(status=404, text=f"The file web/{path.name} does not exist yet.")
        return web.FileResponse(path, headers={"Cache-Control": "no-store"})

    async def end_call(call: Call, sideband_task: asyncio.Task) -> None:
        await call.close_session()
        try:
            await asyncio.wait_for(call.ended.wait(), timeout=CLOSE_WAIT_SECONDS)
        except asyncio.TimeoutError:
            log.warning("Call %s: no session.closed after %s seconds", call.session_id, CLOSE_WAIT_SECONDS)
            sideband_task.cancel()
            await call.finish()

    async def limit_call_length(call: Call, sideband_task: asyncio.Task) -> None:
        try:
            await asyncio.wait_for(call.ended.wait(), timeout=max_call_seconds)
        except asyncio.TimeoutError:
            log.info("Call %s reached the limit of %s seconds", call.session_id, max_call_seconds)
            await end_call(call, sideband_task)

    async def new_session(request: web.Request) -> web.Response:
        if not _same_origin(request):
            return _error(403, "The request came from another web site.")
        if request.content_type != "application/json":
            return _error(415, "Send the offer as JSON.")
        if request.content_length is not None and request.content_length > MAX_OFFER_BYTES:
            return _error(413, "The offer is too large.")
        try:
            body = await request.json()
        except ValueError:
            return _error(400, "The body is not JSON.")
        offer = body.get("sdp") if isinstance(body, dict) else None
        if not isinstance(offer, str) or not offer.strip():
            return _error(400, "The body needs an 'sdp' text value.")

        session_config = build_session_config(
            settings.live_model, prompts_dir, greeting_file, sector_instructions, voice=settings.live_voice
        )
        try:
            session_id, answer_sdp = await create_session(client, session_config, offer)
        except Exception as error:
            status = getattr(error, "status_code", None)
            code = getattr(error, "code", None)
            # The message of an OpenAI error can repeat part of the API key, so the log gets only the type, status and code.
            log.error("OpenAI did not create the session: %s, HTTP status %s, error code %s", type(error).__name__, status, code)
            return _error(502, f"OpenAI did not create the session (HTTP status {status}). The server window shows the reason.")

        call = Call(session_id, listeners)
        calls[session_id] = call
        log.info("Call %s: session created", session_id)
        await call_listeners(listeners, "on_call_start", call)
        sideband_task = start_task(run_sideband(client, call))
        call.end_call = lambda: end_call(call, sideband_task)
        start_task(limit_call_length(call, sideband_task))
        start_task(_forget_when_ended(call))
        return web.json_response({"session_id": session_id, "sdp": answer_sdp}, status=201)

    async def _forget_when_ended(call: Call) -> None:
        await call.ended.wait()
        calls.pop(call.session_id, None)

    async def page_socket(request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse(heartbeat=20)
        if not _same_origin(request):
            return web.Response(status=403, text="The request came from another web site.")
        await socket.prepare(request)
        call = calls.get(request.match_info["session_id"])
        if call is None or call.ended.is_set():
            await socket.close(code=4404, message=b"unknown session")
            return socket

        call.page_sockets.add(socket)
        try:
            async for message in socket:
                if message.type != WSMsgType.TEXT:
                    continue
                try:
                    measurement = parse_page_message(message.data)
                except PageMessageError as error:
                    log.warning("Call %s: page message ignored: %s", call.session_id, error)
                    continue
                if measurement["type"] == CALLER_TEXT:
                    await typed_text.receive(call, measurement)
                    continue
                if measurement["type"] == CALLER_TYPING:
                    await call_listeners(call.listeners, "on_caller_typing", call)
                    continue
                await call_listeners(call.listeners, "on_audio_measurement", call, measurement)
        finally:
            call.page_sockets.discard(socket)
            if not call.page_sockets and not call.ended.is_set():
                log.info("Call %s: the page disconnected", call.session_id)
                start_task(call.end_call())
        return socket

    async def close_open_calls(app: web.Application) -> None:
        for call in list(calls.values()):
            await call.close_session()
        for task in list(tasks):
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app = web.Application(client_max_size=MAX_OFFER_BYTES)
    app[STATE] = {"calls": calls}
    for path in PAGE_FILES:
        app.router.add_get(path, page_file)
    app.router.add_post("/api/session", new_session)
    app.router.add_get("/api/calls/{session_id}/page", page_socket)
    app.on_shutdown.append(close_open_calls)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the receptionist server.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-reload", action="store_true",
                        help="do not restart the server when a code, prompt, workflow or data file changes")
    parser.add_argument("--check", action="store_true",
                        help="load the settings, the listeners, the tools and the workflows, then exit without serving")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    app = create_app(settings)
    if arguments.check:
        return

    async def prepare_voices(app: web.Application) -> None:
        """Load the voices of the typed mode in a thread. The spoken mode works without the voices."""
        async def prepare() -> None:
            try:
                await asyncio.to_thread(speech.prepare)
                log.info("The voices of the typed mode are ready")
            except Exception as error:
                log.error("The voices of the typed mode did not load: %s: %s", type(error).__name__, error)

        app[VOICES] = asyncio.create_task(prepare())

    app.on_startup.append(prepare_voices)
    if not arguments.no_reload:
        # receptionist/reloader.py restarts the server after a change, when no call is active.
        from receptionist import reloader

        async def start_reloader(app: web.Application) -> None:
            calls = app[STATE]["calls"]
            app[RELOADER] = asyncio.create_task(reloader.watch(lambda: len(calls)))

        async def stop_reloader(app: web.Application) -> None:
            app[RELOADER].cancel()

        app.on_startup.append(start_reloader)
        app.on_cleanup.append(stop_reloader)
    print(f"Open http://127.0.0.1:{arguments.port} in Chrome on this computer. Press Control-C to stop.")
    web.run_app(app, host="127.0.0.1", port=arguments.port, print=None)


if __name__ == "__main__":
    main()
