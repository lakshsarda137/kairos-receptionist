# Requirements document: AI receptionist

## Goal

Build a speech-to-speech receptionist for a dental practice. A person runs the receptionist on their own computer and speaks to it through a microphone.

## Decisions

| Topic | Decision |
|---|---|
| Language | Python |
| Client | A browser page opened on the same computer |
| Voice model | GPT-Live (`gpt-live-1.1`). GPT-Live listens and speaks. |
| Backend model | A text model that reasons and calls tools. Our Python server runs it. OpenAI names this arrangement "client delegation". |
| Backend provider | OpenAI or Amazon Bedrock, chosen in `.env` |
| Audio connection | WebRTC, directly between the browser page and OpenAI. WebRTC is the browser standard for live audio between two computers. |
| Event connection | A sideband WebSocket: a second connection from the Python server to the same session. The Python server receives session events through the sideband WebSocket. |
| Personality | Warm and brisk |

Reason for the backend decision: OpenAI's documentation says GPT-Live sends reasoning and tool use to a backend text model. Our server can call any tool directly, whatever form the tool has.

`docs/api_notes.md` quotes the OpenAI documentation behind each decision.

## Separation from the starter code

The starter repository supplies the tools, the sample data and the workflow list. These requirements keep the agent code independent of them.

1. **One tool adapter file.** The tool adapter is the only file that imports starter code. The tool adapter gives each starter tool a name, a description and a parameter list. The tool adapter also labels each tool as a read tool or a write tool. A write tool changes stored data.
2. **Workflows are text files.** Each workflow is one file that the server loads at start. Adding a workflow means adding a file. No workflow step is written in Python code.
3. **Personality is one text file. The greeting is a second text file.** The server sends the greeting as a startup message when the server creates the session. OpenAI's documentation places the greeting in a startup message.
4. **Office facts come from tools.** Hours, address, prices and accepted insurance are read from the sample data. No office fact is written in a prompt.
5. **A TypeScript starter is supported.** In that case the tool adapter sends each tool request to a small local server that runs the TypeScript tools.
6. **Sample tools are separate.** The sample tools and the sample data of each sector are in the sector folder, `sectors/<sector>/`. The file `sectors/dental/adapter.py` connects other tools to the dental sector.

## Components

1. **Browser page.** Records microphone audio and plays the reply audio over WebRTC. Measures the microphone level and the reply audio level. Shows the transcript and the delay of each turn. Shows an animated shape. The size of the shape follows the microphone level, so louder speech makes the shape larger. The page text contains no bullet list and no em dash.
2. **Python server.** Serves the page. Creates the GPT-Live session from the connection offer of the page, so the API key is never sent to the page. Opens the sideband WebSocket and stores the transcript of the call. A delegation event contains only an ID. For each delegation event, the server builds the backend request from the stored transcript. The server runs the backend model with the tools and sends the result to GPT-Live.
3. **Tool adapter.** Described above.
4. **Workflow files and personality file.** Described above.
5. **Call log.** One file per call, with every event and its time.

## Workflows

These four are assumed until the starter workflow list replaces them.

1. Book an appointment.
2. Reschedule or cancel an appointment.
3. Answer office questions.
4. Pass the call to staff with a written summary.

## Latency requirements

Two delays are measured for every turn.

- **Reply delay:** the time from the end of the caller's speech to the first reply audio. The browser page measures the two times from the audio levels. No session event marks the end of the caller's speech.
- **Tool delay:** the time from a delegation event to the result that the server sends.

One turn is one period of caller speech followed by one period of receptionist speech.

The targets below are provisional. We set final targets after the first measurements.

1. The reply delay is under 800 milliseconds for a turn that needs no tool.
2. When a turn needs a tool, the receptionist speaks a short acknowledgment within 800 milliseconds. The session setting `acknowledgement_delay_ms` requests the acknowledgment.
3. The receptionist is never silent for more than 3 seconds while a tool runs.
4. The backend model gets a short prompt and only the tools of the current workflow.
5. The backend model requests independent tool calls together, and the server runs them at the same time.
6. The log confirms each delegation with the `session.delegation.created` event. A spoken "I'm checking that" does not prove that backend work started.

## Personality requirements

1. The receptionist speaks one or two short sentences per turn.
2. The receptionist asks one question at a time.
3. The receptionist uses the caller's name after the caller gives it.
4. The receptionist makes no joke unless the caller clearly tells a joke first. The receptionist never teases the caller.
5. The receptionist says dates and times as a person says them, for example "Tuesday at ten thirty".
6. The receptionist repeats the appointment details and waits for a "yes" before any tool writes an appointment.
7. The receptionist states that the receptionist is an AI assistant when the caller asks.

## Confirmation before a write

OpenAI's documentation says application code must check a required confirmation. A prompt instruction alone is not a check.

1. The server never runs a write tool at the first request. The server stores the requested write.
2. The receptionist reads the details of the stored write to the caller.
3. The server runs the stored write only when a later delegation requests the same write with the same details. The caller's reply to the reading must contain a clear agreement word in English or Spanish, and the reply must not be a question. "Okay" and "sounds good" are an agreement only directly after the confirmation question. Otherwise the receptionist asks again.
4. The server discards the stored write when the details change or the caller changes the request.

## Unexpected input requirements

### Interruptions and corrections

1. When the caller starts speaking, the receptionist stops speaking and listens. Three mechanisms produce the stop.
   - The conversation rules include OpenAI's interruption instruction. GPT-Live reads the conversation rules at the start of the call. GPT-Live may still speak briefly after an interruption.
   - The browser page mutes the reply audio when the caller speaks over a reply. The browser page ends the mute after the reply audio has stopped for 300 milliseconds.
   - The Python server then sends GPT-Live one new instruction: "The caller is speaking over your reply. Stop speaking now and listen until the caller finishes. Then answer the caller's new words and each earlier caller question that you have not answered yet. Delegate to the backend each question that needs an office fact or an open appointment time." The Python server sends the instruction once for each interruption. The message type is `session.instructions.append`.
2. Sometimes the caller stops because the receptionist was still speaking. The caller and the receptionist are then silent. After about 2 seconds, the receptionist says a short invitation such as "Go ahead, you were saying?". The browser page measures the silence from the audio levels, because transcript events do not prove silence.
3. When the caller corrects a detail in the middle of a sentence, the receptionist uses the latest value and confirms the latest value once.
4. When the caller changes the request during a booking, the receptionist drops the unfinished booking. The server discards the stored write and cancels the running backend work. An interruption alone does not stop backend work.

### Requests outside the workflows

1. The receptionist gives no medical advice. It offers an appointment or passes the call to staff.
2. The receptionist answers an unrelated question in one sentence or declines politely. It then returns to the caller's task.
3. When no tool supports a request, the receptionist says so and offers to give staff a message.
4. The receptionist never states an hour, a price or an open slot that a tool did not return.

### Emergencies and distress

1. For severe pain, bleeding or swelling, the receptionist acknowledges the problem and passes the call to staff with a summary. When an emergency rule of the practice type requires 911, such as for a swollen face, the 911 instruction comes first.
2. For trouble breathing or another danger to life, the receptionist tells the caller to call 911.
3. For an angry caller, the receptionist acknowledges the complaint once, uses no humor and offers staff.

### Unclear speech

1. The receptionist asks the caller to repeat only the part it did not understand.
2. The receptionist spells a name back before it searches for the patient.
3. After a long silence, the receptionist checks twice that the caller is present. It then ends the call politely.
4. When the caller changes to Spanish, the receptionist continues in Spanish. A session has one voice, so the voice stays the same.

## Measurement

Each call to the OpenAI API costs money, so repeated tests must not require the API.

1. **Every real call is logged.** The server writes the reply delay and tool delay of each turn. This adds no cost, because the call happens anyway.
2. **Saved calls are replayed at no cost.** Tests read the saved log of a real call. Recorded responses replace both models. These tests check the server code and measure tool delay. They do not measure model delay.
3. **Scripted calls use the real API rarely.** About ten audio files contain scripted callers, including each unexpected input above. We run the set once after the main build and once before the final version.
4. **We estimate the cost before the first scripted run.** OpenAI charges $0.05 per minute of session time. Session time includes silence and tool waits. The backend model is charged separately.
5. During development, the backend model can be the open-weight model on Amazon Bedrock.

## Out of scope

- A phone number and telephony.
- Real patient data.
- Outbound calls, insurance verification and analytics.
- A login for the browser page.

## Facts not found in OpenAI's documentation

1. A promised reply delay for GPT-Live.
2. The minimum version of the `openai` Python package that supports GPT-Live.
3. A command that cancels speech in progress.
4. An event that marks a delegation as finished.

## Build order

1. A voice-only call in the browser, with the personality file.
2. The call log with both delays.
3. Client delegation with the sample tools of the sector.
4. The unexpected input requirements.
5. The replay tests.
6. The starter tools, through the tool adapter.
7. The README and the session transcripts.
