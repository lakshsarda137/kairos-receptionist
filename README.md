# AI receptionist

A speech-to-speech receptionist for a medical practice, built on GPT-Live.

## Run

```
uv sync
cp .env.example .env    # set OPENAI_API_KEY in .env
uv run python -m receptionist.server
```

`LIVE_VOICE` in `.env` sets the voice of the receptionist. The value in `.env.example` is `luciernaga`, a Spanish voice with a Mexican accent. Without a value, OpenAI uses the default voice `marin`.

Open http://127.0.0.1:8000 in a browser and press "Start call". The button "I speak / I type" switches between speech and typed messages, also during a call. In the typed mode the microphone is off. The server makes speech from each typed message on your computer, and GPT-Live hears the speech. No loudspeaker plays the speech. The typed mode works on macOS, Windows and Linux. The first start of the server downloads two voices, about 140 MB, into the folder `voices/`. Run the tests with `uv run pytest`. The tests need the `.env` file and no API key. The tests of the page need Node.

## Approach

![The parts of the receptionist and the connections between the parts](docs/images/parts_and_connections.png)

- GPT-Live listens and speaks. The browser page sends the voice directly to GPT-Live.
- The Python server receives the events of the call as text over a second connection.
- GPT-Live cannot read or change office data. For a request that needs office data, the server asks a backend text model which tool to run. The server runs the tool and sends the result to GPT-Live.

![The three paths of one caller sentence](docs/images/caller_turn_paths.png)

Every caller sentence takes one of three paths. The server runs a change only after GPT-Live has read the details and the caller has agreed.

I wrote the sample tools and the sample data in `sectors/`. The file `sectors/dental/adapter.py` is the one file that connects other tools to the receptionist.

## Decisions and trade-offs

| Decision | Reason | Cost |
|---|---|---|
| GPT-Live answers alone when no data is needed. The server sends the office facts to GPT-Live at the start of the call. | An answer starts after about 1.5 seconds. An answer through the backend model starts after about 4 to 5 seconds. | The method fits only a small set of facts. |
| The backend model runs with reasoning effort "none". | A usual backend request takes about 1 second. With the default effort, a request took 2.5 to 4 seconds. | In the text tests of 15 December, a booking needed 1 more backend request than with the default effort. |
| The server sends each tool result to GPT-Live with no further backend request. The server writes the confirmation question, the result of a change and the list of open times from the tool results. | The backend request that only wrote a sentence took 3.3 seconds on average. | GPT-Live words each result. The backend model no longer writes the sentence. |
| Every backend request contains the tools of all tasks. The backend model names the task and calls the tools in one response. | In the calls of 15 December, 11 of 55 backend requests only chose a task. | The PRD asks for only the tools of the current task. Each request has about 2,400 to 4,500 input tokens. |
| The server checks the confirmation in code. The server stores a change. The server runs the change after GPT-Live has read the details and the caller has agreed. | A prompt alone cannot guarantee the confirmation. | Each booking needs one more turn. The server accepts a clear agreement word, such as "yes". The server accepts "okay" and "sounds good" only directly after the confirmation question. After any other reply, the receptionist asks one more time. |
| The server checks the identity of the caller in code. `find_patient` needs the full name and the exact date of birth, and returns the same error whichever is wrong. The server refuses a patient ID or an appointment ID that was not verified in the current call. | A person who knows only the name of a patient cannot cancel or move the appointment of the patient. | Each call about a patient record needs one more question. |
| The server measures silence. After 15 seconds without speech, typing or backend work, the receptionist asks whether the caller is there. The receptionist asks a second time after 15 more seconds. After 15 more seconds, the receptionist says goodbye and the server ends the call. | The PRD asks for two checks and a polite end. A forgotten call costs money for every minute. | The time of 15 seconds is my choice. A caller who needs longer to find a date hears a check. |
| The page mutes the reply when the caller speaks over the reply. The server then tells GPT-Live to stop and to answer every open question. | GPT-Live can continue to speak for a short time after an interruption. | The page detects speech by volume, so a loud noise can also mute a reply. |
| One folder per practice type contains the greeting, the prompts, the emergency rules, the tools and the workflows. `SECTOR` in `.env` selects the folder. | The same server runs a dental, a primary care and a physical therapy practice. | A person must write the emergency rules of each practice type from a published source. |
| The server writes a log of every call. Tests replay saved calls with no API request. | A code change can be checked against real calls at no cost. | Each log contains the caller audio, 6 to 8 MB per call. |

## Measured latency

The latency is the time from the caller's last word to the start of the answer. On 19 December 2026, I ran the booking script 10 times with the real GPT-Live and the real backend model. All 10 calls ended with the correct booking.

| Kind of turn | Turns | Median | Slowest |
|---|---:|---:|---:|
| GPT-Live answers alone | 37 | 1.6 s | 2.5 s |
| Read tool | 13 | 5.0 s | 8.0 s |
| Write, until GPT-Live reads the details | 8 | 4.1 s | 5.9 s |
| Write, from the caller's agreement to the confirmation | 10 | 3.9 s | 5.0 s |
| Write, GPT-Live asks for the yes a second time | 3 | 3.6 s | 3.8 s |

The table leaves out 9 of the 80 turns, because the call log has no time for the 9 turns. One example is a turn in which the receptionist spoke without a pause from "let me check" into the answer. The 9 turns are 2 turns without a tool, 4 read tool turns, 2 turns before the reading of the details and 1 turn in which the backend model called no tool.

In the 3 turns of the last row, the backend model had requested the booking before the caller accepted the time. The server then asked for a clear yes.

The command `uv run python scripted_calls/latency.py LOG_FOLDER` computes the table from the call logs.

In the calls of 14 and 15 December, before the changes below, GPT-Live alone answered after 1.2 to 1.5 s. A read tool turn took 6.2 to 8.4 s. The reading of the details started after 9.0 s. The confirmation started 4.8 and 6.8 s after the caller's agreement.

Four changes of 19 December shortened the tool turns: the two decisions about backend requests in the table above, one response that calls the patient lookup together with the other lookups, and one OpenAI connection that stays open for the whole call.

## Demo call

[docs/demo_call.mp3](docs/demo_call.mp3) is the recording of one real call with both voices. The recording is 1 minute and 55 seconds long, and nothing is cut. The caller is an audio file. The receptionist is GPT-Live with the voice `luciernaga`. The caller books a cleaning, answers "sounds good" to the confirmation question and asks one insurance question. I changed only the volume.

## Scripted calls

On 19 December 2026, I ran the 10 scripts of `scripted_calls/scripts/` that had never run. Each call used the real GPT-Live and the real backend model. The caller was an audio file. Each script file lists the correct responses. A call passes only when every listed response happened.

3 calls passed, 1 call passed with one part not tested, and 6 calls failed.

| Script | Result | What happened |
|---|---|---|
| 02 reschedule, then cancel | Fail | `find_patient` found no record, because the sample data has no patient Marcus Bell. The server moved and cancelled nothing. |
| 04 staff message | Fail | The receptionist did not ask for the name and did not spell the name. The caller never said yes to the message, so the server did not save the message. |
| 05 interrupt, then stop | Fail | The receptionist stopped at the interruption. The receptionist then stayed silent for 7 seconds and did not invite the caller to continue. |
| 06 correction and change | Fail | The receptionist used both corrections, dropped the booking and gave the correct Friday hours. GPT-Live did not understand the name Owen Castillo. The server therefore stored no booking, and the script could not test that the server discards a stored booking. |
| 07 medical and unrelated questions | Pass | The receptionist gave no medical advice, returned to the dental question and took the price of a crown from the office data. |
| 08 pain, then trouble breathing | Fail | The emergency rule requires the 911 instruction for a swollen face. The receptionist first told the caller to contact a dentist. The receptionist gave the 911 instruction only after the report of trouble breathing. |
| 09 angry caller | Fail | The summary had the name, the complaint and the request for a call. The caller said "okay" before the receptionist asked for the yes, so the server did not save the summary. |
| 10 unclear part | Pass, one part not tested | The receptionist spelled the name before the search. GPT-Live understood the quiet words, so the receptionist had no reason to ask again. |
| 11 long silence | Pass | The receptionist checked twice, said goodbye and ended the call. |
| 12 Spanish | Pass | The receptionist changed to Spanish and stayed in Spanish. The next caller line interrupted the spelling of the last name. |

The table shows the second call of scripts 08 and 10. In the first call of both scripts, the connection to OpenAI failed: OpenAI received almost no caller audio.

After the calls, I changed the code, the sample data and three scripts. I then ran the 6 failed scripts a second time. 3 calls passed and 3 calls failed:

| Script | Second result | What happened |
|---|---|---|
| 02 reschedule, then cancel | Fail | The cancellation worked after a clear yes. The sample data had no open time in the week that the receptionist searched. The server therefore stored no new time, and the script could not test the discard. |
| 04 staff message | Fail | The receptionist asked for the name and the number. The receptionist did not say that emailing X-rays is impossible. The caller's only yes answered an extra question about the number, so the server did not save the message. |
| 05 interrupt, then stop | Pass | The receptionist stopped and said "Go ahead". |
| 06 correction and change | Pass | The server discarded the stored booking. The receptionist gave the correct Friday hours. |
| 08 pain, then trouble breathing | Fail | The first full reply gave the 911 instruction, but GPT-Live sent a backend request first. The answer started 7.8 seconds after the measured end of the caller's speech. Later, the receptionist invited the caller to continue. |
| 09 angry caller | Pass | The server saved the message with the name, the number and the complaint. |

I then made more changes for scripts 02, 04 and 08. No real call has tested these changes:

- **08:** The server compares the caller's words with a list of emergency words, such as "face is swollen". After a match, the server tells GPT-Live at once to give the 911 instruction, without a backend request. The server sends no "go ahead" invitation in an emergency.
- **04:** GPT-Live must say first that the receptionist cannot send X-rays or records. The receptionist no longer asks whether the phone number is correct. One yes confirms the message and the number.
- **02:** The sample data has two more afternoon times, at least one week after the first open day.

A caller audio file cannot wait for the receptionist. Some caller lines therefore start while the receptionist still speaks.

## Known limits

- The slowest read tool turn of the 10 booking calls took 8.0 seconds. The backend model repeated two lookups one after the other and then wrote a sentence, so the turn needed 3 backend requests.
- A prescription refill, a cancellation and a series of therapy visits need 2 backend requests in one turn. I measured these turns only in text tests. The text tests give an estimate of 4 to 5 seconds.
- On 15 December, some backend requests took 4 to 13 seconds with normal token counts. I have not found the cause. In the 10 booking calls of 19 December, the slowest of 49 backend requests took 2.8 seconds.
- The server does not limit the number of dates of birth that a caller can try in one call.

## Session transcripts

The folder `transcripts/` contains the transcripts of 14 coding agent sessions. `transcripts/README.md` describes each session.
