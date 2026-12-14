# API notes: answers to the five open questions in the PRD

I read OpenAI's documentation on 13 December 2026. Each answer below quotes the documentation and links to the quoted page. "Not found" means that the pages I read do not state the fact.

OpenAI publishes each documentation page as text at the page URL plus `.md`. I read the text form of each page.

## Pages read

| Short name | Link |
|---|---|
| Getting started | https://developers.openai.com/api/docs/guides/live |
| WebRTC guide | https://developers.openai.com/api/docs/guides/voice-webrtc?api=live |
| Server-side controls | https://developers.openai.com/api/docs/guides/voice-server-controls?api=live |
| Delegation guide | https://developers.openai.com/api/docs/guides/live-delegation |
| Prompting guide | https://developers.openai.com/api/docs/guides/live-prompting |
| Sessions guide | https://developers.openai.com/api/docs/guides/live-conversations |
| Cost guide | https://developers.openai.com/api/docs/guides/voice-latency-cost?api=live |
| Voice agents guide | https://developers.openai.com/api/docs/guides/voice-agents |
| Model page | https://developers.openai.com/api/docs/models/gpt-live-1.1 |
| Pricing page | https://developers.openai.com/api/docs/pricing |
| Primary event reference | https://developers.openai.com/api/reference/resources/live/primary-websocket |
| Sideband event reference | https://developers.openai.com/api/reference/resources/live/sideband-websocket |

---

## Question 1. How the browser page connects to GPT-Live

**Answer.** The browser page connects with WebRTC. WebRTC is the browser standard for sending live audio between two computers. The browser page creates a connection offer and sends the offer to our Python server. The Python server sends the offer and the session settings to `POST /v1/live/sessions` with the API key. OpenAI returns a connection answer and a session ID. The browser page applies the answer. Audio then goes directly between the browser and OpenAI.

Quotes from the [WebRTC guide](https://developers.openai.com/api/docs/guides/voice-webrtc?api=live):

> We recommend WebRTC for GPT-Live audio connections in browser, mobile, and server applications. [...] Microphone input and generated speech travel on negotiated media tracks. A data channel carries JSON events for transcripts, session updates, and delegated work.

> Your browser creates a Session Description Protocol (SDP) offer. Your application server exchanges it for an answer with `POST /v1/live/sessions`, using the project API key. Keep the key and session configuration on your trusted server.

> 4. Have your server post JSON containing `session` and `transport: { type: "webrtc", sdp: ... }` to OpenAI.
> 5. Apply the returned SDP answer as the remote description. Wait for `session.started` on the data channel before sending application commands.

> The HTTP request starts the session. **Do not send `session.start` on the data channel.**

> A successful request returns HTTP 201 with JSON containing the session ID and SDP answer:
> `{ "session": { "id": "live_123" }, "transport": { "type": "webrtc", "sdp": "<SDP answer>" } }`

> Do not send `session.input_audio.append` or expect `session.output_audio.delta` on the data channel.

Quote from the [Getting started page](https://developers.openai.com/api/docs/guides/live):

> You need a microphone, a browser page served over HTTPS or localhost, and a trusted server with an OpenAI project API key. Keep the key on the server.

**The Python call.** The Python example in the WebRTC guide creates the session with this call:

```python
result = client.live.create(
    session=session, transport={"type": "webrtc", "sdp": offer.sdp}
)
```

The WebRTC guide adds: "Use an SDK version with Live support." The minimum version number of the Python package: not found.

**How the Python server receives session events.** In a WebRTC session, OpenAI sends events to the data channel in the browser. The Python server receives events only after the Python server opens a second connection to the same session. OpenAI names the second connection a "sideband WebSocket".

Quotes from the [Server-side controls page](https://developers.openai.com/api/docs/guides/voice-server-controls?api=live):

> Attach your application server to an existing GPT-Live WebRTC or SIP session when the server needs to receive conversation events, execute private tools, or update the conversation. This second connection is called a **sideband WebSocket**.

> Open a WebSocket from your server at the following URL, substituting the saved ID unchanged. Authenticate with `Authorization: Bearer $OPENAI_API_KEY` [...]
> `wss://api.openai.com/v1/live/sessions/{session_id}/attach`

> Each time you attach, the sideband first replays events from the preceding 3 seconds, then continues with new events. [...] Events older than 3 seconds are not replayed, so attach promptly

> The browser can still receive session events when a sideband is attached.

---

## Question 2. Whether GPT-Live stops speaking by itself when the caller interrupts

**Answer.** GPT-Live usually stops, but the documentation does not promise an immediate stop. A prompt instruction asks GPT-Live to stop. The documentation states that the instruction gives no exact control and that GPT-Live may continue briefly.

Quotes from the [Prompting guide, "Interruptions"](https://developers.openai.com/api/docs/guides/live-prompting#interruptions):

> GPT-Live is full duplex and can speak at the same time as the user. Instructions can encourage it to yield when interrupted, but they do not provide precise control over when it stops speaking. The model may keep speaking briefly after an interruption.

> Interruption policy: When the user interrupts, stop speaking right away, even in the middle of a sentence. Listen until they finish, then respond to what they said.

The recommended prompt template in the [Prompting guide](https://developers.openai.com/api/docs/guides/live-prompting#recommended-prompt-structure) contains this line, and the guide says to keep the heading:

> Interruption policy: Stop speaking when the user interrupts. Listen to what they say.

**A command that cancels the reply: not found.** The event references list no command that cancels speech. The event references also list no event that reports the start or the end of the caller's speech. The documentation names two ways to stop audio from our code.

Quote from the [Server-side controls page, "Control playback when needed"](https://developers.openai.com/api/docs/guides/voice-server-controls?api=live#control-playback-when-needed):

> If your application needs to block model audio, control playback at the client or media relay. Temporarily mute or drop the output, discard locally queued audio, and send the corrective instruction. [...] A sideband alone does not control playback, and corrective instructions cannot retract audio the caller has already heard.

Quote from the [Delegation guide](https://developers.openai.com/api/docs/guides/live-delegation#send-the-right-kind-of-update):

> An appended instruction can interrupt the model's current speech or behavior.

**An interruption does not stop backend work.** Quote from the [Prompting guide](https://developers.openai.com/api/docs/guides/live-prompting#interruptions):

> Stopping speech leaves backend work running. If the user changes the task, update the application's active work too.

---

## Question 3. The exact events of client delegation

**Answer.** Client delegation uses the session setting and the events below. The [Primary event reference](https://developers.openai.com/api/reference/resources/live/primary-websocket) gives the full format of each event.

### Session setting

Quote from the [Sessions guide](https://developers.openai.com/api/docs/guides/live-conversations#configuration-fields):

> Set `delegation.type` to `client` or `responses`. Omitted or `null` delegation selects client mode.

The setting in the session, with the optional delay for the automatic spoken acknowledgment:

```json
{ "delegation": { "type": "client", "acknowledgement_delay_ms": 800 } }
```

Quote from the [Primary event reference](https://developers.openai.com/api/reference/resources/live/primary-websocket) about `acknowledgement_delay_ms`:

> Milliseconds to wait before requesting an automatic spoken acknowledgement for a delegation. The model may still speak before this delay. Any commentary or thinking appended to the session cancels all pending acknowledgements, including those for other delegations. Defaults to 400 for Decisions sessions and 0 (request immediately) for other sessions. [...] `minimum: 0`, `maximum: 800`

### Events that GPT-Live sends

| Event | Content |
|---|---|
| `session.delegation.created` | `event_id`, `offset_ms`, and `delegation` with `id`, `type` and `target` |
| `session.input_transcript.delta` | Text of the caller's speech in `delta`, with `start_ms` and `end_ms` |
| `session.output_transcript.delta` | Text of the receptionist's speech in `delta`, with `start_ms` and `end_ms` |
| `session.commentary.appended`, `session.thinking.appended`, `session.instructions.appended` | Confirmation of an update that our server sent. `client_event_id` equals the `event_id` that our server sent. |

Quote from the [Delegation guide, "Receive a client delegation"](https://developers.openai.com/api/docs/guides/live-delegation?delegation-mode=client#receive-a-client-delegation):

```json
{
  "type": "session.delegation.created",
  "event_id": "event_delegation",
  "offset_ms": 1000,
  "delegation": {
    "id": "item_9tA2bF3h7K9m2P5q8R1s4",
    "type": "delegation",
    "target": "client"
  }
}
```

> Save `event.delegation.id` and include it unchanged in updates about this task.

**The delegation event contains no request text.** Quote from the [Delegation guide](https://developers.openai.com/api/docs/guides/live-delegation?delegation-mode=client#keep-the-conversation-context-in-your-application):

> The separate `session.delegation.created` event contains an `offset_ms` timestamp and delegation metadata, including `delegation.id` and `delegation.target`. It does **not** contain the user's utterance or task text. Use the transcript events and application state to work out what the user wants.

> For client delegation, **collect transcripts and keep the current task state yourself**.

### Events that our server sends

| Event | Use, quoted from the Delegation guide |
|---|---|
| `session.commentary.append` | "Information the model should speak aloud, paraphrasing the appended text" |
| `session.thinking.append` | "Information for internal reasoning, not spoken on append but usable for relevant user questions" |
| `session.instructions.append` | "Instructions for an ongoing live conversation, such as a disclosure or direction to stop speaking" |

Quote from the [Delegation guide, "Send the right kind of update"](https://developers.openai.com/api/docs/guides/live-delegation#send-the-right-kind-of-update):

> All three use a plain-string `content`, limited to 500 tokens per append. Include `delegation_id`: use the original client delegation ID for an update about that task, or `null` for general session context.

The result of a delegation, from the Delegation guide:

```json
{
  "type": "session.commentary.append",
  "event_id": "result_123",
  "delegation_id": "item_9tA2bF3h7K9m2P5q8R1s4",
  "content": "The order shipped today and should arrive tomorrow."
}
```

> You can send multiple updates with the same client delegation ID.

The Python form, from the same guide:

```python
await connection.session.commentary.append(
    event_id="result_123",
    delegation_id=delegation_id,
    content="The order shipped today and should arrive tomorrow.",
)
```

**An event that marks a delegation as finished: not found.**

**A spoken promise is not proof.** Quote from the [Prompting guide, "Delegation"](https://developers.openai.com/api/docs/guides/live-prompting#delegation):

> A spoken promise such as “I’m checking that” does not confirm that backend work has started.

---

## Question 4. Whether GPT-Live speaks Spanish

**Answer.** Yes. The documentation lists five Spanish voices and describes the model as multilingual. A complete list of supported languages: not found.

Quote from the [Model page](https://developers.openai.com/api/docs/models/gpt-live-1.1):

> Full-duplex voice model for multilingual conversations.

> Compared with GPT-Live-1, it transcribes speech more accurately and maintains a more consistent accent and voice across languages.

The voice table in the [Sessions guide, "Voice options"](https://developers.openai.com/api/docs/guides/live-conversations#voice-options) lists these voices with the language "Spanish": `calandria`, `compas` and `hornero` (Argentine), `luciernaga` and `destello` (Mexican). The same guide says:

> Regional influence describes a voice’s speaking style. Test the voice with the languages and pronunciation your application needs.

The voice is fixed for the whole session. Quote from the [Sessions guide](https://developers.openai.com/api/docs/guides/live-conversations#configuration-fields):

> Set `audio.output.voice` to a supported voice or authorized custom voice. The default is `marin`. [...] Start a new session to change it.

A prompt instruction controls the change of language. Quote from the [Prompting guide, "Language and pronunciation"](https://developers.openai.com/api/docs/guides/live-prompting#language-and-pronunciation):

> Speak [language] unless the user asks to switch.

A statement about the quality of one voice in two languages during one call: not found.

---

## Question 5. The price per minute of audio

**Answer.** OpenAI charges $0.05 per minute while the session is active and $0.02 per minute while the session is on standby. OpenAI charges for session time, per second. Silence and waiting for a tool count as active time. The backend model is charged separately.

Quote from the [Pricing page](https://developers.openai.com/api/docs/pricing#live-session-duration):

> | Model | Active rate | Standby rate |
> | gpt-live-1.1 | $0.05 / minute | $0.02 / minute |

> GPT-Live bills voice sessions per second. To estimate the total cost, add any backend model and tool charges separately.

Quotes from the [Cost guide](https://developers.openai.com/api/docs/guides/voice-latency-cost?api=live#voice-session-costs):

> Active time includes speech, silence before the idle timeout expires, and time spent waiting for backend work while inference is running. The standby rate applies while inference is paused in a WebRTC session configured for standby. Muting microphone input leaves the session active.

> With the default startup behavior, creating a WebRTC session with `POST /v1/live/sessions` bills 15 seconds of voice duration while the session initializes. That amount is credited against duration charges once the session starts running.

> Estimate voice cost by multiplying active minutes by the active rate and standby minutes by the standby rate.

The session reports the seconds used. Quote from the [Cost guide, "Monitor actual usage"](https://developers.openai.com/api/docs/guides/voice-latency-cost?api=live#monitor-actual-usage):

> `{ "type": "session.usage.updated", "event_id": "event_usage_1", "usage": { "seconds": 12 }, "context_window": { "usage_ratio": 0.42 } }`

> Each update replaces the previous usage total. Do not sum the snapshots.

---

## Where the documentation contradicts the PRD or the component graph

Each item states the PRD text first and the documentation second. No item is decided yet.

### 1. The Python server needs a second connection to receive delegation events

- PRD, Components 2: the Python server "receives each delegation request from GPT-Live".
- Documentation: in a WebRTC session, GPT-Live sends events to the browser. The Python server receives events only through the sideband WebSocket (quotes under question 1).
- The PRD does not mention the sideband WebSocket.

### 2. A delegation event contains no request

- PRD, Components 2: the server receives a "delegation request" and runs the backend model.
- Documentation: the event "does **not** contain the user's utterance or task text" (quote under question 3).
- Result: the server must store the transcript of the call and build each backend request from the stored transcript.

### 3. No event marks the end of the caller's speech or the end of a turn

- PRD, Latency requirements: the reply delay is "the time from the end of the caller's speech to the first reply audio". The two delays are measured "for every turn".
- Documentation, [Sessions guide, "Transcript deltas"](https://developers.openai.com/api/docs/guides/live-conversations#transcript-deltas):

  > Transcript deltas have no item ID or event that marks a completed conversational turn, so your application decides how to group them for display.

  > They describe approximate fragment timing rather than exact word boundaries

- Documentation, [Server-side controls, "Receive reflected audio"](https://developers.openai.com/api/docs/guides/voice-server-controls?api=live#receive-reflected-audio), about the copy of the reply audio that the sideband WebSocket receives:

  > Reflected output ranges can have gaps for dropped frames and do not indicate when the caller heard the audio.

- Result: the reply delay can only be computed from approximate times. Our code must define what one turn is.

### 4. An interruption stop is not guaranteed, and no cancel command exists

- PRD, Interruptions and corrections 1: "When the caller starts speaking, the receptionist stops speaking and listens."
- Component graph, Interruption and silence timers: "the listener cancels the reply when the caller starts speaking".
- Documentation: "The model may keep speaking briefly after an interruption." A command that cancels speech: not found. An event that reports the start of the caller's speech: not found (quotes under question 2).
- Result: only the browser page can stop the audio immediately, by muting the playback.

### 5. Events alone do not show silence

- PRD, Interruptions and corrections 2 and Unclear speech 3: the receptionist acts after 2 seconds of silence and after a long silence.
- Documentation, [Sessions guide, "Close an idle session and start another"](https://developers.openai.com/api/docs/guides/live-conversations#close-an-idle-session-and-start-another):

  > Gaps between transcript events alone do not establish silence.

- Result: a silence timer must measure the audio, in the browser page or from the audio copy on the sideband WebSocket.

### 6. The price is per minute of session time

- PRD, "To confirm" item 5: "The price per minute of audio."
- Documentation: active time "includes speech, silence before the idle timeout expires, and time spent waiting for backend work" (quote under question 5).
- Result: the cost estimate must use the full length of each call.

### 7. The documentation places the confirmation check in application code

- PRD, Personality requirement 6 and Interruptions and corrections 4: the receptionist waits for a "yes". The PRD gives the wait as the reason that "no tool has written anything".
- Documentation, [Prompting guide](https://developers.openai.com/api/docs/guides/live-prompting):

  > Your application checks permissions and required confirmations before executing an action.

- Result: a prompt instruction alone is not the check that the documentation describes.

### 8. The documentation places the greeting outside the session instructions

- Component graph, Personality file: the server sends the personality file as session instructions.
- Documentation, [Sessions guide, "Greet before the caller speaks"](https://developers.openai.com/api/docs/guides/live-conversations#greet-before-the-caller-speaks):

  > include greeting instructions in a `developer` message in `session.input` when you create the session.

  > Startup instructions can improve greeting behavior, but do not guarantee that the model will speak.

- Result: a greeting written in `prompts/personality.md` may not be spoken at the start of a call.

## Where the documentation agrees with the PRD

| PRD statement | Documentation |
|---|---|
| OpenAI names the arrangement "client delegation". | "With client delegation, connect any model, agent harness, or service your application runs." ([Getting started](https://developers.openai.com/api/docs/guides/live)) |
| The API key is never sent to the page. | "Keep the key and session configuration on your trusted server." ([WebRTC guide](https://developers.openai.com/api/docs/guides/voice-webrtc?api=live)) |
| Latency requirement 2: a spoken acknowledgment within 800 milliseconds. | GPT-Live requests an automatic acknowledgment after `acknowledgement_delay_ms`, which is 0 by default and at most 800. A promised time for the speech itself: not found. |
| Latency requirement 5: independent tool calls run at the same time. | "Independent lookup calls can run together." ([Delegation guide](https://developers.openai.com/api/docs/guides/live-delegation#shared-optimizations)) |
| Latency requirement 6: a spoken "I'm checking that" is not proof. | Same statement in the Prompting guide (quote under question 3). |
| Personality requirement 1: one or two short sentences. | "For routine questions, give one or two short sentences." ([Prompting guide](https://developers.openai.com/api/docs/guides/live-prompting#response-length)) |

## Not found

- A promised reply delay for GPT-Live, in milliseconds.
- The minimum version of the Python package `openai` that supports GPT-Live.
- A complete list of the languages that GPT-Live supports.
- An event that marks a delegation as finished.
- A command that cancels speech in progress.
