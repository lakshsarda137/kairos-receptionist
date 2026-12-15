# Session transcripts

Each file in this folder is the exported transcript of one Claude Code session for this project. The files are numbered in the order in which the sessions started.

| File | What the session did | Session ID |
|---|---|---|
| `01-requirements.txt` | Asked the questions for the requirements document, wrote `PRD.md`, reviewed the reports of the other sessions and wrote the next prompts. | `488f6984` |
| `02-component-graph.txt` | Split `PRD.md` into build components with the order between the components. | `ccec1855` |
| `03-api-documentation.txt` | Read OpenAI's documentation and wrote `docs/api_notes.md`. | `6d88b4d2` |
| `04-voice-server-and-page.txt` | Built the project setup, the personality files, the voice session server, the browser page and the interruption instruction. | `4aa7ca74` |
| `05-tools-and-delegation.txt` | Built the backend model client, the sample tools, the workflow loader, the workflow files and the delegation runner. | `92421848` |
| `06-primary-care-sector.txt` | Added the sector folders and the primary care sector. | `da9defa1` |
| `07-real-calls-and-latency.txt` | Ran the first real calls, fixed the defects that the calls showed and shortened the tool delay. | `a6ab7bc8` |
| `08-reply-delay-research.txt` | Measured how each reply delay divides between GPT-Live, the network and the page. | `26fa5158` |
| `09-replay-tests.txt` | Built the tests that replay saved calls with no API request. | `f33b9e1e` |
| `10-backend-speed.txt` | Compared backend text models, added the reasoning effort setting and fixed the replay order. | `4c277792` |
| `11-sector-setting.txt` | Made `SECTOR` select the practice type and added the physical therapy sector. | `90426f67` |

## How to export one session

1. Run `claude --resume` in the project folder and select the session.
2. Type `/export transcripts/<file name>`.
