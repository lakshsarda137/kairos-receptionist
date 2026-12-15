// The receptionist test page.
//
// The page sends microphone audio to OpenAI and plays the reply audio over WebRTC.
// The server creates the GPT-Live session, so the API key never reaches the page.
// docs/api_notes.md, question 1, quotes the OpenAI documentation for each step.
//
// The page also measures the microphone level and the reply audio level. The page sends
// the levels and the start and end of each period of speech to the server. The message
// formats are in receptionist/events.py.

"use strict";

(() => {
  // ------------------------------------------------------------------ settings

  const SAMPLE_INTERVAL_MS = 20;       // how often the page measures the two audio levels
  const LEVEL_SEND_INTERVAL_MS = 100;  // how often the page sends audio.level to the server
  const SPEECH_START_MARGIN = 0.16;    // level above the noise floor that starts a period of speech
  const SPEECH_END_MARGIN = 0.10;      // level above the noise floor that keeps a period of speech going
  const SPEECH_START_MS = 80;          // the level must stay above the start margin this long
  const CALLER_END_HOLD_MS = 600;      // silence that ends a period of caller speech
  const REPLY_END_HOLD_MS = 300;       // silence that ends a period of receptionist speech
  const ICE_WAIT_MS = 2000;            // longest wait for the browser to collect network addresses
  const CLOSE_WAIT_MS = 3000;          // longest wait for session.closed after the page sends session.close
  const ORB_REST_SCALE = 0.72;         // orb size at silence, as a fraction of the orb box
  const RING_REST_SCALE = 0.76;        // reply ring size at silence, as a fraction of the orb box
  const DISPLAY_DEADBAND = 0.06;       // level changes this small above the noise floor do not move the orb
  const DISPLAY_CURVE = 1.3;           // above 1, quiet changes move the orb less than loud changes
  const GROW_MS = 120;                 // time for the orb to cover about 63 percent of a step up in level
  const SHRINK_MS = 400;               // time for the orb to cover about 63 percent of a step down in level

  // ------------------------------------------------------------------ page elements

  const $ = (id) => document.getElementById(id);
  const elements = {
    status: $("status"),
    start: $("start"),
    end: $("end"),
    orb: $("orb"),
    ring: $("ring"),
    micBar: $("mic-bar"),
    replyBar: $("reply-bar"),
    mutedNote: $("muted-note"),
    transcript: $("transcript"),
    transcriptEmpty: $("transcript-empty"),
    delays: $("delays"),
    delaysBox: $("delays-box"),
    delaysEmpty: $("delays-empty"),
    replyAudio: $("reply-audio"),
    speaking: $("speaking"),
    hearingEmpty: $("hearing-empty"),
    phrase: $("phrase"),
    fragments: $("fragments"),
    fragmentsNote: $("fragments-note"),
  };

  const MAX_FRAGMENTS_SHOWN = 40;   // the panel keeps the newest fragments only
  const SHORT_REPLY_MAX_WORDS = 2;  // a receptionist entry with this many words or fewer, such as "Mm-hm.", is a short reply
  const NEW_PHRASE_GAP_MS = 1500;   // a pause this long between two fragments starts a new phrase

  // Returns true when the transcript entry has at most SHORT_REPLY_MAX_WORDS words.
  function isShortReply(entry) {
    const words = entry.querySelector(".words").textContent.trim().split(/\s+/).filter(Boolean);
    return words.length > 0 && words.length <= SHORT_REPLY_MAX_WORDS;
  }

  // The state of the "What the receptionist hears" panel.
  const hearing = { lastEndMs: null, replySinceLastFragment: false };

  // ------------------------------------------------------------------ display

  const ui = {
    setStatus(text, tone) {
      elements.status.textContent = text;
      elements.status.dataset.tone = tone || "idle";
    },

    setButtons(inCall) {
      elements.start.disabled = inCall;
      elements.end.disabled = !inCall;
    },

    // micLevel and replyLevel are from 0 to 1, measured above the noise floor.
    setLevels(micLevel, replyLevel) {
      // The orb grows from 72 percent to 100 percent of the orb box, so the loudest speech
      // makes the orb at most 39 percent wider than at silence.
      const orbScale = ORB_REST_SCALE + (1 - ORB_REST_SCALE) * micLevel;
      elements.orb.style.transform = `scale(${orbScale.toFixed(3)})`;
      const ringScale = RING_REST_SCALE + (1 - RING_REST_SCALE) * replyLevel;
      elements.ring.style.transform = `scale(${ringScale.toFixed(3)})`;
      elements.ring.style.opacity = Math.min(0.7, replyLevel * 1.2).toFixed(3);
      elements.micBar.style.transform = `scaleX(${micLevel.toFixed(3)})`;
      elements.replyBar.style.transform = `scaleX(${replyLevel.toFixed(3)})`;
    },

    setMuted(muted) {
      elements.mutedNote.hidden = !muted;
    },

    // Adds the text of one transcript event. Text from the same speaker joins the last entry.
    // GPT-Live can send the closing punctuation of a sentence, such as "?", after the other speaker
    // has started. Text with only punctuation and spaces joins the latest entry of the same speaker.
    // GPT-Live can say a short reply, such as "Mm-hm." or "Sure,", during a pause in the caller's sentence.
    // Caller text after a short reply joins the caller entry before the short reply, so the caller's
    // sentence stays in one entry. The short reply stays below the caller entry, and the next
    // receptionist text joins the short reply.
    addTranscript(speaker, text) {
      if (!text) return;
      elements.transcriptEmpty.hidden = true;
      const box = elements.transcript;
      if (/^[\s\p{P}]+$/u.test(text)) {
        const earlier = [...box.querySelectorAll(`.entry.${speaker} .words`)].pop();
        if (earlier) {
          earlier.textContent = earlier.textContent.trimEnd() + text.trimStart();
          return;
        }
      }
      const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
      let entry = box.lastElementChild;
      if (speaker === "caller" && entry && entry.classList.contains("receptionist") && isShortReply(entry)) {
        const before = entry.previousElementSibling;
        if (before && before.classList.contains("caller")) {
          before.querySelector(".words").textContent += text;
          if (nearBottom) box.scrollTop = box.scrollHeight;
          return;
        }
      }
      if (!entry || !entry.classList.contains(speaker)) {
        entry = document.createElement("div");
        entry.className = `entry ${speaker}`;
        const name = document.createElement("span");
        name.className = "speaker";
        name.textContent = speaker === "caller" ? "You" : "Receptionist";
        const words = document.createElement("div");
        words.className = "words";
        entry.append(name, words);
        box.append(entry);
      }
      entry.querySelector(".words").textContent += text;
      if (nearBottom) box.scrollTop = box.scrollHeight;
    },

    // The page microphone detector reports whether the caller is speaking now.
    setCallerSpeaking(speaking) {
      elements.speaking.dataset.on = String(speaking);
      elements.speaking.textContent = speaking ? "You are speaking" : "Not speaking";
      elements.phrase.dataset.live = String(speaking);
    },

    // The receptionist spoke, so the next caller fragment starts a new phrase.
    noteReply() {
      hearing.replySinceLastFragment = true;
    },

    // Shows one caller transcript fragment: in the current phrase and as a box with its session time.
    addHeard(text, startMs, endMs) {
      if (!text) return;
      const newPhrase =
        hearing.lastEndMs === null ||
        hearing.replySinceLastFragment ||
        (typeof startMs === "number" && startMs - hearing.lastEndMs > NEW_PHRASE_GAP_MS);
      hearing.lastEndMs = typeof endMs === "number" ? endMs : hearing.lastEndMs;
      hearing.replySinceLastFragment = false;

      elements.hearingEmpty.hidden = true;
      elements.phrase.hidden = false;
      elements.fragments.hidden = false;
      elements.fragmentsNote.hidden = false;

      if (newPhrase) elements.phrase.textContent = "";
      elements.phrase.querySelectorAll(".latest").forEach((span) => span.classList.remove("latest"));
      // The space before a fragment stays outside the highlight.
      const leadingSpace = newPhrase ? "" : text.match(/^\s*/)[0];
      const span = document.createElement("span");
      span.className = "latest";
      span.textContent = text.trimStart();
      elements.phrase.append(leadingSpace, span);
      elements.phrase.scrollTop = elements.phrase.scrollHeight;

      elements.fragments.querySelectorAll(".new").forEach((box) => box.classList.remove("new"));
      const box = document.createElement("span");
      box.className = "fragment new";
      const words = document.createElement("span");
      words.textContent = text.trim() || "(space)";
      const time = document.createElement("small");
      time.textContent = typeof startMs === "number" ? `${(startMs / 1000).toFixed(1)} s` : "";
      box.append(words, time);
      elements.fragments.append(box);
      while (elements.fragments.childElementCount > MAX_FRAGMENTS_SHOWN) elements.fragments.firstElementChild.remove();
      elements.fragments.scrollTop = elements.fragments.scrollHeight;
    },

    clearTranscript() {
      hearing.lastEndMs = null;
      hearing.replySinceLastFragment = false;
      elements.phrase.textContent = "";
      elements.phrase.hidden = true;
      elements.fragments.textContent = "";
      elements.fragments.hidden = true;
      elements.fragmentsNote.hidden = true;
      elements.hearingEmpty.hidden = false;
      elements.transcript.querySelectorAll(".entry").forEach((entry) => entry.remove());
      elements.transcriptEmpty.hidden = false;
      elements.delays.textContent = "";
      elements.delaysBox.hidden = true;
      elements.delaysEmpty.hidden = false;
    },

    // Shows one turn.delay message from the server. A later message for the same turn replaces the row.
    showDelay(message) {
      const formatDelay = (value, emptyText) =>
        typeof value === "number" && Number.isFinite(value) ? `${Math.round(value)} ms` : emptyText;
      let row = elements.delays.querySelector(`tr[data-turn="${Number(message.turn)}"]`);
      if (!row) {
        row = document.createElement("tr");
        row.dataset.turn = String(Number(message.turn));
        row.append(document.createElement("td"), document.createElement("td"), document.createElement("td"), document.createElement("td"));
        elements.delays.append(row);
      }
      row.cells[0].textContent = String(message.turn);
      row.cells[1].textContent = formatDelay(message.reply_delay_ms, "Not measured");
      row.cells[2].textContent = formatDelay(message.tool_delay_ms, "No tool");
      row.cells[3].textContent = formatDelay(message.answer_ms, "Not measured");
      elements.delaysEmpty.hidden = true;
      elements.delaysBox.hidden = false;
    },
  };

  // The browser console can call these functions to check the display without a call.
  window.receptionistUi = ui;

  // ------------------------------------------------------------------ audio levels

  // Converts the samples of one analyser to a level from 0 to 1.
  // -70 decibels and below gives 0. -10 decibels and above gives 1.
  function readLevel(analyser, buffer) {
    analyser.getFloatTimeDomainData(buffer);
    let sum = 0;
    for (let i = 0; i < buffer.length; i += 1) sum += buffer[i] * buffer[i];
    const rms = Math.sqrt(sum / buffer.length);
    const decibels = 20 * Math.log10(rms || 1e-9);
    return Math.min(1, Math.max(0, (decibels + 70) / 60));
  }

  // Decides when one audio source starts and stops speaking.
  // The noise floor is the level of the source during silence. The floor follows the
  // quietest recent level, so a noisy room does not count as speech.
  function makeSpeechDetector(source, endHoldMs) {
    return {
      source,
      floor: null,
      speaking: false,
      aboveSince: null,
      lastAbove: 0,
      // Returns {edge, time_ms} when a period of speech starts or ends, otherwise null.
      update(level, now) {
        if (this.floor === null) this.floor = level;
        if (level < this.floor) this.floor += (level - this.floor) * 0.2;
        else if (!this.speaking) this.floor += (level - this.floor) * 0.002;

        if (!this.speaking) {
          if (level > this.floor + SPEECH_START_MARGIN) {
            if (this.aboveSince === null) this.aboveSince = now;
            if (now - this.aboveSince >= SPEECH_START_MS) {
              this.speaking = true;
              this.lastAbove = now;
              return { edge: "start", time_ms: this.aboveSince };
            }
          } else {
            this.aboveSince = null;
          }
          return null;
        }
        if (level > this.floor + SPEECH_END_MARGIN) {
          this.lastAbove = now;
        } else if (now - this.lastAbove >= endHoldMs) {
          this.speaking = false;
          this.aboveSince = null;
          return { edge: "end", time_ms: this.lastAbove };
        }
        return null;
      },
      // The level above the noise floor, from 0 to 1, for the display.
      displayLevel(level) {
        const floor = this.floor ?? 0;
        const above = Math.max(0, level - floor - DISPLAY_DEADBAND) / Math.max(0.2, 1 - floor - DISPLAY_DEADBAND);
        return Math.min(1, above) ** DISPLAY_CURVE;
      },
    };
  }

  // ------------------------------------------------------------------ one call

  let call = null;

  const clockMs = () => performance.timeOrigin + performance.now();

  function waitForIce(peer) {
    if (peer.iceGatheringState === "complete") return Promise.resolve();
    return new Promise((resolve) => {
      const done = () => {
        peer.removeEventListener("icegatheringstatechange", check);
        clearTimeout(timer);
        resolve();
      };
      const check = () => { if (peer.iceGatheringState === "complete") done(); };
      const timer = setTimeout(done, ICE_WAIT_MS);
      peer.addEventListener("icegatheringstatechange", check);
    });
  }

  function sendToServer(message) {
    if (call && call.socket && call.socket.readyState === WebSocket.OPEN) {
      call.socket.send(JSON.stringify(message));
    } else if (call && message.type === "audio.speech") {
      call.pendingMessages.push(message);
    }
  }

  function openServerSocket(sessionId) {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const socket = new WebSocket(`${scheme}://${location.host}/api/calls/${encodeURIComponent(sessionId)}/page`);
    socket.addEventListener("open", () => {
      if (!call) return;
      call.pendingMessages.splice(0).forEach((message) => socket.send(JSON.stringify(message)));
    });
    socket.addEventListener("message", (event) => {
      let message;
      try { message = JSON.parse(event.data); } catch { return; }
      if (message && message.type === "turn.delay") ui.showDelay(message);
    });
    return socket;
  }

  function handleSessionEvent(event) {
    switch (event.type) {
      case "session.started":
        ui.setStatus("Connected. The receptionist greets you first. Then speak normally.", "ok");
        break;
      case "session.input_transcript.delta":
        ui.addTranscript("caller", event.delta);
        ui.addHeard(event.delta, event.start_ms, event.end_ms);
        break;
      case "session.output_transcript.delta":
        ui.addTranscript("receptionist", event.delta);
        ui.noteReply();
        break;
      case "session.closed":
        if (call) call.closedReason = event.reason || "unknown";
        finishCall(`Call ended. Reason from OpenAI: ${event.reason || "not given"}.`, "idle");
        break;
      case "error": {
        const detail = (event.error && event.error.message) || event.message || "no message";
        ui.setStatus(`OpenAI sent an error: ${detail}`, "error");
        break;
      }
      default:
        break;
    }
  }

  // Measures both levels, detects speech, mutes an interrupted reply and sends measurements.
  function sample() {
    if (!call) return;
    const now = clockMs();
    const micLevel = readLevel(call.micAnalyser, call.micBuffer);
    const replyLevel = call.replyAnalyser ? readLevel(call.replyAnalyser, call.replyBuffer) : 0;

    const callerEdge = call.caller.update(micLevel, now);
    const replyEdge = call.receptionist.update(replyLevel, now);
    if (callerEdge) {
      sendToServer({ type: "audio.speech", source: "caller", ...callerEdge });
      ui.setCallerSpeaking(callerEdge.edge === "start");
    }
    if (replyEdge) sendToServer({ type: "audio.speech", source: "receptionist", ...replyEdge });

    // The caller speaks over the reply: mute the reply audio until the reply stops.
    // GPT-Live may keep speaking briefly after an interruption, and no API command stops the speech.
    if (callerEdge && callerEdge.edge === "start" && call.receptionist.speaking) call.interrupted = true;
    if (call.interrupted && !call.receptionist.speaking) call.interrupted = false;
    if (elements.replyAudio.muted !== call.interrupted) {
      elements.replyAudio.muted = call.interrupted;
      ui.setMuted(call.interrupted);
    }

    call.micDisplay = call.caller.displayLevel(micLevel);
    call.replyDisplay = call.receptionist.displayLevel(replyLevel);

    if (now - call.lastLevelSent >= LEVEL_SEND_INTERVAL_MS) {
      call.lastLevelSent = now;
      sendToServer({ type: "audio.level", time_ms: now, mic_level: micLevel, reply_level: replyLevel });
    }
  }

  // Draws the orb once per screen frame. The orb grows in about 120 milliseconds and shrinks
  // in about 400 milliseconds, whatever the frame rate of the screen.
  function draw(frameTime) {
    if (!call) return;
    const elapsed = Math.min(100, frameTime - (call.lastFrameTime ?? frameTime));
    call.lastFrameTime = frameTime;
    const smooth = (shown, target) =>
      shown + (target - shown) * (1 - Math.exp(-elapsed / (target > shown ? GROW_MS : SHRINK_MS)));
    call.micShown = smooth(call.micShown, call.micDisplay);
    call.replyShown = smooth(call.replyShown, call.replyDisplay);
    ui.setLevels(call.micShown, call.replyShown);
    call.frame = requestAnimationFrame(draw);
  }

  async function startCall() {
    if (call) return;
    ui.setButtons(true);
    ui.clearTranscript();
    ui.setStatus("Asking for the microphone.", "busy");

    let microphone;
    try {
      microphone = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    } catch (error) {
      ui.setButtons(false);
      ui.setStatus(`The browser did not allow the microphone (${error.name}). Allow the microphone for this page and press Start call again.`, "error");
      return;
    }

    const audioContext = new AudioContext();
    await audioContext.resume();
    const micAnalyser = audioContext.createAnalyser();
    micAnalyser.fftSize = 1024;
    audioContext.createMediaStreamSource(microphone).connect(micAnalyser);

    const peer = new RTCPeerConnection();
    call = {
      peer,
      microphone,
      audioContext,
      micAnalyser,
      micBuffer: new Float32Array(micAnalyser.fftSize),
      replyAnalyser: null,
      replyBuffer: null,
      channel: null,
      socket: null,
      pendingMessages: [],
      caller: makeSpeechDetector("caller", CALLER_END_HOLD_MS),
      receptionist: makeSpeechDetector("receptionist", REPLY_END_HOLD_MS),
      interrupted: false,
      lastLevelSent: 0,
      micDisplay: 0,
      replyDisplay: 0,
      micShown: 0,
      replyShown: 0,
      closed: null,
      closedReason: null,
      ending: false,
    };
    const thisCall = call;
    thisCall.sampler = setInterval(sample, SAMPLE_INTERVAL_MS);
    thisCall.frame = requestAnimationFrame(draw);

    try {
      peer.addEventListener("track", (event) => {
        const stream = event.streams[0] || new MediaStream([event.track]);
        elements.replyAudio.srcObject = stream;
        const replyAnalyser = audioContext.createAnalyser();
        replyAnalyser.fftSize = 1024;
        audioContext.createMediaStreamSource(stream).connect(replyAnalyser);
        thisCall.replyAnalyser = replyAnalyser;
        thisCall.replyBuffer = new Float32Array(replyAnalyser.fftSize);
      });
      peer.addEventListener("connectionstatechange", () => {
        if (peer.connectionState === "failed" && call === thisCall) {
          finishCall("The audio connection to OpenAI failed. Press Start call to try again.", "error");
        }
      });
      microphone.getAudioTracks().forEach((track) => peer.addTrack(track, microphone));

      // OpenAI sends session events on the data channel named "oai-events".
      // The OpenAI WebRTC guide: "Create the event channel before creating the SDP offer."
      const channel = peer.createDataChannel("oai-events");
      thisCall.channel = channel;
      thisCall.closed = new Promise((resolve) => {
        channel.addEventListener("message", (message) => {
          let event;
          try { event = JSON.parse(message.data); } catch { return; }
          if (event && event.type === "session.closed") resolve();
          if (call === thisCall) handleSessionEvent(event);
        });
        channel.addEventListener("close", resolve);
      });

      await peer.setLocalDescription(await peer.createOffer());
      await waitForIce(peer);
      if (call !== thisCall) return;
      ui.setStatus("Connecting to OpenAI.", "busy");

      const response = await fetch("/api/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sdp: peer.localDescription.sdp }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.error || `The server answered with HTTP status ${response.status}.`);
      if (call !== thisCall) return;

      await peer.setRemoteDescription({ type: "answer", sdp: body.sdp });
      thisCall.socket = openServerSocket(body.session_id);
      ui.setStatus("Connected to OpenAI. Waiting for the session to start.", "busy");
    } catch (error) {
      finishCall(`The call did not start. ${error.message}`, "error");
    }
  }

  // Asks OpenAI to close the session, then releases the microphone and the connection.
  async function endCall() {
    if (!call || call.ending) return;
    const thisCall = call;
    thisCall.ending = true;
    elements.end.disabled = true;
    ui.setStatus("Ending the call.", "busy");
    if (thisCall.channel && thisCall.channel.readyState === "open") {
      thisCall.channel.send(JSON.stringify({ type: "session.close" }));
      await Promise.race([thisCall.closed, new Promise((resolve) => setTimeout(resolve, CLOSE_WAIT_MS))]);
    }
    if (call === thisCall) finishCall("Call ended.", "idle");
  }

  function finishCall(text, tone) {
    const thisCall = call;
    if (!thisCall) return;
    call = null;
    clearInterval(thisCall.sampler);
    cancelAnimationFrame(thisCall.frame);
    const now = clockMs();
    for (const detector of [thisCall.caller, thisCall.receptionist]) {
      if (detector.speaking && thisCall.socket && thisCall.socket.readyState === WebSocket.OPEN) {
        thisCall.socket.send(JSON.stringify({ type: "audio.speech", source: detector.source, edge: "end", time_ms: now }));
      }
    }
    if (thisCall.socket) thisCall.socket.close();
    thisCall.peer.close();
    thisCall.microphone.getTracks().forEach((track) => track.stop());
    thisCall.audioContext.close();
    elements.replyAudio.srcObject = null;
    elements.replyAudio.muted = false;
    ui.setMuted(false);
    ui.setCallerSpeaking(false);
    ui.setLevels(0, 0);
    ui.setButtons(false);
    ui.setStatus(text, tone);
  }

  elements.start.addEventListener("click", startCall);
  elements.end.addEventListener("click", endCall);

  // Closing the tab ends the session, so OpenAI stops charging for the session.
  // The server also closes the session when the page socket closes.
  window.addEventListener("pagehide", () => {
    if (call && call.channel && call.channel.readyState === "open") {
      call.channel.send(JSON.stringify({ type: "session.close" }));
    }
  });

  ui.setLevels(0, 0);
})();
