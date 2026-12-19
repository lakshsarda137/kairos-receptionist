// Tests of the typed mode of the call page (web/app.js). tests/test_page.py runs this file with pytest.

import assert from "node:assert/strict";
import { test } from "node:test";

import { openPage, settle } from "./fake_browser.mjs";

const LOUD = 0.3;
const QUIET_ROOM = 0.003;

async function typedCall() {
  const page = openPage();
  await page.press("mode");
  await page.startCall();
  return page;
}

test("the page starts in the spoken mode, without a text box", async () => {
  const page = openPage();
  assert.equal(page.elements.mode.dataset.mode, "speak");
  assert.equal(page.elements["typed-form"].hidden, true);
  await page.startCall();
  assert.equal(page.sender.track.name, "microphone");
  assert.equal(page.elements["typed-form"].hidden, true);
});

test("a call that starts in the typed mode never opens the microphone", async () => {
  const page = await typedCall();
  assert.equal(page.microphones.length, 0);
  assert.equal(page.sender.track.name, "silence");
  assert.equal(page.elements["typed-form"].hidden, false);
  assert.equal(page.elements["typed-text"].disabled, false);
});

test("the switch to the typed mode during a call turns the microphone off", async () => {
  const page = openPage();
  await page.startCall();
  await page.press("mode");
  assert.equal(page.elements.mode.dataset.mode, "type");
  assert.equal(page.microphones[0].tracks[0].stopped, true);
  assert.equal(page.sender.track.name, "silence");
  assert.equal(page.peers.length, 1);
  assert.equal(page.elements["typed-text"].disabled, false);
});

test("the switch back to the spoken mode opens the microphone again in the same call", async () => {
  const page = await typedCall();
  await page.press("mode");
  assert.equal(page.elements.mode.dataset.mode, "speak");
  assert.equal(page.microphones.length, 1);
  assert.equal(page.sender.track, page.microphones[0].tracks[0]);
  assert.equal(page.peers.length, 1);
  assert.equal(page.elements["typed-form"].hidden, true);
});

test("after the switch back, a quiet room is not speech and loud speech is speech", async () => {
  const page = await typedCall();
  page.pass(2000);
  page.micLevel = 0;
  await page.press("mode");
  page.pass(100);
  page.micLevel = QUIET_ROOM;
  page.pass(1000);
  assert.deepEqual(page.sent(), []);
  page.micLevel = LOUD;
  page.pass(200);
  assert.deepEqual(page.sent().map((message) => message.edge), ["start"]);
});

test("a refused microphone keeps the typed mode and the call", async () => {
  const page = await typedCall();
  page.microphoneError = Object.assign(new Error("denied"), { name: "NotAllowedError" });
  await page.press("mode");
  assert.equal(page.elements.mode.dataset.mode, "type");
  assert.equal(page.elements.mode.disabled, false);
  assert.match(page.elements.status.textContent, /NotAllowedError/);
  page.typeAndPressEnter("Hello");
  assert.equal(page.sent().length, 1);
});

test("a call that ends while the browser asks for the microphone leaves no open microphone", async () => {
  const page = await typedCall();
  let allow;
  page.microphoneGate = new Promise((resolve) => { allow = resolve; });
  await page.press("mode");
  page.event({ type: "session.closed", reason: "close_requested" });
  allow();
  await settle();
  assert.equal(page.microphones[0].tracks[0].stopped, true);
  assert.equal(page.elements.mode.disabled, false);
});

test("enter sends the text to the server and empties the box", async () => {
  const page = await typedCall();
  assert.equal(page.typeAndPressEnter("  I need a cleaning "), true);
  assert.deepEqual(page.sent(), [{ type: "caller.text", time_ms: page.now, text: "I need a cleaning" }]);
  assert.equal(page.elements["typed-text"].value, "");
  assert.deepEqual(page.transcript(), [["caller", "I need a cleaning"]]);
});

test("enter with an empty box sends nothing", async () => {
  const page = await typedCall();
  page.typeAndPressEnter("   ");
  assert.deepEqual(page.sent(), []);
  assert.deepEqual(page.transcript(), []);
});

test("before the session starts and after the call, the box is off and the text stays in the box", async () => {
  const page = openPage();
  await page.press("mode");
  assert.equal(page.elements["typed-text"].disabled, true);
  await page.press("start");
  assert.equal(page.elements["typed-text"].disabled, true);
  page.typeAndPressEnter("Hello");
  assert.equal(page.elements["typed-text"].value, "Hello");
  assert.deepEqual(page.transcript(), []);
  page.socket.readyState = 1;
  page.socket.emit("open");
  page.event({ type: "session.started" });
  assert.equal(page.elements["typed-text"].disabled, false);
  page.event({ type: "session.closed", reason: "close_requested" });
  assert.equal(page.elements["typed-text"].disabled, true);
});

test("each typed message is one transcript entry, also after a short reply", async () => {
  const page = await typedCall();
  page.typeAndPressEnter("Tuesday");
  page.event({ type: "session.output_transcript.delta", delta: " Sure." });
  page.typeAndPressEnter("yes");
  page.typeAndPressEnter("?");
  assert.deepEqual(page.transcript(), [["caller", "Tuesday"], ["receptionist", "Sure."], ["caller", "yes"], ["caller", "?"]]);
});

test("the speech of a typed message is a turn of the caller, and the turn ends at the end of the speech", async () => {
  const page = await typedCall();
  await page.speech(2);
  page.pass(2000);
  page.speeches[0].ended();
  const end = page.now;
  page.pass(1000);
  assert.deepEqual(page.sent().map((message) => [message.source, message.edge]), [["caller", "start"], ["caller", "end"]]);
  assert.equal(page.sent()[1].time_ms, end);
  page.event({ type: "session.input_transcript.delta", delta: " misheard" });
  assert.deepEqual(page.transcript(), []);
});

test("speech over a reply still mutes the reply for as long as the reply lasts", async () => {
  const page = openPage();
  await page.startCall();
  page.replyLevel = LOUD;
  page.pass(400);
  page.micLevel = LOUD;
  page.pass(6000);
  assert.equal(page.elements["reply-audio"].muted, true);
});

test("the switch to the typed mode in the middle of speech ends the period of speech", async () => {
  const page = openPage();
  await page.startCall();
  page.micLevel = LOUD;
  page.pass(400);
  await page.press("mode");
  page.pass(1000);
  assert.deepEqual(page.sent().map((message) => message.edge), ["start", "end"]);
});

test("the microphone level is ignored in the typed mode", async () => {
  const page = openPage();
  await page.startCall();
  await page.press("mode");
  page.micLevel = LOUD;
  page.pass(1000);
  assert.deepEqual(page.sent(), []);
});

test("the next call keeps the chosen mode", async () => {
  const page = await typedCall();
  page.event({ type: "session.closed", reason: "close_requested" });
  await page.startCall();
  assert.equal(page.elements.mode.dataset.mode, "type");
  assert.equal(page.microphones.length, 0);
});
