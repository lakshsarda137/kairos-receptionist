// A small replacement for the browser, so Node can run web/app.js without a browser, a microphone or OpenAI.
//
// openPage() runs web/app.js with fake page elements, a fake microphone, a fake audio connection and a
// fake page socket. The test controls the clock and the two audio levels.

import { readFileSync } from "node:fs";
import vm from "node:vm";

const APP_FILE = new URL("../../web/app.js", import.meta.url);
const INDEX_FILE = new URL("../../web/index.html", import.meta.url);

class Emitter {
  constructor() { this.handlers = {}; }
  addEventListener(type, handler) { (this.handlers[type] ??= []).push(handler); }
  removeEventListener(type, handler) { this.handlers[type] = (this.handlers[type] ?? []).filter((item) => item !== handler); }
  emit(type, event = {}) { for (const handler of [...(this.handlers[type] ?? [])]) handler(event); }
}

class Element extends Emitter {
  constructor(id = "") {
    super();
    Object.assign(this, { id, children: [], parent: null, dataset: {}, style: {}, attributes: {}, className: "", value: "", hidden: false, disabled: false, focused: false, text: "" });
    this.classList = {
      contains: (name) => this.className.split(/\s+/).includes(name),
      remove: (name) => { this.className = this.className.split(/\s+/).filter((item) => item !== name).join(" "); },
    };
  }
  get textContent() { return this.text + this.children.map((child) => (typeof child === "string" ? child : child.textContent)).join(""); }
  set textContent(value) { this.children = []; this.text = value; }
  get elementChildren() { return this.children.filter((child) => child instanceof Element); }
  get lastElementChild() { return this.elementChildren.at(-1) ?? null; }
  get firstElementChild() { return this.elementChildren[0] ?? null; }
  get childElementCount() { return this.elementChildren.length; }
  get previousElementSibling() { const all = this.parent.elementChildren; return all[all.indexOf(this) - 1] ?? null; }
  append(...items) { for (const item of items) { if (item instanceof Element) item.parent = this; this.children.push(item); } }
  remove() { this.parent.children = this.parent.children.filter((child) => child !== this); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  focus() { this.focused = true; }
  click() { if (!this.disabled) this.emit("click"); }
  // Supports class selectors with a space between an element and the elements inside it, such as ".entry.caller .words".
  querySelectorAll(selector) {
    const inside = (element) => element.elementChildren.flatMap((child) => [child, ...inside(child)]);
    return selector.split(" ").reduce((found, part) => {
      const names = part.split(".").filter(Boolean);
      return found.flatMap(inside).filter((element) => names.every((name) => element.classList.contains(name)));
    }, [this]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
}

class Track {
  constructor(name) { Object.assign(this, { name, kind: "audio", enabled: true, stopped: false }); }
  stop() { this.stopped = true; }
}

class Stream {
  constructor(tracks = []) { this.tracks = tracks; }
  getTracks() { return this.tracks; }
  getAudioTracks() { return this.tracks; }
}

// Waits until every finished promise has run its next step.
export const settle = async () => { for (let i = 0; i < 20; i += 1) await new Promise((resolve) => setImmediate(resolve)); };

export function openPage() {
  const elements = new Map();
  for (const [, id] of readFileSync(INDEX_FILE, "utf8").matchAll(/\bid="([^"]+)"/g)) elements.set(id, new Element(id));
  const page = {
    elements: Object.fromEntries(elements), now: 1000, micLevel: 0, replyLevel: 0, typedLevel: 0.3, speeches: [], microphones: [], microphoneError: null,
    // A test sets microphoneGate to a promise to keep the permission question of the browser open.
    microphoneGate: null, peers: [], sockets: [], samplers: new Set(),
  };

  class AudioContext {
    constructor() { page.audioContext = this; }
    async resume() {}
    close() {}
    createAnalyser() {
      const analyser = { fftSize: 1024, role: null, getFloatTimeDomainData: (buffer) => buffer.fill(page[analyser.role] ?? 0) };
      return analyser;
    }
    createMediaStreamSource(stream) {
      let analyser;
      return {
        connect: (node) => { analyser = node; node.role = stream.tracks[0].name === "reply" ? "replyLevel" : "micLevel"; },
        disconnect: () => { analyser.role = null; },
      };
    }
    createMediaStreamDestination() { return { stream: new Stream([new Track("silence")]) }; }
    get currentTime() { return page.now / 1000; }
    async decodeAudioData(buffer) { return { duration: buffer.byteLength }; }
    // The speech of a typed message. page.typedLevel is the level of the speech.
    createBufferSource() {
      const source = new Emitter();
      const ended = () => { source.nodes.forEach((node) => { if (node.role === "typedLevel") node.role = null; }); source.emit("ended"); };
      return Object.assign(source, {
        nodes: [], connect: (node) => source.nodes.push(node), disconnect() {}, stop: ended,
        start: (at) => { page.speeches.push({ at, duration: source.buffer.duration, ended }); source.nodes.forEach((node) => { if ("role" in node) node.role = "typedLevel"; }); },
      });
    }
    createConstantSource() { return { offset: { value: 1 }, connect() {}, start() {} }; }
  }

  class Channel extends Emitter {
    constructor() { super(); this.readyState = "open"; this.sent = []; }
    send(text) { this.sent.push(JSON.parse(text)); }
  }

  class RTCPeerConnection extends Emitter {
    constructor() { super(); this.iceGatheringState = "complete"; this.senders = []; page.peers.push(this); }
    addTrack(track) {
      const sender = { track, replaceTrack: async (next) => { sender.track = next; } };
      this.senders.push(sender);
      return sender;
    }
    createDataChannel() { this.channel = new Channel(); return this.channel; }
    async createOffer() { return { sdp: "offer" }; }
    async setLocalDescription(description) { this.localDescription = description; }
    async setRemoteDescription() { this.emit("track", { streams: [new Stream([new Track("reply")])] }); }
    close() {}
  }

  class WebSocket extends Emitter {
    static OPEN = 1;
    constructor() { super(); this.readyState = 0; this.sent = []; page.sockets.push(this); }
    send(text) { this.sent.push(JSON.parse(text)); }
    close() { this.readyState = 3; }
  }

  const window = new Emitter();
  vm.runInNewContext(readFileSync(APP_FILE, "utf8"), {
    window, AudioContext, RTCPeerConnection, WebSocket, console, setTimeout, clearTimeout, Float32Array,
    document: {
      getElementById: (id) => { if (!elements.has(id)) throw new Error(`index.html has no element with the id ${id}`); return elements.get(id); },
      createElement: () => new Element(),
    },
    location: { protocol: "http:", host: "127.0.0.1:8000" },
    performance: { timeOrigin: 0, now: () => page.now },
    navigator: { mediaDevices: { getUserMedia: async () => {
      if (page.microphoneGate) await page.microphoneGate;
      if (page.microphoneError) throw page.microphoneError;
      const stream = new Stream([new Track("microphone")]);
      page.microphones.push(stream);
      return stream;
    } } },
    MediaStream: Stream, atob, Uint8Array,
    fetch: async () => ({ ok: true, status: 201, json: async () => ({ session_id: "live_test", sdp: "answer" }) }),
    setInterval: (handler) => { page.samplers.add(handler); return handler; },
    clearInterval: (handler) => page.samplers.delete(handler),
    requestAnimationFrame: () => 0,
    cancelAnimationFrame: () => {},
  });

  const last = (list) => list.at(-1);
  return Object.defineProperties(page, Object.getOwnPropertyDescriptors({
    get sender() { return last(page.peers).senders[0]; },
    get socket() { return last(page.sockets); },
    // The messages to the server, without the audio.level messages.
    sent: () => last(page.sockets).sent.filter((message) => message.type !== "audio.level"),
    event: (event) => last(page.peers).channel.emit("message", { data: JSON.stringify(event) }),
    // Advances the clock. The page measures the two levels every 20 milliseconds.
    pass(milliseconds) {
      for (let passed = 0; passed < milliseconds; passed += 20) { page.now += 20; for (const sample of [...page.samplers]) sample(); }
    },
    async press(id) { page.elements[id].click(); await settle(); },
    async startCall() {
      await page.press("start");
      page.socket.readyState = 1;
      page.socket.emit("open");
      page.event({ type: "session.started" });
      // No greeting comes, so the page accepts messages after the longest wait for a greeting.
      page.pass(8400);
    },
    // The server sends the speech of a typed message. In the fake browser, one byte is one second of speech.
    async speech(seconds) {
      page.socket.emit("message", { data: JSON.stringify({ type: "caller.speech", wav: btoa("x".repeat(seconds)) }) });
      await settle();
    },
    // Enter in a text box of a form makes the browser send the "submit" event of the form.
    typeAndPressEnter(text) {
      page.elements["typed-text"].value = text;
      let prevented = false;
      page.elements["typed-form"].emit("submit", { preventDefault: () => { prevented = true; } });
      return prevented;
    },
    transcript: () => page.elements.transcript.querySelectorAll(".entry").map((entry) => [
      entry.classList.contains("caller") ? "caller" : "receptionist", entry.querySelector(".words").textContent.trim(),
    ]),
  }));
}
