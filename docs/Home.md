# Usage

## Commands

This is the full list of available commands. Depending on context and usability only some of them are shown for each access method listed below. All usage of "TTS API" require TTS to be running (and the proper game loaded).

| Command | Description | Context
|---|---|---|
| **Get all Live Scripts** | TTS sends the global script and the scripts of every object in the currently running game in their current state (not from the saved state). The files are written to the script folder. Files of objects that no longer exist are not deleted (they may be inside a container now). **Note**: Scripts of objects, which do not exist in the TTS world (e.g. inside container, bags, decks), are not provided by TTS! | TTS API
| **Get Scripts from Selected** | Like above, but only the scripts of the objects currently selected (by the host) in TTS. | TTS API
| | | |
| **Save & Play Current** | Sends the active script file to TTS via the Save & Play function (only saves the scripts and UI, and restores the game to its saved state) with the new scripts.<br>TTS requires to push the Lua and UI XML for an object, otherwise the not provided part becomes empty. Therefore, always both files are pushed, regardless which one you have open.<br>Note: pushing a script for an object, which does not exist in the 3D world, is silently ignored by TTS. | TTS API
| **Save & Play Open** | Like above, but only scripts currently open in Sublime are pushed to TTS (with their partner file) | TTS API
| **Save & Play All** | Like above but pushes all project scripts to TTS.<br>**On history folder (side bar)**: Restores the history state (see [History](#history))<br>**On folder outside script folder (side bar)**: If this folder is holding a `Global.-1.lua` script it will be offered to send all files in that folder to TTS with Save & Play. | TTS API
| **Save & Play Current to Selected** | The script in the current view is written to the selected (by the host) object(s) in TTS. If no object is selected it is written as the **Global** script.
| **Save Used Files on Save & Play** | A checkbox for Save & Play to save all unsaved files, which are needed to push, automatically. | Sublime
| | | |
| **Read Scripts from Save File…** | Reads all scripts directly from a TTS save file. This also covers objects in containers and TTS does not need to run. See [Read/Write from Save Files](#readwrite-from-save-files). | Local
| **Write Scripts to Save File…** | Writes all scripts directly to a TTS save file. See [Read/Write from Save Files](#readwrite-from-save-files). | Local
| **Replace Resource URL…** | Replaces an URL (image, model, ...) everywhere in a save file. The old URL can be picked from the ones of a selected object in TTS, or is pasted; the new URL is prefilled with clipboard. | Local
| **Update Resource URLs…** | Updates the resource URLs in a save file to GitHub or a web server (either replaces Steam cloud URLs or updates GitHub/web server URLs if the files changed). See [Images on GitHub](#images-on-github) below. | Local
| **Move Resources to GitHub…** | Downloads the Steam cloud files of a save file into the local folder of an image repository and points the URLs in the save to the repo. See [Images on GitHub](#images-on-github) below. | Local
| **Download from Steam Cloud…** | Just downloads the Steam cloud files of a save file into a local folder.
| | | |
| **Merge Includes**<br>**Split Includes** | Inserts referenced files into the script or splits a merged file into its parts. See [Includes: Merge & Split](#includes-merge--split) below. | Local
| | | |
| **Goto Documentation** | Opens the documentation of a function from own markdown/TTS/Lua. See [Goto Documentation](#goto-documentation) below. | -
| **Execute Selection**<br>**Execute File** | Directly executes code in TTS. See [Execute & Highlight](#execute--highlight) below for details. | TTS API
| **Highlight Selection** | Evaluates the selection or the word under the cursor and highlights every object. See [Execute & Highlight](#execute--highlight) | TTS API
| **Highlight Script's Object** | Exclusive to object scripts to highlight the parent object for the script. | TTS API
| | | |
| **Show / Hide TTS Console**  | the panel with print output, Lua errors and status lines, and the console input line. With `"show_panel_on_output": false` the panel stays in the background and Lua errors reported by TTS come up in a dialog instead. | Sublime
| **Start / Stop Listener** | Start or stop the listener by hand, see below. | TTS API
| | | |
| **New Project…** | Creates a new TTS project, see section "Usage". | Sublime
| **Rename Script Folder…**<br>*(script folder in side bar)* | Renames the script folder and updates all project accordingly. Do not use Sublime's "Rename…". | Sublime
| **Settings** | Within a project three columns are shown (defaults, user/package settings, project settings); see "Usage" for more info. | Sublime

### Accessing Commands

* **Tools > Tabletop Simulator >**: The main menu for the package with most commands.
* **Projects**: Important commands related to the project are also in the Projects menu.
* **Context Menus** (right-click on **side bar**, **text area**, and **tabs**): Useful commands from the command list appear depending on context.
* **Tools > Build** (Ctrl+B): Sublime's native build system is supported through the `build_systems` entry of the project file (see *Setup*). Note: Sublime is strictly using its setting "Save All on Build", which really saves **all** open files, even if not related and not pushed. The package's "Save & Play" entries all use the package setting "Save Needed Files on Build", which only saves the files being pushed. Apart from this Build behaves exactly like **Save & Play All Files**.
* **Command Palette** (Ctrl+Shift+P): all commands start with "TTS: ..."
* Outside a TTS project (a project file with a `tts_editor` block) most commands are disabled or hidden. Goto Documentation, New Project and Settings work everywhere.
* **Key bindings**: By default no exposed key bindings are active. See **Key Bindings** below for details.

## Read/Write from Save Files

Since the TTS API used by the "Get" and "Save & Play" commands can only reach existing objects (not those in containers) the following commands use a save file to extract or write all scripts there are. To prevent any data loss only use them when the used save file is not open in TTS!

**Read Scripts from Save File…** reads all scripts of a TTS save file:
1. Choose save file: Suggests your last save file or choose one in the TTS saves default folder (setting `"saves_folder"`) with file mask `.json` and `.png`. You can choose any of them (the PNGs are only to help finding a save easier).
2. If `"save_mode"` is enabled the save file is checked for any duplicate GUIDs (in and outside a container) and automatically fixes this to prevent file collisions later (and spares you some confirmation dialogs you may find hard to answer). The old safe file is stored in history (if enabled) with type "Save (Read)". Also see **Double GUIDs**.
3. The existing scripts are stored to history with type "Local (Read)" (if enabled).
4. The extracted scripts are written in the usual manner to the scripts folder (see **Safe Mode**).
5. Load (or reload) the save in TTS afterwards.

**Write Scripts to Save File…** writes every script of the script folder into a save:
1. Choose a save file: like above
2. If `"save_mode"` is enabled the existing save file is stored in history (if enabled) with type "Save (Write)".
3. The local scripts are written to the save file.
4. Load (or reload) the save in TTS afterwards.

## Goto Documentation

This function offers multiple sources to get documentation for a certain function or command, including Markdown documents, custom or official online documentation. Some of them need special preparation, but even without configuring anything it will give you Sublime's Goto Definition (F12), the Lua 5.2 manual (which TTS uses), and official TTS API docu in just one command.

**How it works**: The search term is taken from the word under the cursor or from the selection. If it has a class only the last part is taken (the part after the last dot `.` or `:`). Then the following possibilities are checked after each other and the first useful one is used.

* For **XML script**: The TTS UI API page is called with the selection as target (for help with UI elements). For XML this is the only path and no further lookup is done.
* **Lua Script**:
    1. ***Your own Markdown docu** (optional)*: The search term is looked up in any Markdown file of the folders inside the project folder. To limit the search to certain folders use `"goto_doc_folders"`. If the Markdown files are also uploaded to a GitHub Wiki or a MkDocs/Docsify or similar site, you can view the help in a browser nicely rendered. For a detailed description see **Your Own Markdown Documentation** below.
    2. ***Third-party GitHub Wiki** (optional)*: Instead of above you can specify another GitHub wiki. This works in the same way as described in **Your Own Markdown Documentation** (the underlying markdown files are automatically fetched and stored locally).
    3. **Definition**: If a Definition exists within the project the view jumps to it (like F12).
    4. **Lua function**: For Lua functions by default the Lua 5.2 reference manual is opened, as this is what TTS is using currently. Note: This is resolved by a lookup table in "Goto Documentation.json" in the package folder. If there is the need to change this, you can copy it to the user folder and it will be used instead. The Lua manual URL for TTS can be set with `"goto_doc_lua_manual"`.
    5. **TTS function**: For a TTS class or an object method the page of the TTS API documentation is opened. Note: This is also resolved with "Goto Documentation.json". The URL could be changed with `"goto_doc_tts_api"` if necessary one day.
    6. Any **search page**: You specify with setting `"goto_doc_online_search"` will be called. Use `%s` to be replaced by the search term, e.g. `https://example.org/docs/?q=%s`.
    7. If the above (`"goto_doc_online_search"`) is not specified, but a GitHub Wiki base URL is (step 1) then as last ressort the GitHub Wiki is called with the search page.
* **Outside TTS project**: Goto Documentation works too, but can be set to derive after step 2 above to a different path to e.g. set a different Lua version manual or other programming language. Specify the alternative URL with `"goto_no_tts_doc_manual"`.
  * If the URL does include a search parameter `%s`, it will be replaced with the search term and the URL is called.
  * If the URL does not have `%s` in, it is assumed to be a Lua manual and the target page URL is built like in step 3 but with this alternative base URL.
  * If this URL is not set at all, it will follow the steps from above, but will leave "TTS function" out.

### Your Own Markdown Documentation

#### How Search Works

The search term is looked up in any markdown file in the project folder, or within the `"goto_doc_folders"` in the following order:
1. If the search term is equal to a heading (again only the last part after  `.` or `:` is compared) it jumps to this heading (see example: search term "Example A" would directly go to the heading in a local file or to the heading anchor `#example-a` in an online view)
2. If the search term is found in the first column of a table with \`code\` formatting:
    * and it is also a link, then it jumps to the link target (see example: search term "Example B" would be found in the table and jumps to the anchor `#ex_bd`)
    * if it is not a link then it jumps to the line in the table in a local file, or to the heading of the section the table is in (see example:  search term "Example C" would jump to the table line locally, and to `#function-summary`  online).

```
# Class Example

# Functions Summary
| Function | Description
|---|---|
| [`Example_A`](#example-a) | Lorem ipsum
| [`Example_B`](#ex_bd) | Lorem ipsum
| `Example_C` | Dolores regnum idibus
  
## Example A
...

## Examples B and D<a id="ex_bd"></a>
...
```

#### Viewing Markdown Online

* To view the Markdown files nicely rendered in a browser, you need to upload the local files to a GitHub wiki, or your own web server with MkDocs or Docsify installe. Then set the corresponding base URL (without the page name, e.g. `https://github.com/<owner>/<repo>/wiki/`) in `"goto_doc_online_baseurl"`.
* You also need the markdown files inside the project folder, as at first the search is first performed in the local files as described above. But instead of showing the Markdown file in Sublime, the corresponding page is opened in a browser. The URL is built as `<baseurl>/<markdown file name>#<anchor>` (when the search term was found the markdown name and anchor are known).
* Third-party GitHub Wikis: If the base URL is a GitHub wiki, the Markdown files are downloaded automatically to make this work.
* If you want to have links between your documents which work with GitHub and other services then you can use a variety of GitHub actions to turn Markdown files of a repo into the GitHub wiki, which also manipulate the links so that they work on GitHub (e.g. you write `doc.md#anchor`, which becomes `../doc#anchor`). For example [publish-wiki-badges-action](https://github.com/wunditta/publish-wiki-badges-action) from the same author.

#### Syntax

* **Heading Anchors**: In GitHub, MkDocs, Docsify, and others each heading is also an anchor to which you can link. The anchor is all lower case, punctuations removed and spaces replaced with hyphens, e.g. the anchor for `# This! is a Heading` is `this-is-a-heading`.
* **Manual Anchors**: The most compatible form of an anchor is `<a id="anchor"></a>`.
* **Inter-document Links**: Unfortunately GitHub does not recognize the normal way of linking, e.g. `[link text](document.md#anchor)`, but you would need to write the link as `[link text](../document#anchor)`. So, you either decide upfront how your Markdown files should be shown, or you use the common form and setup your GitHub repo to handle those correctly (see **Viewing Markdown Online**).

## Includes: Merge & Split

Since TTS does not support the `require` or similar functions of Lua, it is not possible to have frameworks or self written class modules in separate files. Therefore, this package provides a similar functionality. It injects the files to be included into the main file upon request or before pushing to TTS (but it a pure text injection and does not create a module table like Lua's `require`).

This is a generic function and works on any Lua file (e.g. also object scripts).

**Features**

* Dependencies (other includes) in an included file are also included.
* On demand merge & split: only for pushing to TTS the merge is done and reversed afterwards
* Edit merged: You can even work on the merged file and also change the code of the included files. When you split again at any time the files are correctly written back and the split is reversed. Just make sure you do not do this for several projects with the same included files at the same time ;-).
* If a function of a module is present in any previously included (already processed) module or the core file, it is outcommented (line by line with --). Therefore it is recommended to keep the comment lines for a function inside the function declaration.
* Local or global variables are inserted unaltered. Since an included module is inserted above the calling module the same logic applies to them as for functions: a variable or function nearer to the core file (or in the core file) wins over one further down.
* If the included file has a sister XML file (i.e. same name) it is appended to the root file's XML pendant (or created if none exists). If for example in `Global.-1.lua` the module `dialogs.lua` is included, which itself includes `core.lue`, and there is also a `core.xml` then it is appended to `Global.-1.xml` (or it is created).

### Syntax

Put these commands at the beginning of the script file.

```lua
-- includepath "?; ?.lua; ../lib/?.lua; c:/lib/?.lua; usr/local/lua/?/?.lua"
-- include "file1"
-- include "file2"
```

* **`includepath`**: This sets the paths (separated by `;`) with patterns for all includes:
  * `?` is replaced with the parameter (file name) given by `include`.
  * Always use slashes `/`, never backslashes (on Windows they are correctly converted)
  * The first matching pattern is used.
  * Relative paths are relative to the including file's folder.
  * A global path list can be stored in settings (`include_paths`), which defaults to `?; ?.lua"; ../lib/?.lua`.
    * A local "includepath" overrides the "include_paths" in settings.
    * To join both parameters write `&` where you want the value of `include_paths` to be inserted, usually at the end (e.g. `--includepath "../mylib/?.lua; &"` will result in `../mylib/?.lua; ?; ?.lua"; ../lib/?.lua`).
* **`include`**: Specify the name of the file to be included. If this contains a path the same rules apply as above (i.e. paths are always relative to the including file).

### Merging

* An included file has the following marker/comment lines before and after. This allows to distinguish between the core code and the included codes and makes it even possible to edit any code in core or includes safely.
* The comments contain the file name as given in the "include" and store the relative path to the core file’s location (or full path if necessary).
* The included files are intended below their "include" line and thus are automatically foldable in Sublime at this line.

Example: If merging this

```lua
-- includepath "?; ?.lua"
-- include "file"
```

it becomes this (in case "file" also includes a file):

```lua
-- includepath "?; ?.lua"
-- included "file2" required by "file"
    --[[START INCLUDE !!DON'T TOUCH THIS LINE!!: "file2", "path"]]
    function barfood() ... end
    --[[END INCLUDE !!DON'T TOUCH THIS LINE!!: "file2", "path"]]
-- include "file"
    --[[START INCLUDE !!DON'T TOUCH THIS LINE!!: "file", "path"]]
    -- include "file2"
    function foobar() ... eat = barfood() ... end
    --[[END INCLUDE !!DON'T TOUCH THIS LINE!!: "file", "path"]]
```

An outcommented function looks like this (each line preceded with "--" to be safe on block comments):

```lua
    --[[START DISABLED FUNCTION !!DON'T TOUCH THIS LINE!!: "function name", "file"]]
    --function name(...)
    --...
    --end
    --[[END DISABLED FUNCTION !!DON'T TOUCH THIS LINE!!: "function name", "file"]]
```

If any of those lines is **changed or removed** the file cannot safely be split into its parts again!!!

### Include Commands

* **Get/Read of a merged script**: The retrieved scripts are scanned for module parts and automatically split, and the modules and the core part are compared with the saved data. If there is a mismatch (or the modules do not exist) a dialog asks to overwrite the saved data or to save them in a folder, which can be specified in an open folder dialog. Each module, the core file and the combined file (`<script name>_Merged.<guid>.lua`) is saved.
* **Save & Play/Write of a script with "include"**: Before sending/writing to TTS any file requested by an "include" is inserted. This is done silently and does not show in the editor. If a file cannot be found, a dialog is showing what was not found and nothing is pushed/written to TTS.
* **Merge Includes**: The files are included in the editor window and can be previewed (e.g. to find the line referenced in TTS for a lua error). It is even possible to edit the file (if `include_allow_merged_edit` is enabled) and save the merged file to be split later.
* **Split Includes**: The file is split into its parts:
  * Each part is marked by the start and end comment lines, which are removed now.
  * All outcommented functions are restored to their original state.
  * The modules are compared to the saved files and if changed offered to be saved (this is done automatically if `include_auto_save_modules` is enabled).
  * Then the whole block (including the comment lines) is deleted.
* **Save**: Saving a merged file (File > Save) follows `include_save_merged_or_split`:
  * "split" writes the edits back into the module files (like Split, then the merged view is closed)
  * "merged" writes the merged text as one file
  * "ask" (default) shows a dialog with these two choices and Cancel.
* **Save As...**: Always writes the merged text as one file.
* **API / File interface**: The commands `saveAndPlay` and `getScripts` dropped into the outbox behave exactly like Save & Play and Get Lua Scripts above (merge before the push, split after the download); a missing include file or a mismatch is reported in the log instead of a dialog.

## TTS Console Commands

The **TTS console** (see **TTS Output**) also has a **command line** (last line of the panel): type and press Enter (Up/Down browse the lines sent before). The console supports the following commands which are evaluted like the corresponding menu commands (see **Execute & Highlight** below):

| Command | Description
|---|---|
| **`[#n] <expression>`** | Executes the expression.<br>**#n** with multiple returns: If the used expression returns multiple values you can specify which return value to use (e.g. `#2 string.find("12345", "234")` will print `4`).<br>**#n** with returned table: If expression returns only one value, which is a keyless table, it will use the n-th index item of the list (e.g. `#2 getSeatedPlayers()` returns "Red").
| **`[GUID] [#n] <object function>`** | Executes the object function.<br>**GUID**: The GUID as is (is treated as `getObjectFromGUID(GUID)`). Example: `BAG-GUID #2 getObjects()` (equal to `getObjectFromGUID("BAG-GUID").getObjects()[2]`) returns the object table for the second element in the bag.
| **`hl [seconds] [GUID] [#n] <expression>`** | **Highlights** the object(s) the expression returns or references in TTS. It works in the same way as above.<br>**Seconds**: The objects are highlighted for the given seconds or until `hl off`.
| **`hl off`** | Removes all highlighting.
| **`revert`**<br>**`rev`**<br>**`reset`** | Resets the table to the saved state (issues a Save & Play without pushing local scripts; make sure you did not change the code in-game).
| **`rev <expression>`** |  Resets the table and after reload runs the expression (e.g. `rev putObject(...)`).<br>The checkbox `☐ Revert before` in front of the console does that for every line while it is ticked.
| **`{"foo": "bar", "lorem": 5}`** | A line that is a JSON object is sent to the mod as a custom message and TTS automatically calls the function `onExternalMessage` with that parameter.
| Anything else | Any other line runs as Lua in TTS like **Execute** (see below). Any return values are shown in the output panel (with `log`).

## Execute & Highlight

* **Execute**:
  * Runs the selection or the whole file as Lua in TTS. If the code has `print` or `log` it shows in the TTS output panel, as well as errors.
  * The values of an expression (e.g. `#getAllObjects()`) are shown with `log`'s formatting (also shows tables in a structured way). (Note: an expression is: one line, no statement keyword, no `;`, no assignment.)
  * `Return` values are also shown with `log`.
* **Highlight**:
  * Evaluates the selection like **Execute** (including console output). In addition it highlights the source or returned objects in the game (colored border). The values can be a GUID (e.g.  `d4e9a0`), an object (`getTableObject()`), list of objects (`Playe["White"].getHandObjects()`.
  * The objects are highlighted until **Highlight Off**.
  * The highlight-color can be set with `"highlight_color"`.
* **Command Line**: Instead of selecting code in the text area you can isssue both commands from the command line (see **TTS Console Commands**).

# File Management

There are two paths to exchange files with TTS:
* **Get Lua / Save & Play**: This uses the TTS API and exchanges scripts of / with the currently running game. TTS only provides the scripts of objects currently existing in the 3D world (i.e. not those in containers), and also writes scripts only to those objects (other scripts are ignored). Those methods are more convenient for the everyday work and/or if you are primarily working on the Global script.
* **Read from / Write to a save file**: This will reach all scripts from any object (even in containers) and will read and write all scripts. This is strongly recommended for the first time to get all existing scripts. And also if you need to update scripts of objects currently inside a container. Since everything happens outside of TTS you need to take care to save the file before and load it afterwards, if it is open in TTS. See **Read/Write from Save Files**.

A state file (`.tts-editor-state.json` beside the project file) remembers, per object, the hash of the script last transferred and whether the object was inside a container. This makes it reliable to distinguish between new and deleted files and also to detect conflicts (i.e. files changed on both sides).

In the **script folder**:

    Global.-1.lua                              the Global script
    Global.-1.xml                              the Global UI
    <Name>.<GUID>.lua                          one file per scripted object (same folder or in "objects_subfolder")
    <Name>.<GUID>.xml                          the object's UI (only for objects that have one)

* The file names will update if any of that information changes (for how the GUID may change see **Double GUIDs** below).
* Other folders of your project are ignored, so notes and other material can live beside the scripts.

# Communication with TTS

Also see [TTS Console Commands](#tts-console-commands).

## Listener

TTS answers on its own connection to port 39998, so the package has to listen there to receive the scripts of a Get, print output, Lua errors; it sends to port 39999. Both can be changed with the settings "listen_port" and "send_port" in case TTS changes them in the future. A separate python process (thread) within Sublime is used for this and has the following modes:
* `"on_demand"`: Started for a Get, Push or Execute. It stops `listener_grace_seconds` afterwards, or at once when 0 (the answer to a Get is always waited for, so it can be checked if the upload was successful).
* `"first_use"`: Started by the first Get, Push, Execute or manual start, then runs until Sublime Text closes.
* `"always"`: Runs from Sublime Text's start on.

Note: Only one program can listen on that port: with another TTS editor tool running, the panel reports that the port is taken and nothing can be received until that tool is closed and the listener restarted.

## In-Game Scripting Editor

When opening the scripting editor for an object in TTS (right-click menu > Scripting > Scripting Editor) it will not open the TTS scripting editor, if its connection port is in use. Instead, it automatically sends out the script to the listener. The package handles this and receives the script and opens it in Sublime. If the object did not have a script so far, an empty tab is opened. Upon saving the correct file name is already suggested and should not be changed.

## TTS Console

Everything TTS reports goes to the TTS console (output panel), a section at the bottom of the Sublime Text window. In order for this to work the **listener** needs to run. Open it with **Tools > Tabletop Simulator > Show TTS Console**. Output from TTS arrives only while the listener is running (see [Listener](#listener)). Escape closes it.

Each line is `[hh:mm:ss] TAG    text`. The tags:
* `PULL`: Scripts requested
* `RECV`: Scripts arrived
* `PUSH`: Save & Play sent
* `XFER`: One line per file a transfer touched: `New:`, `Replaced:`, `Unchanged:`, `Renamed:`, `Removed:`, `Skipped:`, `Orphan:`, `Saved:`, `Uploaded:`, `Twin:`, `Restore:`
* `EXEC`: Lua sent for execution
* `PRINT`: Print output from TTS
* `RETURN`: A value returned by executed Lua
* `SAVED`: TTS saved the game (e.g. auto-save and Save & Play)
* `HIST`: History written
* `SEND`: Custom message sent to TTS arriving in `onExternalMessage` 
* `CUSTOM`: A message the TTS mod sent with `sendExternalMessage`
* `LUAERR`: a Lua error reported by TTS, with the object's GUID; the line ends with `-> file:line` - F4 or a double-click opens the file at that line, include files included
* `INFO`, `WARN`, `ERR`: The package's own statuses (`ERR` means TTS could not be reached or the listener's port is taken).

If the panel is disabled, Lua errors reported by TTS come up in a dialog instead, so they are not missed.

Messages listed in `panel_quiet_messages` (by tag, default `["saved"]`) are written to the panel but never bring it to the front (e.g. this prevents the panel from popping up every few minutes when TTS auto-saves).

## Log File

If enabled (setting `"log"`) the same lines as above are appended to `<log_folder>\log.txt` (relative to the project file). Therefore the listener must run for this too (setting `listener`). The maximum file size can be defined (`log_max_kb`). If this limit is reached the file is renamed to `log.1.txt` and a new log file is created. The API file interface (below) needs the log for its answers and turns it on regardless of the setting.

# Working Safely
    
## Save Mode

Keeping the local script files in sync with TTS is tricky, as TTS does not even provide information, which save file is loaded (the API talks to whatever game is loaded in TTS). If the wrong game is loaded in TTS a push will overwrite (and automatically save) at least the Global script. In addition a GUID is not 100% reliable to identify an object (see below), and the TTS API only provides and accepts scripts for existing objects (not in containers).

Therefore this package offers some methods with safe mode (setting `"safe_mode"`, on by default) to compensate for this. Also read **File Transfer**.

**Save ID**

The first time, scripts are fetched from TTS they are linked to the save file to detect a file transfer when a different save is loaded in TTS. This is done by writing a unique ID as comment line into the `Global.-1.lua` script as first or last line:

`-- Sublime TTS Editor - Unique ID: "#######" - Source: ".../TS_Save_100.json"`

If you **Read from a Save file** the change is immediately written back (and the save file is added as "Source"). If you use **Get** then the save file is not known and the script needs to be uploaded with Save & Play (a dialog asks for confirmation, as the game will be reloaded).

From then on, before a push, the ID of the currently loaded game is compared with the local one. If the IDs do not match, or an ID is missing, a confirmation dialog asks how to proceed.

This also works in the other direction. If downloading scripts from TTS the IDs are compared and if they do not match a confirmation dialog asks for permission. In both directions the history (if enabled) keeps the replaced scripts.

**Double GUIDs**

For TTS, non-existing objects (i.e. inside containers) do not exist as objects (only as data) and thus cannot be directly accessed. Therefore, their GUID is not reliable. It can happen that another object is spawned with the same GUID as one inside a container. If then the container object is taken out, it will be assigned a new GUID (otherwise it will keep it).

This behavior would break a reliable way to sync the local scripts with the objects in TTS. Therefore this package has a built-in safety guard. Whenever files are transferred (by any means) it is checked if there are any double GUIDs (for this the state file (see **File Transfer**) is used, as it also stores whether the object was inside a container).

For this to work, the package needs to know all scripts there are. Therefore you have to use **Read from Save** at least once (as described in the setup procedure).

## History

If history is enabled (setting `"history"`) the history keeps what it replaces in `_history/<yyyy-mm-dd hh-mm-ss> <history type>` beside the project file. The number of history folders kept can be configured (`"history_keep"`). "History type" is:

* `Local (Get)`: The local files a Get overwrote or removed
* `TTS (Upload)`: The files in TTS, which were replaced by a Save & Play (if TTS does not answer within a minute a dialog asks whether to push without it).
* `Local (Read)`: Before a **Read from Save** the current script folder (all files).
* `Local (Push)`: The local files replaced by **Save & Play Current to Selected** (the current file is saved as the selected objects script in the script folder; if this overwrites script files they are saved here).
* `TTS Save`: The **TTS save file (.json)** before it is changed by **Write/Read from Save**, **Replace Resource URL**, **Update Resource URLs**, or **Move Resources to GitHub**. Note: **Read** only changes the file, if `safe_mode` is on and duplicate GUIDs were cleaned up. 

Except for **Read from Save** the folders only hold the changed files. Each folder also has a file `history.json` that lists what happened (`replaced`, `removed`, `created`, or `full`). With it the full state at any point can be reconstructed.

**Save & Play All** on a history folder (side bar) asks:
* *Full State* recreates the script folder as it was before that transfer, from this and the later history folders. The console lists for every file where it came from; objects that do not exist in the game any more are ignored by TTS as always).
* *Present Files* pushes only the files in that folder.

# Images on GitHub

This is an advanced feature and it is recommended that you get familiar with the core functions first. In addition, you should be familiar with [GitHub](https://github.com) and how it works, as you will need to maintain your own repository.

## Introduction

* Custom resources, lime images (cards, tokens, UI assets) are usually uploaded to the Steam cloud. Resources are cached locally and never updated again (TTS does not compare change dates). Therefore, TTS does not offer a replace function and an updated resource has to be uploaded again and gets a new URL. However, exchanging the old URL with the new URL in complex TTS projects can be challenging and sometimes requires to manually edit the save file.
* One alternative is your own server, a web space, or a GitHub repository, which leave all URLs intact and do not require to update any URLs. However, this causes issues with clients, which do not know that a resource has changed, and will only download the new version when the local cache file is deleted.
* The goal of this feature is to have the best of both worlds. Before you decide you should know:

## Steam Cloud

If you want to stay with Steam cloud URLs see the command **Update Resource URLs**, which will help in such cases.
  
## GitHub




* **Steam Cloud**

  * **One way (mostly)**: Since files cannot be uploaded to Steam cloud without a hack this is not supported by the package. Therefore, if you move the images to GitHub this is a **ONE WAY** decision for big projects as the other way can only be done manually!
  * **Available space**: While on Steam cloud each user has 100 GB (in total over all mods), GitHub dislikes repositories over 1 GB, discourage above 5 GB and blocks at 10 GB. In addition you should remember that GitHub is a versioning system, which keeps all old versions, e.g. overwritten images. Thus, the 1 GB can be reached soon, if there are a lot of changes. Note: this can be "reset" from time to time by creating a new repo, moving the images over, deleting the old repo (a deleted repo is more or less the only means to really delete files) and renaming the new to the old, which leaves all links intact. Moving files can be made easy with a git client or the Sublime package [**GitHub Light**](https://github.com/wunditta/sublime-github-light).

## How to Setup

1. It is your choice to maintain GitHub manually over the web interface, with a full blown git client, or with a lightweight Sublime package such as [**GitHub Light**](https://github.com/wunditta/sublime-github-light) (from the same author and therefore both packages work together).
2. *Put you resources into a local folder (optional)*: This is optional but recommended as you will need to store your files locally somewhere anyways.
3. Put the images into a repository:
    * Manually put your images into your repository
    * **Move Resources to GitHub** command of this package, which does all in one flow (from downloading the images from Steam cloud, to upload them to GitHub and to change the URLs in a save file).
4.     
    * (a second repository in the GitHub Light project, e.g. `owner/mod-images`, keeps them beside the mod). The URL of a file is `https://raw.githubusercontent.com/<owner>/<repo>/<ref>/<path>`, where `<ref>` is a branch, a tag or a commit. A branch name (`main`) always serves the latest file but runs into the cache problem above; a tag or a commit hash pins the version and gives a changed image a new URL. GitHub Light's **Moving Tag** is made for that: release the image repository, the tag moves, and the new URL differs from the old one only in the tag.

After a change of the URLs the save file has to follow: **Replace Resource URL…** lists the resource URLs found in the save (card faces and backs, custom images and models, UI assets), takes the new URL for the chosen one and replaces every occurrence (the save goes to `_history` as `Save (URL)` first). TTS must not have the save open while it is rewritten, or must reload it afterwards. Private repositories do not work for this: TTS downloads without a token, so the image repository has to be public.


**Moving the images**: **Move Resources to GitHub…** picks the save file (the last used one or a chosen one), lists its Steam cloud URLs and asks for the local folder: the repo folders of the GitHub Light project (and those in `resource_folders`) or "NEW Folder…" with the system's dialog. Every file is downloaded there as `<name>-<key>.<ext>`: the name of the object holding the URL (its GUID when it has none; two objects with the same name become `Card` and `Card 2`), the key without `URL` (`Custom Mat-Image`, `Deck-Face`, `Deck-Back`; a plain `URL` key, as for UI assets, gives only the name) and the extension from the file's content. A `resources.json` in the folder records the Steam URL of every downloaded file (merged with an existing one); it is committed with the images and is what Update Resource URLs uses to find them. The first file that exists already asks Overwrite All / Skip All / Cancel, for all such files (Skip keeps the files and still points the URLs at them, Cancel leaves the save unchanged). Nothing else is changed yet: a dialog reports the downloads (and how many failed; those keep their Steam URL and are taken by the next run) and asks how to go on. *Commit*: GitHub Light commits the folder - a folder that is no repository of the project yet is added first with **Add Repository…** (token, owner, repository, the folder preset) - and the save is updated once the commit went through. *Enter Repo*: you type `owner/repo` (checked on GitHub; a repository not found there can still be taken with Proceed), the save is updated and the upload is yours. *Cancel*: the files stay, the save is untouched. The URLs become `https://raw.githubusercontent.com/<owner>/<repo>/<branch>/<path>?v=1` (the path relative to the repo folder, the branch from the GitHub Light entry, else `main`; in release mode without `?v=`), a copy of the save goes to `_history` as `Save (URL)`, and the hashes are recorded for Update Resource URLs.

**Downloading only**: **Download from Steam Cloud…** is the first half of Move - save, folder, downloads, `resources.json` - and leaves the save file alone. Commit the files yourself, then run Update Resource URLs…, which turns the Steam URLs into GitHub URLs.

**Updating the URLs**: **Update Resource URLs…** points the save file to GitHub, for both kinds of URL in it. Raw GitHub URLs of the chosen repository get a new version when their file changed since the last update (the package keeps the hashes in `.tts-editor-state.json`); Steam cloud URLs are looked up in the `resources.json` files of the repository and, when the file is there, become `…/<repo>/<branch>/<path>?v=1`. The repository is the one of the save's GitHub URLs; with Steam URLs in the save (or several repositories) a list offers the repositories found in the save, the project's repositories and "OTHER Repository…" (typed `owner/repo`). The local folder is preferred when one is known; without one the repository is read from GitHub - its file hashes tell what changed and the `resources.json` files are fetched - so a public repository of someone else works too (no token, 60 API calls an hour). Steam URLs not found in the repository are listed in the console (`Not found:`), and the command offers to look them up in another repository (the same list again); what is found joins the run. In the end one dialog sums up: "updated successfully" with the count, "updated partly" with the counts of updated and missing URLs (after asking whether to update partly or leave the save unchanged), or "No resources changed and no URLs … were updated". The project setting `github_resource_version` decides the version scheme:

* `"v"` (default, any prefix): the changed files get `?v=n+1` (`?v=1` when there was none; the first run has no hashes yet and offers to bump every file). With a local folder of a GitHub Light repository the command asks whether the repository is committed first (Commit / Save only / Cancel); after *Commit* the URLs are updated once the commit went through.
* `"release"`: the URLs of the repository get the tag of a release. The command asks whether the last changes are committed and released, fetches the tags of the (public) repository from GitHub and lets you choose one; every URL of the repository then uses that tag as `<ref>`, converted Steam URLs too. Use the full version tag (`v1.2.3`), not the moving tag (`v1`), as the latter keeps its name and the URLs would not change.

In both cases the save file is picked as usual, a copy of it goes to `_history` as `Save (URL)`, the console lists every changed URL (`Updated:`), and the save has to be reloaded in TTS afterwards.

GNU General Public License v3.0 or later - see LICENSE. Issues and suggestions: https://github.com/wunditta/sublime-tabletop-simulator-editor/issues

# API

With `"file_interface": true` another program - a build script, an AI assistant - can drive TTS through files while Sublime Text has the project open. Commands and answers live in `<file_interface_folder>/` (default `_bridge`), the log in `<log_folder>/log.txt`, both relative to the folder holding the project file (see "Log File" above):

    outbox/     command files you drop here; each is carried out and deleted (a file that does not parse as JSON
                is renamed to *.json.bad after 30 s)
    inbox/      where "getScripts" writes the scripts of the loaded save (the project's files stay untouched)
    log.txt     in the log folder: every line of the TTS output panel, appended: "[hh:mm:ss] TAG    text"

A command file is one JSON object with a `cmd` field; files are processed in name order, so number them (`001_get.json`, `002_push.json`). Commands:

| command | fields | effect |
|---|---|---|
| `{"cmd": "getScripts"}` | - | asks TTS for all scripts; they arrive in `inbox/` as `Global.-1.lua`, `Global.-1.xml`, `<Name>.<GUID>.lua` and `.xml` (log: `PULL`, then `RECV` with the count; a script with include blocks is written merged, how its parts relate to the project's files is logged) |
| `{"cmd": "saveAndPlay"}` | - | pushes every script file of the script folder (script and UI of each object together, includes merged; a missing include file is reported as `ERR` and nothing is pushed) and TTS reloads the save; the save-id dialog is skipped, the log says so (`PUSH`); with history enabled the scripts TTS runs are fetched into a history folder first |
| `{"cmd": "exec", "guid": "-1", "script": "print(1)"}` | `script`; `guid` optional, default `"-1"` = Global | runs the Lua in Global or in the object with that GUID; `print` output arrives as `PRINT` lines, errors as `LUAERR` |
| `{"cmd": "custom", "payload": {...}}` | `payload`: any JSON | delivered to the mod's `onExternalMessage(payload)` |

After a push the package compares the script list TTS reports after the reload with what was sent and logs the result (`INFO push verified`, or `WARN push result: ...` naming objects whose script TTS did not take because they are not loose in the scene, or scripts that differ). In Sublime this also comes up as a dialog unless `"report_push_result"` is false.

The listener is started for every command that expects an answer, according to the `"listener"` setting. Log tags: `PULL`, `RECV`, `PUSH`, `EXEC`, `SEND`, `HIST`, `PRINT` (TTS print output), `LUAERR` (a Lua error, with the GUID), `CUSTOM` (a message the mod sent with `sendExternalMessage`), `RETURN`, `SAVED`, `INFO`, `WARN`, `ERR`.

## Protocol AI Assistants

What a program (or an AI assistant with file access) needs to know to drive TTS through this interface:

1. Sublime Text must be running with the project open and `"file_interface": true` in its settings; TTS must be running with the save loaded. Nothing else is needed - no helper process.
2. Paths, relative to the folder holding the project file: commands go to `_bridge/outbox/`, downloaded scripts to `_bridge/inbox/` (`file_interface_folder` may name another folder than `_bridge`), results to `log.txt` in the log folder (`log_folder`; by default that folder itself).
3. Write a command file in one step - or write it under another name or elsewhere and rename it into `outbox/` - so the poller (once a second) never reads a half-written file. One JSON object per file, UTF-8, `.json` extension. Number the files when order matters (`001_get.json`, `002_push.json`); they are processed in name order and deleted once carried out. A file that is still there after a few seconds was not processed: Sublime is not running, the project is not open, or the interface is off.
4. Read results from `log.txt`: it is append-only, so remember the last line you saw and read what follows. Every line is `[hh:mm:ss] TAG    text`. The command is echoed first (`PULL`, `PUSH`, `EXEC`, `SEND`), then what TTS answers: `PRINT` for each print() line, `RETURN`/`CUSTOM` for values the mod sends back, `LUAERR` for a Lua error (with the object's GUID), `RECV` when scripts arrived, `SAVED` when TTS saved the game (a Save & Play has saved and starts to reload; the mod's own onLoad prints follow), `INFO`/`WARN`/`ERR` for the package's own notes. Expect `PRINT` lines of an `exec` within a second; a `getScripts` answer within a few seconds; a Save & Play reload may take from seconds to a minute depending on the save.
5. To change scripts: edit the files in the script folder (never the copies in `inbox/`), then `saveAndPlay`. To inspect the live state of the game, `exec` a Lua snippet that prints what you need. To read the scripts TTS runs, `getScripts` and read `inbox/`. Keep in mind that `exec` runs in the game: a snippet that moves or destroys objects does exactly that.
6. Failure signs: `ERR` lines (TTS not reachable, port taken), `LUAERR` lines after a push (the pushed script has an error), `WARN push result` (an object file whose object is not in the scene, or a script TTS runs differently), a command file that is not deleted (see 3).
