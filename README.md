# AI receptionist

A speech-to-speech receptionist for a medical practice, built on GPT-Live.

## Run

```
uv sync
cp .env.example .env    # set OPENAI_API_KEY in .env
uv run python -m receptionist.server
```

Open http://127.0.0.1:8000 in a browser and press "Start call". Run the tests with `uv run pytest`.

## Approach

![The parts of the receptionist and the connections between the parts](docs/images/parts_and_connections.png)

- GPT-Live listens and speaks. The browser page sends the voice directly to GPT-Live.
- The Python server receives the events of the call as text over a second connection.
- GPT-Live cannot read or change office data. For a request that needs office data, the server asks a backend text model which tool to run. The server runs the tool and sends the result to GPT-Live.

![The three paths of one caller sentence](docs/images/caller_turn_paths.png)

Every caller sentence takes one of three paths. The server runs a change only after the caller says yes.

I wrote the sample tools and the sample data in `sectors/`. The file `sectors/dental/adapter.py` is the one file that connects other tools to the receptionist.

## Decisions and trade-offs

| Decision | Reason | Cost |
|---|---|---|
| GPT-Live answers alone when no data is needed. The server sends the office facts to GPT-Live at the start of the call. | An answer starts after 1.4 seconds. An answer through the backend model starts after 4 seconds or more. | The method fits only a small set of facts. |
| The backend model runs with reasoning effort "none". | A backend request takes about 1 second. With the default effort, a request took 2.5 to 4 seconds. | A booking needs 7 backend requests, 1 more than with the default effort. |
| The server checks the confirmation in code. The server stores a change and runs the change after the caller says yes. | A prompt alone cannot guarantee the confirmation. | Each booking needs one more turn. |
| The page mutes the reply when the caller speaks over the reply. The server then tells GPT-Live to stop and to answer every open question. | GPT-Live can continue to speak for a short time after an interruption. | The page detects speech by volume, so a loud noise can also mute a reply. |
| One folder per practice type contains the greeting, the prompts, the emergency rules, the tools and the workflows. `SECTOR` in `.env` selects the folder. | The same server runs a dental, a primary care and a physical therapy practice. | A person must write the emergency rules of each practice type from a published source. |
| The server writes a log of every call. Tests replay saved calls with no API request. | A code change can be checked against real calls at no cost. | Each log contains the caller audio, 6 to 8 MB per call. |

## Measured latency

Time from the caller's last word to the start of the answer, in real calls on 14 December 2026:

| Path | Time | Turns measured |
|---|---|---|
| GPT-Live answers alone | 1.4 s | about 20 |
| Read tool | 4.4 s | 1 |
| Write, until GPT-Live reads the details | 6.8 s | 1 |
| Write, from "yes" to the confirmation | 4.9 s | 1 |

GPT-Live waits about 1 second before each reply. The three tool times were measured before the reasoning effort setting.

## Known limits

- In 3 test runs, a backend request took 7 to 25 seconds at OpenAI with normal token counts.
- The receptionist does not react to a long silence.

## Session transcripts

The folder `transcripts/` contains the transcripts of 10 coding agent sessions. `transcripts/README.md` describes each session.
