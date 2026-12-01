# Changelog

Format: [Keep a Changelog](https://keepachangelog.com), versions: [Semantic Versioning](https://semver.org).

## [Unreleased]

### Added
- **Include**: a script split over several files (`-- include "file"`), merged for TTS and split again (spec: `INCLUDE.md`); commands **Merge Includes** / **Split Includes**; settings `include_paths`, `include_allow_merged_edit`, `include_save_merged_or_split`, `include_auto_save_modules`, `include_warn_on_function_override`
- **Goto Documentation** (F1): the documentation of the name under the cursor - local Markdown, a GitHub wiki, the definition in the project, the Lua manual or the TTS API; in XML files the UI API page of the element; settings `goto_doc_*`
- **Console**: an input line in the TTS output panel for Lua, custom messages, `hl`, `revert`; **Revert before** checkbox and command
- **Execute** shows the values of an expression and the return values of a selection
- **Highlight in TTS**: the objects among the values of a selection are highlighted in the game; **Highlight Off**; **Highlight Script's Object** for a script file
- Jump to line: a Lua error in the output panel opens the file at the line (F4)
- Quiet messages (`panel_quiet_messages`): TTS messages that never raise the panel
- **New Project…**: project file, script folder and settings in a folder chosen in the system's dialog; the command input asks the project name and the script folder, nothing is written before the last step
- **Settings** opens three columns in a project: defaults, user settings, project file
- **Save & Play File** for the active or clicked file
- Right-click menus (side bar, text area, tab header) with the entries that apply to the clicked item
- **Read Scripts from Save File… / Write Scripts to Save File…**: all scripts of a save, objects inside containers included, without TTS running; also in the side bar on a save file
- **Safe mode** (`safe_mode`, replaces `save_id`): unique GUIDs in the save, a state file per object, checks before a Get overwrites local changes or an object taken out of a container, "update the other objects with the same script?" on a push or Write
- **Get Lua Scripts from Selected**: only the objects selected in TTS
- **Replace Resource URL…**: an image, model or asset URL replaced everywhere in the save file
- **Update Resource URLs…**: the raw GitHub URLs of an image repository in the save file get a new version - `?v=n` on the files changed since the last update, or the tag of a release - and Steam cloud URLs of downloaded files become GitHub URLs (left-overs can be looked up in further repositories); optionally after a commit of the repository with GitHub Light; without a local folder a public repository is read from GitHub; setting `github_resource_version`
- **Download from Steam Cloud…**: the Steam cloud files of a save are downloaded into a local folder (`<object name>-<key>.<ext>`, with a `resources.json` naming their Steam URLs), the save is left alone
- **Move Resources to GitHub…**: Download from Steam Cloud, then the files are committed with GitHub Light (the folder added as a repository first when needed) or left to you with the repository typed in, and the URLs in the save point to GitHub afterwards; a failed download stays on Steam and is picked up by the next run
- Transfer log in the console: a transfer lists the files it changed (`New:`, `Replaced:`, `Renamed:`, `Uploaded:`, `Saved:`, …); a command with named targets (Get Scripts from Selected, Save & Play of a file or the open files, Push to object) lists every target, `Unchanged:` included
- Get Scripts from Selected opens the scripts afterwards (several objects: after a question)
- "Scripting Editor" on an object in the game (while the listener runs) writes and opens its script like Get Scripts from Selected; an object without a script gets an empty tab named for it, saved with Ctrl+S
- Orphan files after a Read: script files of objects the save lacks can be moved to `_orphan`
- Setting `add_tts_folder_to_project`: the TTS user folder as a project folder
- **Rename Script Folder…** (side bar on the script folder): renames the folder and keeps the setting, a promoted side-bar entry and open tabs in step
- A script folder renamed by hand is found again by its `Global.-1.lua` and offered when the project loads or a transfer runs
- **Push This File to Selected Object…**: any file becomes the script of the object selected in TTS
- Promoted script folder: the script folder as its own entry in the side bar (`promote_script_folder`, `promoted_folder_badge`)
- A block of TTS entries in the Project menu, shown only in a TTS project
- **Execute Selection** and **Execute File** as two entries
- Menu checkbox **Save Used Files on Build** (`save_used_on_build`)
- `Default.sublime-keymap` lists every command, all commented out, with suggested keys
- `goto_no_tts_doc_manual`: the manual used outside a TTS project

### Changed
- Information and error dialogs all use the same dialog style
- Project file writes clean up the comment blocks Sublime's writer leaves behind when an entry moves
- Merge: an include of an include gets a head line `-- included "x" required by "a", "b"` and is indented and folded under it like a direct include (the `--` separator lines are gone; older merges still split)
- Goto Documentation: `<a id="…">` anchors count like `<a name="…">`
- History folders hold only what a transfer replaces (`Local (Get)`, `TTS (Upload)`; a Read keeps the whole script folder as `Local (Read)`), with a `history.json` of what happened; folder kinds renamed `Local (Get)`, `TTS (Upload)`, `Local (Read)`, `Save (Write)` / `Save (Read)` / `Save (URL)`, `Local (Push)`
- Save & Play All on a history folder asks whether to recreate the full state of that time from the later history folders or to push only the files present; on another folder with a `Global.-1.lua` it asks before pushing
- Read closes with the number of Lua scripts and XML files read
- Global's id line reads `-- Sublime TTS Editor - Unique ID: "<id>" - Source: "<save file>"`; object scripts carry no id line
- Object scripts of objects inside containers are named like every other file (`<Name>.<GUID>.lua`)
- `_history`, `_bridge` and the log folder lie beside the project file; history folders are named `<stamp> TTS` / `<stamp> Local`
- Console `revert` reloads the save without pushing scripts
- Highlight Selection without a selection takes the scope under the cursor
- Outside a TTS project the commands are disabled instead of failing
- Key bindings apply only in TTS projects and scripts (context keys `tts_project`, `tts_script`); Key Bindings menu entry writes to the platform's user keymap
- Multi-line output in the panel starts below the prefix line
- Ctrl+B uses Sublime's build system, written into the project file by New Project; the package ships no build file
- Save & Play (all scripts) saves only the files it pushes
- "Show TTS Output" is "Show / Hide TTS Console"
- Setting `save_before_push` renamed `save_used_on_build`; `save_id` renamed `safe_mode` (old names still read)
- Menu captions are in the menu files
- Console: the Revert before checkbox uses ☐/☒

### Fixed
- Console and Execute: a call to `log`/`print`/`broadcast*` no longer logs its own return value

### Removed
- Setting `push`
- The active default key bindings; the keymap lists them as suggestions

## [v1.0.1] - 2026-11-03

### Fixed

- A plugin reload no longer leaves an orphaned listener on port 39998; a failed bind is retried once

## [v1.0.0] - 2026-11-02

First release.

- Get Lua Scripts, Save & Play (open files or whole folder, Ctrl+B), Execute Selection in Global
- TTS output panel with print output and Lua errors
- Save id in `Global.-1.lua`, checked before a push and before a Get
- History of pushed files with a kept-count
- Listener modes on_demand / first_use / always
- After-push verification against the script list TTS reports
- File interface (command files and log) for automation tools and AI assistants
