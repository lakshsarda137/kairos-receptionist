// The receptionist test page.
//
// The page sends microphone audio to OpenAI and plays the reply audio over WebRTC.
// The server creates the GPT-Live session, so the API key never reaches the page.
// docs/api_notes.md, question 1, quotes the OpenAI documentation for each step.
//
// The page also measures the microphone level and the reply audio level. The page sends
// the levels and the start and end of each period of speech to the server. The message
// formats are in receptionist/events.py.
//
// The page has two modes. In the spoken mode, the page sends the microphone audio. In the typed mode,
// the microphone is off and the page sends another audio track. The track is silent between the messages, because GPT-Live
// expects audio input during the whole session. The page sends each typed message to the server. The server makes
// speech from the text, and the page plays the speech into the track. No loudspeaker plays the speech.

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
  const GREETING_QUIET_MS = 700;       // silence after the greeting that ends the greeting
  const GREETING_MAX_WAIT_MS = 8000;   // longest wait for a greeting after the start of the session
  const TYPING_SEND_INTERVAL_MS = 1000; // how often the page tells the server that the caller types
  const DRAFT_MAX_MS = 60000;          // an unsent text counts as typing this long after the last key
  const HEARD_TAIL_MS = 2000;          // GPT-Live writes the transcript of typed speech at most this long after the speech
  const MIC_SETTLE_MS = 200;           // the page ignores the microphone level this long after the microphone opens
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
    micName: $("mic-name"),
    mode: $("mode"),
    typedForm: $("typed-form"),
    typedText: $("typed-text"),
    typedSend: $("typed-send"),
    typedHint: $("typed-hint"),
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

    // mode is "speak" or "type".
    setMode(mode) {
      const typed = mode === "type";
      elements.mode.dataset.mode = mode;
      elements.mode.setAttribute("aria-checked", String(typed));
      elements.typedForm.hidden = !typed;
      elements.micName.textContent = typed ? "Microphone off" : "Your microphone";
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
    // A typed message is complete, so a typed message always gets an entry of its own.
    addTranscript(speaker, text, typed = false) {
      if (!text) return;
      elements.transcriptEmpty.hidden = true;
      const box = elements.transcript;
      if (!typed && /^[\s\p{P}]+$/u.test(text)) {
        const earlier = [...box.querySelectorAll(`.entry.${speaker} .words`)].pop();
        if (earlier) {
          earlier.textContent = earlier.textContent.trimEnd() + text.trimStart();
          return;
        }
      }
      const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
      let entry = box.lastElementChild;
      if (!typed && speaker === "caller" && entry && entry.classList.contains("receptionist") && isShortReply(entry)) {
        const before = entry.previousElementSibling;
        if (before && before.classList.contains("caller")) {
          before.querySelector(".words").textContent += text;
          if (nearBottom) box.scrollTop = box.scrollHeight;
          return;
        }
      }
      if (typed || !entry || !entry.classList.contains(speaker)) {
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
  let mode = "speak";  // "speak" or "type". The mode stays the same for the next call.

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
      updateTypedBox();
    });
    socket.addEventListener("message", (event) => {
      let message;
      try { message = JSON.parse(event.data); } catch { return; }
      if (!message) return;
      if (message.type === "turn.delay") ui.showDelay(message);
      if (message.type === "caller.speech" && call) {
        const thisCall = call;
        // Each message waits for the message before, so the speech keeps the order of the messages.
        thisCall.typedQueue = thisCall.typedQueue.then(() => playTypedSpeech(thisCall, message.wav)).catch((error) => {
          if (call === thisCall) ui.setStatus(`The page could not play the typed message (${error.name}).`, "error");
        });
      }
      if (message.type === "call.ending" && call) call.endReason = message.reason;
      if (message.type === "caller.speech_failed") {
        ui.setStatus("The server could not make speech from your message. The server window shows the reason.", "error");
      }
    });
    return socket;
  }

  function handleSessionEvent(event) {
    switch (event.type) {
      case "session.started":
        ui.setStatus(`Connected. The receptionist greets you first. Then ${mode === "type" ? "your typed messages go out" : "speak normally"}.`, "ok");
        if (call) {
          call.started = true;
          call.startedAt = clockMs();
        }
        updateTypedBox();
        break;
      case "session.input_transcript.delta":
        // The transcript already has the exact typed text. The panel "What the receptionist hears" shows what GPT-Live heard.
        if (!call || clockMs() > call.typedUntil) ui.addTranscript("caller", event.delta);
        ui.addHeard(event.delta, event.start_ms, event.end_ms);
        break;
      case "session.output_transcript.delta":
        ui.addTranscript("receptionist", event.delta);
        ui.noteReply();
        break;
      case "session.closed":
        if (call) call.closedReason = event.reason || "unknown";
        finishCall(
          call && call.endReason === "silence"
            ? "Call ended, because the receptionist got no answer. Press Start call to call again."
            : `Call ended. Reason from OpenAI: ${event.reason || "not given"}.`,
          "idle",
        );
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

  // ------------------------------------------------------------------ spoken mode and typed mode

  function openMicrophone() {
    return navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  }

  // Measures the level of a newly opened microphone with a new speech detector. The old noise floor is too low
  // after the typed mode, and the first samples of a microphone are silent.
  function listenToMicrophone(thisCall, microphone) {
    thisCall.microphone = microphone;
    thisCall.micSource = thisCall.audioContext.createMediaStreamSource(microphone);
    thisCall.micSource.connect(thisCall.micAnalyser);
    thisCall.caller = makeSpeechDetector("caller", CALLER_END_HOLD_MS);
    thisCall.micReadyAt = clockMs() + MIC_SETTLE_MS;
  }

  function closeMicrophone(thisCall) {
    if (!thisCall.microphone) return;
    thisCall.microphone.getTracks().forEach((track) => track.stop());
    thisCall.micSource.disconnect();
    thisCall.microphone = null;
  }

  // Returns the output for the typed mode. The audio track of the output is silent until the page plays speech into the output.
  function makeTypedOutput(audioContext) {
    const silence = audioContext.createConstantSource();
    silence.offset.value = 0;
    const output = audioContext.createMediaStreamDestination();
    silence.connect(output);
    silence.start();
    return output;
  }

  // Plays the speech of one typed message into the call, after the speech that already plays. The microphone analyser also gets
  // the speech, so the speech detector, the mute of a reply and the delays work in the same way as for the microphone.
  async function playTypedSpeech(thisCall, wav) {
    const bytes = Uint8Array.from(atob(wav), (character) => character.charCodeAt(0));
    const audio = await thisCall.audioContext.decodeAudioData(bytes.buffer);
    if (call !== thisCall || mode !== "type") return;
    const source = thisCall.audioContext.createBufferSource();
    source.buffer = audio;
    source.connect(thisCall.typedOutput);
    source.connect(thisCall.micAnalyser);
    const now = thisCall.audioContext.currentTime;
    const startAt = Math.max(now, thisCall.typedEndsAt);
    thisCall.typedEndsAt = startAt + audio.duration;
    thisCall.typedUntil = clockMs() + (thisCall.typedEndsAt - now) * 1000 + HEARD_TAIL_MS;
    thisCall.typedSources.add(source);
    source.addEventListener("ended", () => thisCall.typedSources.delete(source));
    source.start(startAt);
  }

  function stopTypedSpeech(thisCall) {
    thisCall.typedSources.forEach((source) => { source.stop(); source.disconnect(); });
    thisCall.typedSources.clear();
    thisCall.typedEndsAt = 0;
  }

  // A typed message can go out when the server can get the text and the greeting is over.
  function canSend() {
    return mode === "type" && call !== null && call.started && call.greeted && !call.ending &&
      call.socket !== null && call.socket.readyState === WebSocket.OPEN;
  }

  // The line under the text box says what happens now.
  function typedHint() {
    if (call === null) return ["Press Start call. You can already type your first message.", "idle"];
    if (call.ending) return ["The call is ending.", "idle"];
    if (call.waitingTexts.length > 0) {
      return [`Waiting for the end of the greeting. Then your message goes out: "${call.waitingTexts.join('", "')}"`, "wait"];
    }
    if (!call.started) return ["Connecting. You can already type and send your first message.", "wait"];
    if (!call.greeted) return ["The receptionist is greeting you. You can already type and send your first message.", "wait"];
    if (call.caller.speaking || call.audioContext.currentTime < call.typedEndsAt) return ["The receptionist is listening to your message.", "wait"];
    return ["Press Enter or Send.", "idle"];
  }

  // The text box always accepts text. sample() calls the function often, so the function changes the page only for a new text.
  function updateTypedBox() {
    elements.typedSend.disabled = call === null || call.ending;
    const [text, tone] = typedHint();
    if (elements.typedHint.textContent !== text) elements.typedHint.textContent = text;
    elements.typedHint.dataset.tone = tone;
  }

  // The greeting is over after GREETING_QUIET_MS of silence, or GREETING_MAX_WAIT_MS after the start without a greeting.
  function checkGreeting(now) {
    if (call.greeted || !call.started) return;
    if (call.receptionist.speaking) call.greetingEndedAt = Infinity;
    else if (call.greetingEndedAt === Infinity) call.greetingEndedAt = now;
    const over = call.greetingEndedAt === null ? now - call.startedAt >= GREETING_MAX_WAIT_MS : now - call.greetingEndedAt >= GREETING_QUIET_MS;
    if (over) call.greeted = true;
  }

  // Tells the server that the caller types, so the time is not a silence. A text that the caller has not sent yet also counts.
  function sendTyping(now) {
    const sinceKey = now - call.lastKeyAt;
    const typing = sinceKey < TYPING_SEND_INTERVAL_MS || (elements.typedText.value !== "" && sinceKey < DRAFT_MAX_MS);
    if (!typing || now - call.lastTypingSent < TYPING_SEND_INTERVAL_MS) return;
    call.lastTypingSent = now;
    sendToServer({ type: "caller.typing" });
  }

  function sendWaitingTexts() {
    while (canSend() && call.waitingTexts.length > 0) {
      const text = call.waitingTexts.shift();
      sendToServer({ type: "caller.text", time_ms: clockMs(), text });
      ui.addTranscript("caller", text, true);
    }
  }

  function setMode(nextMode) {
    mode = nextMode;
    ui.setMode(mode);
    updateTypedBox();
    if (mode === "type") elements.typedText.focus();
  }

  async function switchMode() {
    const thisCall = call;
    if (!thisCall) {
      setMode(mode === "speak" ? "type" : "speak");
      ui.setStatus(mode === "type" ? "Press Start call. The microphone stays off." : "Press Start call. The browser then asks to use the microphone.", "idle");
      return;
    }
    elements.mode.disabled = true;
    try {
      if (mode === "speak") await turnMicrophoneOff(thisCall);
      else await turnMicrophoneOn(thisCall);
    } catch (error) {
      if (call === thisCall) ui.setStatus(`The page did not change the mode (${error.name}). The call continues.`, "error");
    } finally {
      // A new call enables the button itself.
      if (call === thisCall || call === null) elements.mode.disabled = false;
    }
  }

  async function turnMicrophoneOff(thisCall) {
    if (thisCall.caller.speaking) {
      sendToServer({ type: "audio.speech", source: "caller", edge: "end", time_ms: clockMs() });
      ui.setCallerSpeaking(false);
    }
    closeMicrophone(thisCall);
    thisCall.caller = makeSpeechDetector("caller", CALLER_END_HOLD_MS);
    setMode("type");
    if (thisCall.started) ui.setStatus("The microphone is off. Type a message and press Enter or Send.", "ok");
    await thisCall.sender.replaceTrack(thisCall.typedOutput.stream.getAudioTracks()[0]);
  }

  async function turnMicrophoneOn(thisCall) {
    let microphone;
    try {
      microphone = await openMicrophone();
    } catch (error) {
      if (call === thisCall) ui.setStatus(`The browser did not allow the microphone (${error.name}). You can continue to type.`, "error");
      return;
    }
    if (call !== thisCall) {
      microphone.getTracks().forEach((track) => track.stop());
      return;
    }
    if (thisCall.caller.speaking) sendToServer({ type: "audio.speech", source: "caller", edge: "end", time_ms: clockMs() });
    stopTypedSpeech(thisCall);
    listenToMicrophone(thisCall, microphone);
    setMode("speak");
    if (thisCall.started) ui.setStatus("The microphone is on. Speak normally.", "ok");
    await thisCall.sender.replaceTrack(microphone.getAudioTracks()[0]);
  }

  // Enter and the button "Send" send the typed message. The server answers with the speech of the message.
  // A message before the end of the greeting waits, so the message does not interrupt the greeting.
  function sendTypedText(event) {
    event.preventDefault();
    const text = elements.typedText.value.trim();
    if (!text || call === null || call.ending) return;
    call.waitingTexts.push(text);
    elements.typedText.value = "";
    sendWaitingTexts();
    updateTypedBox();
    elements.typedText.focus();
  }

  function updateMute() {
    if (call.interrupted && !call.receptionist.speaking) call.interrupted = false;
    if (elements.replyAudio.muted !== call.interrupted) {
      elements.replyAudio.muted = call.interrupted;
      ui.setMuted(call.interrupted);
    }
  }

  // Measures both levels, detects speech, mutes an interrupted reply and sends measurements.
  function sample() {
    if (!call) return;
    const now = clockMs();
    // In the typed mode, the analyser gets the speech of the typed messages.
    const micReady = call.microphone === null || now >= call.micReadyAt;
    const micLevel = micReady ? readLevel(call.micAnalyser, call.micBuffer) : 0;
    const replyLevel = call.replyAnalyser ? readLevel(call.replyAnalyser, call.replyBuffer) : 0;

    const callerEdge = micReady ? call.caller.update(micLevel, now) : null;
    const replyEdge = call.receptionist.update(replyLevel, now);
    if (callerEdge) {
      sendToServer({ type: "audio.speech", source: "caller", ...callerEdge });
      ui.setCallerSpeaking(callerEdge.edge === "start");
    }
    if (replyEdge) sendToServer({ type: "audio.speech", source: "receptionist", ...replyEdge });

    // The caller speaks over the reply: mute the reply audio until the reply stops.
    // GPT-Live may keep speaking briefly after an interruption, and no API command stops the speech.
    if (callerEdge && callerEdge.edge === "start" && call.receptionist.speaking) {
      call.interrupted = true;
    }
    updateMute();

    checkGreeting(now);
    sendWaitingTexts();
    if (mode === "type") {
      updateTypedBox();
      sendTyping(now);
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
    elements.mode.disabled = true;

    let microphone = null;
    if (mode === "speak") {
      ui.setStatus("Asking for the microphone.", "busy");
      try {
        microphone = await openMicrophone();
      } catch (error) {
        ui.setButtons(false);
        elements.mode.disabled = false;
        ui.setStatus(`The browser did not allow the microphone (${error.name}). Allow the microphone for this page and press Start call again.`, "error");
        return;
      }
    }

    const audioContext = new AudioContext();
    await audioContext.resume();
    const micAnalyser = audioContext.createAnalyser();
    micAnalyser.fftSize = 1024;

    const peer = new RTCPeerConnection();
    call = {
      peer,
      microphone: null,
      micSource: null,
      micReadyAt: 0,
      typedOutput: makeTypedOutput(audioContext),
      typedSources: new Set(),
      typedQueue: Promise.resolve(),
      typedEndsAt: 0,       // the time of the audio clock at which the typed speech ends, in seconds
      typedUntil: 0,        // until this time, a caller transcript event is about typed speech
      sender: null,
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
      started: false,
      startedAt: 0,
      greeted: false,
      greetingEndedAt: null,  // null before the greeting, Infinity while the receptionist speaks
      lastKeyAt: -Infinity,
      lastTypingSent: -Infinity,
      endReason: null,
      waitingTexts: [],       // typed messages that wait for the end of the greeting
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
    if (microphone) listenToMicrophone(thisCall, microphone);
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
      const track = (microphone || thisCall.typedOutput.stream).getAudioTracks()[0];
      thisCall.sender = peer.addTrack(track, new MediaStream([track]));
      elements.mode.disabled = false;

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
    updateTypedBox();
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
    closeMicrophone(thisCall);
    thisCall.audioContext.close();
    elements.replyAudio.srcObject = null;
    elements.replyAudio.muted = false;
    ui.setMuted(false);
    ui.setCallerSpeaking(false);
    ui.setLevels(0, 0);
    ui.setButtons(false);
    updateTypedBox();
    ui.setStatus(text, tone);
  }

  elements.start.addEventListener("click", startCall);
  elements.end.addEventListener("click", endCall);
  elements.mode.addEventListener("click", switchMode);
  elements.typedForm.addEventListener("submit", sendTypedText);
  elements.typedText.addEventListener("input", () => { if (call) call.lastKeyAt = clockMs(); });

  // Closing the tab ends the session, so OpenAI stops charging for the session.
  // The server also closes the session when the page socket closes.
  window.addEventListener("pagehide", () => {
    if (call && call.channel && call.channel.readyState === "open") {
      call.channel.send(JSON.stringify({ type: "session.close" }));
    }
  });

  ui.setLevels(0, 0);
  ui.setMode(mode);
})();
