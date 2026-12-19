"""Scripted caller audio: build the audio files and run one scripted call.

Run each command from the project folder.

  uv run python scripted_calls/run.py build [NAME ...]
      Writes one WAV file in scripted_calls/audio/ for each script in scripted_calls/scripts/.
      The command uses the macOS "say" command. No API call happens.

  uv run python scripted_calls/run.py cost
      Prints the estimated GPT-Live cost of each call and of the full set. No API call happens.

  uv run python scripted_calls/run.py call NAME --yes
      Runs one real call. Each real call costs money. Without --yes the command prints the
      estimated cost and stops. Start the server first: uv run python -m receptionist.server
      --record FILE also saves one audio file with the caller and the receptionist (see RECORDER_JS below).

Script file format (one file per script in scripted_calls/scripts/):
  A line that starts with "#" is a header line. The build ignores header lines.
  VOICE <macOS voice name>      The voice of the next caller lines.
  CALLER: <text>                One caller line.
  CALLER fast quiet: <text>     A caller line at 330 words per minute and 12 percent volume.
                                "fast" and "quiet" can also be used alone.
  PAUSE <seconds> [note]        Silence. The note describes the expected receptionist reply.

How the call command supplies the audio:
  The command starts Google Chrome with a new, empty profile in a temporary folder.
  Chrome flags replace the microphone with the WAV file and accept the microphone prompt.
  The command clicks Start call through the Chrome DevTools Protocol, waits for the length of
  the audio plus a fixed tail, clicks End call and closes Chrome. The command changes no page file.
  The Chromium source for each flag is quoted next to CHROME_FLAG_SOURCES below.
"""

from __future__ import annotations

import argparse
import array
import asyncio
import base64
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
SCRIPTS_FOLDER = FOLDER / "scripts"
AUDIO_FOLDER = FOLDER / "audio"

SAMPLE_RATE = 48000             # samples per second of every WAV file
FAST_WORDS_PER_MINUTE = 330     # speech rate of a "fast" caller line
QUIET_VOLUME = 0.12             # volume factor of a "quiet" caller line

PRICE_PER_MINUTE = 0.05         # US dollars per minute of active session time, docs/api_notes.md question 5
DEFAULT_TAIL_SECONDS = 10.0     # time after the end of the audio before the runner clicks End call
DEFAULT_URL = "http://127.0.0.1:8000/"
DEFAULT_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PROFILE_PREFIX = "scripted-call-chrome-"

CHROME_START_SECONDS = 20       # longest wait for Chrome to open the debugging port
PAGE_READY_SECONDS = 20         # longest wait for the page to show the Start call button
CALL_START_SECONDS = 10         # longest wait for the page to disable Start call after the click
END_WAIT_SECONDS = 8            # longest wait for the page to finish the call after End call
CHROME_CLOSE_SECONDS = 10       # longest wait for Chrome to exit after Browser.close

# Chromium source for each flag, quoted from the files at
# https://chromium.googlesource.com/chromium/src/+/HEAD/
CHROME_FLAG_SOURCES = {
    "--use-fake-device-for-media-stream": (
        "media/base/media_switches.cc: \"Use fake device for Media Stream to replace actual camera and microphone.\""
    ),
    "--use-file-for-fake-audio-capture": (
        "media/base/media_switches.cc: \"Play a .wav file as the microphone. ... You can pass either <path> to play "
        "the file looping or <path>%noloop to stop after playing the file to completion. Must also be used with "
        "kDisableAudioInput or kUseFakeDeviceForMediaStream.\""
    ),
    "--use-fake-ui-for-media-stream": (
        "content/public/common/content_switches.cc: \"Bypass the media stream infobar by selecting the default "
        "device for media streams (e.g. WebRTC). Works with --use-fake-device-for-media-stream.\""
    ),
    "--disable-features=AudioServiceSandbox": (
        "base/base_switches.h: \"Comma-separated list of feature names to disable.\" and "
        "content/public/common/content_features.cc: \"Enables the audio-service sandbox.\" The feature is "
        "enabled by default on macOS. With the sandbox on, Chrome 150 writes \"Failed to read <path> as input "
        "to the fake device. Try disabling the sandbox with --no-sandbox.\" and the microphone is silent."
    ),
    "--disable-background-timer-throttling": (
        "content/public/common/content_switches.cc: \"Disable task throttling of timer tasks from background pages.\" "
        "With --mute-audio the page plays no audible sound, so Chrome slows the timers of a hidden page to one run "
        "per second. The page then misses short caller speech."
    ),
    "--disable-renderer-backgrounding": (
        "content/public/common/content_switches.cc: kDisableRendererBackgrounding = \"disable-renderer-backgrounding\". "
        "The comment says that the browser still computes each renderer process's priority, \"so that tests can verify "
        "the priority policy without being slowed down by actual backgrounding.\""
    ),
    "--autoplay-policy=no-user-gesture-required": (
        "media/base/media_switches.cc: \"Command line flag name to set the autoplay policy.\" and "
        "\"Autoplay policy that does not require any user gesture.\""
    ),
    "--remote-debugging-port": (
        "content/public/common/content_switches.cc: \"Enables remote debug over HTTP on the specified port.\""
    ),
    "--user-data-dir": (
        "chrome/common/chrome_switches.h: \"Specifies the user data directory, which is where the browser will "
        "look for all of its state.\" https://developer.chrome.com/blog/remote-debugging-port says that from "
        "Chrome 136 the debugging switches \"must now be accompanied by the --user-data-dir switch to point to "
        "a non-standard directory.\""
    ),
    "--no-first-run": "chrome/common/chrome_switches.h: kNoFirstRun skips the first run experience.",
    "--no-default-browser-check": (
        "chrome/common/chrome_switches.h: \"Disables the default browser check.\""
    ),
}

# Reads the page state. The ids are from web/index.html.
PAGE_STATE_JS = """(() => {
  const start = document.getElementById("start");
  const end = document.getElementById("end");
  const status = document.getElementById("status");
  return {
    ready: document.readyState === "complete",
    buttons: Boolean(start && end),
    startDisabled: start ? start.disabled : null,
    endDisabled: end ? end.disabled : null,
    status: status ? status.textContent : "",
  };
})()"""

START_BUTTON_CENTER_JS = """(() => {
  const button = document.getElementById("start");
  button.scrollIntoView({ block: "center" });
  const box = button.getBoundingClientRect();
  return { x: box.left + box.width / 2, y: box.top + box.height / 2 };
})()"""

CLICK_END_JS = """(() => {
  const button = document.getElementById("end");
  if (!button || button.disabled) return false;
  button.click();
  return true;
})()"""

RESULTS_JS = """(() => {
  const text = (id) => { const element = document.getElementById(id); return element ? element.innerText.trim() : ""; };
  return { transcript: text("transcript"), delays: text("delays-box") };
})()"""

# Records the two voices of the call for the option --record. Chrome runs the script before the code of the page, so no page file changes.
# The script adds the microphone audio and the reply audio of the call into one recording. The page mutes the reply audio when the
# caller interrupts the receptionist. The recording has the same silence, so the recording has only the audio that a caller hears.
RECORDER_JS = """(() => {
  const recorder = window.callRecorder = { chunks: [], media: null };
  let context = null;
  let output = null;
  function add(stream) {
    if (!context) {
      context = new AudioContext();
      output = context.createMediaStreamDestination();
      recorder.media = new MediaRecorder(output.stream, { mimeType: "audio/webm;codecs=opus", audioBitsPerSecond: 128000 });
      recorder.media.ondataavailable = (event) => recorder.chunks.push(event.data);
      recorder.media.start(1000);
    }
    const gain = context.createGain();
    context.createMediaStreamSource(stream).connect(gain).connect(output);
    return gain;
  }
  const devices = navigator.mediaDevices;
  const openMicrophone = devices.getUserMedia.bind(devices);
  devices.getUserMedia = async (constraints) => {
    const stream = await openMicrophone(constraints);
    // The page stops the tracks of the stream at the end of the call. The recording uses a copy of the tracks.
    add(stream.clone());
    return stream;
  };
  const PageConnection = window.RTCPeerConnection;
  window.RTCPeerConnection = class extends PageConnection {
    constructor(...options) {
      super(...options);
      this.addEventListener("track", (event) => {
        const gain = add(event.streams[0] || new MediaStream([event.track]));
        const player = document.getElementById("reply-audio");
        player.addEventListener("volumechange", () => { gain.gain.value = player.muted ? 0 : 1; });
      });
    }
  };
  recorder.finish = async () => {
    if (!recorder.media) return "";
    if (recorder.media.state !== "inactive") {
      await new Promise((resolve) => { recorder.media.onstop = resolve; recorder.media.stop(); });
    }
    const bytes = new Uint8Array(await new Blob(recorder.chunks).arrayBuffer());
    let text = "";
    for (let start = 0; start < bytes.length; start += 32768) {
      text += String.fromCharCode(...bytes.subarray(start, start + 32768));
    }
    return btoa(text);
  };
})()"""


# ---------------------------------------------------------------------------- scripts and audio


@dataclass
class Step:
    kind: str                   # "caller" or "pause"
    seconds: float = 0.0        # length of a pause
    text: str = ""              # words of a caller line
    voice: str = ""             # macOS voice of a caller line
    fast: bool = False
    quiet: bool = False


def parse_script(path: Path) -> list[Step]:
    """Reads one script file and returns the caller lines and pauses in order."""
    steps: list[Step] = []
    voice = "Samantha"
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("VOICE "):
            voice = line[len("VOICE "):].strip()
        elif line.startswith("PAUSE "):
            steps.append(Step(kind="pause", seconds=float(line.split()[1])))
        elif line.startswith("CALLER") and ":" in line:
            label, text = line.split(":", 1)
            modifiers = label.split()[1:]
            unknown = set(modifiers) - {"fast", "quiet"}
            if unknown:
                raise ValueError(f"{path.name} line {number}: unknown caller modifier {sorted(unknown)}")
            steps.append(Step(kind="caller", text=text.strip(), voice=voice,
                              fast="fast" in modifiers, quiet="quiet" in modifiers))
        else:
            raise ValueError(f"{path.name} line {number}: the line is not VOICE, PAUSE, CALLER or a # header")
    if not steps or steps[-1].kind != "pause":
        raise ValueError(f"{path.name}: the last step must be a PAUSE, so the audio file ends in silence")
    return steps


def speak(step: Step, work_folder: Path) -> bytes:
    """Runs the macOS say command for one caller line and returns 16-bit mono samples."""
    text_file = work_folder / "line.txt"
    wav_file = work_folder / "line.wav"
    text_file.write_text(step.text, encoding="utf-8")
    command = ["say", "-v", step.voice, "-f", str(text_file),
               "--file-format=WAVE", f"--data-format=LEI16@{SAMPLE_RATE}", "-o", str(wav_file)]
    if step.fast:
        command[1:1] = ["-r", str(FAST_WORDS_PER_MINUTE)]
    subprocess.run(command, check=True)
    with wave.open(str(wav_file)) as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
            raise RuntimeError(f"say wrote an unexpected format for: {step.text}")
        frames = wav.readframes(wav.getnframes())
    if step.quiet:
        samples = array.array("h", frames)
        samples = array.array("h", (int(value * QUIET_VOLUME) for value in samples))
        frames = samples.tobytes()
    return frames


def build_audio(script: Path) -> Path:
    """Writes the WAV file for one script and returns the path of the WAV file."""
    steps = parse_script(script)
    output = AUDIO_FOLDER / (script.stem + ".wav")
    AUDIO_FOLDER.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        parts = []
        for step in steps:
            if step.kind == "pause":
                parts.append(bytes(2 * round(step.seconds * SAMPLE_RATE)))
            else:
                parts.append(speak(step, Path(work)))
    with wave.open(str(output), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(b"".join(parts))
    return output


def audio_seconds(wav_path: Path) -> float:
    with wave.open(str(wav_path)) as wav:
        return wav.getnframes() / wav.getframerate()


def estimate_cost(session_seconds: float) -> float:
    """GPT-Live cost in US dollars for the given active session time. The backend model is not included."""
    return session_seconds / 60 * PRICE_PER_MINUTE


def find_audio(name: str) -> Path:
    """Accepts a script name such as 01_book_appointment, a WAV file name or a path."""
    candidates = [Path(name), AUDIO_FOLDER / name, AUDIO_FOLDER / f"{name}.wav"]
    if not Path(name).is_absolute():
        # glob() accepts no full path.
        candidates += sorted(AUDIO_FOLDER.glob(f"{name}*.wav"))
    for candidate in candidates:
        if candidate.is_file() and candidate.suffix.lower() == ".wav":
            return candidate.resolve()
    raise FileNotFoundError(f"No WAV file matches {name!r}. Run the build command first, or check the name.")


# ---------------------------------------------------------------------------- Chrome


def build_chrome_command(chrome: str, wav_path: Path, debug_port: int, profile_dir: Path, url: str,
                         headless: bool = False) -> list[str]:
    """Returns the Chrome command line. CHROME_FLAG_SOURCES quotes the source of each flag."""
    if "%" in str(wav_path):
        raise ValueError("The WAV path must not contain %, because Chrome splits the flag value at %.")
    command = [
        chrome,
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={debug_port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--use-fake-device-for-media-stream",
        "--use-fake-ui-for-media-stream",
        # %noloop plays the file once. Each script ends in silence, so the microphone is silent afterwards.
        f"--use-file-for-fake-audio-capture={wav_path}%noloop",
        # The audio sandbox stops Chrome from reading the WAV file. This flag turns off the audio sandbox only.
        "--disable-features=AudioServiceSandbox",
        # A hidden page runs a 20 millisecond timer about once per second. These flags keep the timer at full speed.
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        # The page starts an AudioContext and plays the reply audio. This flag allows both without a user gesture.
        "--autoplay-policy=no-user-gesture-required",
    ]
    if headless:
        command.append("--headless")
    command.append(url)
    return command


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class DevTools:
    """A minimal Chrome DevTools Protocol client for one WebSocket."""

    def __init__(self, socket_connection):
        self.socket = socket_connection
        self.next_id = 0

    async def send(self, method: str, params: dict | None = None, timeout: float = 10) -> dict:
        self.next_id += 1
        message_id = self.next_id
        await self.socket.send_str(json.dumps({"id": message_id, "method": method, "params": params or {}}))

        async def wait_for_reply():
            while True:
                reply = await self.socket.receive_json()
                if reply.get("id") == message_id:
                    if "error" in reply:
                        raise RuntimeError(f"{method} failed: {reply['error']}")
                    return reply.get("result", {})

        return await asyncio.wait_for(wait_for_reply(), timeout)

    async def evaluate(self, expression: str, timeout: float = 10):
        result = await self.send(
            "Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True}, timeout
        )
        if "exceptionDetails" in result:
            raise RuntimeError(f"The page script failed: {result['exceptionDetails'].get('text')}")
        return result["result"].get("value")


async def wait_for_json(http, url: str, seconds: float):
    deadline = time.monotonic() + seconds
    while True:
        try:
            async with http.get(url) as response:
                if response.status == 200:
                    return await response.json(content_type=None)
        except Exception:
            pass
        if time.monotonic() > deadline:
            raise TimeoutError(f"No answer from {url} within {seconds} seconds.")
        await asyncio.sleep(0.25)


async def check_page(http, url: str) -> None:
    """Fails unless the receptionist page answers at the URL with the Start call button."""
    import aiohttp

    try:
        async with http.get(url, timeout=aiohttp.ClientTimeout(total=5)) as response:
            body = await response.text()
            if response.status != 200 or 'id="start"' not in body:
                raise RuntimeError(f"{url} answered, but the answer is not the receptionist page.")
    except aiohttp.ClientError as error:
        raise RuntimeError(f"The page at {url} did not answer ({error}). Start the server first: "
                           "uv run python -m receptionist.server") from error


# The ffmpeg filter for the volume of a recording: short frames (f, g), one target volume for every frame (r) and at most 30 times louder (m).
RECORDING_FILTER = "dynaudnorm=f=200:g=5:r=0.1:m=30:p=0.7"


def save_recording(webm: bytes, output: Path) -> None:
    """Write the recording. ffmpeg converts the recording to the format of the file name, except for a .webm file.

    The caller audio file is about 10 decibels louder than GPT-Live. RECORDING_FILTER reduced the difference to about 1 decibel in the demo call.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.suffix == ".webm":
        output.write_bytes(webm)
        return
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "call.webm"
        source.write_bytes(webm)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(source), "-af", RECORDING_FILTER, str(output)], check=True)


async def run_call(wav_path: Path, url: str, tail: float, chrome: str, headless: bool, record: Path | None = None) -> int:
    """Runs one call. Returns 0 when the call started and ended, otherwise 1."""
    import aiohttp

    total_seconds = audio_seconds(wav_path) + tail
    started_at = time.monotonic()

    def say_line(text: str) -> None:
        print(f"[{time.monotonic() - started_at:6.1f} s] {text}", flush=True)

    profile_dir = Path(tempfile.mkdtemp(prefix=PROFILE_PREFIX))
    debug_port = free_port()
    process = None
    devtools = None
    browser_socket_url = None
    call_started = False
    call_finished = False
    result = 1
    async with aiohttp.ClientSession() as http:
        try:
            await check_page(http, url)
            command = build_chrome_command(chrome, wav_path, debug_port, profile_dir, url, headless)
            say_line("Starting Chrome: " + " ".join(command[1:]))
            # A new session keeps Control-C away from Chrome, so the runner can click End call first.
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       start_new_session=True)
            base = f"http://127.0.0.1:{debug_port}"
            version = await wait_for_json(http, f"{base}/json/version", CHROME_START_SECONDS)
            browser_socket_url = version.get("webSocketDebuggerUrl")
            targets = await wait_for_json(http, f"{base}/json/list", CHROME_START_SECONDS)
            pages = [target for target in targets if target.get("type") == "page"]
            if not pages:
                raise RuntimeError("Chrome opened no page.")
            page_socket = await http.ws_connect(pages[0]["webSocketDebuggerUrl"], max_msg_size=0)
            devtools = DevTools(page_socket)

            if record is not None:
                # The recorder must run before the code of the page, so the page loads again.
                await devtools.send("Page.enable")
                await devtools.send("Page.addScriptToEvaluateOnNewDocument", {"source": RECORDER_JS})
                await devtools.send("Page.reload")
                deadline = time.monotonic() + PAGE_READY_SECONDS
                while not await devtools.evaluate("Boolean(window.callRecorder)"):
                    if time.monotonic() > deadline:
                        raise RuntimeError("The recorder did not start on the page.")
                    await asyncio.sleep(0.25)

            deadline = time.monotonic() + PAGE_READY_SECONDS
            state = await devtools.evaluate(PAGE_STATE_JS)
            while not (state and state["ready"] and state["buttons"] and state["startDisabled"] is False):
                if time.monotonic() > deadline:
                    raise RuntimeError(f"The page did not show an enabled Start call button. State: {state}")
                await asyncio.sleep(0.25)
                state = await devtools.evaluate(PAGE_STATE_JS)

            # A real mouse click through DevTools counts as a user gesture on the page.
            await devtools.send("Page.bringToFront")
            center = await devtools.evaluate(START_BUTTON_CENTER_JS)
            for event in ("mouseMoved", "mousePressed", "mouseReleased"):
                await devtools.send("Input.dispatchMouseEvent", {
                    "type": event, "x": center["x"], "y": center["y"], "button": "left", "clickCount": 1,
                })
            clicked_at = time.monotonic()
            say_line(f"Clicked Start call. The runner clicks End call after {total_seconds:.1f} seconds.")

            deadline = clicked_at + CALL_START_SECONDS
            while not call_started:
                state = await devtools.evaluate(PAGE_STATE_JS)
                call_started = state["startDisabled"] is True
                if not call_started and time.monotonic() > deadline:
                    raise RuntimeError(f"The page did not start the call. Page status: {state['status']}")
                await asyncio.sleep(0.25)

            last_status = None
            while time.monotonic() < clicked_at + total_seconds:
                state = await devtools.evaluate(PAGE_STATE_JS)
                if state["status"] != last_status:
                    last_status = state["status"]
                    say_line("Page status: " + last_status)
                if state["startDisabled"] is False:
                    call_finished = True
                    say_line("The call ended before the runner clicked End call.")
                    break
                await asyncio.sleep(1)

            if not call_finished:
                await end_call(devtools, say_line)
                call_finished = True

            if record is not None:
                recording = base64.b64decode(await devtools.evaluate("window.callRecorder.finish()", timeout=30))
                if not recording:
                    raise RuntimeError("The page recorded no audio.")
                save_recording(recording, record)
                say_line(f"Saved the recording: {record}")

            results = await devtools.evaluate(RESULTS_JS)
            print("\nTranscript shown on the page:\n" + (results["transcript"] or "(empty)"))
            print("\nTurn delays shown on the page:\n" + (results["delays"] or "(none)"))
            print(f"\nThe server call log has every event of the call. Elapsed time: "
                  f"{time.monotonic() - clicked_at:.1f} seconds.")
            result = 0
        except (Exception, asyncio.CancelledError) as error:
            say_line(f"Stopped: {type(error).__name__}: {error}")
        finally:
            if devtools is not None and call_started and not call_finished:
                try:
                    await end_call(devtools, say_line)
                except Exception as error:
                    say_line(f"Could not click End call ({error}). Closing Chrome closes the page, and "
                             "the server then closes the session.")
            if browser_socket_url:
                try:
                    async with http.ws_connect(browser_socket_url, max_msg_size=0) as browser_socket:
                        await DevTools(browser_socket).send("Browser.close", timeout=3)
                except Exception:
                    pass  # close_chrome stops the process below.
            if process is not None:
                close_chrome(process)
                say_line("Chrome is closed.")
            shutil.rmtree(profile_dir, ignore_errors=True)
    return result


async def end_call(devtools: DevTools, say_line) -> None:
    clicked = await devtools.evaluate(CLICK_END_JS)
    say_line("Clicked End call." if clicked else "The End call button was disabled.")
    deadline = time.monotonic() + END_WAIT_SECONDS
    while time.monotonic() < deadline:
        state = await devtools.evaluate(PAGE_STATE_JS)
        if state["startDisabled"] is False:
            say_line("Page status: " + state["status"])
            return
        await asyncio.sleep(0.25)
    say_line("The page did not confirm the end of the call within "
             f"{END_WAIT_SECONDS} seconds. Closing Chrome ends the page connection.")


def close_chrome(process: subprocess.Popen) -> None:
    try:
        process.wait(timeout=CHROME_CLOSE_SECONDS)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


# ---------------------------------------------------------------------------- commands


def command_build(names: list[str]) -> int:
    scripts = sorted(SCRIPTS_FOLDER.glob("*.txt"))
    if names:
        scripts = [script for script in scripts if any(script.stem.startswith(name) for name in names)]
    if not scripts:
        print("No script matches.")
        return 1
    for script in scripts:
        output = build_audio(script)
        print(f"{output.relative_to(FOLDER.parent)}: {audio_seconds(output):.1f} seconds")
    return 0


def command_cost(tail: float) -> int:
    files = sorted(AUDIO_FOLDER.glob("*.wav"))
    if not files:
        print("No WAV files. Run the build command first.")
        return 1
    total = 0.0
    print(f"{'Audio file':34} {'Audio s':>8} {'Session s':>10} {'Cost $':>8}")
    for wav_path in files:
        seconds = audio_seconds(wav_path) + tail
        total += seconds
        print(f"{wav_path.name:34} {audio_seconds(wav_path):8.1f} {seconds:10.1f} {estimate_cost(seconds):8.4f}")
    print(f"{'Full set':34} {'':8} {total:10.1f} {estimate_cost(total):8.4f}")
    print(f"Session time is the audio length plus a tail of {tail:.0f} seconds, at ${PRICE_PER_MINUTE} per minute.")
    print("The backend model is charged separately and is not included.")
    return 0


def command_call(name: str, yes: bool, url: str, tail: float, chrome: str, headless: bool, record: Path | None = None) -> int:
    try:
        wav_path = find_audio(name)
    except FileNotFoundError as error:
        print(error)
        return 1
    seconds = audio_seconds(wav_path) + tail
    print(f"Audio file: {wav_path}")
    print(f"Estimated session time: {seconds:.1f} seconds ({audio_seconds(wav_path):.1f} seconds of audio "
          f"plus a tail of {tail:.0f} seconds).")
    print(f"Estimated GPT-Live cost: ${estimate_cost(seconds):.4f} at ${PRICE_PER_MINUTE} per minute. "
          "The backend model is charged separately.")
    if not yes:
        print("This is a real call to the OpenAI API and costs money. Run the command again with --yes to start it.")
        return 2
    if record is not None and record.suffix != ".webm" and shutil.which("ffmpeg") is None:
        print("ffmpeg was not found. Install ffmpeg, or give --record a file name that ends with .webm.")
        return 1
    if not Path(chrome).is_file():
        print(f"Chrome was not found at {chrome}. Pass the path with --chrome.")
        return 1
    try:
        return asyncio.run(run_call(wav_path, url, tail, chrome, headless, record))
    except KeyboardInterrupt:
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build scripted caller audio and run one scripted call.")
    commands = parser.add_subparsers(dest="command", required=True)

    build = commands.add_parser("build", help="write the WAV files from the scripts (no API call)")
    build.add_argument("names", nargs="*", help="script names or name prefixes; all scripts when empty")

    cost = commands.add_parser("cost", help="print the estimated cost of each call (no API call)")
    cost.add_argument("--tail", type=float, default=DEFAULT_TAIL_SECONDS,
                      help=f"seconds after the audio before End call (default {DEFAULT_TAIL_SECONDS:.0f})")

    call = commands.add_parser("call", help="run one real call; requires --yes")
    call.add_argument("name", help="script name such as 01_book_appointment, or a WAV file path")
    call.add_argument("--yes", action="store_true", help="confirm that the real call may cost money")
    call.add_argument("--url", default=DEFAULT_URL, help=f"page URL (default {DEFAULT_URL})")
    call.add_argument("--tail", type=float, default=DEFAULT_TAIL_SECONDS,
                      help=f"seconds after the audio before End call (default {DEFAULT_TAIL_SECONDS:.0f})")
    call.add_argument("--chrome", default=DEFAULT_CHROME, help="path of the Chrome program")
    call.add_argument("--headless", action="store_true", help="run Chrome without a window")
    call.add_argument("--record", type=Path, metavar="FILE",
                      help="save the caller and the receptionist in one audio file, such as call.mp3")

    arguments = parser.parse_args(argv)
    if arguments.command == "build":
        return command_build(arguments.names)
    if arguments.command == "cost":
        return command_cost(arguments.tail)
    return command_call(arguments.name, arguments.yes, arguments.url, arguments.tail,
                        arguments.chrome, arguments.headless, arguments.record)


if __name__ == "__main__":
    sys.exit(main())
