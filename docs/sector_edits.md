# Edits to existing files for the sector change

The sector change adds the folder `sectors/`, the file `receptionist/sector.py` and the file `receptionist/tools/office_store.py`.
Status on 2026-12-15: the edits below are made, except edit 10, edit 15 and edit 16.
Edit 10 is not made: the folder `placeholder/` stays, because the starter repository will need the folder.
The tests in `placeholder/tests/` pass. The setting `SECTOR` does not select `placeholder/`.
Edits 15 and 16 change documents and scripts only, and wait for a decision.
The sector `physical_therapy` was added after the list. See `sectors/physical_therapy/tools.py`.

## Code

1. `receptionist/settings.py`: add the field `sector`. Read the setting `SECTOR`, with the default `dental`. Remove the fields `tool_adapter` and `workflow_folder` and the settings `TOOL_ADAPTER` and `WORKFLOW_FOLDER`. The sector folder sets both values.
2. `receptionist/session.py`: build the instructions from the shared files in `prompts/` and then `Sector.instructions()`. Read the greeting from `Sector.greeting_file`. Remove the constant `GREETING_FILE`.
3. `receptionist/server.py`: call `load_sector_at_start(settings.sector)` once at start. Pass the sector prompt folder and the sector greeting file to `build_session_config()`.
4. `receptionist/tools/loader.py`: the default module name in `load_tools()` becomes `current_sector().tool_adapter`. Error messages name `SECTOR` in place of `TOOL_ADAPTER`.
5. `receptionist/workflows.py`: the default folder in `load_workflows()` becomes `current_sector().workflow_folder`. Error messages name `SECTOR` in place of `WORKFLOW_FOLDER`.
5a. `receptionist/sector.py` (a new file of the sector change): add the function `current_sector()`. The function calls `load_sector_at_start(get_settings().sector)` and keeps the result. Edits 4 and 5 call `current_sector()`, so a test can replace one function with `monkeypatch`.

## The delegation runner

The delegation runner was read on 2026-12-14: `receptionist/listeners/delegation.py`, `receptionist/pending_writes.py`, `tests/test_delegation.py` and `tests/test_pending_writes.py`.

17. `receptionist/listeners/delegation.py`: no code edit. Line 346 calls `workflows.load_workflows_at_start()` with no arguments. After edits 4 and 5, the call reads the workflows and the tools of the sector in `SECTOR`.
18. `receptionist/server.py`: call `current_sector()` before `load_listeners()`. The delegation listener module reads the workflows when `load_listeners()` imports the module. A wrong `SECTOR` value then stops the server with "Sector error:" before the workflows are read.
19. `receptionist/pending_writes.py` line 189: the docstring of `confirmation_request()` names "the placeholder tool results". Replace the words with "the office tool results in `receptionist/tools/office_store.py`". No code edit.
20. `tests/test_delegation.py` lines 24, 42, 73 to 77 and 118: replace `from placeholder import tools as placeholder_tools` with `from sectors.dental import tools as dental_tools`. Replace `placeholder_tools.reset()` with `dental_tools.STORE.reset()`. Replace `placeholder_tools.list_open_slots()` with `dental_tools.STORE.list_open_slots()`. Replace `placeholder_tools.DATA_FOLDER` with `dental_tools.DATA_FOLDER`.
21. `tests/test_delegation.py` line 660, `make_settings()`: replace `tool_adapter=` and `workflow_folder=` with `sector="dental"`.
22. `tests/test_delegation.py` lines 683 to 703, the two tests of a missing workflow folder and a bad workflow file: the tests replace `workflows_module.get_settings`. After edit 5, the tests must replace `workflows_module.current_sector` with a function that returns a record with the test folder as `workflow_folder`.
23. `tests/test_delegation.py` line 706, the booking call through the server listeners: the test reads the sector from the real `.env` file. With `SECTOR=primary_care` in `.env`, the test books with dental data in the primary care tools and fails. The test must replace `current_sector` with the dental sector.
24. A new test file, `tests/test_primary_care_delegation.py`: one refill call through the delegation runner. The first `request_prescription_refill` request must return `confirmation_required`. The request after the caller's yes must save the refill.
25. `tests/test_sector.py` (a new file of the sector change): add a test that no sector tool has the name `choose_workflow`. The delegation runner reserves the name `choose_workflow` for the workflow selection tool.
26. `tests/test_pending_writes.py`: no edit. The test file names no sector, no placeholder path and no setting.

## Prompt files

6. `prompts/personality.md`: delete the file. The dental text is now in `sectors/dental/prompts/personality.md`.
7. `prompts/rules.md`: delete the two lines about medical questions and unrelated questions. The lines are now in `sectors/<name>/prompts/scope.md`.
8. `prompts/rules.md`: in "Emergencies and distress", delete the lines about trouble breathing, swelling, and severe pain, bleeding or swelling. The sourced rules in `sectors/<name>/emergency_rules.toml` replace the lines. Keep the lines about saying 911 as "nine one one", giving the 911 instruction first, giving no advice, and angry or upset callers.
9. `startup/greeting.md`: delete the file. The greeting is now in `sectors/<name>/greeting.md`.
10. `placeholder/`: delete the folder. `sectors/dental/` has copies of the data files and the workflow files. The dental tool code is now in `receptionist/tools/office_store.py`.

## Settings files

11. `.env.example` and `.env`: replace the lines `TOOL_ADAPTER=...` and `WORKFLOW_FOLDER=...` with `SECTOR=dental`. The edit to `.env` changes only those two lines.

## Tests

12. `tests/test_settings.py`, `tests/test_backend.py`, `tests/test_session.py`, `tests/test_interruption.py`, `tests/test_delays.py`: replace `tool_adapter=` and `workflow_folder=` with `sector="dental"` in each `Settings(...)` call.
13. `tests/test_workflows.py` and `tests/test_tool_loader.py`: change the tests of the default folder and the default module so that the tests set `SECTOR`.

## Documents

14. `docs/workflow_format.md`: the workflow folder is `sectors/<name>/workflows/`. Replace the `placeholder/` paths.
15. `PRD.md` line 5 and `pyproject.toml` line 4: describe a receptionist for a dental office or a primary care practice. `PRD.md` separation rule 6 names the placeholder folder. Rule 6 needs new text.
16. `scripted_calls/scripts/03`, `04` and `08` contain dental speech. Move the three scripts to `sectors/dental/scripted_calls/`, or keep the scripts for dental tests only.
