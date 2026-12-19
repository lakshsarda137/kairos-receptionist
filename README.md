# AI receptionist

A speech-to-speech receptionist for a medical practice, built on GPT-Live.

## Run

```
uv sync
cp .env.example .env    # set OPENAI_API_KEY in .env
uv run python -m receptionist.server
```

`LIVE_VOICE` in `.env` sets the voice of the receptionist. The value in `.env.example` is `luciernaga`, a Spanish voice with a Mexican accent. Without a value, OpenAI uses the default voice `marin`.

Open http://127.0.0.1:8000 in a browser and press "Start call". The button "I speak / I type" switches between speech and typed messages, also during a call. In the typed mode the microphone is off, and the receptionist still answers with voice. Run the tests with `uv run pytest`. The tests need the `.env` file and no API key. The tests of the page need Node.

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
| GPT-Live answers alone when no data is needed. The server sends the office facts to GPT-Live at the start of the call. | An answer starts after about 1.4 seconds. An answer through the backend model starts after 5 seconds or more. | The method fits only a small set of facts. |
| The backend model runs with reasoning effort "none". | A usual backend request takes 1 to 2 seconds. With the default effort, a request took 2.5 to 4 seconds. | A booking needs 7 backend requests, 1 more than with the default effort. |
| The server checks the confirmation in code. The server stores a change. The server runs the change after GPT-Live has read the details and the caller has agreed. | A prompt alone cannot guarantee the confirmation. | Each booking needs one more turn. The server accepts only a clear agreement word, such as "yes". After a reply such as "okay", the receptionist asks one more time. |
| The server checks the identity of the caller in code. `find_patient` needs the full name and the exact date of birth, and returns the same error whichever is wrong. The server refuses a patient ID or an appointment ID that was not verified in the current call. | A person who knows only the name of a patient cannot cancel or move the appointment of the patient. | Each call about a patient record needs one more question. |
| The page mutes the reply when the caller speaks over the reply. The server then tells GPT-Live to stop and to answer every open question. | GPT-Live can continue to speak for a short time after an interruption. | The page detects speech by volume, so a loud noise can also mute a reply. |
| One folder per practice type contains the greeting, the prompts, the emergency rules, the tools and the workflows. `SECTOR` in `.env` selects the folder. | The same server runs a dental, a primary care and a physical therapy practice. | A person must write the emergency rules of each practice type from a published source. |
| The server writes a log of every call. Tests replay saved calls with no API request. | A code change can be checked against real calls at no cost. | Each log contains the caller audio, 6 to 8 MB per call. |

## Measured latency

Time from the caller's last word to the start of the answer, in real calls on 14 and 15 December 2026:

| Path | Time | Turns measured |
|---|---|---|
| GPT-Live answers alone, my own voice | 0.7 s | 2 |
| GPT-Live answers alone, scripted audio | 1.2 to 1.5 s | about 26 |
| Read tool | 6.2 to 8.4 s | 4 |
| Write, until GPT-Live reads the details | 9.0 s | 1 |
| Write, from the caller's agreement to the confirmation | 4.8 and 6.8 s | 2 |

A scripted audio file was the caller in every row, except the first row. Two of the four read tool turns and one write turn are from a call with my own voice.

## Known limits

- Some backend requests take 4 to 13 seconds with normal token counts. OpenAI's processing time accounts for the delay. I have not found the cause.
- The receptionist does not react to a long silence.
- The server does not limit the number of dates of birth that a caller can try in one call.
- The latency measurements are from before the question for the date of birth and from before the change of the voice.

## Session transcripts

The folder `transcripts/` contains the transcripts of 11 coding agent sessions. `transcripts/README.md` describes each session.
