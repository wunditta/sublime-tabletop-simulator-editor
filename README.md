# Tabletop Simulator Editor

A [Sublime Text](https://www.sublimetext.com) 3 / 4 package to edit Tabletop Simulator scripts with Sublime. The package talks to Tabletop Simulator through its External Editor API (with a listener python script running within Sublime as separate thread); no separate program has to be installed, started or kept running.

Repository: https://github.com/wunditta/sublime-tabletop-simulator-editor

## Features

* Get / Save & Play scripts from / to TTS while running a game (via the TTS API)
* Read / Write scripts from / to a save file
* Include functionality, which also allows to edit the merged script and split anytime later
* Update the URL if a new version of an image or resource was uploaded to Steam cloud
* Goto Documentation (own markdown, Lua manual, TTS API docu, etc all in one command)
* Run code directly in TTS by selection or command line input
* Highlight objects from selected GUID or as result of a function
* Safe mode to prevent accidental overwriting
* History of all changed files
* Image & resources handling on GitHub instead of Steam cloud
* Simple file based API for an AI agent or other build system

For a detailed description see the [Wiki](wiki/).

## Installation & Setup

Install via [Package Control](https://packagecontrol.io): `Package Control: Install Package` > `Tabletop Simulator Editor`. By hand: copy this repository into a folder `Tabletop Simulator Editor` inside Sublime's `Packages` folder (**Preferences > Browse Packages...**).

### Getting Started

1. Start TTS and load the game you want to edit
2. Create a separate project for each game you work on (also see [Sublime Projects](https://www.sublimetext.com/docs/projects.html)), either by:
    * **Tools > Tabletop Simulator > New Project...**: 
      1. In the "Select Folder" dialog choose (or create) the project folder.
      2. The Sublime project file will be written into this folder (the same name is suggested, which you can change), and a subfolder `scripts` is created as script folder.
      3. The settings window is opened automatically.
    * **Manually**:
      1. It is recommended to have separate folder for each project, but the package accepts the same structure for projects as Sublime does. At least it is recommended to create a folder for the TTS scripts (with the recommended setup you have "readme" and other project related files in the project folder and the subfolder "scripts" only holds the script files).
      2. Save the Sublime project (Project > Save Project as...). Recommended is to save it to the project folder.
      3. Add the project folder to the project (Project > Add Folders to Project...). Note: This folder (first added) is used as script folder automatically unless the script folder is set in the project settings (`script_folder`).
3. Edit settings: **Preferences > Package Settings > Tabletop Simulator Editor > Settings**. You will see a 3 column layout:
    * Default settings (left; read only)
    * Package/User settings (middle): copy from default and edit your settings, which should be applied to all projects
    * Project settings (right; same as Project > Edit Project): copy the settings, which should be project specific, from default and insert under `"settings" > "tts_editor"`
4. **Package/User settings**: Settings apply to all projects, for example:
```JSONC
{
    // The listener is a python program running in the background for communication with TTS.
    // The following values are possible:
    //   "on_demand": runs only when needed for Get, Save & Play and Execute and exits after listener_grace_seconds
    //   "first_use": starts with first communication with TTS or manual start and then runs until Sublime Text closes
    //   "always":    runs while Sublime Text is open (print output while playing; blocks the port for other TTS tools)
    "listener": "first_use",
    // If true all open, unsaved files needed to be pushed to TTS are saved automatically, otherwise confirmation is asked.
    "save_used_on_build": true,
    // Keep replaced or changed files in separate folders _history/<yyyy-mm-dd hh-mm-ss> <kind> (beside project file).
    "history": true,
    // Number of history folders kept: the oldest beyond this number are deleted at the next push; null = keep everything
    "history_keep": 100,
}
```
5. **Project settings**: Project specific settings, typically:
```JSONC
{
    "folders": [
        { "path": ".", "folder_exclude_patterns": ["_history", "_backup"] },
    ],
    "settings": {
        "tts_editor":
        {
            // Local folder for the downloaded TTS scripts. Naming is: <Name>.<GUID>.lua
            "script_folder": "scripts",
            // Subfolder of script_folder holding the object scripts. Empty = same as script_folder.
            "objects_subfolder": "",
        }
    },
    // Ctrl+B / Tools > Build pushes all scripts; only in this project, with a Lua or XML file active
    "build_systems":
    [
        { "name": "Tabletop Simulator", "target": "tts_save_and_play", "mode": "folder", "selector": "source.lua, text.xml" }
    ]
}
```
6. **Fetch scripts** from TTS:
    * It is strongly recommended to use *Read Scripts from Save File* for the first time, as this ensures that all scripts (even those in containers) are fetched and linked to the game objects (see *File Transfer* for more info).
    * If you have the scripts only locally, you need to place and name the files according to the specs explained under **File Names**.

### Key bindings

* No keys are bound by default. The default values (left side) in **Preferences › Package Settings › Tabletop Simulator Editor › Key Bindings** show all available commands (commented out), some with suggested keys (which are the ones recommended to enable). Copy the ones you want to the right-hand side. Note: `primary` is Ctrl on Windows and Linux, ⌘ on macOS.
* All key bindings apply only within a TTS project (except for **Goto Documentation**, **New project**, and **Settings**). For this, new contexts were introduced:
  * `tts_project`: Is `true` if the active Sublime window has a project file with a `tts_editor` settings block (if you used **New TTS Project** then this is setup already).
  * `tts_script`: A Lua file (`.lua`) or an XML script (`.xml`) file in such a project in the `script_folder`.
  * Both contexts can of course also be used for your own bindings.
* Within the specific context of the command line the keys "Enter", "Up", and "Down" are defined by default, but will not conflict with anything, as they do not work outside of it. It is recommended to not change those bindings.

# Legal

* License: GPL-3.0
* AI: code written with Claude AI