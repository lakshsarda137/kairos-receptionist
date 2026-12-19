# Cost estimate for one run of the scripted calls

One run of the full set of 12 scripted calls costs about $0.93 in GPT-Live session time. The backend model is charged separately and is not included.

## Price

`docs/api_notes.md`, question 5, quotes the OpenAI pricing page and cost guide:

- GPT-Live `gpt-live-1.1` costs $0.05 per minute of active session time.
- OpenAI bills session time per second.
- Active time includes speech, silence and the wait for backend work.
- OpenAI bills 15 seconds when the session is created. OpenAI credits the 15 seconds once the session starts running.
- The backend model and the tools are charged separately.

## Session time of each call

The session time of one call is at least the length of the audio file plus the tail.
The tail is the 10 seconds that the runner waits after the audio ends before the runner clicks End call.
The audio lengths are the lengths of the WAV files in `scripted_calls/audio/`, measured with `afinfo`.

| Audio file | Audio (seconds) | Session time (seconds) | Cost (US dollars) |
|---|---:|---:|---:|
| 01_book_appointment.wav | 94.6 | 104.6 | 0.0872 |
| 02_reschedule_then_cancel.wav | 111.5 | 121.5 | 0.1013 |
| 03_office_questions.wav | 102.2 | 112.2 | 0.0935 |
| 04_staff_message.wav | 89.6 | 99.6 | 0.0830 |
| 05_interrupt_then_stop.wav | 58.0 | 68.0 | 0.0567 |
| 06_correction_and_change.wav | 91.1 | 101.1 | 0.0842 |
| 07_medical_and_unrelated.wav | 57.4 | 67.4 | 0.0562 |
| 08_pain_then_breathing.wav | 54.5 | 64.5 | 0.0538 |
| 09_angry_caller.wav | 100.5 | 110.5 | 0.0921 |
| 10_unclear_part.wav | 79.9 | 89.9 | 0.0749 |
| 11_long_silence.wav | 72.9 | 82.9 | 0.0690 |
| 12_spanish.wav | 80.8 | 90.8 | 0.0756 |
| Full set | | 1113.0 | 0.9275 |

The full set is 1113.0 seconds, or 18.55 minutes. 18.55 minutes at $0.05 per minute is $0.93.

The command `uv run python scripted_calls/run.py cost` prints the same table from the WAV files.

The script `13_demo` is not a part of the full set. The session time of `13_demo` is 112.9 seconds, which costs $0.09.

## Assumptions

1. The session runs for the whole audio file and the whole tail. Silence counts as active time.
2. The page creates the session about 1 to 2 seconds after the runner clicks Start call. The page waits up to 2 seconds for network addresses first.
3. The page waits up to 3 seconds for the session to close after End call.
4. Assumptions 2 and 3 can add up to about 5 seconds to each call. With 5 more seconds per call, the full set is 1173.0 seconds and costs $0.98.
5. A call that the receptionist ends early costs less. Script 11 is the most likely script to end early.
6. A session that is created but never starts may be billed for 15 seconds, which is $0.0125.
7. No session is on standby, so the standby rate of $0.02 per minute does not apply.

## Not included

- The backend model. The server runs the backend model with OpenAI or Amazon Bedrock, chosen in `.env`. Each backend request is billed by the backend provider.
- The tools. The sample tools of each sector run on this computer and cost nothing.

## Two runs

The PRD, Measurement item 3, plans one run after the main build and one run before the final version. Two runs of the full set cost about $1.86 in GPT-Live session time, or $1.96 with the extra 5 seconds per call.

## Checking the real cost

The session sends a `session.usage.updated` event with the billed seconds (`docs/api_notes.md`, question 5). Each event replaces the previous total. The call log can show the last value of each call to compare with this estimate.

On 19 December 2026, the 10 scripts 02 and 04 to 12 ran. Scripts 08 and 10 ran twice. The last value of each of the 12 calls adds up to 791 seconds, which costs $0.66.
