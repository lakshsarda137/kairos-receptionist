# Workflow file format

A workflow file describes one task of the receptionist, for example booking an appointment.
The server reads every workflow file once, when the server starts.
The first backend request of a call has the names of all workflows and all tools. The backend model names the workflow and calls the tools in the same response.
Each later request has the prompt of the current workflow and all tools. When the backend model calls a tool of another workflow, the server changes the workflow.

The code that reads the workflow files is in `receptionist/workflows.py`.
The tests for the code are in `tests/test_workflows.py`.

## Where the workflow files are

The workflow folder is `sectors/<sector>/workflows/`. The setting `SECTOR` in `.env` names the sector.
The default value of `SECTOR` is `dental`.

The loader reads each file in the workflow folder whose name ends in `.toml`.
The loader skips every other file and every subfolder.
The loader reads the workflow files in file name order.

## The file format

Each workflow file is a TOML file. TOML is a plain text format for settings files.
Python 3.11 and later can read TOML with the `tomllib` module, so the project needs no extra package.

Each workflow file has exactly three fields.

| Field | Type | Rule |
|---|---|---|
| `name` | text | 1 to 64 characters. The allowed characters are letters, digits, `_` and `-`. |
| `prompt` | text | The instructions that the backend model gets for the workflow. At most 2000 characters. |
| `tools` | list of text | The names of the tools that the workflow uses. Each name must match the name of a loaded tool. |

The `name` field is the workflow name that other code uses to request the workflow.
The `prompt` field can span several lines. Write a multi-line prompt between three single quotes (`'''`).
The loader removes the spaces and line breaks at the start and the end of the prompt.
The `tools` field can be an empty list (`tools = []`) when the workflow uses no tool.

The tool names come from the tool adapter module of the sector, `sectors/<sector>/adapter.py`.
See `receptionist/tools/loader.py` for the tool record format.

## Example file

The file `sectors/dental/workflows/book_appointment.toml` could contain the following text.

```toml
name = "book_appointment"

prompt = '''
Book one appointment for the caller.
Ask for the caller's name and the preferred day before you search for a time.
Read the open times from the find_open_slots tool.
Book the time only after the caller confirms the day and the time.
'''

tools = ["find_open_slots", "book_appointment"]
```

## Rules that the loader checks

The loader checks every workflow file when the server starts.
When a check fails, the server stops and prints a message that starts with `Workflow error:`.
The message names the folder or the file, and the message names the wrong value.

The loader stops the server in each of the following cases.

1. The workflow folder does not exist, or the path names a file.
2. The workflow folder has no file whose name ends in `.toml`.
3. A workflow file is not UTF-8 text.
4. A workflow file is not valid TOML.
5. A workflow file has a field other than `name`, `prompt` and `tools`. The loader rejects an unknown field, so a misspelled field name such as `tool` stops the server.
6. A workflow file has no `name` field, no `prompt` field or no `tools` field.
7. The `name` field is empty or contains a character outside the allowed characters.
8. The `prompt` field is empty or has more than 2000 characters.
9. The `tools` field is not a list of text values, or the `tools` field names one tool twice.
10. The `tools` field names a tool that the tool adapter module does not supply. The message names the tool, the file and the loaded tools.
11. Two workflow files have the same workflow name. The message names both files.

The 2000-character limit comes from latency requirement 4 in `PRD.md`: "The backend model gets a short prompt and only the tools of the current workflow."
The limit is the constant `MAX_PROMPT_CHARACTERS` in `receptionist/workflows.py`.

## How to add a workflow

Adding a workflow needs no change to Python code.

1. Create a new file in the workflow folder. Give the file a name that ends in `.toml`, for example `refill_prescription.toml`.
2. Copy the example file above into the new file. Change the values of the `name`, `prompt` and `tools` fields.
3. Check that each tool name in the `tools` field matches a tool name from the tool adapter module.
4. Restart the server. The server reads the new file at start.

If the server stops with a message that starts with `Workflow error:`, correct the file that the message names. Then restart the server.
