"""
Tabletop Simulator Editor - the TTS External Editor API for Sublime Text 3 and 4.

Copyright (C) 2026 wunditta (https://github.com/wunditta/tabletop-simulator-editor)

This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public
License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later
version. It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied
warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details
(the LICENSE file, or https://www.gnu.org/licenses/).

Talks to Tabletop Simulator directly:
  sends on   127.0.0.1:39999   (Get Lua Scripts, Save & Play, Execute Lua)
  listens on 127.0.0.1:39998   (TTS answers on its own connection: scripts, print output, errors)

Files (in the script folder; subfolders are ignored unless "objects_subfolder" names one):
  Global.-1.lua, Global.-1.xml      the Global script and its UI
  <Name>.<GUID>.lua                 one file per scripted object

Settings come from the project file ("settings": {"tts_editor": {...}}) first, then from the
package settings (Tabletop Simulator Editor.sublime-settings).
"""

import sublime
import sublime_plugin

import json
import os
import re
import shutil
import socket
import tempfile
import threading
import time
import uuid
import webbrowser
import urllib.request
import urllib.parse

TTS_PORT = 39999          # TTS listens here (defaults; "send_port" / "listen_port" override them)
LISTEN_PORT = 39998       # TTS sends here
SETTINGS_FILE = "Tabletop Simulator Editor.sublime-settings"
PANEL = "tts"
GLOBAL_LUA = "Global.-1.lua"
GLOBAL_XML = "Global.-1.xml"
# <Name>.<GUID>.lua for every object, inside or outside a container (the "virt" group accepts the names an earlier
# version gave objects inside containers, "(in <GUID>)"; they are renamed at the next Read from Save)
OBJECT_RE = re.compile(r"^(.+)\.([0-9a-fA-F]{6})(?P<virt>\((?:\d+ )?in [0-9a-fA-F]{6}\))?\.(?P<ext>lua|xml)$")
# Global's id line (safe_mode): -- Sublime TTS Editor - Unique ID: "<id>" [(replaces "<old>")] [- Source: "<save file>"]
# "replaces": a Get took this id over from the game; the other side still has <old> (or none) and matches once more.
# The old form "tts-editor-id: <id>" is still read. Object scripts carry no id (an earlier version's line is removed).
ID_LINE = '-- Sublime TTS Editor - Unique ID: "%s"'
ID_RE = re.compile(r'(?:Unique ID: "|tts-editor-id:[ \t]*)([\w-]+)')
REPLACES_RE = re.compile(r'\(replaces "([\w-]*)"\)')
SAVE_PATH_RE = re.compile(r'Source: "(.+?)"')
OBJ_ID_RE = re.compile(r'^.*(?:Object ID: "|tts-editor-obj:[ \t]*)[\w-]+.*\n?', re.M)
STATE_FILE = ".tts-editor-state.json"   # beside the project file: per GUID the container at the last Read, the hash as last transferred
HISTORY_DIR = "_history"
HISTORY_MANIFEST = "history.json"
STAMP_RE = re.compile(r"^\d{4}-\d\d-\d\d \d\d-\d\d-\d\d")
RESULT_RE = r"-> (.+):(\d+)$"

DEFAULTS = {
    "script_folder": "",
    "objects_subfolder": "",
    "promote_script_folder": False,
    "promoted_folder_badge": "\u2605",
    "saves_folder": "%USERPROFILE%/Documents/My Games/Tabletop Simulator/Saves",
    "add_tts_folder_to_project": False,
    "listener": "on_demand",
    "save_used_on_build": False,
    "report_push_result": True,
    "listener_grace_seconds": 30,
    "safe_mode": True,
    "history": False,
    "history_keep": None,
    "confirm_get": True,
    "show_panel_on_output": True,
    "file_interface": False,
    "file_interface_folder": "_bridge",
    "send_port": None,
    "listen_port": None,
    "log_max_kb": 1024,
    "log": False,
    "log_folder": "",
    "panel_quiet_messages": ["saved"],
    "include_paths": "?; ?.lua",
    "include_allow_merged_edit": False,
    "include_save_merged_or_split": "ask",
    "include_auto_save_modules": False,
    "include_warn_on_function_override": True,
    "goto_doc_online_baseurl": "",
    "goto_doc_online_search": "",
    "goto_doc_folders": [],
    "goto_doc_tts_api": "https://api.tabletopsimulator.com/",
    "goto_no_tts_doc_manual": "",
    "goto_doc_lua_manual": "https://www.lua.org/manual/5.2/manual.html",
    "highlight_color": [1, 0, 1],
    "github_resource_version": "v",
    "resource_folders": {},
}


def port(window, key, default):
    v = setting(window, key)
    try:
        return int(v) if v else default
    except (TypeError, ValueError):
        return default

_listener = None           # Listener thread
_deadline = 0.0            # on_demand: when the listener may stop
_waiters = []              # [(messageID, callback)] one-shot consumers of incoming messages
_known_guids = {}          # guid -> name as of the last Get
_incoming = {"folder": None, "suffix": "", "only": None, "after": None, "selected": 0}   # where incoming scripts go (None = script folder); only: GUIDs for a history fetch; after: callback(written paths)
_logfiles = set()          # file interface: log files that mirror the panel
_poller_running = False
_expecting = 0             # answers to a Get still outstanding (keeps an on-demand listener alive)
_after_reload = []         # console: lines to run once the game has reloaded ("revert <code>")


# ------------------------------------------------------------------ settings --

def setting(window, key):
    """Project setting ("settings": {"tts_editor": {...}}), else package setting, else default."""
    if window is not None:
        pd = window.project_data() or {}
        proj = (pd.get("settings") or {}).get("tts_editor") or {}
        if key in proj:
            return proj[key]
    s = sublime.load_settings(SETTINGS_FILE)
    if s.has(key):
        return s.get(key)
    return DEFAULTS.get(key)


def has_setting(window, key):
    """is the key set explicitly (project file or settings file), not just a default?"""
    if window is not None:
        proj = ((window.project_data() or {}).get("settings") or {}).get("tts_editor") or {}
        if key in proj:
            return True
    return sublime.load_settings(SETTINGS_FILE).has(key)


def script_folder(window):
    """The configured folder; without one, the project's first folder."""
    f = setting(window, "script_folder")
    if f:
        f = os.path.expandvars(os.path.expanduser(f))
        if not os.path.isabs(f) and window is not None and window.project_file_name():
            f = os.path.join(os.path.dirname(window.project_file_name()), f)
        return os.path.normpath(f)
    if window is not None and window.folders():
        return os.path.normpath(window.folders()[0])
    return None


def objects_folder(window, base):
    sub = setting(window, "objects_subfolder") or ""
    return os.path.normpath(os.path.join(base, sub)) if sub else base


# ------------------------------------------------------------------- helpers --

def safe_name(name):
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", name or "").strip("_")
    return name[:50] or "unnamed"


def read_text(path):
    with open(path, "rb") as f:
        data = f.read()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8")


def write_text(path, text):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))


def xfer(kind, name):
    """One transfer line in the TTS console: "new:        Loose.aaaaaa.lua" (kinds: new, replaced, renamed, removed,
    skipped, orphan, uploaded, twin); unchanged files get no line."""
    log("XFER", "%-10s %s" % (kind[:1].upper() + kind[1:] + ":", name))


def rel_name(window, path):
    """A file's name for the console: relative to the script folder."""
    base = script_folder(window)
    try:
        return os.path.relpath(path, base).replace(os.sep, "/") if base else os.path.basename(path)
    except ValueError:
        return os.path.basename(path)


def put_file(window, path, text, hist=None, named=False):
    """write_text with a transfer line: New / Replaced - and Unchanged when named (the command's targets were named,
    so every one is listed). hist: the history folder that keeps the replaced file (Hist)."""
    if os.path.isfile(path):
        if read_text(path) == text:
            if named:
                xfer("unchanged", rel_name(window, path))
            return "unchanged"
        if hist is not None:
            hist.replaced(path)
        write_text(path, text)
        xfer("replaced", rel_name(window, path))
        return "replaced"
    else:
        if hist is not None:
            hist.created(path)
        write_text(path, text)
        xfer("new", rel_name(window, path))
        return "new"


def state_name(window, st, files=None):
    """The console name of a script state: its file relative to the script folder (files: {guid: path}), else
    <Name>.<GUID>.lua (Global.-1.lua for Global)."""
    guid = str(st.get("guid"))
    if guid == "-1":
        return GLOBAL_LUA
    path = (files or {}).get(guid.lower())
    return rel_name(window, path) if path else "%s.%s.lua" % (safe_name(st.get("name") or ""), guid)


def stamp():
    return time.strftime("%Y-%m-%d %H-%M-%S")


OWN_TAGS = ("INFO", "WARN", "ERR", "RECV", "PULL", "PUSH", "HIST", "XFER", "EXEC", "SEND", "SAVED")


def log(tag, text, quiet=False):
    """A line in the TTS output panel (on the main thread). The package's own lines start with a capital; what TTS
    prints (PRINT, LUAERR, CUSTOM, RETURN) is left as it is. quiet: written, but the panel is not raised - for a line
    right before an overlay opens, which a panel appearing would close."""
    if tag in OWN_TAGS and text and text[0].islower():
        text = text[0].upper() + text[1:]

    def do():
        window = sublime.active_window()
        if window is None:
            return
        panel = get_panel(window)
        prefix = "[%s] %-6s " % (time.strftime("%H:%M:%S"), tag)
        line = prefix + text + "\n"
        if "\n" in text.rstrip("\n"):                      # several lines (a table from log, a stack trace): below the prefix
            line = prefix.rstrip() + "\n" + text.rstrip("\n") + "\n"
        for lf in list(_logfiles):            # file interface: the same line into its log file
            try:
                cap = setting(window, "log_max_kb")
                if isinstance(cap, (int, float)) and cap > 0 and os.path.isfile(lf) and os.path.getsize(lf) > cap * 1024:
                    old = os.path.splitext(lf)[0] + ".1.txt"      # log.txt -> log.1.txt (one generation kept)
                    if os.path.exists(old):
                        os.remove(old)
                    os.rename(lf, old)
                d = os.path.dirname(lf)
                if d and not os.path.isdir(d):
                    os.makedirs(d)
                with open(lf, "ab") as f:
                    f.write(line.encode("utf-8"))
            except (IOError, OSError):
                pass
        panel_write(panel, line)
        quiet_tags = [str(q).lower() for q in (setting(window, "panel_quiet_messages") or [])]
        show = setting(window, "show_panel_on_output")
        active = sublime.active_window()
        if show and not quiet and tag.lower() not in quiet_tags and active is not None and active.id() == window.id():   # never a background window
            window.run_command("show_panel", {"panel": "output." + PANEL})
            if isinstance(show, (int, float)) and not isinstance(show, bool) and show > 0:
                arm_hide(window, show)                   # a number: hide again that many seconds after the last line
    sublime.set_timeout(do, 0)


def flow(on):
    """on: a flow of dialogs, quick panels and inputs begins - the panel's hide timer waits meanwhile, since hiding the panel
    would close the open overlay (seen as a cancel). off: the timer runs again."""
    _flow_quiet[0] = bool(on)


def arm_hide(window, seconds):
    """The panel hides seconds after the last line - or the last key pressed on its console line (TtsConsoleTyping)."""
    _hide_at[0] = time.time() + seconds

    def hide():
        if time.time() < _hide_at[0] - 0.05 or window.active_panel() != "output." + PANEL:
            return
        if _flow_quiet[0]:                                 # an overlay may be open: hiding would close it - later
            return sublime.set_timeout(hide, 1000)
        active = sublime.active_window()
        if active is None or active.id() != window.id():   # another window has the focus: hiding would take it - later
            return sublime.set_timeout(hide, 2000)
        window.run_command("hide_panel", {"panel": "output." + PANEL})
    sublime.set_timeout(hide, int(seconds * 1000) + 100)


class TtsConsoleTyping(sublime_plugin.EventListener):
    """Typing on the console line restarts the panel's hide timer (show_panel_on_output as a number)."""

    def touched(self, view):
        if not view.settings().get("tts_console"):
            return
        w = view.window() or sublime.active_window()
        show = setting(w, "show_panel_on_output")
        if isinstance(show, (int, float)) and not isinstance(show, bool) and show > 0:
            arm_hide(w, show)

    def on_modified(self, view):
        self.touched(view)

    def on_selection_modified(self, view):               # cursor keys, clicks
        self.touched(view)

    def on_activated(self, view):                        # the console line gets the focus
        self.touched(view)


PROMPT = ""                # the console line at the end of the panel: the "> " is drawn by the phantom in front of it


def get_panel(window):
    """The TTS output panel; created with the console prompt as its last line."""
    panel = window.find_output_panel(PANEL)
    if panel is None:
        panel = window.create_output_panel(PANEL)
        st = panel.settings()
        st.set("word_wrap", True)
        st.set("gutter", False)
        st.set("scroll_past_end", False)
        st.set("result_file_regex", RESULT_RE)     # "-> file:line" at the end of a line: F4 / double-click opens it
        st.set("tts_console", True)                # Enter on the prompt line sends it (Default.sublime-keymap)
        st.set("auto_complete", False)
        panel.run_command("append", {"characters": PROMPT})
    panel.set_read_only(False)                     # the console line must take input (an older version left it read-only)
    draw_prompt_switch(panel)
    return panel


_revert_before = [False]   # console switch "Revert before": every line sent reloads the save first
REVERT_PHANTOM = "tts_revert_before"


def draw_prompt_switch(panel):
    """The "Revert before" checkbox in front of the prompt line (a phantom; a click toggles it)."""
    panel.erase_phantoms(REVERT_PHANTOM)
    pr = prompt_region(panel)
    if pr is None:
        return
    html = ('<body><a href="toggle" style="text-decoration: none; color: var(--foreground);">%s Revert before</a>&nbsp; &gt;&nbsp;</body>'
            % ("\u2612" if _revert_before[0] else "\u2610"))
    panel.add_phantom(REVERT_PHANTOM, sublime.Region(pr.begin()), html, sublime.LAYOUT_INLINE, lambda href: toggle_revert_before(panel))


def toggle_revert_before(panel=None):
    _revert_before[0] = not _revert_before[0]
    sublime.status_message("TTS console: Revert before %s" % ("on" if _revert_before[0] else "off"))
    if panel is None:
        w = sublime.active_window()
        panel = w.find_output_panel(PANEL) if w else None
    if panel is not None:
        draw_prompt_switch(panel)


def prompt_region(panel):
    """The last line of the panel: the console prompt with whatever was typed (the prompt mark is a phantom, so the
    line holds the input only)."""
    return panel.line(panel.size())


def panel_write(panel, text):
    """Appends output above the prompt line (what was typed on it stays), keeps the end in view."""
    panel.set_read_only(False)
    pr = prompt_region(panel)
    if pr is None:
        panel.run_command("append", {"characters": text + PROMPT, "scroll_to_end": True})
    else:
        panel.run_command("tts_panel_insert", {"point": pr.begin(), "text": text})
    draw_prompt_switch(panel)
    panel.show(panel.size())


class TtsPanelInsertCommand(sublime_plugin.TextCommand):
    def run(self, edit, point, text):
        self.view.insert(edit, point, text)


_errors = []               # Lua errors collected for one dialog when the panel is not shown automatically
_hide_at = [0.0]           # show_panel_on_output as a number: when the panel may be hidden again
_flow_quiet = [False]      # a flow of dialogs, quick panels and inputs is open: the panel is not hidden meanwhile


def report_error(err):
    """With show_panel_on_output off the panel stays hidden, so Lua errors are brought up in a dialog instead
    (collected for a second, one dialog for all of them - a reload can report several at once)."""
    if setting(sublime.active_window(), "show_panel_on_output"):
        return
    _errors.append(err)
    if len(_errors) > 1:
        return
    def show():
        errs = list(_errors)
        del _errors[:]
        text = "Tabletop Simulator reports %d Lua error(s):\n\n%s" % (len(errs), "\n\n".join(e[:400] for e in errs[:5]))
        if len(errs) > 5:
            text += "\n\n... and %d more (see the TTS output panel)" % (len(errs) - 5)
        info_dialog(text)
    sublime.set_timeout(show, 1000)


def send(payload):
    """One JSON message to TTS. True when delivered."""
    data = json.dumps(payload).encode("utf-8")
    try:
        sock = socket.create_connection(("127.0.0.1", port(sublime.active_window(), "send_port", TTS_PORT)), timeout=3)
        try:
            sock.sendall(data)
        finally:
            sock.close()
        return True
    except (socket.error, OSError) as e:
        msg = "cannot reach Tabletop Simulator on port %d - is the game running with a save loaded? (%s)" % (port(sublime.active_window(), "send_port", TTS_PORT), e)
        log("ERR", msg)
        info_dialog("" + msg)
        return False


def wait_for(message_id, callback, timeout, on_timeout, match=None):
    """Call callback(msg) on the main thread for the next message with this id (and match(msg) true, when given),
    or on_timeout() after timeout seconds."""
    entry = [message_id, callback, match]
    _waiters.append(entry)

    def expire():
        if entry in _waiters:
            _waiters.remove(entry)
            on_timeout()
    sublime.set_timeout(expire, int(timeout * 1000))


# ------------------------------------------------------------------ incoming --

def save_incoming_scripts(states, window, only=None):
    """Write the script states TTS sent: into the script folder, or into a history folder with a suffix. only: a set of
    GUIDs (Get Lua Scripts from Selected) - other objects are left alone."""
    global _known_guids
    hist, suffix, after, selected = _incoming["folder"], _incoming["suffix"], _incoming["after"], _incoming["selected"]
    if hist and _incoming["only"] is not None and only is None:
        only = _incoming["only"]                           # a history fetch before a push: the pushed objects only
    _incoming["folder"], _incoming["suffix"], _incoming["only"], _incoming["after"], _incoming["selected"] = None, "", None, None, 0
    named = only is not None and not hist                  # named targets: every one gets its line
    written = []
    expect_answer(-1)
    base = hist or script_folder(window)
    if not base:
        log("ERR", "no script folder - open a project with a folder or set \"script_folder\"")
        return
    objdir = base if hist else objects_folder(window, base)
    where = id_mode(window)
    for st in states:                                      # an earlier version's object id lines: gone wherever they turn up
        if str(st.get("guid", "")) != "-1" and st.get("script"):
            st["script"] = strip_obj_ids(st["script"])
    project_id, loaded_id = "", ""
    if not hist:
        local = os.path.join(base, GLOBAL_LUA)
        existing = folder_script_files(window)
        h = Hist.make(window, base, "Local (Get)") if existing else None
        has_global = any(str(s.get("guid", "")) == "-1" for s in states)
        if where is not None and os.path.isfile(local) and has_global:   # without Global (a single object pushed from the game) there is nothing to compare
            # the reverse check: does the loaded TTS file belong to this project? Otherwise a Get would overwrite the wrong scripts
            received = next((s.get("script") or "" for s in states if str(s.get("guid", "")) == "-1"), "")
            loaded_id, local_ids = text_id(received), text_ids(read_text(local))
            project_id = local_ids[0]
            if loaded_id not in local_ids:
                text = (QUESTION_GET + "\n\nLoaded file: %s\nThis project: %s" % (loaded_id or "no id yet", project_id or "no id yet"))
                if h is not None:
                    text += "\n\nThe replaced scripts are kept in the history (%s)." % HISTORY_DIR
                text += "\n\nGo ahead and overwrite?"
                if not sublime.ok_cancel_dialog(text, "Overwrite"):
                    log("INFO", "Get cancelled - id %s loaded, project has %s; nothing written" % (loaded_id or "none", project_id or "none"))
                    return
        if where is not None and not get_safety_checks(window, states, objdir, only):
            return
    else:
        h = None
    count, known, pending = 0, {}, []
    done = {"new": 0, "replaced": 0, "unchanged": 0, "empty": 0}
    inbox = bool(hist) and os.path.basename(hist) == "inbox"
    by_guid = files_by_guid(window) if not hist else {}
    state = load_state(window) if (not hist and where) else None
    for s in states:
        guid, name = str(s.get("guid", "")), str(s.get("name", ""))
        known[guid] = name
        if only is not None and guid not in only:
            continue
        script, ui = s.get("script") or "", s.get("ui") or ""
        if guid == "-1":
            fn, folder = "Global.-1%s.lua" % suffix, base
            if s.get("ui") is not None:
                if hist:
                    write_text(os.path.join(base, "Global.-1%s.xml" % suffix), ui)
                else:
                    put_file(window, os.path.join(base, GLOBAL_XML), ui, h, named)
                    written.append(os.path.join(base, GLOBAL_XML))
        else:
            if not script.strip() and not ui.strip():
                done["empty"] += 1               # object without script and UI
                if named:
                    xfer("no script", "%s (%s)" % (name, guid))
                continue
            fn, folder = "%s.%s%s.lua" % (safe_name(name), guid, suffix), objdir
            if not hist:
                old = by_guid.get(guid.lower())            # the object's file under an earlier name (or the old "(in ...)" form)
                if old and os.path.normcase(old) != os.path.normcase(os.path.join(objdir, fn)):
                    if h is not None:
                        h.removed(old)
                        if os.path.isfile(partner_file(old)):
                            h.removed(partner_file(old))
                    if rename_script_files(old, os.path.join(objdir, fn)):
                        xfer("renamed", "%s -> %s" % (rel_name(window, old), fn))
                        if h is not None:
                            h.created(os.path.join(objdir, fn))
            if ui.strip():
                if hist:
                    write_text(os.path.join(objdir, "%s.%s%s.xml" % (safe_name(name), guid, suffix)), ui)
                else:
                    put_file(window, os.path.join(objdir, "%s.%s.xml" % (safe_name(name), guid)), ui, h, named)
                    written.append(os.path.join(objdir, "%s.%s.xml" % (safe_name(name), guid)))
            elif not hist and os.path.isfile(os.path.join(objdir, "%s.%s.xml" % (safe_name(name), guid))):
                if h is not None:
                    h.removed(os.path.join(objdir, "%s.%s.xml" % (safe_name(name), guid)))
                os.remove(os.path.join(objdir, "%s.%s.xml" % (safe_name(name), guid)))
                xfer("removed", rel_name(window, os.path.join(objdir, "%s.%s.xml" % (safe_name(name), guid))))
        path = os.path.join(folder, fn)
        if not hist and has_includes(script):
            pending.append((path, script))          # split and compared with the saved parts after this loop
        elif hist:
            write_text(path, script)
        else:
            r = put_file(window, path, script, h, named)
            done[r] += 1
            if inbox and has_includes(script):      # file interface: the comparison goes to the log
                report_split(window, os.path.join(base_project_folder(window, guid), fn), script)
        if not hist:
            written.append(path)
        if state is not None:
            state["objects"][guid] = {"hash": script_hash(script), "container": None, "name": safe_name(name) if guid != "-1" else "Global"}
        count += 1
    if not suffix:
        _known_guids = known
    if hist:
        log("RECV", "%d scripts written to %s" % (count, os.path.relpath(base, script_folder(window) or base)))
    elif named:                                            # the selection: every object accounted for
        missing = [g for g in only if g not in known]
        for g in missing:
            xfer("not sent", "%s (TTS did not deliver it: no script, inside a container, or gone)" % g)
        if pending:                                        # every object has its own line; a summary only for the includes note
            log("RECV", "%d of the scripts carry includes, see below" % len(pending))
    else:
        changed = done["new"] + done["replaced"]
        log("RECV", "%d scripts received for %d objects: %d written, %d unchanged%s" % (
            count, len(known), changed, done["unchanged"], " - %d with includes, see below" % len(pending) if pending else ""))
    if pending:
        resolve_splits(window, pending, hist=h, named=named)
    if h is not None:
        h.finish()
    if not hist:
        gpath = os.path.join(base, GLOBAL_LUA)
        if where is not None and os.path.isfile(gpath) and (only is None or "-1" in only):
            new_id = ensure_file_id(gpath, window)
            if project_id and new_id != project_id:        # the id changed hands: the other side matches once more with the old one
                write_text(gpath, rewrite_id_line(read_text(gpath), replaces=project_id))
                if state is not None:
                    state["objects"]["-1"]["hash"] = script_hash(read_text(gpath))
        if state is not None:
            save_state(window, state)

        def open_global():
            w = sublime.active_window()
            if w is not None:
                w.run_command("refresh_folder_list")
                if os.path.isfile(gpath) and (only is None or "-1" in only):
                    w.open_file(gpath)
        sublime.set_timeout(open_global, 0)
        if after is not None:
            sublime.set_timeout(lambda: after([p for p in written if os.path.isfile(p)]), 50)


def bring_to_front(window):
    """Sublime's window over the game (Windows only: the Win32 SetForegroundWindow, with the Alt tap that makes
    Windows allow it from a background process; restored when minimised). Nothing on other platforms."""
    if os.name != "nt" or window is None or not hasattr(window, "hwnd"):
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = window.hwnd()
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)                     # SW_RESTORE
        user32.keybd_event(0x12, 0, 0, 0)                  # Alt down ...
        user32.SetForegroundWindow(hwnd)
        user32.keybd_event(0x12, 0, 2, 0)                  # ... and up: Windows then accepts the foreground change
    except Exception as e:
        log("WARN", "could not bring the window to the front: %s" % e)


def pushed_from_game(states, window):
    """An object's script sent by "Scripting Editor" in the game (the API's push, messageID 0): written and opened like
    Get Scripts from Selected. An object without a script gets an unsaved tab named <Name>.<GUID>.lua on the objects
    folder, so Ctrl+S proposes the right file; nothing is written until then."""
    if window is None or not is_tts_project(window) or not states:
        return
    base = script_folder(window)
    if not base or not script_folder_ok(window):
        return
    log("INFO", "Starting Scripting Editor (pushed from TTS)...")
    scripted = [st for st in states if (st.get("script") or "").strip() or (st.get("ui") or "").strip()]
    for st in states:
        if st in scripted:
            continue
        guid, name = str(st.get("guid", "")), safe_name(st.get("name") or "")
        folder = base if guid == "-1" else objects_folder(window, base)
        fn = GLOBAL_LUA if guid == "-1" else "%s.%s.lua" % (name, guid)
        if os.path.isfile(os.path.join(folder, fn)):       # a local file exists although the object has no script: open it
            xfer("no script", "%s (%s) - the local file is opened" % (name, guid))
            window.open_file(os.path.join(folder, fn))
            continue
        xfer("no script", "%s (%s) - an empty tab, Ctrl+S saves it as %s" % (name, guid, fn))
        v = window.new_file()
        v.set_name(fn)
        v.settings().set("default_dir", folder)
        v.assign_syntax("Packages/Lua/Lua.sublime-syntax")
        window.focus_view(v)
        bring_to_front(window)
    if scripted:
        only = set(str(st.get("guid", "")) for st in scripted)

        def opened(paths):
            for p in paths:
                window.open_file(p)
            bring_to_front(window)
        _incoming["after"] = opened
        _incoming["selected"] = len(states)
        save_incoming_scripts(scripted, window, only=only)


def get_safety_checks(window, states, objdir, only):
    """safe_mode, before a Get writes: (1) a loose object whose GUID the state knows as contained: taken out of its bag
    when the script is the one recorded, else an unresolvable clash (the dialog recommends the way out); (2) a file
    changed locally since the last transfer that the game delivers differently: a diff tab and Skip / Overwrite per file.
    Skipped objects are removed from states. True = go on."""
    state = load_state(window)
    objects = state.get("objects") or {}
    clashes = []
    for st in states:
        guid = str(st.get("guid", ""))
        if guid == "-1" or (only is not None and guid not in only):
            continue
        entry = objects.get(guid)
        if entry and entry.get("container") and entry.get("hash") != script_hash(st.get("script") or ""):
            clashes.append("%s (%s): recorded inside %s" % (st.get("name") or "", guid, entry.get("container")))
    if clashes:
        text = ("Unresolvable: %d loose objects carry the GUID of an object that was inside a container at the last Read, "
                "with a different script - the files would mix two objects:\n\n%s\n\nRecommended: Cancel, push your own changed "
                "files, save the game in TTS, Read Scripts from Save File, reload the game.\n\nOverwrite anyway?"
                % (len(clashes), "\n".join(clashes[:12]) + ("\n..." if len(clashes) > 12 else "")))
        if not sublime.ok_cancel_dialog(text, "Overwrite anyway"):
            log("INFO", "Get cancelled - GUID clash: %s" % "; ".join(clashes))
            return False
    by_guid = files_by_guid(window)
    base = script_folder(window)
    skipped = set()
    for st in states:
        guid = str(st.get("guid", ""))
        if only is not None and guid not in only:
            continue
        path = os.path.join(base, GLOBAL_LUA) if guid == "-1" else by_guid.get(guid.lower())
        entry = objects.get(guid)
        if not path or not os.path.isfile(path) or not entry or not entry.get("hash"):
            continue
        local = read_text(path)
        received = st.get("script") or ""
        if script_hash(local) == entry["hash"] or norm_script(local) == norm_script(received):
            continue                                       # unchanged here, or the same text anyway
        diff_tab_text(window, os.path.basename(path), unified_lines(local.splitlines(), received.splitlines(),
                                                                     "local (changed since the last transfer)", "received from TTS"))
        r = sublime.yes_no_cancel_dialog("%s was changed here since the last transfer and TTS delivers a different script (the diff is "
                                         "shown in a tab).\n\nOverwrite the local file, or skip it?" % os.path.basename(path), "Overwrite", "Skip")
        if r == sublime.DIALOG_CANCEL:
            log("INFO", "Get cancelled at %s (local changes)" % os.path.basename(path))
            return False
        if r == sublime.DIALOG_NO:
            skipped.add(guid)
            xfer("skipped", rel_name(window, path) + " (local changes kept)")
    if skipped:
        states[:] = [st for st in states if str(st.get("guid", "")) not in skipped]
    return True


def unified_lines(a, b, a_name, b_name):
    import difflib
    return "\n".join(difflib.unified_diff(a, b, a_name, b_name, lineterm=""))


def diff_tab_text(window, name, text):
    """A read-only scratch tab with Diff syntax."""
    view = window.new_file()
    view.set_name("%s (Get diff)" % name)
    view.set_scratch(True)
    view.run_command("append", {"characters": (text or "No difference") + "\n"})
    view.assign_syntax("Packages/Diff/Diff.sublime-syntax")
    view.set_read_only(True)
    return view


def base_project_folder(window, guid):
    base = script_folder(window) or ""
    return base if guid == "-1" else objects_folder(window, base)


def report_split(window, project_path, script):
    """File interface: how a received merged script relates to the project's files - in the log, no dialog."""
    try:
        core, modules = split_merged(project_path, script)
    except IncludeError as e:
        return log("WARN", "%s: %s" % (os.path.basename(project_path), e))
    diff = changed_parts(project_path, core, modules)
    if diff:
        log("WARN", "%s: %d includes; parts differing from the project files: %s" % (os.path.basename(project_path), len(modules), ", ".join(diff)))
    else:
        log("INFO", "%s: %d includes, all parts match the project files" % (os.path.basename(project_path), len(modules)))


def resolve_splits(window, items, idx=0, hist=None, named=False):
    """Get: a received script carries include blocks. Its parts are compared with the saved files; when they differ a
    dialog asks to overwrite them or to save everything (core, includes, merged script) into a folder of choice."""
    if idx >= len(items):
        return
    path, script = items[idx]
    fn = os.path.basename(path)

    def nxt():
        resolve_splits(window, items, idx + 1, hist, named)
    try:
        core, modules = split_merged(path, script)
    except IncludeError as e:
        log("ERR", "%s: %s - written as received" % (fn, e))
        put_file(window, path, script, hist, named)
        return nxt()
    diff = changed_parts(path, core, modules)
    if not diff:
        put_file(window, path, core, hist, named)
        log("RECV", "%s: %d includes, all parts match the saved files" % (fn, len(modules)))
        return nxt()
    text = ("The script of %s came back with %d include(s). These parts differ from the saved files:\n\n%s\n\n"
            "Overwrite: write every part into its file. Save to folder: write the core file, the includes and the merged "
            "script into a folder of your choice; the saved files stay." % (fn, len(modules), "\n".join(diff)))
    ans = sublime.yes_no_cancel_dialog(text, "Overwrite", "Save to folder\u2026")
    if ans == sublime.DIALOG_YES:
        put_file(window, path, core, hist, named)
        n = save_modules(window, modules, ask=False)
        log("RECV", "%s: core and %d include file(s) written" % (fn, n))
        nxt()
    elif ans == sublime.DIALOG_NO:
        choose_folder(window, lambda folder: save_split_to(window, folder, path, script, core, modules, nxt), nxt)
    else:
        log("INFO", "%s: not written (cancelled)" % fn)
        nxt()


def choose_folder(window, then, cancelled):
    """A folder from the user: the system dialog (Sublime Text 4) or an input panel."""
    start = script_folder(window) or ""
    if hasattr(sublime, "select_folder_dialog"):
        sublime.select_folder_dialog(lambda f: then(f) if f else cancelled(), directory=start)
    else:
        window.show_input_panel("Folder for the split files:", start, lambda f: then(f.strip()) if f.strip() else cancelled(), None, cancelled)


def save_split_to(window, folder, path, script, core, modules, then):
    """Writes core, includes (by their file names) and the merged script ("<Name>_Merged.<guid>.lua") into folder."""
    fn = os.path.basename(path)
    stem, guid, ext = fn.rsplit(".", 2)
    files = [(fn, core), ("%s_Merged.%s.%s" % (stem, guid, ext), script)] + [(os.path.basename(p), t) for _, _, p, t in modules]
    if not os.path.isdir(folder):
        try:
            os.makedirs(folder)
        except OSError as e:
            error_dialog("cannot create \"%s\" (%s)" % (folder, e))
            return then()
    existing = [n for n, _ in files if os.path.exists(os.path.join(folder, n))]
    if existing:
        ans = sublime.yes_no_cancel_dialog("These files exist in \"%s\" already:\n\n%s" % (folder, "\n".join(existing)), "Overwrite", "Change folder")
        if ans == sublime.DIALOG_NO:
            return choose_folder(window, lambda f: save_split_to(window, f, path, script, core, modules, then), then)
        if ans == sublime.DIALOG_CANCEL:
            log("INFO", "%s: not written (cancelled)" % fn)
            return then()
    for n, t in files:
        write_text(os.path.join(folder, n), t)
    log("RECV", "%s: %d files written to %s" % (fn, len(files), folder))
    then()


def handle_message(text):
    try:
        msg = json.loads(text)
    except ValueError:
        log("ERR", "unparseable message from TTS: " + text[:200])
        return
    mid = msg.get("messageID")
    if mid == 1 and _after_reload:        # "revert <code>": the game has reloaded, run the rest a moment after its onLoad
        todo, _after_reload[:] = list(_after_reload), []
        for fn in todo:
            sublime.set_timeout(fn, 1000)
    for entry in list(_waiters):          # one-shot consumers first (save-id check, overwrite backup)
        if entry[0] == mid and (entry[2] is None or entry[2](msg)):
            _waiters.remove(entry)
            sublime.set_timeout(lambda e=entry, m=msg: e[1](m), 0)
            return
    if mid in (0, 1):
        # 1 comes as the answer to a Get, but also unasked whenever TTS loads a game (after every Save & Play, after a
        # manual load); 0 when a player pushes an object's script from TTS. Only an answer we asked for is written.
        states = msg.get("scriptStates") or []
        if _expecting > 0 or _incoming["folder"] is not None:
            sublime.set_timeout(lambda: save_incoming_scripts(states, sublime.active_window()), 0)
        elif mid == 0:                                     # "Scripting Editor" on an object in the game: like Get Scripts from Selected
            sublime.set_timeout(lambda: pushed_from_game(states, sublime.active_window()), 0)
        else:
            log("RECV", "TTS loaded a game with %d scripts - not written (no Get requested)" % len(states))
    elif mid == 2:
        log("PRINT", str(msg.get("message", "")))
    elif mid == 3:
        err = "%s%s  (guid %s)" % (msg.get("errorMessagePrefix", ""), msg.get("error", ""), msg.get("guid", ""))
        log("LUAERR", err + error_location(sublime.active_window(), str(msg.get("guid", "")), str(msg.get("errorMessagePrefix", "")) + str(msg.get("error", ""))))
        report_error(err)
    elif mid == 4:
        log("CUSTOM", json.dumps(msg.get("customMessage")))
    elif mid == 5:
        log("RETURN", json.dumps(msg.get("returnValue")))
    elif mid == 6:
        log("SAVED", "TTS saved the game")
    elif mid == 7:
        log("RECV", "object created: %s" % msg.get("guid", ""))
    else:
        log("RECV", "unhandled messageID %s" % mid)


class Listener(threading.Thread):
    """Accepts connections from TTS on 39998; each connection carries one JSON message."""

    def __init__(self):
        threading.Thread.__init__(self)
        self.daemon = True
        self.stop_flag = False
        self.ready = threading.Event()
        self.error = None
        self.sock = None

    def run(self):
        sock = self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        lport = port(sublime.active_window(), "listen_port", LISTEN_PORT)
        try:
            if os.name != "nt":          # lets the port be reused while old connections linger; on Windows it would allow a second binder
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", lport))
            sock.listen(5)
            sock.settimeout(0.5)
        except (socket.error, OSError) as e:
            self.error = str(e)
            self.ready.set()
            log("ERR", "cannot listen on port %d - another TTS editor tool is running? (%s)" % (lport, e))
            return
        self.ready.set()
        log("INFO", "listening for Tabletop Simulator on port %d" % lport)
        while not self.stop_flag:
            try:
                client, _ = sock.accept()
            except socket.timeout:
                continue
            except (socket.error, OSError):
                break                       # closed by stop()
            t = threading.Thread(target=self.receive, args=(client,))
            t.daemon = True
            t.start()
        try:
            sock.close()
        except (socket.error, OSError):
            pass
        log("INFO", "listener stopped")

    def stop(self):
        """Stops the accept loop at once (closing the socket frees the port for an immediate restart)."""
        self.stop_flag = True
        try:
            if self.sock is not None:
                self.sock.close()
        except (socket.error, OSError):
            pass
        self.join(2)

    @staticmethod
    def receive(client):
        """Reads one JSON message. TTS does not close its connection after sending, so the message is complete when it
        parses - waiting for the close (or a read timeout) would stall every message for seconds."""
        chunks, text, msg = [], "", None
        try:
            client.settimeout(10)
            while True:
                try:
                    data = client.recv(65536)
                except socket.timeout:
                    break
                if not data:
                    break
                chunks.append(data)
                text = b"".join(chunks).decode("utf-8", "replace")
                try:
                    msg = json.loads(text)
                    break
                except ValueError:
                    continue
        finally:
            client.close()
        if msg is None and not text.strip():
            return
        try:
            handle_message(text)
        except Exception as e:         # one bad message must not kill the listener
            log("ERR", "while handling a message: %s" % e)


# The running listener is also registered on the sublime module, which survives a reload of this plugin: a reload (an update of the
# package, a saved package file) must not leave a listener thread behind that still holds the port while the new module cannot bind.
_REGISTRY = "_tts_editor_listener"


def listener_running():
    return _listener is not None and _listener.is_alive() and not _listener.error


def stop_orphan():
    """Stops a listener started by an earlier instance of this module, if one is still alive."""
    old = getattr(sublime, _REGISTRY, None)
    if old is not None and old is not _listener:
        try:
            old.stop()
        except Exception:
            pass
    setattr(sublime, _REGISTRY, None)


def start_listener():
    global _listener
    if listener_running():
        return True
    stop_listener()
    stop_orphan()
    _listener = Listener()
    _listener.start()
    _listener.ready.wait(2)
    err = _listener.error or ""
    if "10048" in err or "in use" in err.lower() or "98" in err[:12]:
        time.sleep(1)                         # a socket of our own may still be closing: one retry
        _listener = Listener()
        _listener.start()
        _listener.ready.wait(2)
    if listener_running():
        setattr(sublime, _REGISTRY, _listener)
    return listener_running()


def stop_listener():
    global _listener
    if _listener is not None:
        l, _listener = _listener, None
        l.stop()
        if getattr(sublime, _REGISTRY, None) is l:
            setattr(sublime, _REGISTRY, None)


def ensure_listener(window, seconds=None):
    """Listener for the next operation, according to the "listener" setting. False when nothing can be received."""
    global _deadline
    mode = setting(window, "listener")
    if not start_listener():
        return False
    if mode not in ("always", "first_use"):     # both keep the listener until Sublime closes
        grace = seconds if seconds is not None else float(setting(window, "listener_grace_seconds") or 0)
        _deadline = max(_deadline, time.time() + grace)
        sublime.set_timeout(listener_check, int(grace * 1000) + 100)
    return True


def listener_check():
    """on_demand: stop the listener once the grace period is over and nothing is outstanding."""
    if _listener is None or setting(sublime.active_window(), "listener") in ("always", "first_use"):
        return
    if _waiters or _expecting > 0:
        sublime.set_timeout(listener_check, 500)      # an answer is still due - look again
    elif time.time() >= _deadline - 0.05:
        stop_listener()


def expect_answer(delta):
    """A Get is outstanding (+1) or answered (-1); an outstanding Get times out after 60 s."""
    global _expecting
    _expecting = max(0, _expecting + delta)
    if delta > 0:
        def give_up():
            global _expecting
            if _expecting > 0:
                _expecting -= 1
        sublime.set_timeout(give_up, 60000)


def plugin_loaded():
    stop_orphan()                             # a listener left behind by a previous instance of this module (reload)

    def go():
        if setting(sublime.active_window(), "listener") == "always":
            start_listener()
        start_poller()
        for w in sublime.windows():
            check_promoted_folder(w)
            add_tts_folder(w)
    sublime.set_timeout(go, 500)


def plugin_unloaded():
    stop_listener()


# -------------------------------------------------------------------- files --

def is_script_file(window, path):
    """Global.-1.lua / Global.-1.xml in the script folder, or <Name>.<GUID>.lua in the objects folder."""
    if not path:
        return False
    base = script_folder(window)
    if not base:
        return False
    d, fn = os.path.split(os.path.normpath(path))
    if fn in (GLOBAL_LUA, GLOBAL_XML):
        return os.path.normcase(d) == os.path.normcase(base)
    if OBJECT_RE.match(fn):
        return os.path.normcase(d) == os.path.normcase(objects_folder(window, base))
    return False


def menu_view(window, group=None, index=None):
    """The view a right-click menu means: the clicked tab (the tab header menu passes group and index), else the active
    view."""
    if group is not None and index is not None and group >= 0 and index >= 0:   # -1: the placeholder left unfilled
        views = window.views_in_group(group)
        if 0 <= index < len(views):
            return views[index]
    return window.active_view()


def menu_file(window, files=None, group=None, index=None):
    """The file a right-click menu means: the side bar's single file, the clicked tab's file or the active file."""
    if files is not None:
        return files[0] if len(files) == 1 else None
    v = menu_view(window, group, index)
    return v.file_name() if v else None


def script_kind(window, path):
    """"lua" / "xml" for a script file of this project (see is_script_file), None for any other file."""
    if not is_script_file(window, path):
        return None
    return "xml" if path.lower().endswith(".xml") else "lua"


def is_global_script(path):
    return bool(path) and os.path.basename(path) in (GLOBAL_LUA, GLOBAL_XML)


def in_script_folder(window, path):
    """is path the script folder itself or below it?"""
    base = script_folder(window)
    if not base or not path:
        return False
    p, b = os.path.normcase(os.path.normpath(path)), os.path.normcase(base)
    return p == b or p.startswith(b + os.sep)


def folder_script_files(window, base=None):
    base = base or script_folder(window)
    files = []
    for fn in (GLOBAL_LUA, GLOBAL_XML):
        if os.path.isfile(os.path.join(base, fn)):
            files.append(os.path.join(base, fn))
    objdir = objects_folder(window, base)
    if os.path.isdir(objdir):
        for fn in sorted(os.listdir(objdir)):
            if OBJECT_RE.match(fn) and os.path.isfile(os.path.join(objdir, fn)):
                files.append(os.path.join(objdir, fn))
    return files


def partner_file(path):
    """The other file of a Lua/XML pair (Global.-1.lua <-> Global.-1.xml, <Name>.<GUID>.lua <-> .xml), existing or not."""
    root, ext = os.path.splitext(path)
    return root + (".xml" if ext.lower() == ".lua" else ".lua")


def with_partners(files):
    """The files plus the existing partner of each: script and UI of an object always travel together."""
    out = list(files)
    for f in files:
        p = partner_file(f)
        if p not in out and os.path.isfile(p):
            out.append(p)
    return out


# ------------------------------------------------------------------- include --
# TTS has no require: "-- include "file"" lines pull other Lua files into the script as plain text before a push (see
# INCLUDE.md). The merged text keeps every part between marker lines, so it can be split into its files again - after a
# Get, with Split Includes, or when a merged view is saved.

INCLUDE_RE = re.compile(r'^[ \t]*--[ \t]*include[ \t]+"([^"]+)"[ \t]*$')
INCLUDEPATH_RE = re.compile(r'^[ \t]*--[ \t]*includepath[ \t]+"([^"]+)"[ \t]*$')
MARK = "!!DON'T TOUCH THIS LINE!!"
START_INC = re.compile(r'^[ \t]*--\[\[START INCLUDE !!DON\'T TOUCH THIS LINE!!: "(.*)", "(.*)"\]\]$')
END_INC = re.compile(r'^[ \t]*--\[\[END INCLUDE !!DON\'T TOUCH THIS LINE!!: "(.*)", "(.*)"\]\]$')
START_DIS = re.compile(r'^[ \t]*--\[\[START DISABLED FUNCTION !!DON\'T TOUCH THIS LINE!!: "(.*)", "(.*)"\]\]$')
END_DIS = re.compile(r'^[ \t]*--\[\[END DISABLED FUNCTION !!DON\'T TOUCH THIS LINE!!: "(.*)", "(.*)"\]\]$')
FUNC_RE = re.compile(r"^\s*(?:local\s+)?function\s+([\w.:]+)\s*\(")
ASSIGN_FUNC_RE = re.compile(r"^\s*(?:local\s+)?([\w.:]+)\s*=\s*function\s*\(")
LUA_WORD = re.compile(r"[A-Za-z_]\w*")
LUA_OPEN, LUA_CLOSE = ("function", "if", "do", "repeat"), ("end", "until")


def indent_unit(window, path):
    """One indentation level as Sublime has it for the core file: the file's view (if open), else the window's active
    view, else the global preferences - a tab, or tab_size spaces."""
    v = None
    if window is not None:
        v = window.find_open_file(path) if path else None
        v = v or window.active_view()
    st = v.settings() if v is not None else sublime.load_settings("Preferences.sublime-settings")
    if st.get("translate_tabs_to_spaces", False):
        return " " * int(st.get("tab_size", 4) or 4)
    return "\t"


SEPARATOR = "--"                    # older merges: the line before and after an indirect include's block (still split)
HEAD_INC = re.compile(r'^[ \t]*--[ \t]*included[ \t]+"([^"]+)"[ \t]+required by[ \t]+.*$')   # the head line of an indirect block


def head_line(name, requesters):
    """The line above an include of an include: who asked for it (the core has no "-- include" line for it); the fold
    head of the block below, like the core's own "-- include" line for a direct include."""
    return '-- included "%s" required by %s' % (name, ", ".join('"%s"' % r for r in requesters))


def marker(kind, a, b, indent=""):
    """A marker line, indented or not (see module_block)."""
    return '%s--[[%s %s: "%s", "%s"]]' % (indent, kind, MARK, a, b)


class IncludeError(Exception):
    pass


class LuaScanner(object):
    """Feeds Lua line by line and returns each line's code without comments and strings (strings become ""); keeps
    track of long brackets ([[ ]], --[[ ]]) across lines. inside() tells whether the next line starts inside one."""

    def __init__(self):
        self.state = None            # None | ("comment", level) | ("string", level)

    def inside(self):
        return self.state is not None

    def in_string(self):
        """The next line starts inside a multi-line string - its text must not change. (Inside a block comment it may
        be indented like code, so the comment folds with the module.)"""
        return self.state is not None and self.state[0] == "string"

    def feed(self, line):
        code, i = [], 0
        while i < len(line):
            if self.state is not None:
                kind, level = self.state
                m = re.compile(r"\]" + "=" * level + r"\]").search(line, i)
                if not m:
                    i = len(line)
                    break
                i, self.state = m.end(), None
                if kind == "string":
                    code.append('""')
                continue
            c = line[i]
            if line.startswith("--", i):
                m = re.match(r"--\[(=*)\[", line[i:])
                if m:
                    self.state = ("comment", len(m.group(1)))
                    i += m.end()
                    continue
                break                                       # line comment
            if c in "\"'":
                j = i + 1
                while j < len(line) and line[j] != c:
                    j += 2 if line[j] == "\\" else 1
                code.append('""')
                i = j + 1
                continue
            m = re.match(r"\[(=*)\[", line[i:])
            if m:
                self.state = ("string", len(m.group(1)))
                i += m.end()
                continue
            code.append(c)
            i += 1
        return "".join(code)


def strip_lua(lines):
    """Each line without comments and string contents, and per line whether it starts inside a multi-line string."""
    sc, code, in_string = LuaScanner(), [], []
    for line in lines:
        in_string.append(sc.in_string())
        code.append(sc.feed(line))
    return code, in_string


def lua_functions(lines):
    """[(name, first line index, last line index)] of the functions declared at the top level of the text:
    "function a.b:c(", "local function f(" and "f = function(" - a block ends when its function/if/do/repeat
    nesting is closed again."""
    code, _ = strip_lua(lines)
    funcs, depth, cur = [], 0, None
    for i, c in enumerate(code):
        if depth == 0 and cur is None:
            m = FUNC_RE.match(c) or ASSIGN_FUNC_RE.match(c)
            if m:
                cur = (m.group(1), i)
        for w in LUA_WORD.findall(c):
            if w in LUA_OPEN:
                depth += 1
            elif w in LUA_CLOSE:
                depth -= 1
        if cur is not None and depth <= 0:
            funcs.append((cur[0], cur[1], i))
            cur, depth = None, 0
    return funcs


def resolve_include(name, patterns, folder):
    """The first existing file of the "?"-patterns (semicolon separated) for the included name, relative to folder."""
    for pat in patterns.split(";"):
        pat = pat.strip()
        if not pat:
            continue
        cand = os.path.expandvars(os.path.expanduser(pat.replace("?", name)))
        if not os.path.isabs(cand):
            cand = os.path.join(folder, cand)
        cand = os.path.normpath(cand)
        if os.path.isfile(cand):
            return cand
    return None


def marker_path(path, core_dir):
    """Path as stored in the marker lines: relative to the core file's folder, with / (full path on another drive)."""
    try:
        rel = os.path.relpath(path, core_dir)
    except ValueError:
        rel = path
    return rel.replace("\\", "/")


def from_marker_path(rel, core_dir):
    return os.path.normpath(rel if os.path.isabs(rel) else os.path.join(core_dir, rel))


def include_graph(core_path, core_lines, default_paths):
    """{normcase(path): [names of the files that include it, in merge order]} over the whole include tree of a core
    file; a file that includes itself again or cannot be found is simply skipped here (merge_includes reports it)."""
    out, seen = {}, set([os.path.normcase(core_path)])

    def walk(lines, folder, requester):
        patterns = default_paths
        for ln in lines:
            m = INCLUDEPATH_RE.match(ln)
            if m:
                patterns = m.group(1).replace("&", default_paths)
                continue
            m = INCLUDE_RE.match(ln)
            if not m:
                continue
            t = resolve_include(m.group(1), patterns, folder)
            if t is None:
                continue
            key = os.path.normcase(t)
            lst = out.setdefault(key, [])
            if requester not in lst:
                lst.append(requester)
            if key not in seen:
                seen.add(key)
                try:
                    walk(read_text(t).replace("\r\n", "\n").split("\n"), os.path.dirname(t), m.group(1))
                except (IOError, OSError, UnicodeDecodeError):
                    pass
    walk(core_lines, os.path.dirname(core_path), os.path.basename(core_path))
    return out


def merge_includes(core_path, text, window):
    """The merged text of a script and its include lines.
    Returns (lines, map, warnings): lines are the merged text, map holds (source path, source line number) per
    merged line (None for marker lines), warnings name the functions disabled because an earlier part defines them.
    Raises IncludeError when an included file cannot be found. Parts already merged into the text are left alone.
    An included file is indented by one level (the core file's Sublime settings; not the lines inside multi-line
    strings, whose content must not change - block comments are indented); a disabled function gets "--" after the
    indentation."""
    core_dir = os.path.dirname(core_path)
    indent = indent_unit(window, core_path)
    default_paths = str(setting(window, "include_paths") or "?; ?.lua")
    core_lines = text.replace("\r\n", "\n").split("\n")
    done = set([os.path.normcase(core_path)])
    for ln in core_lines:
        m = START_INC.match(ln)
        if m:
            done.add(os.path.normcase(from_marker_path(m.group(2), core_dir)))
    defined = set(name for name, _, _ in lua_functions(core_lines))      # the core file always wins
    missing, warnings = [], []

    requesters = include_graph(core_path, core_lines, default_paths)   # include name -> the files that include it

    def module_block(name, target, direct):
        """The included file as [(text, src)]: its own includes first (they sit above it and, for a direct include,
        above the core's "-- include" line), then its marked block.
        Markers and body are indented one level under their head line: the core's "-- include" line for a direct
        include, a '-- included "x" required by "a", "b"' line (added here) for an include of an include."""
        mark, body_indent = indent, indent
        lines = read_text(target).replace("\r\n", "\n").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        pre, patterns = [], default_paths
        for ln in lines:
            m = INCLUDEPATH_RE.match(ln)
            if m:
                patterns = m.group(1).replace("&", default_paths)
            else:
                m = INCLUDE_RE.match(ln)
                if m:
                    t = resolve_include(m.group(1), patterns, os.path.dirname(target))
                    if t is None:
                        missing.append('"%s" (included by %s)' % (m.group(1), os.path.basename(target)))
                    elif os.path.normcase(t) not in done:
                        done.add(os.path.normcase(t))
                        pre.extend(module_block(m.group(1), t, False))
        # functions an earlier part defines are disabled; the others are registered
        code, in_string = strip_lua(lines)
        disabled = set()
        for fname, a, b in lua_functions(lines):
            if fname in defined:
                disabled.add((fname, doc_start(lines, code, in_string, a), b))
                warnings.append("%s in %s" % (fname, name))
            else:
                defined.add(fname)
        body, i = [], 0
        starts = dict(((a, (fname, b)) for fname, a, b in disabled))
        while i < len(lines):
            if i in starts:
                fname, b = starts[i]
                body.append((marker("START DISABLED FUNCTION", fname, name, body_indent), None))
                for j in range(i, b + 1):
                    body.append((indent_line(lines[j], in_string[j], True, body_indent), (target, j + 1)))
                body.append((marker("END DISABLED FUNCTION", fname, name, body_indent), None))
                i = b + 1
            else:
                body.append((indent_line(lines[i], in_string[i], False, body_indent), (target, i + 1)))
                i += 1
        rel = marker_path(target, core_dir)
        block = [(marker("START INCLUDE", name, rel, mark), None)] + body + [(marker("END INCLUDE", name, rel, mark), None)]
        if not direct:
            block = [(head_line(name, requesters.get(os.path.normcase(target)) or ["?"]), None)] + block
        return pre + block

    out, patterns = [], default_paths
    for i, ln in enumerate(core_lines):
        m = INCLUDEPATH_RE.match(ln)
        if m:
            patterns = m.group(1).replace("&", default_paths)
        m = INCLUDE_RE.match(ln)
        if m:
            t = resolve_include(m.group(1), patterns, core_dir)
            if t is None:
                missing.append('"%s" (included by %s)' % (m.group(1), os.path.basename(core_path)))
            elif os.path.normcase(t) not in done:
                done.add(os.path.normcase(t))
                block = module_block(m.group(1), t, True)
                # the includes of the included file come first, then the "-- include" line directly followed by its block
                k = next(j for j, (text, _) in enumerate(block) if START_INC.match(text) and START_INC.match(text).group(2) == marker_path(t, core_dir))
                out.extend(block[:k])
                out.append((ln, (core_path, i + 1)))
                out.extend(block[k:])
                continue
        out.append((ln, (core_path, i + 1)))
    if missing:
        raise IncludeError("Include file(s) not found:\n  " + "\n  ".join(missing)
                           + "\n\nSearched with the patterns \"%s\"" % patterns)
    return [t for t, _ in out], [src for _, src in out], warnings


def doc_start(lines, code, in_string, a):
    """The first line of the comment lines directly above line a (a function's doc: line comments or a block
    comment, contiguous - the first empty line ends it); include directives and marker lines never belong to it."""
    j = a
    while j > 0:
        ln = lines[j - 1]
        is_comment = (ln.strip() != "" and code[j - 1].strip() == "" and not in_string[j - 1]
                      and not INCLUDE_RE.match(ln) and not INCLUDEPATH_RE.match(ln) and not HEAD_INC.match(ln) and MARK not in ln)
        if not is_comment:
            break
        j -= 1
    return j


def indent_line(line, in_string, disabled, indent):
    """A module line in the merged text: the indent (unless the line starts inside a multi-line string or is empty),
    then "--" for a disabled function, then the line."""
    prefix = "--" if disabled else ""
    if in_string or line == "":
        return prefix + line
    return indent + prefix + line


def merged_text(core_path, text, window):
    """The merged text (unchanged when there is nothing to include); warnings go to the panel per the setting."""
    lines, _, warnings = merge_includes(core_path, text, window)
    if warnings and setting(window, "include_warn_on_function_override"):
        for w in warnings:
            log("WARN", "include: function %s is disabled - an earlier part defines it" % w)
    return "\n".join(lines)


def restore_module(lines):
    """The original lines of an include block: the DISABLED FUNCTION markers are dropped, the indentation and the
    "--" of disabled lines removed - line by line, following the multi-line strings of the restored text, so a line
    inside one (never indented) comes back untouched."""
    sc, out, inside_dis = LuaScanner(), [], False
    indent = block_indent(lines)
    for ln in lines:
        if START_DIS.match(ln):
            inside_dis = True
            continue
        if END_DIS.match(ln):
            inside_dis = False
            continue
        if indent and not sc.in_string() and ln.startswith(indent):
            ln = ln[len(indent):]
        if inside_dis and ln.startswith("--"):
            ln = ln[2:]
        sc.feed(ln)
        out.append(ln)
    return out


def block_indent(lines):
    """The indentation an include block was given: the shortest leading whitespace of its code lines (a module has
    lines at column 0 - function definitions - so this is exactly the added indent, whatever the settings were).
    Disabled functions are skipped (they are balanced blocks, so the bracket tracking stays right); if the block
    consists of disabled functions only, the whitespace before their "--" is taken."""
    sc, best, dis_lead, inside_dis = LuaScanner(), None, None, False
    for ln in lines:
        if START_DIS.match(ln):
            inside_dis = True
            continue
        if END_DIS.match(ln):
            inside_dis = False
            continue
        if inside_dis:
            m = re.match(r"([ \t]*)--", ln)
            if m and dis_lead is None:
                dis_lead = m.group(1)
            continue
        if not sc.in_string() and ln.strip():
            lead = re.match(r"[ \t]*", ln).group(0)
            if best is None or len(lead) < len(best):
                best = lead
        sc.feed(ln)
    if best is None:
        best = dis_lead
    return best or ""


def restore_disabled(lines):
    """Core part: DISABLED FUNCTION markers dropped and the "--" removed (the core is never indented)."""
    out, inside = [], False
    for ln in lines:
        if START_DIS.match(ln):
            inside = True
        elif END_DIS.match(ln):
            inside = False
        elif inside:
            out.append(ln[2:] if ln.startswith("--") else ln)
        else:
            out.append(ln)
    return out


def split_merged(core_path, text):
    """(core text, [(name, marker path, file path, text)]) of a merged text; the markers are removed with the parts.
    Raises IncludeError when an END marker is missing."""
    core_dir = os.path.dirname(core_path)
    lines = text.replace("\r\n", "\n").split("\n")
    core, modules, i = [], [], 0
    while i < len(lines):
        m = START_INC.match(lines[i])
        if m:
            name, rel = m.groups()
            j = i + 1
            while j < len(lines) and not (END_INC.match(lines[j]) and END_INC.match(lines[j]).groups() == (name, rel)):
                j += 1
            if j >= len(lines):
                raise IncludeError('The END INCLUDE marker of "%s" is missing - the text cannot be split' % name)
            modules.append((name, rel, from_marker_path(rel, core_dir), "\n".join(restore_module(lines[i + 1:j])) + "\n"))
            if core and HEAD_INC.match(core[-1]) and HEAD_INC.match(core[-1]).group(1) == name:
                core.pop()                                 # an indirect block: its head line goes with it
            elif lines[i].startswith("--[["):               # an older merge: the "--" lines around an indirect block
                if core and core[-1] == SEPARATOR:
                    core.pop()
                if j + 1 < len(lines) and lines[j + 1] == SEPARATOR:
                    j += 1
            i = j + 1
            continue
        core.append(lines[i])
        i += 1
    return "\n".join(restore_disabled(core)), modules


def has_includes(text):
    """Whether a text is merged: it holds an include block (read from the text, never from a flag)."""
    return any(START_INC.match(ln) for ln in (text or "").split("\n"))


def file_has_includes(path):
    try:
        return bool(path) and os.path.isfile(path) and has_includes(read_text(path))
    except (IOError, OSError, UnicodeDecodeError):
        return False


def view_text(view):
    return view.substr(sublime.Region(0, view.size()))


def path_has_includes(window, path):
    """Whether the file is merged as the user sees it: the open view's text when the file is open (a merge not saved
    yet counts), else the file on disk."""
    v = window.find_open_file(path) if window is not None else None
    if v is not None:
        return has_includes(view_text(v))
    return file_has_includes(path)


def merged_in_editor(view):
    """A merged view: the buffer holds include blocks while the file on disk holds none (Save then asks)."""
    return view is not None and view.file_name() is not None and has_includes(view_text(view)) and not file_has_includes(view.file_name())


def changed_parts(core_path, core, modules):
    """The parts whose text differs from the file on disk: ["core", module names...]."""
    out = []
    if not os.path.isfile(core_path) or norm_script(read_text(core_path)) != norm_script(core):
        out.append(os.path.basename(core_path))
    for name, rel, path, txt in modules:
        if not os.path.isfile(path) or norm_script(read_text(path)) != norm_script(txt):
            out.append("%s (%s)%s" % (name, rel, "" if os.path.isfile(path) else " - file missing"))
    return out


def save_modules(window, modules, ask=True):
    """Writes the module files that differ from the text. ask: a dialog per module (Save / Save all / Cancel = leave
    the file) unless include_auto_save_modules is on. Returns the number written."""
    save_all = not ask or bool(setting(window, "include_auto_save_modules"))
    written = 0
    for name, rel, path, txt in modules:
        exists = os.path.isfile(path)
        if exists and norm_script(read_text(path)) == norm_script(txt):
            continue
        do = save_all
        if not save_all:
            ans = sublime.yes_no_cancel_dialog(
                'The include "%s" (%s) differs from %s.\n\nSave: write this file. Save all: write this and every '
                'following changed include without asking. Cancel: leave this file as it is.' % (name, rel, "the saved file" if exists else "the saved files (it does not exist yet)"),
                "Save", "Save all")
            if ans == sublime.DIALOG_NO:
                save_all = do = True
            elif ans == sublime.DIALOG_YES:
                do = True
        if do:
            write_text(path, txt)
            written += 1
            log("INFO", "include %s written to %s" % (name, path))
    return written


def preview_flags(view, on):
    """A merged preview (edit not allowed) is read-only and scratch (closing it asks nothing); off = ordinary view."""
    view.set_read_only(bool(on))
    view.set_scratch(bool(on))


def guid_file(window, guid):
    """The script file of an object (or Global) in the project, or None."""
    base = script_folder(window)
    if not base:
        return None
    if guid == "-1":
        p = os.path.join(base, GLOBAL_LUA)
        return p if os.path.isfile(p) else None
    objdir = objects_folder(window, base)
    if os.path.isdir(objdir):
        for fn in os.listdir(objdir):
            m = OBJECT_RE.match(fn)
            if m and m.group(2).lower() == guid.lower() and m.group("ext") == "lua":
                return os.path.join(objdir, fn)
    return None


def error_location(window, guid, error):
    """" -> file:line" for a Lua error TTS reports: the line counts in the merged script, so it is mapped back to the
    include file and line it came from. "" when nothing can be found."""
    try:
        m = re.search(r"\((\d+),", error or "")
        path = guid_file(window, guid)
        if not m or not path or "executeScript" in (error or ""):     # Execute / exec runs its own chunk: no file to point at
            return ""
        line = int(m.group(1))
        try:
            _, srcmap, _ = merge_includes(path, read_text(path), window)
            if 0 < line <= len(srcmap) and srcmap[line - 1]:
                path, line = srcmap[line - 1]
        except (IncludeError, IOError, OSError):
            pass
        return " -> %s:%d" % (path, line)
    except Exception:
        return ""


class TtsReplaceAllCommand(sublime_plugin.TextCommand):
    def run(self, edit, text):
        self.view.set_read_only(False)
        self.view.replace(edit, sublime.Region(0, self.view.size()), text)


def lua_target(window, files, group=None, index=None):
    """The view a Merge/Split acts on: the side bar's file (opened), the clicked tab or the active view; None when not
    a .lua file."""
    if files:
        v = window.open_file(files[0])
    else:
        v = menu_view(window, group, index)
    if v is None or not (v.file_name() or "").lower().endswith(".lua"):
        return None
    return v


def when_loaded(view, fn, tries=100):
    if view.is_loading():
        if tries > 0:
            sublime.set_timeout(lambda: when_loaded(view, fn, tries - 1), 50)
        return
    fn()


class TtsMergeIncludesCommand(sublime_plugin.WindowCommand):
    """Shows a .lua file with its includes merged, as TTS gets it. Read-only unless include_allow_merged_edit; Save
    then follows include_save_merged_or_split, Split Includes gives the plain file back. Offered only for a file
    without include blocks (menu bar: greyed out, right-click menus: hidden)."""

    def run(self, files=None, context=False, group=None, index=None, hide_outside=False):
        v = lua_target(self.window, files, group, index)
        if v is None:
            return
        when_loaded(v, lambda: self.merge(v))

    def merge(self, v):
        w, path = self.window, v.file_name()
        text = view_text(v)
        if has_includes(text):
            return sublime.status_message("TTS: %s is merged already" % os.path.basename(path))
        if v.is_dirty():
            if not sublime.ok_cancel_dialog("The file is not saved. Save it and merge the includes?", "Save"):
                return
            v.run_command("save")
        try:
            merged = merged_text(path, text, w)
        except IncludeError as e:
            info_dialog("" + str(e))
            return
        if merged == text:
            sublime.status_message("TTS: nothing to include in %s" % os.path.basename(path))
            return
        v.run_command("tts_replace_all", {"text": merged})
        preview_flags(v, not setting(w, "include_allow_merged_edit"))
        log("INFO", "%s shown merged (%d lines)%s" % (os.path.basename(path), merged.count("\n") + 1,
                                                       "" if setting(w, "include_allow_merged_edit") else " - read-only (include_allow_merged_edit)"))

    def applies(self, files=None, group=None, index=None, menu=False):
        """menu: right-click menus offer Merge/Split only for a Lua script file of the project"""
        if files is not None:
            return len(files) == 1 and files[0].lower().endswith(".lua") and not path_has_includes(self.window, files[0]) \
                and (not menu or script_kind(self.window, files[0]) == "lua")
        v = menu_view(self.window, group, index)
        return v is not None and (v.file_name() or "").lower().endswith(".lua") and not has_includes(view_text(v)) \
            and (not menu or script_kind(self.window, v.file_name()) == "lua")

    def is_enabled(self, files=None, context=False, group=None, index=None, hide_outside=False):
        return is_tts_project(self.window) and self.applies(files, group, index)

    def is_visible(self, files=None, context=False, group=None, index=None, hide_outside=False):
        if hide_outside and not is_tts_project(self.window):
            return False
        if files is not None or context:
            return self.applies(files, group, index, menu=True)
        return True


class TtsSplitIncludesCommand(sublime_plugin.WindowCommand):
    """Splits a merged text into the core file (this view) and the include files (saved after a dialog per changed
    file, or automatically with include_auto_save_modules). Offered only for a file with include blocks."""

    def run(self, files=None, context=False, group=None, index=None, hide_outside=False):
        v = lua_target(self.window, files, group, index)
        if v is None:
            return
        when_loaded(v, lambda: self.split(v))

    def split(self, v):
        w, path = self.window, v.file_name()
        text = view_text(v)
        if not has_includes(text):
            return sublime.status_message("TTS: no include blocks in %s" % os.path.basename(path))
        try:
            core, modules = split_merged(path, text)
        except IncludeError as e:
            info_dialog("" + str(e))
            return
        n = save_modules(w, modules)
        was_editor_only = not file_has_includes(path)
        preview_flags(v, False)
        if was_editor_only and os.path.isfile(path) and norm_script(read_text(path)) == norm_script(core):
            v.run_command("revert")                      # the core file is unchanged: back to the saved file, not dirty
        else:
            v.run_command("tts_replace_all", {"text": core})
        log("INFO", "%s split: %d includes, %d written" % (os.path.basename(path), len(modules), n))

    def applies(self, files=None, group=None, index=None, menu=False):
        if files is not None:
            return len(files) == 1 and files[0].lower().endswith(".lua") and path_has_includes(self.window, files[0]) \
                and (not menu or script_kind(self.window, files[0]) == "lua")
        v = menu_view(self.window, group, index)
        return v is not None and (v.file_name() or "").lower().endswith(".lua") and has_includes(view_text(v)) \
            and (not menu or script_kind(self.window, v.file_name()) == "lua")

    def is_enabled(self, files=None, context=False, group=None, index=None, hide_outside=False):
        return is_tts_project(self.window) and self.applies(files, group, index)

    def is_visible(self, files=None, context=False, group=None, index=None, hide_outside=False):
        if hide_outside and not is_tts_project(self.window):
            return False
        if files is not None or context:
            return self.applies(files, group, index, menu=True)
        return True


class TtsSaveMergedCommand(sublime_plugin.TextCommand):
    """Save of a merged view (include_save_merged_or_split): "split" writes the include files and the core file,
    "merged" writes the merged text as one file, "ask" offers both."""

    def run(self, edit):
        v, w = self.view, self.view.window()
        mode = setting(w, "include_save_merged_or_split")
        if mode not in ("split", "merged"):
            ans = sublime.yes_no_cancel_dialog(
                "%s is shown with its includes merged.\n\nSplit: the edits go back into the include files and the core file. "
                "Merged: the merged text is saved as one file (Split Includes separates it again later)." % os.path.basename(v.file_name() or ""),
                "Split", "Merged")
            if ans == sublime.DIALOG_CANCEL:
                return
            mode = "split" if ans == sublime.DIALOG_YES else "merged"
        preview_flags(v, False)
        if mode == "merged":
            sublime.set_timeout(lambda: v.run_command("save"), 0)       # the file on disk is then merged too: an ordinary save
            return
        w.run_command("tts_split_includes")
        if not has_includes(view_text(v)):
            sublime.set_timeout(lambda: v.run_command("save"), 0)


def is_tts_project(window):
    """The window belongs to a TTS project: its project file has a "tts_editor" settings block."""
    if window is None:
        return False
    pd = window.project_data() or {}
    return (pd.get("settings") or {}).get("tts_editor") is not None


def is_tts_script(view):
    """The view holds a Lua file of a TTS project (a script or an include module), or an XML script file of the
    project (Global.-1.xml, <Name>.<GUID>.xml in the script folder)."""
    if view is None:
        return False
    w = view.window()
    if view.match_selector(0, "source.lua"):
        return is_tts_project(w)
    return script_kind(w, view.file_name()) == "xml"


# ------------------------------------------------------------ promoted folder --
# promote_script_folder: the script folder as a top-level entry of the side bar (true: the root folder hides it,
# "duplicate": the root shows it too); checked when a project loads, when the project file is saved and at plugin load.
# Existing entries are never moved or removed - false means hands off.

def promote_folder(window, folder, mode, badge, top):
    """Ensures a top-level "folders" entry for folder (absolute path) in the project file: inserted at the top (top=True)
    or directly above the root entry that contains it; with mode true the root entry excludes it. Writes the project
    file only when something changes. Returns True when it did."""
    if not mode or window is None or not folder or not window.project_file_name():
        return False
    pd = window.project_data() or {}
    folders = pd.get("folders") or []
    base = os.path.dirname(window.project_file_name())
    folder = os.path.normpath(folder)

    def absolute(entry):
        p = entry.get("path") or ""
        return os.path.normpath(p if os.path.isabs(p) else os.path.join(base, p))
    key = os.path.normcase(folder)
    exists = any(os.path.normcase(absolute(e)) == key for e in folders)
    roots = [e for e in folders if key.startswith(os.path.normcase(absolute(e)) + os.sep)]
    changed = False
    if not exists:
        rel = os.path.relpath(folder, base)
        entry = {"path": folder if rel.startswith("..") or os.path.isabs(rel) else rel.replace(os.sep, "/")}
        if badge:
            entry["name"] = "%s %s" % (os.path.basename(folder), badge)
        at = 0 if top or not roots else folders.index(roots[0])
        folders.insert(at, entry)
        changed = True
    if mode is True:
        for root in roots:
            rel = os.path.relpath(folder, absolute(root)).replace(os.sep, "/")
            pattern = rel if "/" not in rel else "*/" + rel      # a direct child by name, a nested one by its path
            pats = root.setdefault("folder_exclude_patterns", [])
            if pattern not in pats:
                pats.append(pattern)
                changed = True
    if changed:
        pd["folders"] = folders
        set_project_data_clean(window, pd)
    return changed


def check_promoted_folder(window):
    if window is None or not is_tts_project(window):
        return
    mode = setting(window, "promote_script_folder")
    if mode not in (True, "duplicate"):
        return
    if promote_folder(window, script_folder(window), mode, str(setting(window, "promoted_folder_badge") or "").strip(), top=True):
        log("INFO", "project: the script folder was added to the side bar's folders (promote_script_folder)")


def set_project_data_clean(window, pd):
    """window.set_project_data, then a cleanup of the project file: Sublime's writer pairs the old and the new entries
    by position and keeps the keys it cannot place as /* ... */ comment blocks (an entry inserted above the root
    entry leaves the root's old keys commented). The blocks that were not in the file before the write are removed
    again, with the whitespace-only lines they came with; comments of your own stay as they are."""
    path = window.project_file_name()
    before = read_text(path) if path and os.path.isfile(path) else None
    window.set_project_data(pd)
    if before is None:
        return
    old = {}
    for b in re.findall(r"/\*.*?\*/", before, re.S):
        old[b] = old.get(b, 0) + 1

    def clean():
        try:
            text = read_text(path)
        except (IOError, OSError):
            return
        seen, changed = {}, False
        for b in re.findall(r"/\*.*?\*/", text, re.S):
            seen[b] = seen.get(b, 0) + 1
            if seen[b] > old.get(b, 0):                   # a block the write produced
                text = re.sub(r"[ \t]*" + re.escape(b) + r"[ \t]*\n?", "", text, count=1)
                changed = True
        if changed:
            text = re.sub(r"(?m)^[ \t]+\n", "", text)         # the whitespace-only lines left around them
            write_text(path, text)                             # Sublime reloads the project file from disk
    sublime.set_timeout(clean, 300)


def set_project_setting(window, key, value):
    pd = window.project_data() or {}
    pd.setdefault("settings", {}).setdefault("tts_editor", {})[key] = value
    set_project_data_clean(window, pd)


def folder_setting(window, path):
    """The value for script_folder: relative to the project file when the folder lies below it, else absolute."""
    base = os.path.dirname(window.project_file_name() or "")
    rel = os.path.relpath(path, base) if base else path
    return path if rel.startswith("..") or os.path.isabs(rel) else rel.replace(os.sep, "/")


def side_bar_entries(window, folder):
    """(pd, the project's "folders" entries that are this folder, the root entries holding it, base)"""
    pd = window.project_data() or {}
    base = os.path.dirname(window.project_file_name() or "")
    folders = pd.get("folders") or []

    def absolute(e):
        q = e.get("path") or ""
        return os.path.normcase(os.path.normpath(q if os.path.isabs(q) else os.path.join(base, q)))
    key = os.path.normcase(os.path.normpath(folder))
    return pd, [e for e in folders if absolute(e) == key], [e for e in folders if key.startswith(absolute(e) + os.sep)], base


def find_moved_script_folder(window):
    """A folder holding a Global.-1.lua (the script folder renamed by hand): the siblings of the expected folder and
    the project's folders, one level deep. None when there is none."""
    expected = script_folder(window)
    places = ([os.path.dirname(expected)] if expected else []) + list(window.folders() or [])
    seen = set()
    for place in places:
        if not place or not os.path.isdir(place) or os.path.normcase(place) in seen:
            continue
        seen.add(os.path.normcase(place))
        for fn in sorted(os.listdir(place)):
            d = os.path.join(place, fn)
            if os.path.isdir(d) and os.path.isfile(os.path.join(d, GLOBAL_LUA)):
                return d
    return None


def script_folder_ok(window):
    """True when the configured script folder exists. A missing one: the folder found by its Global.-1.lua is offered
    (the setting is updated on OK), else a dialog names the missing folder."""
    folder = script_folder(window)
    if not folder or os.path.isdir(folder) or not window.project_file_name() or not setting(window, "script_folder"):
        return True
    moved = find_moved_script_folder(window)
    if moved:
        if sublime.ok_cancel_dialog("The script folder does not exist:\n%s\n\nThe folder\n%s\nholds a %s - was the script folder "
                                    "renamed? Use it as the script folder (the setting is updated)?" % (folder, moved, GLOBAL_LUA), "Use it"):
            set_project_setting(window, "script_folder", folder_setting(window, moved))
            log("INFO", "project: script folder set to \"%s\"" % moved)
            return True
        return False
    error_dialog("the script folder does not exist:\n%s\n\nRename it back, or set \"script_folder\" in the "
                          "project settings (Rename Script Folder... in the side bar renames and updates the setting in one go)." % folder)
    return False


class TtsRenameScriptFolderCommand(sublime_plugin.WindowCommand):
    """Side bar on the script folder: rename the folder and keep the project in step - the script_folder setting, a
    promoted side-bar entry and its exclude pattern, open tabs."""

    def is_script_folder(self, dirs):
        f = script_folder(self.window)
        return bool(dirs) and len(dirs) == 1 and f is not None and os.path.normcase(os.path.normpath(dirs[0])) == os.path.normcase(f)

    def is_visible(self, dirs=None):
        return is_tts_project(self.window) and bool(self.window.project_file_name()) and self.is_script_folder(dirs)

    def run(self, dirs=None):
        if not self.is_script_folder(dirs):
            return
        old = script_folder(self.window)
        self.window.show_input_panel("New name of the script folder:", os.path.basename(old),
                                     lambda name: self.rename(old, name.strip()), None, None)

    def rename(self, old, name):
        w = self.window
        if not name or name == os.path.basename(old) or os.sep in name or "/" in name:
            return
        new = os.path.join(os.path.dirname(old), name)
        if os.path.exists(new):
            return error_dialog("%s exists already" % new)
        try:
            os.rename(old, new)
        except OSError as e:
            return error_dialog("the folder could not be renamed: %s" % e)
        pd, entries, roots, base = side_bar_entries(w, old)
        if setting(w, "script_folder"):
            set_project_setting(w, "script_folder", folder_setting(w, new))
            pd = w.project_data() or {}
            pd, entries, roots, base = side_bar_entries(w, old)   # the entries again, from the data just written
        badge = str(setting(w, "promoted_folder_badge") or "").strip()
        for e in entries:                                  # the folder's own entry (promoted, or the project folder itself)
            e["path"] = folder_setting(w, new)
            if e.get("name"):
                e["name"] = "%s %s" % (name, badge) if badge else name
        for root in roots:                                 # ... and the root's exclude pattern
            pats = root.get("folder_exclude_patterns") or []
            rp = root.get("path") or ""
            rb = rp if os.path.isabs(rp) else os.path.normpath(os.path.join(base, rp))
            rel_old, rel_new = os.path.relpath(old, rb).replace(os.sep, "/"), os.path.relpath(new, rb).replace(os.sep, "/")
            for i, pat in enumerate(pats):
                if pat in (rel_old, "*/" + rel_old):
                    pats[i] = rel_new if "/" not in rel_new else "*/" + rel_new
        if entries or any(root.get("folder_exclude_patterns") for root in roots):
            set_project_data_clean(w, pd)
        for v in w.views():                                # open tabs follow their files
            fn = v.file_name()
            if fn and os.path.normcase(fn).startswith(os.path.normcase(old) + os.sep):
                v.retarget(os.path.join(new, os.path.relpath(fn, old)))
        w.run_command("refresh_folder_list")
        log("INFO", "project: script folder \"%s\" renamed to \"%s\"" % (old, new))


class TtsProjectListener(sublime_plugin.EventListener):
    def on_load_project_async(self, window):
        check_promoted_folder(window)
        if is_tts_project(window):
            sublime.set_timeout(lambda: script_folder_ok(window), 500)

    def on_post_save_async(self, view):
        w = view.window()
        if w is not None and view.file_name() and w.project_file_name() \
                and os.path.normcase(view.file_name()) == os.path.normcase(w.project_file_name()):
            check_promoted_folder(w)


class TtsContextListener(sublime_plugin.EventListener):
    """Key binding contexts of the package: "tts_project" (the window is a TTS project) and "tts_script" (the view is a
    TTS script or a Lua file of a TTS project), so the shipped key bindings apply nowhere else."""

    def on_query_context(self, view, key, operator, operand, match_all):
        if key == "tts_project":
            value = is_tts_project(view.window())
        elif key == "tts_script":
            value = is_tts_script(view)
        else:
            return None
        if operator == sublime.OP_EQUAL:
            return value == operand
        if operator == sublime.OP_NOT_EQUAL:
            return value != operand
        return None


class TtsMergedViewListener(sublime_plugin.EventListener):
    """Save on a view that is merged in the editor only goes through tts_save_merged; a reload (File > Revert) ends a
    preview's read-only state."""

    def on_text_command(self, view, name, args):
        if name == "save" and merged_in_editor(view):
            return ("tts_save_merged", {})

    def on_window_command(self, window, name, args):
        if name == "save" and merged_in_editor(window.active_view()):
            return ("tts_save_merged", {})

    def on_reload(self, view):
        if view.is_scratch() and view.is_read_only() and view.file_name():
            preview_flags(view, False)

    def on_load(self, view):
        if view.is_scratch() and view.is_read_only() and view.file_name():
            preview_flags(view, False)


_new_project = {}   # New Project: per window the folder chosen in the dialog while the command input asks the rest


class ProjectNameInputHandler(sublime_plugin.TextInputHandler):
    """New Project: the name of the project file, prefilled with the folder's name."""

    def __init__(self, folder, nxt=None):
        self.folder, self.nxt = folder, nxt

    def name(self):
        return "project"

    def placeholder(self):
        return "the project name"

    def initial_text(self):
        return os.path.basename(self.folder)

    def validate(self, text, *rest):
        t = text.strip()
        return bool(t) and not re.search(r"[<>:\"/\\|?*\x00-\x1f]", t)

    def preview(self, text):
        return "Project file: %s" % os.path.join(self.folder, (text.strip() or "?") + ".sublime-project")

    def description(self, text):
        return ""                                          # the next step stands on its own

    def next_input(self, args):
        return self.nxt(args) if self.nxt else None


class ScriptFolderInputHandler(sublime_plugin.TextInputHandler):
    """New Project: the script folder, relative to the project folder."""

    def __init__(self, folder):
        self.folder = folder

    def name(self):
        return "script_folder"

    def placeholder(self):
        return "the script folder"

    def initial_text(self):
        return "scripts"

    def validate(self, text, *rest):
        return bool(text.strip().strip("/\\"))

    def preview(self, text):
        return "Script folder: %s" % os.path.normpath(os.path.join(self.folder, text.strip() or "?"))

    def description(self, text):
        return text.strip()


class TtsNewProjectCommand(sublime_plugin.WindowCommand):
    """Menu bar: a project file for the TTS Editor in a folder chosen (or created) in the system's folder dialog; the
    command input then asks the project name (the folder's name) and the script folder ("scripts"); only at the end the
    script folder is created and the project file written and opened with its settings, so a cancel leaves nothing.
    Sublime 3 has no folder dialog: an input panel asks for the path."""

    def is_visible(self, hide_outside=False, project=None, script_folder=None):
        return is_tts_project(self.window) if hide_outside else True

    def input(self, args):
        ctx = _new_project.get(self.window.id())
        if not ctx:
            return None
        if "project" not in args:
            return ProjectNameInputHandler(ctx["folder"], lambda a: ScriptFolderInputHandler(ctx["folder"]))
        if "script_folder" not in args:
            return ScriptFolderInputHandler(ctx["folder"])
        return None

    def run(self, hide_outside=False, project=None, script_folder=None):
        w = self.window
        if project is None:                                # from the menu: the folder first, then the command input
            _new_project.pop(w.id(), None)
            if hasattr(sublime, "select_folder_dialog"):
                sublime.select_folder_dialog(lambda folder: folder and self.start(folder))
            else:
                w.show_input_panel("Folder of the new TTS project (created if missing):", "",
                                   lambda folder: folder.strip() and self.start(folder.strip()), None, None)
            return
        ctx = _new_project.pop(w.id(), None)
        if not ctx:
            return
        self.create(ctx["folder"], project.strip(), script_folder.strip().strip("/\\"))

    def start(self, folder):
        folder = os.path.normpath(folder)
        if not os.path.basename(folder):
            return error_dialog("a drive root cannot be the project folder")
        _new_project[self.window.id()] = {"folder": folder}
        self.window.run_command("show_overlay", {"overlay": "command_palette", "command": "tts_new_project"})

    def create(self, folder, name, scripts):
        project = os.path.join(folder, name + ".sublime-project")
        if os.path.exists(project):
            return error_dialog("%s exists already" % project)
        os.makedirs(os.path.join(folder, scripts), exist_ok=True)   # the script folder; _history comes beside the project file
        write_text(project, PROJECT_TEMPLATE.replace('"script_folder": "scripts"', '"script_folder": %s' % json.dumps(scripts.replace(os.sep, "/"))))
        open_project_with_settings(project, "tts_settings")
        log("INFO", "project %s created" % project)

PROJECT_TEMPLATE = """{
    "folders":
    [
        { "path": "." }
    ],
    "settings":
    {
        // Settings of the Tabletop Simulator Editor for this project.
        // Any setting can be set here and overrides the package settings.
        "tts_editor":
        {
            // The script folder, relative to this file.
            "script_folder": "scripts",
        }
    },
    // Tools > Build: Save & Play of all scripts (only for a TTS project).
    "build_systems":
    [
        { "name": "Tabletop Simulator", "target": "tts_save_and_play", "mode": "folder", "selector": "source.lua, text.xml" }
    ]
}
"""


def user_settings_exist():
    """The user has package settings of his own (Packages/User/<settings file>)."""
    return os.path.isfile(os.path.join(sublime.packages_path(), "User", SETTINGS_FILE))


def open_project_with_settings(project, settings_command):
    """Opens the project in a new window and then, when the user has no package settings yet, its Settings (three
    columns) - the project file holds what matters most, so settings that exist are left alone."""
    sublime.run_command("new_window")
    w = sublime.active_window()
    w.run_command("open_project_or_workspace", {"file": project})
    if user_settings_exist():
        return

    def settings(tries=20):
        if not w.project_file_name():
            if tries > 0:
                sublime.set_timeout(lambda: settings(tries - 1), 100)
            return
        w.run_command(settings_command)
    sublime.set_timeout(settings, 200)


def build_states(window, files, base=None):
    """Script states for the files. Script and UI of an object (Global included) always travel together - TTS clears
    the part that is not sent - so for each file the partner is read from disk; no .xml file means no UI. The scripts
    get their includes merged; raises IncludeError (nothing is sent) when an included file is missing."""
    base = base or script_folder(window)
    states, done = [], set()
    for path in files:
        fn = os.path.basename(path)
        lua = path if fn.lower().endswith(".lua") else partner_file(path)
        if lua in done:
            continue
        done.add(lua)
        xml = partner_file(lua)
        if fn in (GLOBAL_LUA, GLOBAL_XML):
            name, guid, lua = "Global", "-1", os.path.join(base, GLOBAL_LUA)
            xml = os.path.join(base, GLOBAL_XML)
        else:
            m = OBJECT_RE.match(fn)
            name, guid = m.group(1), m.group(2)
        # every object file is sent: TTS drops a script whose object is not loose in the scene (inside a bag or deck,
        # or gone) without harm, and filtering by the last Get would miss objects taken out of a bag since
        script = merged_text(lua, read_text(lua), window) if os.path.isfile(lua) else ""     # IncludeError: a missing include file
        st = {"name": name, "guid": guid, "script": script, "ui": read_text(xml) if os.path.isfile(xml) else ""}
        if guid == "-1":
            states.insert(0, st)
        else:
            states.append(st)
    return states


def id_mode(window):
    """None (safe_mode off), "first" or "last": where a missing id line is added. safe_mode governs the id line of
    Global, the unique-GUID check of the save file commands and the state file; the old key save_id is still read."""
    v = setting(window, "safe_mode")
    if not has_setting(window, "safe_mode") and has_setting(window, "save_id"):
        v = setting(window, "save_id")                     # the old key of files written before the rename
    if v is False or v is None:
        return None
    return "first" if v == "first" else "last"


def text_id(text):
    """The id of Global's id line anywhere in a script text, or ""."""
    m = ID_RE.search(text or "")
    return m.group(1) if m else ""


def text_ids(text):
    """The ids the other side may carry: the id and, after a Get that changed it, the replaced one ("" = none)."""
    ids = [text_id(text)]
    m = REPLACES_RE.search(text or "")
    if m:
        ids.append(m.group(1))
    return ids


def id_line_of(text):
    """(line index, line) of the id line in text, or (None, None)."""
    for i, line in enumerate((text or "").split("\n")):
        if ID_RE.search(line):
            return i, line
    return None, None


def rewrite_id_line(text, new_id=None, replaces=None, source=None, drop_replaces=False, drop_source=False):
    """Global's id line in the current form with the parts changed as asked; text unchanged when it has no id line."""
    i, line = id_line_of(text)
    if line is None:
        return text
    cur = text_id(line)
    rep = REPLACES_RE.search(line)
    src = SAVE_PATH_RE.search(line)
    new = ID_LINE % (new_id or cur)
    rep_val = replaces if replaces is not None else (rep.group(1) if rep else None)
    if rep_val is not None and not drop_replaces:
        new += ' (replaces "%s")' % rep_val
    src_val = source if source is not None else (src.group(1) if src else None)
    if src_val is not None and not drop_source:
        new += ' - Source: "%s"' % src_val.replace("\\", "/")
    lines = text.split("\n")
    lines[i] = new
    return "\n".join(lines)


def strip_obj_ids(text):
    """An earlier version gave object scripts an id line; it is removed wherever it turns up."""
    return OBJ_ID_RE.sub("", text or "")


def file_id(path):
    try:
        return text_id(read_text(path))
    except (IOError, OSError):
        return ""


def with_id(text, where, new_id):
    """The text with the id line added at the configured end (the text is returned unchanged when it has an id)."""
    if text_id(text):
        return text
    line = ID_LINE % new_id
    if where == "first":
        return line + "\n" + text
    return text + ("" if text.endswith("\n") or text == "" else "\n") + line + "\n"


def ensure_file_id(path, window):
    """Adds the id line to Global.-1.lua when it has none; returns the id ("" when save_id is off)."""
    where = id_mode(window)
    if where is None:
        return ""
    cur = file_id(path)
    if cur:
        return cur
    new = uuid.uuid4().hex[:12]
    write_text(path, with_id(read_text(path), where, new))
    log("INFO", "save id %s written to the %s line of %s" % (new, where, GLOBAL_LUA))
    return new


def history_root(window, base):
    """The _history folder: beside the project file, or inside the script folder when there is no project file."""
    return os.path.join(package_root(window) or base, HISTORY_DIR)


def history_folder(window, base, kind="Local (Get)"):
    """A new _history/<stamp> <kind>/ (not created yet); kinds: "Local (Get)" the files a Get replaces, "TTS (Upload)"
    the game's scripts of the objects a push replaces, "Local (Read)" the whole script folder before a Read,
    "Save (Write)" / "Save (Read)" / "Save (URL)" the save file before it is rewritten."""
    hist = history_root(window, base)
    name = "%s %s" % (stamp(), kind)
    dest = os.path.join(hist, name)
    n = 1
    while os.path.exists(dest):
        n += 1
        dest = os.path.join(hist, "%s-%d %s" % (stamp(), n, kind))
    return dest


def write_history(window, files, dest=None):
    """Copies the files into dest (default: a new history folder) and applies the kept-count."""
    base = script_folder(window)
    hist = history_root(window, base)
    dest = dest or history_folder(window, base)
    if not os.path.isdir(dest):
        os.makedirs(dest)
    for path in files:
        shutil.copy2(path, os.path.join(dest, os.path.basename(path)))
    log("HIST", "%d files copied to %s" % (len(files), os.path.relpath(dest, base)))
    prune_history(window, base)


class Hist(object):
    """A history folder written on demand (setting "history"): the folder is created with the first file; a replaced or
    removed file is copied in - under its path relative to the script folder - before it is overwritten or removed, a
    created file only noted; history.json records replaced / removed / created, or "full" for a complete copy of the
    script folder (Read). Nothing happens when nothing changes. None when the setting is off."""

    def __init__(self, window, base, kind):
        self.window, self.base, self.kind = window, base, kind
        self.dest, self.events, self.full = None, {"replaced": [], "removed": [], "created": []}, False

    @staticmethod
    def make(window, base, kind):
        return Hist(window, base, kind) if setting(window, "history") else None

    def folder(self):
        if self.dest is None:
            self.dest = history_folder(self.window, self.base, self.kind)
            os.makedirs(self.dest)
        return self.dest

    def rel(self, path):
        return os.path.relpath(path, self.base).replace(os.sep, "/")

    def copy(self, path):
        target = os.path.join(self.folder(), self.rel(path).replace("/", os.sep))
        d = os.path.dirname(target)
        if not os.path.isdir(d):
            os.makedirs(d)
        shutil.copy2(path, target)

    def replaced(self, path):
        if os.path.isfile(path):
            self.copy(path)
            self.events["replaced"].append(self.rel(path))

    def removed(self, path):
        if os.path.isfile(path):
            self.copy(path)
            self.events["removed"].append(self.rel(path))

    def created(self, path):
        self.events["created"].append(self.rel(path))

    def full_copy(self, files):
        """Read: every script file as it is now."""
        for path in files:
            self.copy(path)
        self.full = True
        self.events["replaced"] = [self.rel(p) for p in files]

    def finish(self):
        copied = len(self.events["replaced"]) + len(self.events["removed"])
        if not copied and not self.events["created"]:
            return
        data = dict(self.events, kind=self.kind, full=self.full)
        with open(os.path.join(self.folder(), HISTORY_MANIFEST), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        log("HIST", "%d files copied to %s%s" % (copied, os.path.relpath(self.dest, self.base),
                                                 " (%d created, noted)" % len(self.events["created"]) if self.events["created"] else ""))
        prune_history(self.window, self.base)


def prune_history(window, base):
    keep = setting(window, "history_keep")
    hist = history_root(window, base)
    if isinstance(keep, (int, float)) and keep > 0 and os.path.isdir(hist):
        folders = sorted(fn for fn in os.listdir(hist) if STAMP_RE.match(fn) and os.path.isdir(os.path.join(hist, fn)))
        for fn in folders[:-int(keep)] if len(folders) > keep else []:
            shutil.rmtree(os.path.join(hist, fn), ignore_errors=True)
            log("HIST", "removed %s (keeping the newest %d)" % (fn, int(keep)))


def history_state(window, base, chosen):
    """The script folder as it was before the transfer of the history folder chosen: for every file the copy in the
    earliest Local history folder from that stamp on that holds it (a diff folder keeps the file as it was before that
    transfer, a full Read folder everything as it was then), else the file as it is now; a file a manifest records as
    created after the stamp, or missing from a later full copy, did not exist then. Returns ({relative path: source
    path}, [console lines])."""
    root = history_root(window, base)
    stamp = os.path.basename(chosen)[:19]
    folders = sorted(fn for fn in os.listdir(root) if STAMP_RE.match(fn) and " Local (" in fn and fn[:19] >= stamp
                     and os.path.isdir(os.path.join(root, fn)))
    decided, lines, anchored = {}, [], False
    for fn in folders:
        d = os.path.join(root, fn)
        try:
            man = json.load(open(os.path.join(d, HISTORY_MANIFEST), "r", encoding="utf-8"))
        except (OSError, ValueError):
            man = {}
        files = {}
        for r, _, names in os.walk(d):
            for name in names:
                if name != HISTORY_MANIFEST:
                    full = os.path.join(r, name)
                    files[os.path.relpath(full, d).replace(os.sep, "/")] = full
        for rel, src in files.items():
            if rel not in decided:
                decided[rel] = (src, fn)
        for rel in man.get("created") or []:
            if rel not in decided:
                decided[rel] = (None, fn)
        if man.get("full"):
            anchored = True                                # everything not seen by now did not exist at the stamp
            break
    result = {}
    for rel, (src, fn) in decided.items():
        if src:
            result[rel] = src
            lines.append("%-10s %s  <- %s" % ("Restore:", rel, fn))
        else:
            lines.append("%-10s %s  (created later, left out)" % ("Left out:", rel))
    if not anchored:
        for path in folder_script_files(window, base):
            rel = os.path.relpath(path, base).replace(os.sep, "/")
            if rel not in decided:
                result[rel] = path
                lines.append("%-10s %s  <- current file" % ("Restore:", rel))
    return result, lines


QUESTION = ("Are you sure the script should be pushed to the currently loaded file in TTS?\n\n"
            "(TTS does not provide the name of the loaded file. Therefore a unique id is added to the global script "
            "for identification. If the ids do not match (or the id is missing) this dialog comes up.)")
QUESTION_GET = ("Are you sure the scripts of the currently loaded file in TTS should overwrite this project's scripts?\n\n"
                "(TTS does not provide the name of the loaded file. Therefore a unique id is added to the global script "
                "for identification. If the ids do not match (or the id is missing) this dialog comes up.)")


# ------------------------------------------------------------ file interface --
# An external program (a build script, an AI assistant, ...) drives TTS by dropping small .json files into
# <file_interface_folder>/outbox/ (relative to the folder holding the project file); the package carries them out and
# mirrors the TTS output panel into <log_folder>/log.txt (the log is on while the interface is on). Commands:
#   {"cmd": "getScripts"}                       scripts of the loaded save -> <file_interface_folder>/inbox/ (the sources stay untouched)
#   {"cmd": "saveAndPlay"}                      push every script file of the folder
#   {"cmd": "exec", "guid": "-1", "script": "..."}   run Lua in Global (or in the object with that GUID)
#   {"cmd": "custom", "payload": {...}}         a custom message to the mod (onExternalMessage)

def interface_windows():
    """(window, interface folder) for every window whose project enables the file interface."""
    out = []
    for w in sublime.windows():
        if setting(w, "file_interface"):
            base = package_root(w)
            if base:
                sub = setting(w, "file_interface_folder") or "_bridge"
                out.append((w, os.path.normpath(os.path.join(base, sub))))
    return out


def start_poller():
    global _poller_running
    if _poller_running:
        return
    _poller_running = True
    sublime.set_timeout(poll_outbox, 1000)


def package_root(window):
    """Where the package's own folders go (_history, _bridge, the log): the folder holding the project file, or the
    script folder when there is no project file; None without either."""
    pf = window.project_file_name() if window is not None else None
    return os.path.dirname(pf) if pf else script_folder(window)


def log_path(window):
    """<log_folder>/log.txt of a window (relative to the project file's folder), or None when it has neither a project
    file nor a script folder."""
    base = package_root(window)
    if not base:
        return None
    sub = setting(window, "log_folder") or ""
    return os.path.normpath(os.path.join(base, os.path.expandvars(os.path.expanduser(sub)), "log.txt"))


def log_files():
    """The log files to mirror the panel into: one per window with "log" on - or with the file interface on, which
    needs the log for its answers."""
    files = set()
    for w in sublime.windows():
        if setting(w, "log") or setting(w, "file_interface"):
            lf = log_path(w)
            if lf:
                files.add(lf)
    return files


def poll_outbox():
    global _logfiles
    try:
        wins = interface_windows()
        _logfiles = log_files()
        for w, folder in wins:
            outbox = os.path.join(folder, "outbox")
            if not os.path.isdir(outbox):
                continue
            for fn in sorted(os.listdir(outbox)):
                if not fn.lower().endswith(".json"):
                    continue
                path = os.path.join(outbox, fn)
                try:
                    cmd = json.loads(read_text(path))
                except (IOError, OSError):
                    continue                      # still being written
                except ValueError:
                    if time.time() - os.path.getmtime(path) > 30:
                        os.rename(path, path + ".bad")
                        log("WARN", "unparseable command file, renamed to %s.bad" % fn)
                    continue
                os.remove(path)
                try:
                    run_file_command(w, folder, cmd, fn)
                except Exception as e:
                    log("ERR", "command %s failed: %s" % (fn, e))
    finally:
        sublime.set_timeout(poll_outbox, 1000)


def run_file_command(window, folder, cmd, fn):
    name = cmd.get("cmd") if isinstance(cmd, dict) else None
    if name == "getScripts":
        if not ensure_listener(window):
            log("ERR", "getScripts: nothing can be received (port taken)")
            return
        _incoming["folder"], _incoming["suffix"] = os.path.join(folder, "inbox"), ""
        expect_answer(+1)
        if send({"messageID": 0}):
            log("PULL", "requested all scripts from TTS (-> %s)" % os.path.join(os.path.basename(folder), "inbox"))
        else:
            expect_answer(-1)
            _incoming["folder"] = None
    elif name == "saveAndPlay":
        files = folder_script_files(window)
        try:
            states = build_states(window, files)
        except IncludeError as e:
            log("ERR", "saveAndPlay: nothing pushed - " + str(e).replace("\n", " "))
            return
        if not states:
            log("WARN", "saveAndPlay: no script files in %s" % script_folder(window))
            return

        def push():
            if send({"messageID": 1, "scriptStates": states}):
                log("PUSH", "Save & Play (file interface): %d scripts, %d chars - save id not checked" % (len(states), sum(len(s["script"]) for s in states)))
                if ensure_listener(window):
                    expect_push_result(window, states, False)
        if setting(window, "history") and ensure_listener(window):
            backup_then(window, script_folder(window), push,
                        lambda: (log("WARN", "the scripts TTS runs could not be retrieved for the history - pushed without backup"), push()))
        else:
            push()
    elif name == "exec":
        script = cmd.get("script") or ""
        ensure_listener(window)
        if send({"messageID": 3, "guid": str(cmd.get("guid") or "-1"), "script": script}):
            preview = re.sub(r"\s+", " ", script)
            log("EXEC", "[%s] %s" % (cmd.get("guid") or "-1", preview[:90] + ("..." if len(preview) > 90 else "")))
    elif name == "custom":
        if send({"messageID": 2, "customMessage": cmd.get("payload")}):
            log("SEND", "custom message")
    else:
        log("WARN", "unknown command %r in %s" % (name, fn))


def norm_script(text):
    return (text or "").replace("\r\n", "\n").rstrip()


def verify_push(window, sent, states, dialog):
    """After a push TTS reloads and sends the scripts it now runs: compare them with what was sent. Reports objects
    whose script TTS did not take (not loose in the scene) and scripts that differ (should never happen)."""
    loaded = dict((str(st.get("guid", "")), st) for st in states)
    missing, differ = [], []
    for guid, st in sent.items():
        if guid not in loaded:
            missing.append("%s (%s)" % (st["name"], guid))
        elif norm_script(loaded[guid].get("script")) != norm_script(st["script"]):
            differ.append("%s (%s)" % (st["name"], guid))
    if not missing and not differ:
        log("INFO", "push verified: TTS runs the %d scripts as sent" % len(sent))
        return
    lines = []
    if missing:
        lines.append("Scripts TTS did not take - their objects are not loose in the scene (inside a bag or deck, or gone):\n  " + "\n  ".join(missing))
    if differ:
        lines.append("Scripts TTS runs differently from what was sent (check these!):\n  " + "\n  ".join(differ))
    log("WARN", "push result: " + " | ".join(l.replace("\n  ", " ") for l in lines))
    if not dialog or not setting(window, "report_push_result"):
        return
    text = "Save & Play: TTS reloaded, but not everything matches what was sent.\n\n" + "\n\n".join(lines)
    text += "\n\n\"Don't show again\" sets \"report_push_result\": false in this project's settings; the result is still written to the TTS output panel."
    answer = sublime.yes_no_cancel_dialog(text, "OK", "Don't show again")
    if answer == sublime.DIALOG_NO:
        if window is not None and window.project_file_name():
            pd = window.project_data() or {}
            pd.setdefault("settings", {}).setdefault("tts_editor", {})["report_push_result"] = False
            set_project_data_clean(window, pd)
        else:
            st = sublime.load_settings(SETTINGS_FILE)
            st.set("report_push_result", False)
            sublime.save_settings(SETTINGS_FILE)
        log("INFO", "push results are no longer reported in a dialog (report_push_result = false)")


def backup_then(window, base, then, on_failure, files=None):
    """History: fetch the scripts TTS runs now into a new history folder - of the objects the files belong to, the
    state the push replaces - then call then(fetched states) - or then() when it takes no argument."""
    dest = history_folder(window, base, "TTS (Upload)")
    _incoming["folder"], _incoming["suffix"] = dest, ""
    if files:
        only = set()
        for f in files:
            m = OBJECT_RE.match(os.path.basename(f))
            only.add(m.group(2) if m else "-1")
        _incoming["only"] = only

    def got(m):
        fetched = m.get("scriptStates") or []
        save_incoming_scripts(fetched, window)
        try:
            then(fetched)
        except TypeError:
            then()
    wait_for(1, got, 60, on_failure)
    log("PULL", "requesting the scripts TTS runs now for the history (%s)" % os.path.join(HISTORY_DIR, os.path.basename(dest)))
    expect_answer(+1)
    if not send({"messageID": 0}):
        expect_answer(-1)
        _waiters[:] = [e for e in _waiters if e[0] != 1]
        _incoming["folder"], _incoming["suffix"], _incoming["only"] = None, "", None


def expect_push_result(window, states, dialog):
    """Waits (up to 90 s) for the script list TTS sends after the reload and verifies it."""
    sent = dict((st["guid"], st) for st in states)
    wait_for(1, lambda m: verify_push(window, sent, m.get("scriptStates") or [], dialog), 90,
             lambda: log("WARN", "no script list from TTS after the push - result not verified (did the save reload?)"))


# ----------------------------------------------------------------- commands --

class TtsGetScriptsCommand(sublime_plugin.WindowCommand):
    """Ask TTS for all scripts; they arrive on the listener and are written to the script folder. Enabled in a TTS project
    only (a project file with a "tts_editor" block), like every command that reads or writes the script folder."""

    def is_visible(self, hide_outside=False):
        return is_tts_project(self.window) if hide_outside else True

    def is_enabled(self, hide_outside=False):
        return is_tts_project(self.window)

    def run(self, hide_outside=False):
        if not script_folder_ok(self.window):
            return
        folder = script_folder(self.window)
        if not folder:
            error_dialog("open a project with a folder, or set \"script_folder\"")
            return
        if not os.path.isfile(os.path.join(folder, GLOBAL_LUA)):   # nothing here yet: the save file delivers more than the API can
            if id_mode(self.window):
                if sublime.ok_cancel_dialog("The first fetch of a project has to be \"Read Scripts from Save File\" (safe mode): it reads all "
                                            "scripts, also those of objects inside containers, and makes the GUIDs of the save unique, which "
                                            "the later Gets rely on.\n\nRead from a save file now?", "Read from Save"):
                    self.window.run_command("tts_get_from_save")
                return
            r = sublime.yes_no_cancel_dialog(
                "It seems you fetch the scripts for the first time. If so, it is strongly recommended to use \"Read Scripts from "
                "Save File\", which reads all scripts, also those of objects inside containers, which this command cannot do.\n\n"
                "Proceed anyway, or read from a save file instead?", "Proceed", "Read from Save")
            if r == sublime.DIALOG_CANCEL:
                return
            if r == sublime.DIALOG_NO:
                return self.window.run_command("tts_get_from_save")
        elif setting(self.window, "confirm_get"):
            if not sublime.ok_cancel_dialog("Get Lua Scripts from the game?\n\nScript files in\n%s\nwill be overwritten." % folder, "Get"):
                return
        expect_answer(+1)
        log("INFO", "Starting Get Lua Scripts...")
        if not ensure_listener(self.window):
            log("ERR", "nothing can be received: the port is taken (see above)")
            return
        if send({"messageID": 0}):
            log("PULL", "requested all scripts from TTS")
        else:
            expect_answer(-1)


def folder_has_scripts(path):
    return bool(path) and os.path.isfile(os.path.join(path, GLOBAL_LUA))


class TtsSaveAndPlayCommand(sublime_plugin.WindowCommand):
    """Push script files to TTS, which reloads the save with them.
    mode "open" (default): the open script files; "folder": every script file of the script folder; "current": the
    active file. From the side bar: files=[...] pushes those files, dirs=[...] pushes a folder (the script folder, or -
    after a confirmation - any other folder holding a Global.-1.lua, e.g. a history snapshot)."""

    def run(self, mode=None, files=None, dirs=None, group=None, index=None, hide_outside=False, **kwargs):   # kwargs: whatever a build system passes along
        w = self.window
        if not script_folder_ok(w):
            return
        base = script_folder(w)
        if dirs and in_script_folder(w, dirs[0]):             # the script folder or a folder below it: all scripts
            dirs = None
            mode = "folder"
        from_history = False
        if dirs:
            base = os.path.normpath(dirs[0])
            hist_root = history_root(w, script_folder(w) or base)
            from_history = os.path.normcase(base).startswith(os.path.normcase(hist_root) + os.sep)
            if from_history:                                   # a history folder
                r = sublime.yes_no_cancel_dialog("The full state of this history will be recreated with all file changes from later history "
                                                 "folders.\n\nDo you want to proceed, or only upload the files present in this history folder?",
                                                 "Full State", "Present Files")
                if r == sublime.DIALOG_CANCEL:
                    return
                if r == sublime.DIALOG_YES:
                    files, lines = history_state(w, script_folder(w), base)
                    if not files:
                        return error_dialog("nothing to restore from \"%s\"" % base)
                    log("INFO", "Starting Save & Play (full state of %s)..." % os.path.basename(base))
                    for line in lines:
                        log("XFER", line)
                    base = tempfile.mkdtemp(prefix="tts-history-")
                    for rel, src in files.items():
                        target = os.path.join(base, rel.replace("/", os.sep))
                        d = os.path.dirname(target)
                        if not os.path.isdir(d):
                            os.makedirs(d)
                        shutil.copy2(src, target)
                if not folder_script_files(w, base):
                    return error_dialog("no script files in \"%s\"" % base)
            else:
                if not folder_has_scripts(base):
                    return error_dialog("no %s in \"%s\"" % (GLOBAL_LUA, base))
                if not sublime.ok_cancel_dialog("All scripts in this folder are sent to TTS as Save & Play. Proceed?", "Proceed"):
                    return
            mode = "folder"
        if not from_history and not folder_has_scripts(base):
            error_dialog("no %s in \"%s\" - open a project with the script folder or set \"script_folder\"" % (GLOBAL_LUA, base))
            return
        mode = mode or "open"
        if files:
            files = with_partners([f for f in files if is_script_file(w, f)])
            if not files:
                return error_dialog("none of the selected files is a script file of this project")
        elif mode == "current":
            fn = menu_file(w, None, group, index)
            if not is_script_file(w, fn):
                return error_dialog("the current file is not a script file of this project")
            files = with_partners([fn])
        elif mode == "open":
            files = with_partners(sorted(set(v.file_name() for v in w.views() if is_script_file(w, v.file_name()))))
            if not files:
                log("WARN", "no script files are open - nothing to push (open %s or an object script, or use Save & Play (all scripts))" % GLOBAL_LUA)
                return
        else:
            files = folder_script_files(w, base)
        # unsaved files among the used ones: save them (Save Used Files on Build) or ask
        wanted = set(os.path.normcase(f) for f in files)
        dirty = [v for v in w.views() if v.is_dirty() and v.file_name() and os.path.normcase(v.file_name()) in wanted]
        if dirty:
            if not setting(w, "save_used_on_build"):
                if not sublime.ok_cancel_dialog("%d script file(s) are not saved:\n\n%s\n\nSave them and push?" % (len(dirty), "\n".join(os.path.basename(v.file_name()) for v in dirty)), "Save and push"):
                    return
            for v in dirty:
                v.run_command("save")
                xfer("saved", rel_name(w, v.file_name()))
        self.files = files
        self.base = base
        self.global_path = os.path.join(base, GLOBAL_LUA)
        log("INFO", "Starting Save & Play...")

        listening = ensure_listener(w)
        if id_mode(w) is not None:
            project_id = ensure_file_id(self.global_path, w)
            if listening:
                # the loaded save reports its id through a custom message (messageID 4) - more reliable than the
                # return value of Execute Lua, which not every TTS version sends
                script = ("local s = Global.getLuaScript() or '' "
                          "sendExternalMessage({tts_editor_id = string.match(s, 'Unique ID: \"([%w%-]+)\"') or string.match(s, 'tts%-editor%-id:[ \\t]*([%w%-]+)') or ''})")
                wait_for(4, lambda m: self.check_id(project_id, m["customMessage"]["tts_editor_id"]), 5,
                         lambda: self.no_answer(project_id),
                         match=lambda m: isinstance(m.get("customMessage"), dict) and "tts_editor_id" in m["customMessage"])
                if not send({"messageID": 3, "guid": "-1", "script": script}):
                    _waiters[:] = [e for e in _waiters if e[0] != 4]
                return
            log("WARN", "save id not checked - nothing can be received (port taken)")
        self.proceed()

    def no_answer(self, project_id):
        text = ("TTS did not answer the id check (is the game running with a save loaded? see the TTS output panel).\n\n"
                + QUESTION + "\n\nGo ahead and push?")
        if sublime.ok_cancel_dialog(text, "Push"):
            self.proceed()
        else:
            log("INFO", "push cancelled - no answer to the id check")

    def check_id(self, project_id, loaded_id):
        loaded_id = str(loaded_id or "")
        local_ids = text_ids(read_text(self.global_path)) if os.path.isfile(self.global_path) else [project_id]
        if loaded_id in local_ids:
            if len(local_ids) > 1:                          # the id a Get took over is confirmed: the "replaces" part has done its job
                write_text(self.global_path, rewrite_id_line(read_text(self.global_path), drop_replaces=True))
            self.proceed()
            return
        text = QUESTION + "\n\nLoaded file: %s\nThis project: %s" % (loaded_id or "no id yet", project_id)
        if setting(self.window, "history"):
            text += "\n\nThe scripts TTS runs now are saved to the history folder before they are replaced."
        text += "\n\nGo ahead and push?"
        if not sublime.ok_cancel_dialog(text, "Push"):
            log("INFO", "push cancelled - id %s loaded, project has %s" % (loaded_id or "none", project_id))
            return
        self.proceed()

    def proceed(self):
        """History on: the scripts TTS runs now go to a history folder first (the state this push replaces), then push."""
        if setting(self.window, "history") and listener_running():
            backup_then(self.window, self.base, self.push, self.backup_timeout, self.files)
        else:
            if setting(self.window, "history"):
                log("WARN", "history: the scripts TTS runs could not be retrieved (nothing can be received) - pushed without backup")
            self.push()

    def backup_timeout(self):
        _incoming["folder"], _incoming["suffix"] = None, ""
        if sublime.ok_cancel_dialog("The scripts, currently in TTS, could not be retrieved for backup.\n\nPush anyways?", "Push"):
            self.push()
        else:
            log("INFO", "push cancelled - no backup of the scripts TTS runs")

    def is_enabled(self, mode=None, files=None, dirs=None, group=None, index=None, hide_outside=False, **kwargs):
        if not is_tts_project(self.window):
            return False
        if mode == "current":
            return is_script_file(self.window, menu_file(self.window, None, group, index))
        return True

    # side bar: Sublime fills "files": [] / "dirs": [] with the clicked items - an EMPTY list on the other kind of item
    def is_visible(self, mode=None, files=None, dirs=None, context=False, group=None, index=None, hide_outside=False, **kwargs):
        """side bar / right-click menu entries (context=true) are shown only where they apply; menu bar entries always:
        files - script files (.lua or .xml); folders - the script folder and its subfolders, or a folder holding a
        Global.-1.lua (a history snapshot)"""
        if hide_outside and not is_tts_project(self.window):
            return False
        if files is not None:
            return bool(files) and any(is_script_file(self.window, f) for f in files)
        if dirs is not None:
            return bool(dirs) and any(in_script_folder(self.window, d) or folder_has_scripts(d) for d in dirs)
        if context and mode == "current":
            return self.is_enabled(mode, group=group, index=index)
        return True

    def push(self, fetched=None):
        w = self.window
        try:
            states = build_states(w, self.files, self.base)
        except IncludeError as e:
            log("ERR", "push cancelled - " + str(e).replace("\n", " "))
            return error_dialog("nothing pushed.\n\n" + str(e))
        if not states:
            log("WARN", "nothing to push")
            return
        if fetched and id_mode(w):                          # other loose objects with exactly the old script: update them too?
            game = {str(f.get("guid", "")): f for f in fetched}
            objs = [({"LuaScript": f.get("script") or "", "XmlUI": f.get("ui") or "", "GUID": g, "Nickname": f.get("name") or ""}, [])
                    for g, f in game.items() if g != "-1"]
            by_guid = {o["GUID"]: o for o, _ in objs}
            if not identical_scripts_ok(w, [(st, by_guid.get(st["guid"])) for st in states if st["guid"] != "-1"], objs):
                return log("INFO", "push cancelled")
            sent = set(st["guid"] for st in states)
            files = files_by_guid(w)
            for o, _ in objs:                               # twins that got the new script are sent along; their local files follow
                if o["GUID"] not in sent and o.get("_updated"):
                    states.append({"name": o["Nickname"], "guid": o["GUID"], "script": o["LuaScript"], "ui": o["XmlUI"], "_twin": True})
                    if files.get(o["GUID"].lower()):
                        write_text(files[o["GUID"].lower()], o["LuaScript"])
        if id_mode(w):
            state = load_state(w)
            for st in states:
                e = state["objects"].setdefault(st["guid"], {})
                e["hash"], e["name"] = script_hash(st["script"]), ("Global" if st["guid"] == "-1" else safe_name(st["name"]))
                e.setdefault("container", None)
            save_state(w, state)
        total = sum(len(s["script"]) for s in states)
        files = files_by_guid(w)
        for st in states:
            xfer("twin" if st.pop("_twin", False) else "uploaded", state_name(w, st, files))
        if send({"messageID": 1, "scriptStates": states}):
            log("PUSH", "Save & Play: %d scripts, %d chars (%s)" % (len(states), total, ", ".join(os.path.basename(f) for f in self.files)))
            sublime.status_message("TTS: %d scripts sent" % len(states))
            if ensure_listener(w):      # errors from the reload arrive during the grace period; the script list TTS sends is verified
                expect_push_result(w, states, True)


STATEMENT_RE = re.compile(r"^\s*(local|if|for|while|do|function|return|repeat|break|goto)\b")


OUTPUT_CALL_RE = re.compile(r"(?:log|print|broadcastToAll|broadcastToColor|printToAll|printToColor)\s*\(")


def is_expression(code):
    """Whether a piece of code reads as one Lua expression (sent as "return <code>" so its values can be shown):
    one line, no statement keyword at its start, no ";", no assignment outside brackets and strings. Everything else
    runs as statements, so does a call of an output function (log, print, broadcastToAll, ...): its own return
    value would only clutter the panel after its output."""
    code = code.strip()
    if not code or "\n" in code or STATEMENT_RE.match(code) or OUTPUT_CALL_RE.match(code):
        return False
    bare = re.sub(r'"(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27', '""', code)      # strings out
    while True:                                                               # bracketed parts out, inside first
        stripped = re.sub(r"\([^()\[\]{}]*\)|\[[^()\[\]{}]*\]|\{[^()\[\]{}]*\}", "_", bare)
        if stripped == bare:
            break
        bare = stripped
    return ";" not in bare and not re.search(r"(?<![=~<>])=(?!=)", bare)


def exec_chunk(code, values="if not (__r.n == 1 and __r[1] == nil) then for __i = 1, __r.n do log(__r[__i]) end end"):
    """The Lua sent for a piece of code: an expression is evaluated and its values logged (TTS's log formats tables);
    statements run as they are, their own return values logged too. values: the Lua that handles the packed results
    __r (__r.n values). TTS has no load(), so the package decides what is an expression (is_expression)."""
    body = ("return " + code.strip()) if is_expression(code) else code
    return ("local __f = function()\n%s\nend\n"
            "local __r = table.pack(__f())\n%s\n") % (body, values)


def execute(window, code, chunk=None, tag="EXEC"):
    """Sends code to Global through exec_chunk (or the given chunk) and logs the call."""
    ensure_listener(window)
    if send({"messageID": 3, "guid": "-1", "script": chunk or exec_chunk(code)}):
        preview = re.sub(r"\s+", " ", code)
        log(tag, preview[:90] + ("..." if len(preview) > 90 else ""))
        return True
    return False


class TtsExecuteCommand(sublime_plugin.WindowCommand):
    """Run Lua in Global; print() output and the values of an expression (or the chunk's return values) show in the
    panel. what = "selection" (the selection of the active view; greyed out without one), "file" (the whole file: the
    active view, the clicked tab or the side bar's file) or "auto" (the selection, else the file - for a key binding)."""

    def code(self, what="auto", files=None, group=None, index=None):
        w = self.window
        if what != "file":
            v = w.active_view()
            parts = [v.substr(r) for r in v.sel() if not r.empty()] if v else []
            if parts:
                return "\n".join(parts)
            if what == "selection":
                return ""
        fn = menu_file(w, files, group, index)
        if files is not None or group is not None:
            if script_kind(w, fn) != "lua":
                return ""
            v = w.find_open_file(fn)
            return view_text(v) if v is not None else read_text(fn)
        v = w.active_view()
        return v.substr(sublime.Region(0, v.size())) if v else ""

    def run(self, what="auto", context=False, files=None, group=None, index=None, hide_outside=False):
        code = self.code(what, files, group, index)
        if code.strip():
            execute(self.window, code)

    def is_enabled(self, what="auto", context=False, files=None, group=None, index=None, hide_outside=False):
        if not is_tts_project(self.window):
            return False
        if what == "selection":
            v = self.window.active_view()
            return bool(v) and any(not r.empty() for r in v.sel())
        return True

    def is_visible(self, what="auto", context=False, files=None, group=None, index=None, hide_outside=False):
        # right-click menus: only for a Lua script file of the project; menu bar and palette: always
        if hide_outside and not is_tts_project(self.window):
            return False
        if context or files is not None or group is not None:
            return script_kind(self.window, menu_file(self.window, files, group, index)) == "lua"
        return True


# ---------------------------------------------------------------- state file --
# .tts-editor-state.json beside the project file (safe_mode): per GUID the container it sat in at the last Read from
# Save (None = loose), the hash of its script as last transferred and its name. Get uses it to tell an object taken out
# of a bag from a loose object that happens to carry a contained object's GUID, and to see local changes since the last
# transfer (the conflict check).

import hashlib


def script_hash(text):
    return hashlib.sha1(norm_script(text or "").encode("utf-8")).hexdigest()[:16]


def state_path(window):
    root = package_root(window)
    return os.path.join(root, STATE_FILE) if root else None


def load_state(window):
    path = state_path(window)
    if path and os.path.isfile(path):
        try:
            return json.loads(read_text(path))
        except (OSError, ValueError):
            pass
    return {"objects": {}}


def save_state(window, state):
    path = state_path(window)
    if path and id_mode(window):
        write_text(path, json.dumps(state, indent=1, sort_keys=True))


def note_transfer(window, guid, text, container=None, name=None, keep_container=False):
    """Records a transferred script in the state: hash, container (None = loose; keep_container: leave as it is), name."""
    st = load_state(window)
    entry = st["objects"].setdefault(guid, {})
    entry["hash"] = script_hash(text)
    if not keep_container:
        entry["container"] = container
    if name is not None:
        entry["name"] = name
    save_state(window, st)
    return st


# ------------------------------------------------------------- save file --
# Read Scripts from Save File / Write Scripts to Save File: the scripts in a save's JSON, read and written directly -
# also those of objects inside bags and decks, which the API never delivers - without TTS running.
# Global: "LuaScript" / "XmlUI" at the top; objects: "ObjectStates", nested in "ContainedObjects" and "States".
# Every object file is <Name>.<GUID>.lua; with safe_mode the save is kept free of duplicate GUIDs (a contained copy
# gets a new GUID; nothing can refer to a contained object by GUID, so no script needs a change), which is what lets an
# object keep its GUID when it leaves a container.

def saves_folder(window):
    f = os.path.expandvars(os.path.expanduser(str(setting(window, "saves_folder") or "")))
    return f if f and os.path.isdir(f) else None


def tts_folder(window):
    """The TTS user folder (Saves, Mods, ... below it): the parent of saves_folder."""
    sf = saves_folder(window)
    return os.path.dirname(sf) if sf else None


def is_tts_save(window, path):
    """a .json below the TTS user folder (a save, a saved object, a mod)"""
    tf = tts_folder(window)
    if not tf or not path or not path.lower().endswith(".json"):
        return False
    return os.path.normcase(os.path.normpath(path)).startswith(os.path.normcase(tf) + os.sep)


def text_save_path(text):
    m = SAVE_PATH_RE.search(text or "")
    return m.group(1).strip() if m else ""


def save_objects(data):
    """Every object of a save with its container chain: [(obj, chain)], chain = GUIDs of the containers around it (outermost
    first), [] for an object loose in the scene. Alternate states count as contained in their object."""
    out = []

    def visit(obj, chain):
        out.append((obj, chain))
        g = str(obj.get("GUID") or "")
        for sub in obj.get("ContainedObjects") or []:
            visit(sub, chain + [g])
        for sub in (obj.get("States") or {}).values():
            visit(sub, chain + [g])
    for obj in data.get("ObjectStates") or []:
        visit(obj, [])
    return out


def new_guid(taken):
    while True:
        g = uuid.uuid4().hex[:6]
        if g not in taken:
            taken.add(g)
            return g


def unique_guids(data):
    """Gives every duplicate GUID of the save a new one - the loose object keeps its GUID, contained copies change (both
    contained: the first keeps it). Returns [(old, new, name, container)] of the changes."""
    objects = save_objects(data)
    taken = set(str(o.get("GUID") or "").lower() for o, _ in objects)
    groups = {}
    for obj, chain in objects:
        groups.setdefault(str(obj.get("GUID") or "").lower(), []).append((obj, chain))
    changes = []
    for guid, items in groups.items():
        if len(items) < 2 or not guid:
            continue
        items.sort(key=lambda it: len(it[1]))            # loose first, then by depth: the first keeps the GUID
        for obj, chain in items[1:]:
            g = new_guid(taken)
            obj["GUID"] = g
            changes.append((guid, g, obj.get("Nickname") or obj.get("Name") or "", chain[-1] if chain else None))
    return changes


def read_save(path):
    """(data, newline) of a save file; the key order is kept so the file can be written back in its own order."""
    with open(path, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8-sig")
    return json.loads(text), ("\r\n" if "\r\n" in text[:2000] else "\n")


def write_save(path, data, newline):
    for obj, _ in save_objects(data):                      # working marks of the identical-scripts check never reach the file
        obj.pop("_updated", None)
    text = json.dumps(data, indent=2, ensure_ascii=False)
    if newline != "\n":
        text = text.replace("\n", newline)
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))


def save_dialog(window, callback):
    """The system's open dialog for a save file, started in the Saves folder; a chosen .png maps to its .json."""
    def chosen(path):
        if not path:
            return
        if path.lower().endswith(".png"):
            path = path[:-4] + ".json"
            if not os.path.isfile(path):
                return error_dialog("there is no save \"%s\" for this picture" % os.path.basename(path))
        callback(os.path.normpath(path))
    types = [("TTS saves", ["json", "png"]), ("Pictures of saves", ["png"]), ("Save files", ["json"])]
    if hasattr(sublime, "open_dialog"):
        sublime.open_dialog(chosen, file_types=types, directory=saves_folder(window))
    else:
        window.show_input_panel("Save file (.json):", saves_folder(window) or "", chosen, None, None)


def files_by_guid(window):
    """{GUID (lower): lua path} of the project's object files."""
    out = {}
    for path in folder_script_files(window):
        m = OBJECT_RE.match(os.path.basename(path))
        if m and m.group("ext") == "lua":
            out[m.group(2).lower()] = path
    return out


def rename_script_files(old_lua, new_lua):
    """Renames a script file and its UI partner (the files follow their object's name); True when something moved."""
    if os.path.normcase(old_lua) == os.path.normcase(new_lua):
        return False
    for a, b in ((old_lua, new_lua), (partner_file(old_lua), partner_file(new_lua))):
        if os.path.isfile(a):
            if os.path.isfile(b):
                os.remove(b)
            os.replace(a, b)
    return True


def save_mismatch(window, path, other_text, verb):
    """The dialog before reading from / writing to a save that is not the project's: source and/or id differ (safe_mode).
    True = go ahead. verb: "read" / "write"."""
    if not id_mode(window):
        return True
    base = script_folder(window)
    local = read_text(os.path.join(base, GLOBAL_LUA)) if os.path.isfile(os.path.join(base, GLOBAL_LUA)) else ""
    if not local:
        return True
    src = text_save_path(local)
    local_ids = text_ids(local)
    other_id = text_id(other_text)
    src_differs = bool(src) and os.path.normcase(os.path.normpath(src)) != os.path.normcase(os.path.normpath(path))
    id_differs = other_id not in local_ids
    if not src_differs and not id_differs:
        return True
    now = "the file to %s them %s now is '%s'" % (verb, "from" if verb == "read" else "to", path.replace("\\", "/"))
    if src_differs and id_differs:
        text = ("The local scripts were originally read from '%s' (%s) and their unique ID '%s' does not match the one in that "
                "file '%s'." % (src, now, local_ids[0] or "none", other_id or "none"))
    elif src_differs:
        text = "The local scripts were originally read from '%s', while %s." % (src, now)
    else:
        text = "The local scripts' unique ID '%s' does not match the one of the file to %s now '%s'." % (local_ids[0] or "none", verb, other_id or "none")
    return sublime.ok_cancel_dialog(text + "\n\nProceed?", "Proceed")


class TtsGetFromSaveCommand(sublime_plugin.WindowCommand):
    """Read Scripts from Save File: all scripts of a save, nested objects included, into the script folder. files=[...]:
    the save clicked in the side bar (a .json below the TTS folder), else the file dialog."""

    def is_enabled(self, files=None, hide_outside=False):
        return is_tts_project(self.window) and (files is None or (len(files) == 1 and is_tts_save(self.window, files[0])))

    def is_visible(self, files=None, hide_outside=False):
        if files is not None:
            return self.is_enabled(files)
        return is_tts_project(self.window) if hide_outside else True

    def run(self, files=None, hide_outside=False):
        w = self.window
        if not script_folder_ok(w):
            return
        if not script_folder(w):
            return error_dialog("open a project with a folder, or set \"script_folder\"")
        text = "Read the scripts from a save file.\n\nIf the game is open in TTS and scripts were changed there, save it first, or the file is stale."
        if not sublime.ok_cancel_dialog(text, "Choose file" if not files else "Read"):
            return
        if files:
            return self.pull(os.path.normpath(files[0]))
        save_dialog(w, self.pull)

    def pull(self, path):
        w = self.window
        base = script_folder(w)
        objdir = objects_folder(w, base)
        where = id_mode(w)
        try:
            data, newline = read_save(path)
        except (OSError, ValueError) as e:
            return error_dialog("cannot read %s\n\n%s" % (path, e))
        if not save_mismatch(w, path, data.get("LuaScript") or "", "read"):
            return log("INFO", "Read from save cancelled")
        log("INFO", "Starting Read Scripts from Save File...")
        existing = folder_script_files(w)
        changed_save = False
        if where:
            changes = unique_guids(data)
            if changes:
                lines = ["%s -> %s  %s%s" % (o, n, name, " (in %s)" % c if c else "") for o, n, name, c in changes]
                if not sublime.ok_cancel_dialog("%d objects share a GUID with another object. The copies inside containers get new GUIDs, the save "
                                                "file is rewritten and must be reloaded in TTS afterwards.\n\n%s\n\nProceed?"
                                                % (len(changes), "\n".join(lines[:12]) + ("\n..." if len(lines) > 12 else "")), "Proceed"):
                    return log("INFO", "Read from save cancelled (duplicate GUIDs)")
                for o, n, name, c in changes:
                    log("INFO", "GUID %s -> %s for %s%s" % (o, n, name, " (in %s)" % c if c else ""))
                changed_save = True
        elif existing and setting(w, "confirm_get"):
            if not sublime.ok_cancel_dialog("Read the scripts from \"%s\"?\n\nScript files in\n%s\nwill be overwritten." % (os.path.basename(path), base), "Read"):
                return
        if existing and setting(w, "history"):
            h = Hist(w, base, "Local (Read)")
            h.full_copy(existing)
            h.finish()
        state = load_state(w)
        by_guid = files_by_guid(w)
        # Global
        gscript = strip_obj_ids(data.get("LuaScript") or "")
        if where:
            gscript = with_id(gscript, where, uuid.uuid4().hex[:12])
            gscript = rewrite_id_line(gscript, source=path, drop_replaces=True)
        if gscript != (data.get("LuaScript") or ""):
            data["LuaScript"] = gscript
            changed_save = True
        put_file(w, os.path.join(base, GLOBAL_LUA), gscript)
        if data.get("XmlUI") is not None:
            put_file(w, os.path.join(base, GLOBAL_XML), data.get("XmlUI") or "")
        state["objects"]["-1"] = {"hash": script_hash(gscript), "container": None, "name": "Global"}
        count, renamed, inside, seen, xmls = 1, 0, 0, set(), (1 if data.get("XmlUI") is not None else 0)
        for obj, chain in save_objects(data):
            script, ui = strip_obj_ids(obj.get("LuaScript") or ""), obj.get("XmlUI") or ""
            if script != (obj.get("LuaScript") or ""):
                obj["LuaScript"] = script
                changed_save = True
            if not script.strip() and not ui.strip():
                continue
            guid = str(obj.get("GUID") or "")
            name = safe_name(obj.get("Nickname") or obj.get("Name") or "")
            new_lua = os.path.join(objdir, "%s.%s.lua" % (name, guid))
            old_lua = by_guid.get(guid.lower())
            seen.add(guid.lower())
            if old_lua and rename_script_files(old_lua, new_lua):
                renamed += 1
                xfer("renamed", "%s -> %s" % (rel_name(w, old_lua), os.path.basename(new_lua)))
            put_file(w, new_lua, script)
            if ui.strip():
                put_file(w, partner_file(new_lua), ui)
                xmls += 1
            elif os.path.isfile(partner_file(new_lua)):
                os.remove(partner_file(new_lua))
                xfer("removed", rel_name(w, partner_file(new_lua)))
            state["objects"][guid] = {"hash": script_hash(script), "container": chain[-1] if chain else None, "name": name}
            count += 1
            inside += 1 if chain else 0
        save_state(w, state)
        if changed_save:
            try:
                write_history(w, [path], history_folder(w, base, "Save (Read)"))
                write_save(path, data, newline)
                log("INFO", "%s rewritten (unique GUIDs, id line) - reload it in TTS" % os.path.basename(path))
            except OSError as e:
                log("ERR", "the save file could not be written back: %s" % e)
        log("RECV", "%d Lua scripts, %d XML files read from %s (%d inside containers, %d files renamed)"
            % (count, xmls, os.path.basename(path), inside, renamed))
        move_orphans(w, seen)
        w.run_command("refresh_folder_list")
        w.open_file(os.path.join(base, GLOBAL_LUA))


ORPHAN_DIR = "_orphan"


def move_orphans(window, seen):
    """After a Read: object script files whose GUID the save does not hold are orphans - a dialog offers to move them
    to _orphan/ beside the project file (outside the script folder, so a push ignores them); names are kept, a name
    already there gets " (2)", " (3)", ..."""
    orphans = [p for p in folder_script_files(window) if os.path.basename(p) not in (GLOBAL_LUA, GLOBAL_XML)
               and (OBJECT_RE.match(os.path.basename(p)).group(2).lower() not in seen)]
    if not orphans:
        return
    names = [rel_name(window, p) for p in orphans]
    dest = os.path.join(package_root(window) or script_folder(window), ORPHAN_DIR)
    if not sublime.yes_no_cancel_dialog("%d script files belong to no object of the save:\n\n%s\n\nMove them to \"%s\" (beside the "
                                        "project file)?" % (len(orphans), "\n".join(names[:15]) + ("\n..." if len(names) > 15 else ""),
                                                            ORPHAN_DIR), "Move", "Leave") == sublime.DIALOG_YES:
        return log("INFO", "%d orphan files left in place: %s" % (len(orphans), ", ".join(names)))
    try:
        if not os.path.isdir(dest):
            os.makedirs(dest)
        for src, name in zip(orphans, names):
            target = os.path.join(dest, os.path.basename(src))
            n = 2
            while os.path.exists(target):
                stem, ext = os.path.splitext(os.path.basename(src))
                target = os.path.join(dest, "%s (%d)%s" % (stem, n, ext))
                n += 1
            view = window.find_open_file(src)
            if view is not None:
                view.retarget(target)
            os.rename(src, target)
            xfer("orphan", "%s -> %s" % (name, os.path.relpath(target, package_root(window) or script_folder(window)).replace(os.sep, "/")))
    except OSError as e:
        log("ERR", "moving orphan files failed: %s" % e)


class TtsWriteToSaveCommand(sublime_plugin.WindowCommand):
    """Write Scripts to Save File: every script file of the script folder into a save's JSON (Global and objects by GUID);
    the save must not be open in TTS. files=[...]: the save clicked in the side bar, else the known source or the dialog."""

    def is_enabled(self, files=None, hide_outside=False):
        return is_tts_project(self.window) and (files is None or (len(files) == 1 and is_tts_save(self.window, files[0])))

    def is_visible(self, files=None, hide_outside=False):
        if files is not None:
            return self.is_enabled(files)
        return is_tts_project(self.window) if hide_outside else True

    def run(self, files=None, hide_outside=False):
        w = self.window
        if not script_folder_ok(w):
            return
        base = script_folder(w)
        if not base or not os.path.isfile(os.path.join(base, GLOBAL_LUA)):
            return error_dialog("no %s in the script folder" % GLOBAL_LUA)
        text = ("Write the project's scripts into a save file.\n\nIf the save is loaded in TTS, save the game there first, or its next "
                "save overwrites the change; load (or reload) the save in TTS afterwards.")
        if files:
            if sublime.ok_cancel_dialog(text, "Write"):
                self.push(os.path.normpath(files[0]))
            return
        known = text_save_path(read_text(os.path.join(base, GLOBAL_LUA)))
        if known and os.path.isfile(known):
            r = sublime.yes_no_cancel_dialog(text + "\n\nLast used: %s" % known, "Use %s" % os.path.basename(known), "Choose…")
            if r == sublime.DIALOG_YES:
                return self.push(known)
            if r == sublime.DIALOG_NO:
                return save_dialog(w, self.push)
            return
        if sublime.ok_cancel_dialog(text, "Choose file"):
            save_dialog(w, self.push)

    def push(self, path):
        w = self.window
        base = script_folder(w)
        where = id_mode(w)
        try:
            data, newline = read_save(path)
        except (OSError, ValueError) as e:
            return error_dialog("cannot read %s\n\n%s" % (path, e))
        if not save_mismatch(w, path, data.get("LuaScript") or "", "write"):
            return log("INFO", "Write to save cancelled")
        log("INFO", "Starting Write Scripts to Save File...")
        try:
            states = build_states(w, folder_script_files(w), base)
        except IncludeError as e:
            return error_dialog("nothing written.\n\n" + str(e))
        if where:
            for o, n, name, c in unique_guids(data):
                log("INFO", "GUID %s -> %s for %s%s" % (o, n, name, " (in %s)" % c if c else ""))
        objects = save_objects(data)
        by_guid = {}
        for obj, chain in objects:
            by_guid.setdefault(str(obj.get("GUID") or "").lower(), (obj, chain))
        if not identical_scripts_ok(w, [(st, (by_guid.get(st["guid"].lower()) or (None, None))[0]) for st in states if st["guid"] != "-1"], objects):
            return log("INFO", "Write to save cancelled")
        state = load_state(w)
        missing, written = [], 0
        files = files_by_guid(w)
        for obj, chain in objects:                         # twins updated by the identical-scripts check: their local files follow
            if obj.get("_updated"):
                guid = str(obj.get("GUID") or "")
                local = files.get(guid.lower())
                if local:
                    write_text(local, obj["LuaScript"])
                state["objects"][guid] = {"hash": script_hash(obj["LuaScript"]), "container": chain[-1] if chain else None,
                                          "name": safe_name(obj.get("Nickname") or obj.get("Name") or "")}
                xfer("twin", state_name(w, {"guid": guid, "name": obj.get("Nickname") or obj.get("Name") or ""}, files))
                written += 1
        for st in states:
            if st["guid"] != "-1" and (by_guid.get(st["guid"].lower()) or (None, None))[0] is not None \
                    and by_guid[st["guid"].lower()][0].get("_updated"):
                continue                                   # already carries the new script (see above)
            if st["guid"] == "-1":
                script = st["script"]
                if where and text_id(script):             # the save behind the id, in the file and in the save; a Get's "replaces" is settled
                    script = rewrite_id_line(script, source=path, drop_replaces=True)
                    gpath = os.path.join(base, GLOBAL_LUA)
                    write_text(gpath, rewrite_id_line(read_text(gpath), source=path, drop_replaces=True))
                data["LuaScript"], data["XmlUI"] = script, st["ui"]
                state["objects"]["-1"] = {"hash": script_hash(script), "container": None, "name": "Global"}
                xfer("uploaded", GLOBAL_LUA)
                written += 1
                continue
            hit = by_guid.get(st["guid"].lower())
            if hit is None:
                missing.append("%s.%s" % (st["name"], st["guid"]))
                continue
            obj, chain = hit
            obj["LuaScript"], obj["XmlUI"] = st["script"], st["ui"]
            state["objects"][st["guid"]] = {"hash": script_hash(st["script"]), "container": chain[-1] if chain else None, "name": st["name"]}
            xfer("uploaded", state_name(w, st, files))
            written += 1
        try:
            write_history(w, [path], history_folder(w, base, "Save (Write)"))
            write_save(path, data, newline)
        except OSError as e:
            return error_dialog("the save could not be written\n\n%s" % e)
        save_state(w, state)
        log("PUSH", "%d scripts written into %s%s" % (written, os.path.basename(path),
                                                        "; not in the save (left out): " + ", ".join(missing) if missing else ""))
        if missing:
            info_dialog("%d scripts written to %s.\n\nNot in the save, left out:\n%s"
                                   % (written, os.path.basename(path), "\n".join(missing)))


def identical_scripts_ok(window, pairs, objects):
    """Before a write: an object whose script changes, while other objects carry exactly its old script, asks whether they
    get the new script too (Yes), only this one (No) or nothing is written (Cancel). pairs: [(state, save object or None)],
    objects: every (obj, chain) of the save. Applies the choice to the save objects in place. True = go on."""
    for st, obj in pairs:
        if obj is None:
            continue
        old = obj.get("LuaScript") or ""
        if not old.strip() or norm_script(old) == norm_script(st["script"]):
            continue
        twins = [o for o, _ in objects if o is not obj and norm_script(o.get("LuaScript") or "") == norm_script(old)]
        if not twins:
            continue
        names = ", ".join("%s (%s)" % (o.get("Nickname") or o.get("Name") or "", o.get("GUID")) for o in twins[:10]) + (" ..." if len(twins) > 10 else "")
        r = sublime.yes_no_cancel_dialog("%d other objects have the same script as %s (%s): %s\n\nUpdate them as well?"
                                         % (len(twins), st["name"], st["guid"], names), "Yes", "No")
        if r == sublime.DIALOG_CANCEL:
            return False
        if r == sublime.DIALOG_YES:
            for o in twins:
                o["LuaScript"], o["XmlUI"], o["_updated"] = st["script"], st["ui"], True
            log("INFO", "%s: the same new script also written to %d objects with the old one" % (st["name"], len(twins)))
    return True


class TtsAddTtsFolderListener(sublime_plugin.EventListener):
    """add_tts_folder_to_project: the TTS user folder (Saves, Mods, ... below it) as a top-level folder of the project, so
    saves can be right-clicked for Read / Write; added once, never moved or removed."""

    def on_load_project_async(self, window):
        add_tts_folder(window)

    def on_post_save_async(self, view):
        w = view.window()
        if w is not None and view.file_name() and w.project_file_name() \
                and os.path.normcase(view.file_name()) == os.path.normcase(w.project_file_name()):
            add_tts_folder(w)


def add_tts_folder(window):
    if window is None or not is_tts_project(window) or not setting(window, "add_tts_folder_to_project"):
        return
    folder = tts_folder(window)
    if not folder or not window.project_file_name():
        return
    pd = window.project_data() or {}
    folders = pd.get("folders") or []
    base = os.path.dirname(window.project_file_name())
    for e in folders:
        p = e.get("path") or ""
        if os.path.normcase(os.path.normpath(p if os.path.isabs(p) else os.path.join(base, p))) == os.path.normcase(folder):
            return
    folders.append({"path": folder, "name": "Tabletop Simulator"})
    pd["folders"] = folders
    set_project_data_clean(window, pd)
    log("INFO", "project: the TTS folder %s was added to the side bar's folders (add_tts_folder_to_project)" % folder)


# ---------------------------------------------------- get from selected --

class TtsGetSelectedCommand(sublime_plugin.WindowCommand):
    """Get Lua Scripts from Selected: the scripts of the objects the host has selected in TTS, nothing else."""

    def is_enabled(self, hide_outside=False):
        return is_tts_project(self.window) and os.path.isfile(os.path.join(script_folder(self.window) or "", GLOBAL_LUA))

    def is_visible(self, hide_outside=False):
        return is_tts_project(self.window) if hide_outside else True

    def run(self, hide_outside=False):
        w = self.window
        log("INFO", "Starting Get Lua Scripts from Selected...")
        if not ensure_listener(w):
            return log("ERR", "nothing can be received: the port is taken (see above)")
        wait_for(4, lambda m: self.selected(str(m["customMessage"]["tts_editor_selection"])), 8,
                 lambda: error_dialog("TTS did not answer (is the game running with a save loaded?)"),
                 custom_answer("tts_editor_selection"))
        if not send({"messageID": 3, "guid": "-1", "script": SELECTION_LUA}):
            _waiters[:] = [e for e in _waiters if e[0] != 4]

    def selected(self, answer):
        w = self.window
        rows = [r.split("|") for r in answer.split("\n") if r.count("|") == 3 and not r.startswith("-1|")]
        if not rows:
            return info_dialog("no object is selected in TTS.")
        guids, unscripted = set(), []
        for guid, name, has_script, has_ui in rows:        # TTS lists only scripted objects: the others are reported here
            if has_script == "1" or has_ui == "1":
                guids.add(guid)
            else:
                unscripted.append("%s (%s)" % (name, guid))
        if len(unscripted) <= 5:
            for u in unscripted:
                xfer("no script", u)
        else:
            xfer("no script", "%d objects (%s, \u2026 %d more)" % (len(unscripted), ", ".join(u.split(" (")[0] for u in unscripted[:5]), len(unscripted) - 5))
        if not guids:
            return
        _incoming["after"] = self.opened
        _incoming["selected"] = len(rows)
        wait_for(1, lambda m: save_incoming_scripts(m.get("scriptStates") or [], w, only=guids), 60,
                 lambda: (expect_answer(-1), _incoming.update(after=None), log("ERR", "Get from selected: TTS did not send its scripts")))
        expect_answer(+1)
        if send({"messageID": 0}):
            log("PULL", "requested the scripts of %d of %d selected objects from TTS" % (len(guids), len(rows)))
        else:
            expect_answer(-1)
            _incoming["after"] = None

    def opened(self, paths):
        """The scripts just written: one object's open at once, several after a question."""
        if not paths:
            return
        guids = set()
        for p in paths:
            m = OBJECT_RE.match(os.path.basename(p))
            guids.add(m.group(2) if m else "-1")
        if len(guids) > 1:
            if not sublime.ok_cancel_dialog("%d objects were downloaded. The written files are listed in the TTS console.\n\n"
                                            "Open their scripts now?" % len(guids), "Open"):
                return
        for p in paths:
            self.window.open_file(p)


# -------------------------------------------------------- replace URL --
# Replace Resource URL: every string value in a save that equals an URL (an image, a model, ...) gets a new one; the
# old URL comes from the object selected in TTS (its URL properties), from the URLs found in the project's save file,
# or is pasted. Sublime's command input (the overlay at the top) asks step by step: old URL, new URL.

URL_KEYS = ("FaceURL", "BackURL", "ImageURL", "ImageSecondaryURL", "MeshURL", "DiffuseURL", "NormalURL", "ColliderURL",
            "URL", "AssetbundleURL", "AssetbundleSecondaryURL", "PDFUrl")
SELECTION_URLS_LUA = """local host
for _, p in ipairs(Player.getPlayers()) do if p.host then host = p end end
local out, guid = {}, ""
local function walk(t, path, depth)
    if depth > 6 or type(t) ~= "table" then return end
    for k, v in pairs(t) do
        local name = path == "" and tostring(k) or (path .. "." .. tostring(k))
        if type(v) == "string" then
            if v:match("^https?://") or v:match("^file://") then out[#out + 1] = name .. "|" .. guid .. "|" .. v end
        elseif type(v) == "table" then
            walk(v, name, depth + 1)
        end
    end
end
if host then
    local sel = host.getSelectedObjects()
    if sel[1] then
        guid = sel[1].getGUID()
        local ok, data = pcall(function() return sel[1].getData() end)
        if ok and type(data) == "table" then
            data.ContainedObjects = nil
            walk(data, "", 0)
        end
    end
end
sendExternalMessage({tts_editor_urls = table.concat(out, "\\n")})"""


def save_urls(data):
    """{url: count} of every URL-valued string in a save (keys of URL_KEYS, nested objects included)."""
    out = {}

    def visit(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if isinstance(v, str) and k in URL_KEYS and v.startswith(("http://", "https://", "file://")):
                    out[v] = out.get(v, 0) + 1
                else:
                    visit(v)
        elif isinstance(node, list):
            for v in node:
                visit(v)
    visit(data)
    return out


def replace_url(data, old, new):
    """Every string value equal to old becomes new; returns (values changed, objects touched)."""
    changed, objects = [0], set()

    def visit(node, owner):
        if isinstance(node, dict):
            owner = node.get("GUID", owner) if "GUID" in node else owner
            for k, v in list(node.items()):
                if isinstance(v, str):
                    if v == old:
                        node[k] = new
                        changed[0] += 1
                        objects.add(owner)
                else:
                    visit(v, owner)
        elif isinstance(node, list):
            for v in node:
                visit(v, owner)
    visit(data, None)
    return changed[0], len(objects)


def short_url(url, keep=20):
    """The breadcrumb of a chosen URL in the command input: its last characters, so the next step stays visible."""
    url = (url or "").strip()
    return url if len(url) <= keep + 3 else "..." + url[-keep:]


class OldUrlInputHandler(sublime_plugin.ListInputHandler):
    """The old URL: the URLs of the object selected in TTS, then those of the project's save, then "Paste..." (value "")."""

    def __init__(self, items):
        self.items = items

    def name(self):
        return "old"

    def placeholder(self):
        return "the URL to replace"

    def list_items(self):
        return self.items + [("Paste the old URL...", "")]

    def description(self, value, text):
        return short_url(value)

    def next_input(self, args):
        return PasteUrlInputHandler() if not args.get("old") else NewUrlInputHandler()


class PasteUrlInputHandler(sublime_plugin.TextInputHandler):
    def name(self):
        return "old"

    def placeholder(self):
        return "Insert the old URL..."

    def description(self, text):
        return short_url(text)

    def validate(self, text, *rest):
        return bool(text.strip())

    def next_input(self, args):
        return NewUrlInputHandler()


class NewUrlInputHandler(sublime_plugin.TextInputHandler):
    """The new URL: the text field, with the clipboard's text filled in (selected) when it holds one line."""

    def name(self):
        return "new"

    def placeholder(self):
        return "Insert new URL..."

    def initial_text(self):
        try:
            text = sublime.get_clipboard(4096).strip()
        except Exception:
            text = ""
        return text if text and "\n" not in text else ""

    def validate(self, text, *rest):
        return bool(text.strip())


class TtsReplaceUrlCommand(sublime_plugin.WindowCommand):
    """Replace Resource URL... (see the section comment above). The list of old URLs is gathered when the command starts
    (prepare: the selected object's URLs come from TTS as a custom message), then the command input at the top asks for the
    old URL (list, or pasted) and the new one; the save file is the project's source, else chosen."""

    def is_enabled(self, old=None, new=None, hide_outside=False):
        return is_tts_project(self.window)

    def is_visible(self, old=None, new=None, hide_outside=False):
        return is_tts_project(self.window) if hide_outside else True

    def input(self, args):
        if "old" not in args:
            return OldUrlInputHandler(getattr(self, "_items", None) or [])
        if "new" not in args:
            return NewUrlInputHandler()
        return None

    def run(self, old=None, new=None, hide_outside=False):
        w = self.window
        if old is None or new is None:                     # from a menu: gather the list, then open the command input
            return self.prepare()
        old, new = old.strip(), new.strip()
        if not old or not new:
            return log("INFO", "Replace Resource URL cancelled")
        label = getattr(self, "_labels", {}).get(old)
        log("XFER", "%-14s %s%s" % ("Replace:", (label + ": ") if label else "", old))
        gpath = os.path.join(script_folder(w) or "", GLOBAL_LUA)
        known = text_save_path(read_text(gpath)) if os.path.isfile(gpath) else ""
        text = ("Replace\n%s\nby\n%s\nin a save file.\n\nIf the save is loaded in TTS, save the game there first (the file is "
                "rewritten) and reload it afterwards." % (short_url(old, 60), short_url(new, 60)))
        if known and os.path.isfile(known):
            r = sublime.yes_no_cancel_dialog(text + "\n\nLast used: %s" % known, "Use %s" % os.path.basename(known), "Choose…")
            if r == sublime.DIALOG_YES:
                return self.apply(known, old, new)
            if r == sublime.DIALOG_NO:
                return save_dialog(w, lambda p: self.apply(p, old, new))
            return log("INFO", "Replace Resource URL cancelled")
        if sublime.ok_cancel_dialog(text, "Choose file"):
            return save_dialog(w, lambda p: self.apply(p, old, new))
        log("INFO", "Replace Resource URL cancelled")

    def prepare(self):
        w = self.window
        self._items, self._labels = [], {}
        gpath = os.path.join(script_folder(w) or "", GLOBAL_LUA)
        path = text_save_path(read_text(gpath)) if os.path.isfile(gpath) else ""
        if path and os.path.isfile(path):
            try:
                data, _ = read_save(path)
                for url, n in sorted(save_urls(data).items(), key=lambda kv: -kv[1]):
                    self._items.append(("In %s (%d): %s" % (os.path.basename(path), n, url), url))
            except (OSError, ValueError):
                pass

        def show():
            w.run_command("show_overlay", {"overlay": "command_palette", "command": "tts_replace_url"})

        def got(m):
            rows = [r.split("|", 2) for r in str(m["customMessage"]["tts_editor_urls"]).split("\n") if r.count("|") >= 2]
            found = []
            for key, guid, url in rows:
                label = "%s (%s)" % (key.rsplit(".", 1)[-1], guid)
                self._labels.setdefault(url, label)
                found.append(("Selected in TTS - %s: %s" % (label, url), url))
            self._items = found + [it for it in self._items if it[1] not in self._labels]
            show()

        def late():
            log("WARN", "Replace Resource URL: TTS did not answer with the selected object's URLs (a Lua error above?)")
            show()
        log("INFO", "Starting Replace Resource URL...")
        if ensure_listener(w):
            wait_for(4, got, 4, late, custom_answer("tts_editor_urls"))
            if not send({"messageID": 3, "guid": "-1", "script": SELECTION_URLS_LUA}):
                _waiters[:] = [e for e in _waiters if e[0] != 4]
                show()
        else:
            show()

    def apply(self, path, old, new):
        w = self.window
        try:
            data, newline = read_save(path)
        except (OSError, ValueError) as e:
            log("ERR", "cannot read %s: %s" % (path, e))
            return error_dialog("cannot read %s\n\n%s" % (path, e))
        values, objects = replace_url(data, old, new)
        if not values:
            log("ERR", "the URL does not occur in %s" % os.path.basename(path))
            return info_dialog("the URL does not occur in %s." % os.path.basename(path))
        try:
            write_history(w, [path], history_folder(w, script_folder(w), "Save (URL)"))
            write_save(path, data, newline)
        except OSError as e:
            log("ERR", "the save could not be written: %s" % e)
            return error_dialog("the save could not be written\n\n%s" % e)
        log("XFER", "%-14s %s" % ("Replaced with:", new))
        log("INFO", "%d values in %d objects replaced in %s - reload the save in TTS" % (values, objects, os.path.basename(path)))
        info_dialog("%d values in %d objects replaced in %s.\n\nReload the save in TTS." % (values, objects, os.path.basename(path)))


# ----------------------------------------------------- update resource URLs --
# Update Resource URLs: the raw GitHub URLs (https://raw.githubusercontent.com/<owner>/<repo>/<ref>/<path>) of an image
# repository in a save file get a new version, so clients download the changed files again (TTS caches by URL).
# github_resource_version: "<prefix>" (default "v"): the files changed since the last update get ?<prefix>=n+1 - the
# hashes of the files at the last update are kept in the state file - optionally after a commit of the repository
# with GitHub Light (its commit runs this command again, ghl_ok tells whether it succeeded); "release": every URL of
# the repository gets the chosen tag as ref (the tags are fetched from GitHub). Steam cloud URLs whose file was
# downloaded (Download from Steam Cloud / Move, see RESOURCES_INDEX) become GitHub URLs in the same run; Steam URLs
# left over can be looked up in further repositories. Without a local folder a public repository is read from GitHub
# (its tree gives the file hashes, RESOURCES_INDEX files are fetched), so foreign repositories work too.

def info_dialog(text):
    """An information dialog (OK), the way Sublime itself shows one; the text starts with a capital."""
    if text and text[0].islower():
        text = text[0].upper() + text[1:]
    sublime.message_dialog(text)


def error_dialog(text):
    """An error dialog (OK), the way Sublime itself shows one; the text starts with a capital."""
    if text and text[0].islower():
        text = text[0].upper() + text[1:]
    sublime.error_message(text)


def ended(tag, text):
    """The end of a flow (see flow): the line is written and the console behaves as usual again."""
    flow(False)
    log(tag, text)


def ended_dialog(text):
    flow(False)
    info_dialog(text)


def ended_error(text):
    flow(False)
    error_dialog(text)


RAW_URL_RE = re.compile(r"^(https?://raw\.githubusercontent\.com/)([^/]+/[^/]+)/([^/?#]+)/([^?#]+)(\?[^#]*)?$")


def raw_urls(data):
    """{url: (owner/repo, ref, path, query)} of the raw GitHub URLs in a save."""
    out = {}
    for url in save_urls(data):
        m = RAW_URL_RE.match(url)
        if m:
            out[url] = (m.group(2), m.group(3), m.group(4), m.group(5) or "")
    return out


def file_hash(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def bumped_query(query, prefix):
    """?v=3 -> ?v=4 (any other parameters kept); no such parameter: ?v=1 added."""
    params = [p for p in query.lstrip("?").split("&") if p]
    for i, p in enumerate(params):
        if p.startswith(prefix + "="):
            try:
                n = int(p[len(prefix) + 1:])
            except ValueError:
                n = 0
            params[i] = "%s=%d" % (prefix, n + 1)
            return "?" + "&".join(params)
    params.append("%s=1" % prefix)
    return "?" + "&".join(params)


def resource_folder(window, repo):
    """The local folder of a resource repository: the GitHub Light project entry for it, else the package's own
    resource_folders project setting, else None."""
    pd = window.project_data() or {}
    block = (pd.get("settings") or {}).get("github_light") or {}
    entries = block.get("repositories") if isinstance(block.get("repositories"), list) else [block]
    base = os.path.dirname(window.project_file_name() or "")
    for e in entries:
        if isinstance(e, dict) and str(e.get("repository") or "").strip().strip("/").lower() == repo.lower():
            f = os.path.expandvars(os.path.expanduser(str(e.get("repo_folder") or "")))
            if not f:
                return os.path.normpath(window.folders()[0]) if window.folders() else None
            return os.path.normpath(f if os.path.isabs(f) else os.path.join(base, f))
    own = setting(window, "resource_folders") or {}
    f = own.get(repo) if isinstance(own, dict) else None
    if f:
        return os.path.normpath(f if os.path.isabs(f) else os.path.join(base, f))
    return None


def github_json(url):
    """GitHub's API without a token (public repositories, 60 calls an hour)."""
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "sublime-tts-editor"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def github_tags(repo):
    """The tag names of a public repository, newest first."""
    return [t["name"] for t in github_json("https://api.github.com/repos/%s/tags?per_page=100" % repo) if isinstance(t, dict) and t.get("name")]


def github_default_branch(repo):
    return str(github_json("https://api.github.com/repos/%s" % repo).get("default_branch") or "main")


def github_tree(repo, branch):
    """{path: blob sha} of the branch (the whole tree in one call)."""
    t = github_json("https://api.github.com/repos/%s/git/trees/%s?recursive=1" % (repo, urllib.parse.quote(branch, safe="")))
    return dict((e["path"], e["sha"]) for e in t.get("tree", []) if e.get("type") == "blob")


def github_text(repo, branch, path):
    """A text file of a public repository, from its raw URL."""
    url = "https://raw.githubusercontent.com/%s/%s/%s" % (repo, urllib.parse.quote(branch, safe=""), urllib.parse.quote(path))
    req = urllib.request.Request(url, headers={"User-Agent": "sublime-tts-editor"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8-sig")


RESOURCES_INDEX = "resources.json"   # in a download folder: {file name: Steam URL} of the files Download / Move fetched


def read_index(folder):
    """{file name: Steam URL} of a folder's RESOURCES_INDEX, {} without one."""
    p = os.path.join(folder, RESOURCES_INDEX)
    if os.path.isfile(p):
        try:
            d = json.loads(read_text(p))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            pass
    return {}


def write_index(folder, entries):
    """Merges {file name: Steam URL} into the folder's RESOURCES_INDEX."""
    d = read_index(folder)
    d.update(entries)
    write_text(os.path.join(folder, RESOURCES_INDEX), json.dumps(d, indent=1, sort_keys=True, ensure_ascii=False))


def steam_index(root):
    """{Steam URL: path relative to root} from every RESOURCES_INDEX below root (the download folders), for the files that
    exist."""
    out = {}
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "_backup")]
        if RESOURCES_INDEX in files:
            for fn, url in read_index(base).items():
                if os.path.isfile(os.path.join(base, fn)):
                    out[url] = os.path.relpath(os.path.join(base, fn), root).replace(os.sep, "/")
    return out


class TtsUpdateResourceUrlsCommand(sublime_plugin.WindowCommand):
    """Update Resource URLs… (see the section comment above). GitHub Light's commit calls it again with path, repo and
    folder set (ghl_ok telling whether it succeeded), which goes straight to the bump."""

    def is_enabled(self, path=None, repo=None, folder=None, hide_outside=False, ghl_ok=None):
        return is_tts_project(self.window)

    def is_visible(self, path=None, repo=None, folder=None, hide_outside=False, ghl_ok=None):
        return is_tts_project(self.window) if hide_outside else True

    def mode(self):
        """"release", or the prefix of the version parameter ("v" by default)."""
        v = setting(self.window, "github_resource_version")
        if v is True or str(v or "").strip().lower() == "release":
            return "release"
        return str(v or "").strip() or "v"

    def run(self, path=None, repo=None, folder=None, hide_outside=False, ghl_ok=None):
        w = self.window
        flow(True)
        mode = self.mode()
        if path and repo and folder:                       # back from GitHub Light's commit
            if ghl_ok is False:
                log("ERR", "Update Resource URLs: the commit failed, the save file is unchanged")
                return ended_dialog("the commit failed (see the console), the save file is unchanged.")
            return self.apply(path, repo, folder, mode, None)
        gpath = os.path.join(script_folder(w) or "", GLOBAL_LUA)
        known = text_save_path(read_text(gpath)) if os.path.isfile(gpath) else ""
        text = ("Update the resource URLs in a save file to GitHub (%s): changed files get a new version, Steam cloud URLs of "
                "downloaded files become GitHub URLs.\n\nIf the save is loaded in TTS, save the game there first (the file is "
                "rewritten) and reload it afterwards." % ("release tag" if mode == "release" else "?%s=n" % mode))
        if known and os.path.isfile(known):
            r = sublime.yes_no_cancel_dialog(text + "\n\nLast used: %s" % known, "Use %s" % os.path.basename(known), "Choose…")
            if r == sublime.DIALOG_YES:
                return self.chosen(known, mode)
            if r == sublime.DIALOG_NO:
                return save_dialog(w, lambda p: self.chosen(p, mode))
            return ended("INFO", "Update Resource URLs cancelled")
        if sublime.ok_cancel_dialog(text, "Choose file"):
            return save_dialog(w, lambda p: self.chosen(p, mode))
        ended("INFO", "Update Resource URLs cancelled")

    def read(self, path):
        try:
            return read_save(path)
        except (OSError, ValueError) as e:
            log("ERR", "cannot read %s: %s" % (path, e))
            ended_error("cannot read %s\n\n%s" % (path, e))
            return None, None

    def chosen(self, path, mode):
        """The repository: the one of the save's raw GitHub URLs; with Steam URLs in the save (or several repositories) the
        repositories of the project are offered too."""
        w = self.window
        data, _ = self.read(path)
        if data is None:
            return
        in_save = sorted(set(v[0] for v in raw_urls(data).values()), key=str.lower)
        steam = steam_urls(data)
        if not in_save and not steam:
            log("INFO", "Update Resource URLs: no GitHub or Steam cloud URLs in %s" % os.path.basename(path))
            return ended_dialog("%s holds no raw GitHub URLs and no Steam cloud URLs." % os.path.basename(path))
        if len(in_save) == 1 and not steam:
            return self.with_repo(path, in_save[0], mode)
        known = resource_repos(w)
        rows, picks = [], []
        for r in in_save:
            f = resource_folder(w, r)
            rows.append([r, "in the save" + (", folder " + folder_setting(w, f) if f else "")])
            picks.append(r)
        for r, f, b in known:
            if r.lower() not in [x.lower() for x in picks]:
                rows.append([r, "folder " + folder_setting(w, f)])
                picks.append(r)
        if len(picks) == 1 and not steam:
            return self.with_repo(path, picks[0], mode)
        rows.append(["OTHER Repository…", "owner/repo typed in, read from GitHub (no local folder)"])

        def picked(i):
            if i < 0:
                return flow(False)
            if i == len(picks):
                return self.typed_repo(lambda repo: self.apply(path, repo, None, mode, None))
            self.with_repo(path, picks[i], mode)
        sublime.set_timeout(lambda: w.show_quick_panel(rows, picked, placeholder="Repository for the resource URLs"), 0)

    def typed_repo(self, then, cancel=None):
        """owner/repo from an input panel (checked on GitHub), then(repo); empty cancels."""
        w = self.window
        cancel = cancel or (lambda: ended("INFO", "Update Resource URLs cancelled"))

        def got(s):
            repo = s.strip().strip("/")
            if not repo:
                return cancel()
            if not re.match(r"^[\w.-]+/[\w.-]+$", repo):
                if sublime.ok_cancel_dialog("\"%s\" is not of the form owner/repo." % repo, "Retry"):
                    return w.show_input_panel("Repository (owner/repo), empty cancels:", repo, got, None, cancel)
                return cancel()
            log("INFO", "Checking %s on GitHub ..." % repo, quiet=True)

            def check():
                ok = github_repo_exists(repo)
                sublime.set_timeout(lambda: then(repo) if ok else retry(repo), 0)
            threading.Thread(target=check).start()

        def retry(repo):
            if sublime.ok_cancel_dialog("The repository \"%s\" was not found (or is not public)." % repo, "Retry"):
                return w.show_input_panel("Repository (owner/repo), empty cancels:", repo, got, None, cancel)
            cancel()
        w.show_input_panel("Repository (owner/repo), empty cancels:", "", got, None, cancel)

    def with_repo(self, path, repo, mode):
        w = self.window
        if mode == "release":
            if not sublime.ok_cancel_dialog("Did you commit the last changes of %s and create a new release with GitHub Light?\n\n"
                                            "The URLs of the repository in %s get the tag of a release." % (repo, os.path.basename(path)), "Proceed"):
                return ended("INFO", "Update Resource URLs cancelled")
            log("INFO", "Fetching the tags of %s ..." % repo, quiet=True)

            def fetch():
                try:
                    tags = github_tags(repo)
                except Exception as e:
                    sublime.set_timeout(lambda: log("ERR", "the tags of %s could not be fetched: %s" % (repo, e)), 0)
                    return sublime.set_timeout(lambda: ended_error("the tags of %s could not be fetched\n\n%s" % (repo, e)), 0)
                if not tags:
                    sublime.set_timeout(lambda: log("INFO", "Update Resource URLs: %s has no tags" % repo), 0)
                    return sublime.set_timeout(lambda: ended_dialog("%s has no tags - create a release first." % repo), 0)
                sublime.set_timeout(lambda: w.show_quick_panel(tags, lambda i: self.apply(path, repo, resource_folder(w, repo), "release", tags[i]) if i >= 0 else flow(False),
                                                               placeholder="Tag for the URLs of " + repo), 0)
            threading.Thread(target=fetch).start()
            return
        folder = resource_folder(w, repo)
        if not folder or not os.path.isdir(folder):
            r = sublime.yes_no_cancel_dialog("No local folder of %s is known.\n\nRead the repository from GitHub (public repository; what "
                                             "changed is told by GitHub's file hashes), or choose its local folder (remembered in the project "
                                             "settings, resource_folders)?" % repo, "GitHub", "Choose folder")
            if r == sublime.DIALOG_CANCEL:
                return ended("INFO", "Update Resource URLs cancelled")
            if r == sublime.DIALOG_YES:
                return self.apply(path, repo, None, mode, None)

            def got(d):
                if not d:
                    return ended("INFO", "Update Resource URLs cancelled")
                own = setting(w, "resource_folders")
                own = dict(own) if isinstance(own, dict) else {}
                own[repo] = folder_setting(w, os.path.normpath(d))
                set_project_setting(w, "resource_folders", own)
                self.ask_commit(path, repo, os.path.normpath(d), mode)
            return choose_folder(w, got, lambda: got(None))
        self.ask_commit(path, repo, folder, mode)

    def ask_commit(self, path, repo, folder, mode):
        w = self.window
        ghl = bool(sublime.find_resources("github_light.py")) and ghl_entry_for_folder(w, folder) is not None
        if not ghl:
            if not sublime.ok_cancel_dialog("Update the URLs of %s in %s?\n\nThe files changed since the last update get a new version, "
                                            "downloaded Steam cloud files their GitHub URL. Commit the files to GitHub yourself%s."
                                            % (repo, os.path.basename(path), "" if sublime.find_resources("github_light.py") else " (GitHub Light is not installed)"), "Update"):
                return ended("INFO", "Update Resource URLs cancelled")
            return self.apply(path, repo, folder, mode, None)
        r = sublime.yes_no_cancel_dialog("Commit %s with GitHub Light before the URLs in %s are updated, or update the save file only?\n\n"
                                         "The files changed since the last update get a new version, downloaded Steam cloud files their GitHub URL."
                                         % (folder, os.path.basename(path)), "Commit", "Save only")
        if r == sublime.DIALOG_CANCEL:
            return ended("INFO", "Update Resource URLs cancelled")
        if r == sublime.DIALOG_NO:
            return self.apply(path, repo, folder, mode, None)
        log("INFO", "Committing %s with GitHub Light, the URLs are updated afterwards ..." % folder, quiet=True)
        w.run_command("ghl_commit", {"scope": "all", "dirs": [folder],
                                     "then": {"command": "tts_update_resource_urls", "args": {"path": path, "repo": repo, "folder": folder}}})

    # --- the update itself: per repository the changes are collected (from the local folder, else from GitHub), Steam URLs
    # left over can be looked up in further repositories, then the save is written once

    def repo_rows(self, path, data, exclude=()):
        """[(repo, description)] of the repositories to offer: those in the save's GitHub URLs first, then the project's."""
        w = self.window
        out, seen = [], set(x.lower() for x in exclude)
        for r in sorted(set(v[0] for v in raw_urls(data).values()), key=str.lower):
            if r.lower() not in seen:
                f = resource_folder(w, r)
                out.append((r, "in the save" + (", folder " + folder_setting(w, f) if f else "")))
                seen.add(r.lower())
        for r, f, b in resource_repos(w):
            if r.lower() not in seen:
                out.append((r, "folder " + folder_setting(w, f)))
                seen.add(r.lower())
        return out

    def apply(self, path, repo, folder, mode, tag):
        """Starts the update for the first repository (GitHub URLs bumped / retagged, Steam URLs converted)."""
        data, newline = self.read(path)
        if data is None:
            return
        ctx = {"path": path, "data": data, "newline": newline, "mode": mode, "tag": tag, "changes": [], "missing": [],
               "total": 0, "state": load_state(self.window), "repos": []}
        self.collect(ctx, repo, folder, False)

    def collect(self, ctx, repo, folder, steam_only):
        """Worker thread: the changes for one repository, then after_collect on the UI thread. steam_only: a further
        repository asked for the Steam URLs left over - its GitHub URLs are not touched."""
        w = self.window
        ctx["repos"].append(repo)
        branch = "main"
        for r, f, b in resource_repos(w):
            if r.lower() == repo.lower():
                branch = b
                break
        local = bool(folder) and os.path.isdir(folder)
        log("INFO", "Looking at %s (%s) ..." % (repo, folder if local else "on GitHub, no local folder"), quiet=True)

        def work():
            try:
                if local:
                    index = steam_index(folder)

                    def hash_of(rel):                        # None when the file is not there
                        p = os.path.join(folder, *rel.split("/"))
                        return file_hash(p) if os.path.isfile(p) else None
                else:
                    if not any(r.lower() == repo.lower() for r, f, b in resource_repos(w)):
                        branch_here = github_default_branch(repo)
                    else:
                        branch_here = branch
                    tree = github_tree(repo, branch_here)
                    index = {}
                    for p in tree:
                        if p.rsplit("/", 1)[-1] == RESOURCES_INDEX:
                            base = p[:-len(RESOURCES_INDEX)]
                            try:
                                d = json.loads(github_text(repo, branch_here, p))
                            except ValueError:
                                continue
                            for fn, url in (d.items() if isinstance(d, dict) else []):
                                if base + fn in tree:
                                    index[url] = base + fn

                    def hash_of(rel):
                        sha = tree.get(rel)
                        return "git:" + sha if sha else None
                    sublime.set_timeout(lambda: log("INFO", "%s read from GitHub (%s@%s): %d files, %d downloaded Steam resources listed"
                                                    % (repo, repo, branch_here, len(tree), len(index)), quiet=True), 0)
                where = folder if local else "%s on GitHub" % repo
                self.gather(ctx, repo, branch if local else branch_here, index, hash_of, where, steam_only)
            except Exception as e:
                sublime.set_timeout(lambda: log("ERR", "%s could not be read from GitHub: %s" % (repo, e)), 0)
                return sublime.set_timeout(lambda: ended_error("%s could not be read from GitHub\n\n%s" % (repo, e)), 0)
            sublime.set_timeout(lambda: self.after_collect(ctx), 0)
        threading.Thread(target=work).start()

    def gather(self, ctx, repo, branch, index, hash_of, where, steam_only):
        """The changes of one repository into ctx (worker thread). hash_of(rel): the current hash of a file of the repository,
        None when it is not there; index: {Steam URL: rel path} of the downloaded resources."""
        data, mode, tag = ctx["data"], ctx["mode"], ctx["tag"]
        rec = ctx["state"].setdefault("resources", {}).setdefault(repo, {})
        warn = []
        if not steam_only:
            for url, (r, ref, rel, query) in sorted(raw_urls(data).items()):
                if r.lower() != repo.lower():
                    continue
                ctx["total"] += 1
                head = RAW_URL_RE.match(url).group(1)
                rel_u = urllib.parse.unquote(rel)
                if tag:
                    if ref != tag:
                        ctx["changes"].append((url, "%s%s/%s/%s%s" % (head, r, tag, rel, query), "%s -> %s" % (rel_u, tag), repo, None, None))
                    continue
                h = hash_of(rel_u)
                if h is None:
                    warn.append("%s is not in %s - its URL is left alone" % (rel_u, where))
                    continue
                if rec.get(rel_u) != h:
                    new = "%s%s/%s/%s%s" % (head, r, ref, rel, bumped_query(query, mode))
                    ctx["changes"].append((url, new, "%s -> %s" % (rel_u, new.rsplit("/", 1)[-1]), repo, rel_u, h))
        steam = ctx["missing"] if steam_only else [u for u, n, k in steam_urls(data)]
        labels = dict((u, "%s-%s" % (n, re.sub(r"(?i)url$", "", k))) for u, n, k in steam_urls(data))
        ctx["missing"] = []
        for url in steam:
            if not steam_only:
                ctx["total"] += 1
            rel_u = index.get(url)
            if not rel_u:
                ctx["missing"].append(url)
                warn.append("%-14s %s (%s) - no downloaded file for it in %s" % ("Not found:", short_url(url, 40), labels.get(url, "?"), where))
                continue
            query = "" if tag else "?%s=1" % mode
            new = "https://raw.githubusercontent.com/%s/%s/%s%s" % (repo, tag or branch, urllib.parse.quote(rel_u), query)
            ctx["changes"].append((url, new, "%s -> %s" % (short_url(url, 40), new), repo, rel_u, hash_of(rel_u)))
        for t in warn:
            sublime.set_timeout(lambda t=t: log("WARN", t, quiet=True), 0)

    def after_collect(self, ctx):
        """UI thread: Steam URLs left over can be looked up in another repository; else the confirmation and the write."""
        w = self.window
        path, data = ctx["path"], ctx["data"]
        others = [x for x in self.repo_rows(path, data, exclude=ctx["repos"])]
        if ctx["missing"]:
            if sublime.ok_cancel_dialog("%d Steam cloud URLs were not found in %s.\n\nLook them up in another repository?"
                                        % (len(ctx["missing"]), ctx["repos"][-1]), "Choose repository"):
                rows = [[r, d] for r, d in others] + [["OTHER Repository…", "owner/repo typed in, read from GitHub (no local folder)"]]

                def picked(i):
                    if i < 0:
                        return self.partial(ctx)
                    if i == len(others):
                        return self.typed_repo(lambda repo: self.collect(ctx, repo, None, True), lambda: self.partial(ctx))
                    repo = others[i][0]
                    self.collect(ctx, repo, resource_folder(w, repo), True)
                return sublime.set_timeout(lambda: w.show_quick_panel(rows, picked, placeholder="Repository for %d Steam cloud URLs" % len(ctx["missing"])), 0)
            return self.partial(ctx)
        name = os.path.basename(path)
        if not ctx["changes"]:
            text = "No resources changed and no URLs in save file \"%s\" were updated." % name
            if ctx["missing"]:
                text += "\n\n%d URLs could not be updated because of missing resource files.\n\nSee TTS console for details." % len(ctx["missing"])
            log("INFO", "Update Resource URLs: nothing to update in %s (%d of %d URLs without a file)" % (name, len(ctx["missing"]), ctx["total"]))
            return ended_dialog("" + text)
        if ctx["missing"]:
            return self.partial(ctx)
        if not sublime.ok_cancel_dialog("%d of %d resource URLs in %s are updated.\n\nProceed?" % (len(ctx["changes"]), ctx["total"], name), "Update"):
            return ended("INFO", "Update Resource URLs cancelled")
        self.finish(ctx)

    def partial(self, ctx):
        """Steam URLs stay unresolved: update what was found, or leave the save alone."""
        name = os.path.basename(ctx["path"])
        if not ctx["changes"]:
            log("INFO", "Update Resource URLs: nothing to update in %s (%d URLs without a file)" % (name, len(ctx["missing"])))
            return ended_dialog("No resources changed and no URLs in save file \"%s\" were updated.\n\n%d URLs could "
                                "not be updated because of missing resource files.\n\nSee TTS console for details." % (name, len(ctx["missing"])))
        if not sublime.ok_cancel_dialog("Do you want to update the URLs in the save file \"%s\" partly (%d as found until now, %d left as they "
                                        "are), or leave the save file unchanged?" % (name, len(ctx["changes"]), len(ctx["missing"])), "Update"):
            return ended("INFO", "Update Resource URLs cancelled - the save file is unchanged")
        self.finish(ctx)

    def finish(self, ctx):
        w = self.window
        path, data, newline, changes, missing = ctx["path"], ctx["data"], ctx["newline"], ctx["changes"], ctx["missing"]
        name = os.path.basename(path)
        resources = ctx["state"].setdefault("resources", {})
        for old, new, text, repo, rel_u, h in changes:
            replace_url(data, old, new)
            if rel_u and h:
                resources.setdefault(repo, {})[rel_u] = h
        flow(False)
        try:
            write_history(w, [path], history_folder(w, script_folder(w), "Save (URL)"))
            write_save(path, data, newline)
        except OSError as e:
            log("ERR", "the save could not be written: %s" % e)
            return ended_error("the save could not be written\n\n%s" % e)
        if state_path(w):
            write_text(state_path(w), json.dumps(ctx["state"], indent=1, sort_keys=True))
        for old, new, text, repo, rel_u, h in changes:
            log("XFER", "%-14s %s" % ("Updated:", text))
        if missing:
            log("INFO", "%d resource URLs updated in %s, %d not (no file) - reload the save in TTS" % (len(changes), name, len(missing)))
            return ended_dialog("Save file \"%s\" was updated partly.\n\n%d URLs have been updated.\n%d URLs could not be "
                                "updated because of missing resource files.\n\nSee TTS console for details.\n\nReload the save in TTS." % (name, len(changes), len(missing)))
        log("INFO", "%d resource URLs updated in %s - reload the save in TTS" % (len(changes), name))
        ended_dialog("Save file \"%s\" was updated successfully.\n\n%d URLs have been updated.\n\nReload the save in TTS." % (name, len(changes)))

# ------------------------------------------------------ move resources to GitHub --
# Move Resources to GitHub: the Steam cloud files of a save (…steamusercontent…/ugc/<id>/<hash>/) are downloaded into
# a local folder as <object name>-<key>.<ext> (the name of the object holding the URL, else its GUID; the key without
# "URL"; the extension from the content). Then either GitHub Light commits them (the folder is added as a repository
# of the project first when it is none yet) or the repository is typed in (checked on GitHub) and the upload is left
# to the user; afterwards the URLs in the save are rewritten to https://raw.githubusercontent.com/<owner>/<repo>/
# <branch>/<path>?v=1 (no ?v= in release mode). A failed download keeps its Steam URL, so a later run takes only what
# is left. The hashes are recorded for Update Resource URLs.

STEAM_URL_RE = re.compile(r"^https?://[^/]*steamusercontent[^/]*/ugc/(\d+)/[0-9A-Fa-f]+/?$")
MAGIC = ((b"\x89PNG", "png"), (b"\xff\xd8", "jpg"), (b"GIF8", "gif"), (b"BM", "bmp"), (b"%PDF", "pdf"), (b"UnityFS", "unity3d"),
         (b"ID3", "mp3"), (b"OggS", "ogg"), (b"fLaC", "flac"))
MIME_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp", "image/bmp": "bmp",
            "application/pdf": "pdf", "audio/mpeg": "mp3", "audio/ogg": "ogg", "audio/wav": "wav", "audio/x-wav": "wav"}


def steam_urls(data):
    """[(url, owner name or GUID, key)] of the Steam cloud URLs in a save, each URL once, with the first object holding
    it: its Nickname, else its GUID; items with a Name and a URL (custom UI assets) by their Name."""
    seen, out, used = set(), [], {}

    def visit(node, owner):
        if isinstance(node, dict):
            if "GUID" in node:
                owner = (str(node.get("Nickname") or "").strip() or str(node.get("GUID") or ""), id(node))
            elif "Name" in node and "URL" in node:
                owner = (str(node.get("Name") or "").strip(), id(node))
            for k, v in node.items():
                if isinstance(v, str) and k in URL_KEYS and STEAM_URL_RE.match(v):
                    if v not in seen:
                        seen.add(v)
                        out.append((v, owner, k))
                else:
                    visit(v, owner)
        elif isinstance(node, list):
            for v in node:
                visit(v, owner)
    visit(data, ("", None))
    # names made unique per object: two objects called "Card" become "Card" and "Card 2"
    names = {}
    for url, (name, ident), k in out:
        if ident not in names:
            base, n, cand = name or "unnamed", 1, name or "unnamed"
            while cand.lower() in used:
                n += 1
                cand = "%s %d" % (base, n)
            used[cand.lower()] = ident
            names[ident] = cand
    return [(url, names[ident], k) for url, (name, ident), k in out]


def resource_file_name(name, key):
    """<name>-<key without URL>, cleaned for the file system; a plain "URL" key gives just the name."""
    k = re.sub(r"(?i)url$", "", key)
    text = "%s-%s" % (name, k) if k else name
    text = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", "", text).strip(" .")
    return re.sub(r"\s+", " ", text)[:80] or "resource"


def content_extension(data, content_type):
    for magic, ext in MAGIC:
        if data.startswith(magic):
            return ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    ext = MIME_EXT.get((content_type or "").split(";")[0].strip().lower())
    if ext:
        return ext
    head = data[:4000].decode("utf-8", "ignore")
    if re.search(r"(?m)^(v|f|vn|vt|o|g) ", head):
        return "obj"
    return ""


def ask_on_ui(fn):
    """Runs fn on the UI thread and waits for its result (for a worker thread that needs a dialog)."""
    box, done = [], threading.Event()

    def go():
        try:
            box.append(fn())
        finally:
            done.set()
    sublime.set_timeout(go, 0)
    done.wait()
    return box[0] if box else None


def resource_repos(window, ghl_only=False):
    """[(owner/repo, folder, branch)] known to the project: the GitHub Light entries, then resource_folders."""
    out, seen = [], set()
    pd = window.project_data() or {}
    block = (pd.get("settings") or {}).get("github_light") or {}
    entries = block.get("repositories") if isinstance(block.get("repositories"), list) else [block]
    for e in entries:
        if isinstance(e, dict) and e.get("repository"):
            repo = str(e["repository"]).strip().strip("/")
            folder = resource_folder(window, repo)
            if folder and repo.lower() not in seen:
                seen.add(repo.lower())
                out.append((repo, folder, str(e.get("branch") or block.get("branch") or "main").strip() or "main"))
    own = setting(window, "resource_folders")
    for repo in sorted(own or {}, key=str.lower) if (isinstance(own, dict) and not ghl_only) else []:
        folder = resource_folder(window, repo)
        if folder and repo.lower() not in seen:
            seen.add(repo.lower())
            out.append((repo, folder, "main"))
    return out


def ghl_entry_for_folder(window, folder):
    """(owner/repo, branch, repo root) of the GitHub Light entry whose folder holds folder, else None."""
    folder = os.path.normcase(os.path.normpath(folder))
    best = None
    for repo, root, branch in resource_repos(window, ghl_only=True):
        r = os.path.normcase(os.path.normpath(root))
        if folder == r or folder.startswith(r + os.sep):
            if best is None or len(r) > len(best[2]):
                best = (repo, branch, root)
    return best


def github_repo_exists(repo):
    """True when GitHub serves the repository without a token (it exists and is public)."""
    req = urllib.request.Request("https://api.github.com/repos/%s" % repo,
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "sublime-tts-editor"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status == 200
    except urllib.error.HTTPError:
        return False


class TtsMoveResourcesCommand(sublime_plugin.WindowCommand):
    """Move Resources to GitHub… (see the section comment above). GitHub Light's Add Repository and Commit call it again
    with stage set and ghl_ok telling whether they succeeded. TtsDownloadResourcesCommand reuses the download half."""

    NAME = "Move Resources"
    INTRO = ("Move the Steam cloud resources of a save file to a GitHub repository: the files are downloaded into a local "
             "folder and the URLs in the save point to the repository afterwards.\n\nIf the save is loaded in TTS, save the "
             "game there first (the file is rewritten) and reload it afterwards.")

    def is_enabled(self, hide_outside=False, stage=None, path=None, folder=None, ghl_ok=None):
        return is_tts_project(self.window)

    def is_visible(self, hide_outside=False, stage=None, path=None, folder=None, ghl_ok=None):
        return is_tts_project(self.window) if hide_outside else True

    def run(self, hide_outside=False, stage=None, path=None, folder=None, ghl_ok=None):
        w = self.window
        flow(True)
        if stage == "added":                               # back from GitHub Light's Add Repository
            if not ghl_ok:
                return self.failed()
            return self.commit(path, folder)
        if stage == "committed":                           # back from GitHub Light's Commit
            if not ghl_ok:
                return self.failed()
            entry = ghl_entry_for_folder(w, folder)
            if not entry:
                return self.failed()
            return self.update(path, folder, entry[0], entry[1], entry[2], "commit")
        gpath = os.path.join(script_folder(w) or "", GLOBAL_LUA)
        known = text_save_path(read_text(gpath)) if os.path.isfile(gpath) else ""
        text = self.INTRO
        if known and os.path.isfile(known):
            r = sublime.yes_no_cancel_dialog(text + "\n\nLast used: %s" % known, "Use %s" % os.path.basename(known), "Choose…")
            if r == sublime.DIALOG_YES:
                return self.chosen(known)
            if r == sublime.DIALOG_NO:
                return save_dialog(w, self.chosen)
            return ended("INFO", self.NAME + " cancelled")
        if sublime.ok_cancel_dialog(text, "Choose file"):
            return save_dialog(w, self.chosen)
        ended("INFO", self.NAME + " cancelled")

    def chosen(self, path):
        w = self.window
        try:
            data, _ = read_save(path)
        except (OSError, ValueError) as e:
            log("ERR", "cannot read %s: %s" % (path, e))
            return ended_error("cannot read %s\n\n%s" % (path, e))
        items = steam_urls(data)
        if not items:
            log("INFO", "%s: no Steam cloud URLs in %s" % (self.NAME, os.path.basename(path)))
            return ended_dialog("%s holds no Steam cloud URLs." % os.path.basename(path))
        repos = resource_repos(w)
        if not repos:
            return self.new_folder(path, items)
        rows = [[folder_setting(w, f), "repository " + r] for r, f, b in repos] + [["NEW Folder…", "a folder chosen in the system's dialog"]]

        def picked(i):
            if i < 0:
                return ended("INFO", self.NAME + " cancelled")
            if i == len(repos):
                return self.new_folder(path, items)
            self.download(path, items, repos[i][1])
        sublime.set_timeout(lambda: w.show_quick_panel(rows, picked, placeholder="Local folder for %d resources" % len(items)), 0)

    def new_folder(self, path, items):
        if not sublime.ok_cancel_dialog("Choose the local folder for the %d resources - the folder of the GitHub repository they are "
                                        "committed to, or a folder inside it." % len(items), "Choose folder"):
            return ended("INFO", self.NAME + " cancelled")
        choose_folder(self.window, lambda d: self.download(path, items, os.path.normpath(d)), lambda: ended("INFO", self.NAME + " cancelled"))

    def download(self, path, items, folder):
        log("INFO", "Downloading %d resources of %s to %s ..." % (len(items), os.path.basename(path), folder))
        threading.Thread(target=lambda: self.work(path, items, folder)).start()

    def work(self, path, items, folder):
        done, failed, existing = [], [], None               # existing: the answer for every file that exists already
        sublime.set_timeout(lambda: flow(False), 0)         # the downloads show in the console
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            return sublime.set_timeout(lambda: (log("ERR", "cannot create %s: %s" % (folder, e)), self.failed()), 0)
        for i, (url, name, key) in enumerate(items):
            base = resource_file_name(name, key)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "sublime-tts-editor"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    blob = r.read()
                    ctype = r.headers.get("Content-Type", "")
            except Exception as e:
                failed.append(base)
                sublime.set_timeout(lambda b=base, e=e: log("WARN", "%s could not be downloaded: %s" % (b, e)), 0)
                continue
            ext = content_extension(blob, ctype)
            fn = base + ("." + ext if ext else "")
            local = os.path.join(folder, fn)
            if os.path.isfile(local):
                if existing is None:
                    sublime.set_timeout(lambda: flow(True), 0)
                    existing = ask_on_ui(lambda: sublime.yes_no_cancel_dialog("%s exists already in\n%s\n\nThe choice holds for every file that exists already."
                                                                              % (fn, folder), "Overwrite All", "Skip All"))
                    sublime.set_timeout(lambda: flow(False), 0)
                if existing == sublime.DIALOG_CANCEL:
                    sublime.set_timeout(lambda: log("INFO", self.NAME + " cancelled - the save file is unchanged"), 0)
                    return sublime.set_timeout(lambda: ended_dialog("No URLs have been changed in the save file."), 0)
                if existing == sublime.DIALOG_NO:
                    done.append((url, fn, local))            # the existing file is the resource from now on
                    sublime.set_timeout(lambda i=i, f=fn: log("XFER", "%-14s %s (%d/%d)" % ("Kept:", f, i + 1, len(items))), 0)
                    continue
            try:
                with open(local, "wb") as f:
                    f.write(blob)
            except OSError as e:
                failed.append(fn)
                sublime.set_timeout(lambda f=fn, e=e: log("WARN", "%s could not be written: %s" % (f, e)), 0)
                continue
            done.append((url, fn, local))
            sublime.set_timeout(lambda i=i, f=fn: log("XFER", "%-14s %s (%d/%d)" % ("Downloaded:", f, i + 1, len(items))), 0)
        if done:
            try:
                write_index(folder, dict((fn, url) for url, fn, local in done))   # file name -> Steam URL, for Update Resource URLs
            except OSError as e:
                sublime.set_timeout(lambda: log("WARN", "%s could not be written: %s" % (RESOURCES_INDEX, e)), 0)
        sublime.set_timeout(lambda: self.downloaded(path, folder, done, failed), 0)

    def downloaded(self, path, folder, done, failed):
        w = self.window
        flow(True)
        _moves[w.id()] = done                               # waits here while GitHub Light adds the repository / commits
        if not done:
            log("INFO", self.NAME + ": nothing downloaded, the save file is unchanged")
            return ended_dialog("nothing was downloaded (%d failed), the save file is unchanged." % len(failed))
        text = "Downloaded %d files in save \"%s\" from Steam cloud to local folder \"%s\"" % (len(done), os.path.basename(path), folder)
        if failed:
            text += " (%d resources could not be downloaded and will keep their Steam URL)" % len(failed)
        text += "."
        if sublime.find_resources("github_light.py"):
            r = sublime.yes_no_cancel_dialog(text + "\n\nDo you want to commit the resources to GitHub now? Proceed?", "Commit", "Enter Repo")
            if r == sublime.DIALOG_YES:
                return self.commit(path, folder)
            if r == sublime.DIALOG_NO:
                return self.enter_repo(path, folder)
        elif sublime.ok_cancel_dialog(text, "Enter Repo"):
            return self.enter_repo(path, folder)
        self.cancelled()

    def cancelled(self):
        _moves.pop(self.window.id(), None)
        flow(False)
        log("INFO", self.NAME + ": no URLs have been changed in the save file")
        ended_dialog("No URLs have been changed in the save file.")

    def failed(self):
        _moves.pop(self.window.id(), None)
        flow(False)
        log("ERR", self.NAME + ": something went wrong, the save file is unchanged")
        ended_dialog("Something went wrong. Check the console log. You can rerun the command after resolving the issue.")

    def enter_repo(self, path, folder):
        w = self.window

        def got(s):
            repo = s.strip().strip("/")
            if not repo:
                return self.cancelled()
            if not re.match(r"^[\w.-]+/[\w.-]+$", repo):
                return retry("\"%s\" is not of the form owner/repo." % repo, repo)
            log("INFO", "Checking %s on GitHub ..." % repo, quiet=True)

            def check():
                ok = github_repo_exists(repo)
                sublime.set_timeout(lambda: self.manual(path, folder, repo) if ok else missing(repo), 0)
            threading.Thread(target=check).start()

        def missing(repo):                                 # not on GitHub (yet): Retry the name, or Proceed with it as it is
            r = sublime.yes_no_cancel_dialog("The repository \"%s\" was not found (or is not public).\n\n"
                                             "Proceed with it anyway (create it on GitHub and upload the files yourself)?" % repo, "Retry", "Proceed")
            if r == sublime.DIALOG_YES:
                return w.show_input_panel("Repository (owner/repo), empty cancels:", repo, got, None, self.cancelled)
            if r == sublime.DIALOG_NO:
                return self.manual(path, folder, repo)
            self.cancelled()

        def retry(text, repo):
            if sublime.ok_cancel_dialog("" + text, "Retry"):
                return w.show_input_panel("Repository (owner/repo), empty cancels:", repo, got, None, self.cancelled)
            self.cancelled()
        entry = ghl_entry_for_folder(w, folder)
        w.show_input_panel("Repository (owner/repo), empty cancels:", entry[0] if entry else "", got, None, self.cancelled)

    def manual(self, path, folder, repo):
        """A typed repository: a known entry for the folder gives root and branch, else the folder is the root (remembered)."""
        w = self.window
        branch, root = "main", folder
        for r, f, b in resource_repos(w):
            fn = os.path.normcase(os.path.normpath(f))
            if r.lower() == repo.lower() and (os.path.normcase(folder) == fn or os.path.normcase(folder).startswith(fn + os.sep)):
                branch, root = b, f
                break
        else:
            own = setting(w, "resource_folders")
            own = dict(own) if isinstance(own, dict) else {}
            own[repo] = folder_setting(w, folder)
            set_project_setting(w, "resource_folders", own)
        self.update(path, folder, repo, branch, root, "manual")

    def commit(self, path, folder):
        w = self.window
        entry = ghl_entry_for_folder(w, folder)
        if not entry:                                      # not a repo folder of the project yet: GitHub Light adds it, then back here
            log("INFO", "Adding %s as a repository with GitHub Light ..." % folder, quiet=True)
            return w.run_command("ghl_add_repository", {"folder": folder_setting(w, folder),
                                                        "then": {"command": "tts_move_resources", "args": {"stage": "added", "path": path, "folder": folder}}})
        log("INFO", "Committing %s with GitHub Light ..." % entry[2], quiet=True)
        w.run_command("ghl_commit", {"scope": "all", "dirs": [entry[2]],
                                     "then": {"command": "tts_move_resources", "args": {"stage": "committed", "path": path, "folder": folder}}})

    def update(self, path, folder, repo, branch, root, how):
        """The save gets the GitHub URLs of the downloaded files (root: the repository's folder, the path is relative to it)."""
        w = self.window
        done = _moves.pop(w.id(), None)
        flow(False)
        if not done:
            return self.failed()
        try:
            data, newline = read_save(path)
        except (OSError, ValueError) as e:
            log("ERR", "cannot read %s: %s" % (path, e))
            return self.failed()
        mode = setting(w, "github_resource_version")
        query = "" if mode is True or str(mode or "").strip().lower() == "release" else "?%s=1" % (str(mode or "").strip() or "v")
        st = load_state(w)
        rec = st.setdefault("resources", {}).setdefault(repo, {})
        for url, fn, local in done:
            rel = os.path.relpath(local, root).replace(os.sep, "/")
            new = "https://raw.githubusercontent.com/%s/%s/%s%s" % (repo, branch, urllib.parse.quote(rel), query)
            replace_url(data, url, new)
            rec[rel] = file_hash(local)
            log("XFER", "%-14s %s -> %s" % ("Updated:", short_url(url, 40), new))
        try:
            write_history(w, [path], history_folder(w, script_folder(w), "Save (URL)"))
            write_save(path, data, newline)
        except OSError as e:
            log("ERR", "the save could not be written: %s" % e)
            return self.failed()
        if state_path(w):
            write_text(state_path(w), json.dumps(st, indent=1, sort_keys=True))
        log("INFO", "%d resource URLs updated in %s (now %s@%s) - reload the save in TTS" % (len(done), os.path.basename(path), repo, branch))
        text = "Completed successfully."
        if how == "manual":
            text += "\n\nMake sure you upload the files to your repository."
        else:
            text += "\n\nFor future updates you can use the function \"Update Resource URLs\"."
        ended_dialog(text + "\n\nReload the save in TTS.")



class TtsDownloadResourcesCommand(TtsMoveResourcesCommand):
    """Download from Steam Cloud…: the download half of Move - the files land in the folder with RESOURCES_INDEX, the save
    file is left alone (Update Resource URLs… points it to GitHub once the files are there)."""

    NAME = "Download Resources"
    INTRO = ("Download the Steam cloud resources of a save file into a local folder (the folder of the GitHub repository they "
             "will be committed to). The save file is not changed; Update Resource URLs… points it to GitHub afterwards.")

    def downloaded(self, path, folder, done, failed):
        flow(False)
        text = "Downloaded %d files in save \"%s\" from Steam cloud to local folder \"%s\"" % (len(done), os.path.basename(path), folder)
        if failed:
            text += " (%d resources could not be downloaded)" % len(failed)
        log("INFO", text)
        info_dialog("" + text + ".\n\nThe save file is unchanged. Commit the files, then use Update Resource URLs… to "
                    "point the save file to GitHub.")

_moves = {}     # Move Resources: per window the downloaded files while GitHub Light adds the repository or commits

# --------------------------------------------------------- push to object --
# Push to Selected Object: the active file (saved anywhere, any name) becomes the script of the object the host has
# selected in TTS - or of Global when nothing is selected, or of every selected object. The file (and its .xml/.lua
# partner of the same name beside it) is moved into the script folder under the usual name and pushed with Save & Play.

SELECTION_LUA = """local host
for _, p in ipairs(Player.getPlayers()) do if p.host then host = p end end
local out = {}
if host then
    for _, o in ipairs(host.getSelectedObjects()) do
        out[#out + 1] = o.getGUID() .. "|" .. (o.getName() or "") .. "|" .. (((o.getLuaScript() or "") ~= "") and "1" or "0")
            .. "|" .. (((o.UI.getXml() or "") ~= "") and "1" or "0")
    end
end
out[#out + 1] = "-1|Global|" .. (((Global.getLuaScript() or "") ~= "") and "1" or "0") .. "|" .. (((UI.getXml() or "") ~= "") and "1" or "0")
sendExternalMessage({tts_editor_selection = table.concat(out, "\\n")})"""


def custom_answer(key):
    """wait_for: a custom message (messageID 4) carrying this key - the way Lua sent with Execute answers the package."""
    return lambda m: isinstance(m.get("customMessage"), dict) and key in m["customMessage"]


def rel_to_scripts(window, path):
    """A path for a dialog: relative to the script folder when inside it, else absolute."""
    base = script_folder(window)
    if base and in_script_folder(window, path):
        return os.path.relpath(path, base)
    return path


class TtsPushToObjectCommand(sublime_plugin.WindowCommand):
    """Push the active file to the object selected in TTS (see the section comment above)."""

    def is_enabled(self, hide_outside=False):
        v = self.window.active_view()
        return is_tts_project(self.window) and v is not None and bool(v.file_name()) \
            and v.file_name().lower().endswith((".lua", ".xml"))

    def is_visible(self, hide_outside=False):
        return is_tts_project(self.window) if hide_outside else True

    def run(self, hide_outside=False):
        w = self.window
        v = w.active_view()
        if v is None or not v.file_name() or v.is_dirty():
            return info_dialog("save your file first (anywhere). To upload a Lua script and an XML UI "
                                          "together you need two files with identical names side by side (name.lua, name.xml).")
        src = v.file_name()
        root = os.path.splitext(src)[0]
        lua, xml = root + ".lua", root + ".xml"
        have = [f for f in (lua, xml) if os.path.isfile(f)]
        text = ("Pushes the current script (%s) to the selected object in TTS, or to Global if none is selected.\n\n"
                "To send Lua and XML to the object(s), both must be in the same folder and have the same name (name.lua & name.xml). "
                "The file(s) are locally saved for each object.\n\nProceed?" % rel_to_scripts(w, src))
        if not sublime.ok_cancel_dialog(text, "Proceed"):
            return
        if not ensure_listener(w):
            return log("ERR", "push to object: nothing can be received - the port is taken (see above)")
        wait_for(4, lambda m: self.selected(str(m["customMessage"]["tts_editor_selection"]), lua, xml), 8,
                 lambda: error_dialog("TTS did not answer (is the game running with a save loaded?)"),
                 custom_answer("tts_editor_selection"))
        if not send({"messageID": 3, "guid": "-1", "script": SELECTION_LUA}):
            _waiters[:] = [e for e in _waiters if e[0] != 4]

    def selected(self, answer, lua, xml):
        w = self.window
        rows = [r.split("|") for r in answer.split("\n") if r.count("|") == 3]
        objects = [r for r in rows if r[0] != "-1"]
        glob = next((r for r in rows if r[0] == "-1"), ["-1", "Global", "0", "0"])
        if not objects:
            if not sublime.ok_cancel_dialog("No object is selected. The script is pushed to Global. Proceed?", "Proceed"):
                return
            targets = [glob]
        elif len(objects) > 1:
            if not sublime.ok_cancel_dialog("Multiple objects are selected (%s). Push the script to all of them. Proceed?"
                                            % ", ".join(r[0] for r in objects), "Proceed"):
                return
            targets = objects
        else:
            targets = objects
        base = script_folder(w)
        objdir = objects_folder(w, base)
        plan, old_local = [], []
        for guid, name, has_script, has_ui in targets:
            if guid == "-1":
                dest = os.path.join(base, GLOBAL_LUA)
                local = [os.path.join(base, f) for f in (GLOBAL_LUA, GLOBAL_XML) if os.path.isfile(os.path.join(base, f))]
            else:
                dest = os.path.join(objdir, "%s.%s.lua" % (safe_name(name), guid))
                local = []
                for p in folder_script_files(w):
                    m = OBJECT_RE.match(os.path.basename(p))
                    if m and m.group(2).lower() == guid.lower():
                        local.append(p)
            local = [p for p in local if os.path.normcase(p) not in (os.path.normcase(lua), os.path.normcase(xml))]
            if has_script == "1" or has_ui == "1" or local:
                what = ("already has a script in TTS" if has_script == "1" or has_ui == "1"
                        else "seems to have had a script before (%s)" % ", ".join(rel_to_scripts(w, p) for p in local))
                who = "Global" if guid == "-1" else "This object (%s)" % guid
                if not sublime.ok_cancel_dialog("%s %s. Overwrite the old code (a backup will be done)?" % (who, what), "Overwrite"):
                    return
            plan.append((guid, dest))
            old_local += local
        if old_local and setting(w, "history"):
            write_history(w, old_local, history_folder(w, base, "Local (Push)"))
        pushed = []
        for guid, dest in plan:
            for src, target in ((lua, dest), (xml, partner_file(dest))):
                if os.path.isfile(src):
                    if os.path.normcase(src) != os.path.normcase(target):
                        write_text(target, read_text(src))
                    pushed.append(target)
            for p in old_local:                              # the former files of this object go (their content is in the history)
                if os.path.normcase(p) not in (os.path.normcase(dest), os.path.normcase(partner_file(dest))) and os.path.isfile(p):
                    view = w.find_open_file(p)
                    if view is not None:
                        view.close()
                    os.remove(p)
        for src in (lua, xml):                               # the source files, unless they already were the destination
            if os.path.isfile(src) and os.path.normcase(src) not in [os.path.normcase(x) for x in pushed]:
                view = w.find_open_file(src)
                if view is not None:
                    view.close()
                os.remove(src)
        for target in pushed:
            if target.lower().endswith(".lua"):
                w.open_file(target)
        log("INFO", "push to object: %s -> %s" % (os.path.basename(lua), ", ".join(os.path.basename(t) for t in pushed if t.endswith(".lua"))))
        w.run_command("tts_save_and_play", {"files": pushed})


# ---------------------------------------------------------- console, highlight --
# The last line of the TTS output panel is the console: Enter sends it. A JSON object is a custom message to the mod,
# "hl [seconds] [#n] <expression>" highlights the objects an expression yields ("hl off" clears), "revert" / "rev" /
# "reset" reloads the save without touching a script (with a line behind it, that line runs after the reload; the
# "Revert before" switch does that for every line), anything else runs like Execute.

HL_RE = re.compile(r"^hl(?:\s+(.*))?$", re.S)
HL_PRELUDE = """__hl = __hl or {}
local function __isobj(v)
    local t = type(v)
    if v == nil or t == "string" or t == "number" or t == "boolean" or t == "table" or t == "function" then return false end
    local ok, has = pcall(function() return v.highlightOn ~= nil and v.getGUID ~= nil end)
    return ok and has
end
local function __mark(v, seen)
    seen = seen or {}
    if __isobj(v) then
        v.highlightOn(%(color)s%(seconds)s)
        table.insert(__hl, v.getGUID())
    elseif type(v) == "string" and v:match("^%%x%%x%%x%%x%%x%%x$") then
        local o = getObjectFromGUID(v)
        if o then __mark(o, seen) end
    elseif type(v) == "table" and not seen[v] then
        seen[v] = true
        for _, x in pairs(v) do __mark(x, seen) end
    end
end
local __n = #__hl
"""
HL_VALUES = """local __pick = %(index)s
if __pick and __r.n == 1 and type(__r[1]) == "table" then   -- one table: #n means its n-th item
    local __k, __v = 0, nil
    for _, __x in ipairs(__r[1]) do
        __k = __k + 1
        if __k == __pick then __v = __x end
    end
    __mark(__v)
    log(__v)
else
    for __i = 1, __r.n do                                  -- #n: that value only, highlighted and logged
        if not __pick or __i == __pick then __mark(__r[__i]) log(__r[__i]) end
    end
end"""
LOG_VALUES = """local __pick = %(index)s
if __pick and __r.n == 1 and type(__r[1]) == "table" then   -- one table: #n means its n-th item
    local __k, __v = 0, nil
    for _, __x in ipairs(__r[1]) do
        __k = __k + 1
        if __k == __pick then __v = __x end
    end
    log(__v)
elseif not (__r.n == 1 and __r[1] == nil) then             -- a lone nil (a call that returns nothing) is not worth a line
    for __i = 1, __r.n do
        if not __pick or __i == __pick then log(__r[__i]) end
    end
end"""
HL_OFF = "for _, g in ipairs(__hl or {}) do local o = getObjectFromGUID(g) if o then o.highlightOff() end end __hl = {}"


def highlight_chunk(window, expr, seconds=None, index=None):
    """Lua that evaluates expr and highlights every TTS object, GUID string or table of those among its values - all of
    them, or the index-th value (the index-th item when the one value is a table) - logs the values, and remembers the
    GUIDs in __hl for "hl off"."""
    col = setting(window, "highlight_color") or [1, 0, 1]
    color = "Color(%s)" % ", ".join(str(float(c)) for c in list(col)[:4])
    prelude = HL_PRELUDE % {"color": color, "seconds": (", %s" % float(seconds)) if seconds else ""}
    values = HL_VALUES % {"index": "nil" if index is None else "%d" % index}
    return prelude + exec_chunk(expr, values)             # the helpers first: a GUID expression marks its object itself


def console_line(window, text):
    """Carries out one console line."""
    text = text.strip()
    if not text:
        return
    if text.startswith("{"):
        try:
            payload = json.loads(text)
            ensure_listener(window)
            if send({"messageID": 2, "customMessage": payload}):
                log("SEND", "custom message " + text[:80])
            return
        except ValueError:
            pass                                           # not JSON: Lua after all
    m = re.match(r"^(revert|rev|reset)(?:\s+(.*))?$", text, re.S)
    if m:                                                  # back to the saved state, scripts as TTS runs them now
        return revert_game(window, (m.group(2) or "").strip())
    m = HL_RE.match(text)
    rest = (m.group(1) or "").strip() if m else text
    if m and (rest == "off" or not rest):
        return execute(window, "hl off", HL_OFF, "HL")
    parsed = parse_hl(rest)
    if m or (parsed and (parsed[2] or parsed[3].strip())):   # "hl ...", or a line opened by #n / seconds / a GUID
        seconds, index, guid, call = parsed or (None, None, None, rest)
        expr = call
        if guid:                                           # the object's method; with "hl" the object itself is lit too
            expr = '"%s"' % guid if not call else \
                '(function() local __o = getObjectFromGUID("%s") if not __o then return nil end %s return __o.%s end)()' \
                % (guid, "__mark(__o)" if m else "", call)
        if m:                                              # hl: the values' objects are highlighted and the values logged
            return execute(window, text, highlight_chunk(window, expr, seconds, index), "HL")
        return execute(window, text, exec_chunk(expr, LOG_VALUES % {"index": "nil" if index is None else "%d" % index}))
    execute(window, text)


GUID_TOKEN_RE = re.compile(r"""^(?:"([0-9a-fA-F]{6})"|'([0-9a-fA-F]{6})'|([0-9a-fA-F]{6}))$""")


def parse_hl(rest):
    """"[seconds] [#n] [GUID] [expression]" in any order of the leading tokens: (seconds, index, guid, expression), or
    None when the line does not start with any of them. The expression is what is left (a method call after a GUID)."""
    seconds, index, guid = None, None, None
    while True:
        md = re.match(r"^([0-9a-fA-F]{6})\.(\w.*)$", rest, re.S) if guid is None else None
        if md:                                             # GUID.method(...)
            guid, rest = md.group(1), md.group(2)
            continue
        tok, _, tail = rest.partition(" ")
        tok = tok.strip()
        if seconds is None and re.fullmatch(r"\d+(?:\.\d+)?", tok) and tail.strip():
            seconds, rest = float(tok), tail.strip()
            continue
        if index is None and re.fullmatch(r"#\d+", tok):
            index, rest = int(tok[1:]), tail.strip()
            continue
        mg = GUID_TOKEN_RE.match(tok.rstrip(".")) if guid is None else None
        if mg:
            guid, rest = (mg.group(1) or mg.group(2) or mg.group(3)), tail.strip()
            continue
        break
    if seconds is None and index is None and guid is None:
        return None
    return seconds, index, guid, rest


def revert_game(window, then=""):
    """Console "revert": reloads the save without changing a script - a Save & Play with an empty script list, which TTS
    answers with a plain save and reload (tested 21 Nov 2026); `then` (console "rev <line>") runs after the reload."""
    ensure_listener(window)
    if then:
        _after_reload.append(lambda: console_line(window, then))
    if send({"messageID": 1, "scriptStates": []}):
        log("INFO", "revert: the save reloads, scripts unchanged%s" % ((", then: " + then[:80]) if then else ""))
    elif then:
        _after_reload.pop()


_history = []              # console lines sent, oldest first
_history_pos = [0]         # position while browsing with Up/Down (len(_history) = the empty new line)


class TtsConsoleEnterCommand(sublime_plugin.TextCommand):
    """Enter in the panel: the text of the prompt line is sent, a fresh prompt follows."""

    def run(self, edit):
        v = self.view
        pr = prompt_region(v)
        if pr is None:
            v.insert(edit, v.size(), "\n" + PROMPT)
            return
        text = v.substr(pr)[len(PROMPT):]
        v.replace(edit, pr, PROMPT)
        if text.strip():
            if not _history or _history[-1] != text:
                _history.append(text)
            del _history[:-100]
        _history_pos[0] = len(_history)
        draw_prompt_switch(v)
        w = v.window() or sublime.active_window()
        if _revert_before[0] and text.strip() and not re.match(r"^(revert|rev|reset)\b", text.strip()):
            text = "rev " + text.strip()                   # the "Revert before" switch
        console_line(w, text)


class TtsToggleRevertBeforeCommand(sublime_plugin.WindowCommand):
    """The console's "Revert before" switch (also the checkbox in front of the prompt line)."""

    def run(self):
        toggle_revert_before(self.window.find_output_panel(PANEL))


class TtsConsoleHistoryCommand(sublime_plugin.TextCommand):
    """Up / Down on the prompt line: the previous / next line sent."""

    def run(self, edit, forward=False):
        v = self.view
        pr = prompt_region(v)
        if pr is None or not _history:
            return
        pos = _history_pos[0] + (1 if forward else -1)
        pos = max(0, min(len(_history), pos))
        _history_pos[0] = pos
        text = _history[pos] if pos < len(_history) else ""
        v.replace(edit, pr, PROMPT + text)
        v.sel().clear()
        v.sel().add(sublime.Region(v.size()))


class TtsHighlightCommand(sublime_plugin.TextCommand):
    """Highlight in TTS: the selection or the word under the cursor as an expression (a GUID lights its object);
    off=true turns the highlights off."""

    def run(self, edit, off=False, context=False, hide_outside=False):
        w = self.view.window()
        if off:
            return execute(w, "hl off", HL_OFF, "HL")
        v = self.view
        if not v.sel():
            return
        sel = v.sel()[0]
        if not sel.empty():
            expr = v.substr(sel).strip()
        else:                                             # the scope under the cursor (what Expand Selection to Scope selects)
            expr = v.substr(v.extract_scope(sel.b)).strip()
            if len(expr) >= 2 and expr[0] == expr[-1] and expr[0] in "\"'":
                expr = expr[1:-1]                         # a string: its content (a GUID lights its object)
            if not expr or "\n" in expr:
                expr = v.substr(v.word(sel.b)).strip()
        if not expr:
            return sublime.status_message("TTS: nothing to highlight (select an expression or a GUID)")
        if re.match(r"^[0-9a-fA-F]{6}$", expr):
            expr = '"%s"' % expr
        execute(w, expr, highlight_chunk(w, expr), "HL")

    def is_enabled(self, off=False, context=False, hide_outside=False):
        return is_tts_project(self.view.window()) and (off or self.view.match_selector(0, "source.lua"))

    def is_visible(self, off=False, context=False, hide_outside=False):
        # right-click menu ("Highlight Selection"): only in a Lua script file of the project; menu bar and palette: always
        if hide_outside and not is_tts_project(self.view.window()):
            return False
        return script_kind(self.view.window(), self.view.file_name()) == "lua" if context else True


class TtsHighlightObjectCommand(sublime_plugin.WindowCommand):
    """Right-click menus on an object's script file: highlights the object the file belongs to (the GUID in the file
    name); not for Global, which has no object."""

    def guid(self, files=None, group=None, index=None):
        fn = menu_file(self.window, files, group, index)
        if script_kind(self.window, fn) != "lua" or is_global_script(fn):
            return None
        m = OBJECT_RE.match(os.path.basename(fn))
        return m.group(2) if m else None

    def run(self, files=None, context=False, group=None, index=None, hide_outside=False):
        guid = self.guid(files, group, index)
        if guid:
            expr = '"%s"' % guid
            execute(self.window, expr, highlight_chunk(self.window, expr), "HL")

    def is_enabled(self, files=None, context=False, group=None, index=None, hide_outside=False):
        return is_tts_project(self.window)

    def is_visible(self, files=None, context=False, group=None, index=None, hide_outside=False):
        if hide_outside and not is_tts_project(self.window):
            return False
        return self.guid(files, group, index) is not None


class TtsHighlightOffCommand(sublime_plugin.WindowCommand):
    """Right-click menus: turns the highlights off (the same as tts_highlight with off=true, which the menu bar, the
    palette and the key bindings use); shown on a Lua script file of the project only."""

    def run(self, files=None, context=False, group=None, index=None, hide_outside=False):
        execute(self.window, "hl off", HL_OFF, "HL")

    def is_enabled(self, files=None, context=False, group=None, index=None, hide_outside=False):
        return is_tts_project(self.window)

    def is_visible(self, files=None, context=False, group=None, index=None, hide_outside=False):
        if hide_outside and not is_tts_project(self.window):
            return False
        return script_kind(self.window, menu_file(self.window, files, group, index)) == "lua"

# ----------------------------------------------------------- documentation --
# Goto Documentation (Shift+F12 in a Lua file): the function name under the cursor is looked up in the Markdown files of
# the project folders (a heading or an <a name> anchor with that name); the hit is opened at its line, or - with
# goto_doc_online_baseurl set - as <base><page>#<anchor> in the browser. Nothing found: the TTS API documentation for a
# call with a known class prefix or an object method, else the base URL, else the TTS API start page.

NAME_CHARS = re.compile(r"[A-Za-z0-9_.:]")
DOC_NAMES_FILE = "Goto Documentation.json"   # the name tables (TTS classes, Lua libraries and functions); a copy in Packages/User wins
_doc_names = {}


def doc_names():
    """The tables of DOC_NAMES_FILE: the last resource found wins (Packages/User after the package's own)."""
    if not _doc_names:
        data = {}
        for res in sublime.find_resources(DOC_NAMES_FILE):
            try:
                data = sublime.decode_value(sublime.load_resource(res))
            except Exception as e:
                log("WARN", "%s could not be read: %s" % (res, e))
        _doc_names.update(data or {})
    return _doc_names


def name_at(view, point):
    """The dotted name under the cursor (e.g. "Wait.time", "obj:setPosition", "setTable"), "" when there is none."""
    line = view.line(point)
    text = view.substr(line)
    start = end = point - line.begin()
    while start > 0 and NAME_CHARS.match(text[start - 1]):
        start -= 1
    while end < len(text) and NAME_CHARS.match(text[end]):
        end += 1
    name = text[start:end]
    if name.startswith((".", ":")) and start > 0 and text[start - 1] == "]":      # Player[sp].getHandObjects
        depth, j = 0, start - 1
        while j >= 0:
            if text[j] == "]":
                depth += 1
            elif text[j] == "[":
                depth -= 1
                if depth == 0:
                    break
            j -= 1
        k = j
        while k > 0 and NAME_CHARS.match(text[k - 1]):
            k -= 1
        name = text[k:j] + name
    return name.strip(".:")


def heading_anchor(text):
    """GitHub's anchor for a heading text: lower case, punctuation removed, spaces to hyphens."""
    text = re.sub(r"<[^>]*>", "", text).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return re.sub(r"\s+", "-", text)


def search_lines(name, lines):
    """(line number, anchor) of the documentation of name in Markdown lines: a heading with the name at its start
    (with or without a module prefix) or an <a name> / <a id> anchor with the name; else - second choice - the first table
    row starting with the name (a function summary), its anchor the row's own link target or the heading of its
    section. None when nothing matches."""
    pat_heading = re.compile(r"^#{1,6}\s+(?:[\w.]+[.:])?%s\b" % re.escape(name))
    pat_anchor = re.compile(r'<a\s+(?:name|id)="%s"\s*>' % re.escape(name))
    pat_row = re.compile(r"^\|\s*\[?`(?:[\w.]+[.:])?%s\b" % re.escape(name))
    row_hit, section = None, ""
    for i, ln in enumerate(lines):
        if ln.startswith("#"):
            m = re.search(r'<a\s+(?:name|id)="([^"]+)"', ln)
            section = m.group(1) if m else heading_anchor(ln.lstrip("#"))
        if pat_anchor.search(ln) or pat_heading.match(ln):
            return i + 1, section
        if row_hit is None and pat_row.match(ln):
            m = re.search(r"\]\(#([^)]+)\)", ln)
            row_hit = (i + 1, m.group(1) if m else section)
    return row_hit


def find_doc(window, name):
    """(path, line number, page, anchor) of the documentation of name in the Markdown files of the documentation
    folders (an open tab's buffer counts, so unsaved edits are seen), or None. A heading or anchor anywhere wins over
    a table row."""
    row_hit = None
    for root in doc_folders(window):
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if not d.startswith((".", "_")) and d != "node_modules")
            for fn in sorted(files):
                if not fn.lower().endswith(".md"):
                    continue
                path = os.path.join(dirpath, fn)
                try:
                    v = window.find_open_file(path)
                    lines = (view_text(v) if v is not None else read_text(path)).split("\n")
                except (IOError, OSError, UnicodeDecodeError):
                    continue
                hit = search_lines(name, lines)
                if hit is None:
                    continue
                if not lines[hit[0] - 1].startswith("|"):
                    return path, hit[0], os.path.splitext(fn)[0], hit[1]
                row_hit = row_hit or (path, hit[0], os.path.splitext(fn)[0], hit[1])
    return row_hit


_wiki_cache = {}           # base URL -> {page: lines} of a GitHub wiki, fetched once per Sublime session


def github_wiki(base):
    """(owner, repo) when the base URL is a GitHub wiki (https://github.com/owner/repo/wiki/), else None."""
    m = re.match(r"^https?://github\.com/([^/]+)/([^/]+)/wiki/?$", base.strip())
    return (m.group(1), m.group(2)) if m else None


def fetch(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.read().decode("utf-8", "replace")


def wiki_pages(base):
    """{page: lines} of the GitHub wiki at base (raw Markdown from raw.githubusercontent.com), cached."""
    if base in _wiki_cache:
        return _wiki_cache[base]
    owner, repo = github_wiki(base)
    pages = {}
    try:
        listing = fetch("https://github.com/%s/%s/wiki/_pages" % (owner, repo))
        names = set(re.findall(r'href="(?:https://github\.com)?/%s/%s/wiki/([^"/?#]+)"' % (re.escape(owner), re.escape(repo)), listing))
        names.add("Home")                                  # linked as /wiki without a name
        for name in sorted(names):
            if name.startswith("_"):
                continue
            try:
                pages[name] = fetch("https://raw.githubusercontent.com/wiki/%s/%s/%s.md" % (owner, repo, name)).split("\n")
            except (IOError, OSError):
                pass
    except (IOError, OSError):
        pass
    _wiki_cache[base] = pages
    return pages


def find_doc_online(base, name):
    """(page, anchor) of the documentation of name in the pages of the GitHub wiki at base, or None."""
    row_hit = None
    for page, lines in sorted(wiki_pages(base).items()):
        hit = search_lines(name, lines)
        if hit is None:
            continue
        if not lines[hit[0] - 1].startswith("|"):
            return page, hit[1]
        row_hit = row_hit or (page, hit[1])
    return row_hit


def search_url(window, base, name):
    """The search page for name: goto_doc_online_search with %s, derived for a GitHub wiki, else None."""
    pattern = str(setting(window, "goto_doc_online_search") or "").strip()
    gh = github_wiki(base)
    if not pattern and gh:
        pattern = "https://github.com/%s/%s/search?q=%%s&type=wikis" % gh
    return pattern.replace("%s", urllib.parse.quote(name)) if pattern else None


def doc_folders(window):
    """The folders searched for documentation: goto_doc_folders (relative to the script folder - like the include
    paths - or absolute), or all folders of the project when the setting is empty."""
    if window is None:
        return []
    folders = setting(window, "goto_doc_folders") or []
    if not folders:
        return list(window.folders())
    base = script_folder(window) or (window.folders() or [""])[0]
    out = []
    for f in folders:
        f = os.path.expandvars(os.path.expanduser(str(f)))
        out.append(os.path.normpath(f if os.path.isabs(f) else os.path.join(base, f)))
    return out


def has_definition(window, name):
    """True when Sublime's symbol index knows a definition of the name in the project (then it is no TTS function)."""
    try:
        return bool(window.lookup_symbol_in_index(name))
    except Exception:
        return False


def tts_api_url(api, full_name):
    """The page of the TTS API documentation (at api) for a call: a known class prefix, an object method (any other
    prefix), or a Global function (no prefix); the names come from DOC_NAMES_FILE."""
    tts = doc_names().get("tts") or {}
    api = api.rstrip("/") + "/"
    parts = re.split(r"[.:]", full_name)
    func = parts[-1].lower()
    if len(parts) == 1:
        page = (tts.get("pages") or {}).get(func)
        return api + page if page else api + "base/#" + func
    page = (tts.get("classes") or {}).get(parts[0].lower(), "object")
    return api + page + "/#" + func


def lua_manual_url(manual, full_name):
    """The Lua reference manual entry for a keyword (for), a standard library function (string.format) or a base
    function (pairs) as listed in DOC_NAMES_FILE, None for anything else."""
    if "%s" in manual:                                     # a URL with the name's place: any name goes there, no Lua table
        return manual.replace("%s", urllib.parse.quote(full_name, safe=".:"))
    lua = doc_names().get("lua") or {}
    section = (lua.get("keywords") or {}).get(full_name)
    if section:                                            # a keyword: the section of the manual that describes it
        return manual + "#" + str(section)
    parts = full_name.split(".")
    if len(parts) == 2 and parts[0] in (lua.get("libraries") or []) or len(parts) == 1 and parts[0] in (lua.get("functions") or []):
        return manual + "#" + (lua.get("anchor") or "pdf-%s").replace("%s", full_name)
    return None


def show_line(window, view, line, tries=100):
    """Puts the cursor on the line (1-based) and centers it once the view is loaded - also right with word wrap."""
    if view.is_loading():
        if tries > 0:
            sublime.set_timeout(lambda: show_line(window, view, line, tries - 1), 50)
        return
    pt = view.text_point(line - 1, 0)
    view.sel().clear()
    view.sel().add(sublime.Region(pt))
    view.show_at_center(pt)
    window.focus_view(view)


UI_PAGES = {                                              # the TTS UI API pages and the elements they describe
    "basicelements": ("text", "image", "progressbar"),
    "inputelements": ("inputfield", "button", "toggle", "togglebutton", "togglegroup", "slider", "dropdown", "option"),
    "layoutelements": ("panel", "horizontallayout", "verticallayout", "gridlayout", "tablelayout", "row", "cell",
                       "horizontalscrollview", "verticalscrollview"),
    "defaults": ("defaults",),
}


def ui_doc_url(api, view, point):
    """The UI API page for the cursor in an XML file: the element under the cursor (its page and anchor), an attribute
    inside a tag (the attributes page), anything else the UI introduction."""
    api = api.rstrip("/") + "/ui/"
    word = view.substr(view.word(point)).strip().lower()
    for page, elements in UI_PAGES.items():
        if word in elements:
            return api + page + "/#" + word
    before = view.substr(sublime.Region(view.line(point).begin(), point))
    if before.rfind("<") > before.rfind(">"):
        return api + "attributes/"
    return api + "introUI/"


class TtsGotoDocCommand(sublime_plugin.TextCommand):
    """Opens the documentation of the function under the cursor, see the section comment above; in an XML UI file of
    the project the page of the TTS UI API for the element under the cursor."""

    def is_enabled(self, context=False, hide_outside=False, inside=None, outside=None):
        return self.view.match_selector(0, "source.lua") or script_kind(self.view.window(), self.view.file_name()) == "xml"

    def description(self, context=False, hide_outside=False, inside="Goto Documentation", outside="Goto Documentation"):
        # the caption per case comes from the menu entry's args ("inside" / "outside" a TTS project); these are the fallback
        return inside if is_tts_project(self.view.window()) else outside

    def is_visible(self, context=False, hide_outside=False, inside=None, outside=None):
        # right-click menu: only where it works - any Lua file, or an XML script file of the project; menu bar and
        # palette: always
        if hide_outside and not is_tts_project(self.view.window()):
            return False
        return self.is_enabled() if context else True

    def run(self, edit, context=False, hide_outside=False, inside=None, outside=None):
        v, w = self.view, self.view.window()
        if not v.sel():
            return
        sel = v.sel()[0]
        if script_kind(w, v.file_name()) == "xml":
            api = setting(w, "goto_doc_tts_api")
            api = DEFAULTS["goto_doc_tts_api"] if api is True or not api else str(api).strip()
            return self.open_url(ui_doc_url(api, v, sel.b))
        # a selection is taken as it is; otherwise the word under the cursor (as Sublime's "expand selection to word"
        # finds it), extended to the dotted name around it (Wait.time, obj:method) so the TTS API page can be told
        full = v.substr(sel).strip() if not sel.empty() else (name_at(v, sel.b) or v.substr(v.word(sel.b)).strip())
        if not full or not re.match(r"^[\w.:]+$", full):
            return sublime.status_message("TTS: no name under the cursor (select a name, or put the cursor on one)")
        name = re.split(r"[.:]", full)[-1]
        base = str(setting(w, "goto_doc_online_baseurl") or "").strip()
        api = setting(w, "goto_doc_tts_api")
        api = DEFAULTS["goto_doc_tts_api"] if api is True else (str(api or "").strip() if api is not False else "")
        manual = str(setting(w, "goto_doc_lua_manual") or "").strip()
        if not is_tts_project(w):                          # outside a TTS project: no TTS API; an own manual may replace Lua's
            api = ""
            manual = str(setting(w, "goto_no_tts_doc_manual") or "").strip() or manual
        hit = find_doc(w, name)
        if hit:
            path, line, page, anchor = hit
            if base:
                return self.open_url(base + ("" if base.endswith("/") else "/") + page + ("#" + anchor if anchor else ""))
            show_line(w, w.open_file(path), line)
            return sublime.status_message("TTS: %s in %s" % (name, os.path.basename(path)))
        if base and github_wiki(base):                    # no local docs: the wiki's own Markdown, fetched once
            sublime.status_message("TTS: looking up %s in %s ..." % (name, base))

            def remote():
                hit = find_doc_online(base, name)
                sublime.set_timeout(lambda: self.finish(w, full, name, base, api, manual, hit), 0)
            threading.Thread(target=remote).start()
            return
        self.finish(w, full, name, base, api, manual, None)

    def finish(self, w, full, name, base, api, manual, hit):
        if hit:
            page, anchor = hit
            return self.open_url(base + ("" if base.endswith("/") else "/") + page + ("#" + anchor if anchor else ""))
        if has_definition(w, name):                       # defined in the project: no TTS or Lua function, go there instead
            return w.run_command("goto_definition")
        if manual and lua_manual_url(manual, full):
            return self.open_url(lua_manual_url(manual, full))
        if api:
            return self.open_url(tts_api_url(api, full))
        search = search_url(w, base, name) if base else None
        if search:
            return self.open_url(search)
        sublime.status_message("TTS: no documentation found for %s" % full)

    def open_url(self, url):
        webbrowser.open(url)
        sublime.status_message("TTS: " + url)


class TtsShowPanelCommand(sublime_plugin.WindowCommand):
    """Toggles the TTS console (the output panel): shown with the cursor on its input line, or hidden."""

    def is_enabled(self, show=None, hide=None, hide_outside=False):
        return is_tts_project(self.window)

    def is_visible(self, show=None, hide=None, hide_outside=False):
        return is_tts_project(self.window)                 # hidden outside a project in every menu (the caption is code, see description)

    def shown(self):
        return self.window.active_panel() == "output." + PANEL

    def run(self, show=None, hide=None, hide_outside=False):
        if self.shown():
            return self.window.run_command("hide_panel", {"panel": "output." + PANEL})
        panel = get_panel(self.window)
        self.window.run_command("show_panel", {"panel": "output." + PANEL})
        self.window.focus_view(panel)
        panel.sel().clear()
        panel.sel().add(sublime.Region(panel.size()))

    def description(self, show="Show TTS Console", hide="Hide TTS Console", hide_outside=False, **kwargs):
        # the caption per state comes from the menu entry's args ("show" / "hide"); these defaults are the fallback
        return hide if self.shown() else show


class TtsSettingsCommand(sublime_plugin.WindowCommand):
    """Settings: default settings (read-only) | user settings | project file, when a project is open; else Sublime's two panes."""

    def is_visible(self, hide_outside=False):
        return is_tts_project(self.window) if hide_outside else True

    def run(self, hide_outside=False):
        package = "Tabletop Simulator Editor"
        base = "${packages}/%s/%s" % (package, SETTINGS_FILE)
        w0 = self.window
        project = w0.project_file_name()
        if not project:
            return w0.run_command("edit_settings", {"base_file": base, "default": "{\n\t$0\n}\n"})
        user = os.path.join(sublime.packages_path(), "User", SETTINGS_FILE)
        if not os.path.isfile(user):
            with open(user, "w", encoding="utf-8") as f:
                f.write("{\n}\n")
        sublime.run_command("new_window")
        w = sublime.active_window()
        w.set_layout({"cols": [0.0, 0.34, 0.67, 1.0], "rows": [0.0, 1.0], "cells": [[0, 0, 1, 1], [1, 0, 2, 1], [2, 0, 3, 1]]})
        w.focus_group(0)
        default = os.path.join(sublime.packages_path(), package, SETTINGS_FILE)
        if os.path.isfile(default):
            self.read_only(w.open_file(default))
        else:                                             # installed as .sublime-package: show the packed default file
            v = w.new_file()
            v.set_name(SETTINGS_FILE + " (default)")
            v.set_scratch(True)
            v.run_command("append", {"characters": sublime.load_resource("Packages/%s/%s" % (package, SETTINGS_FILE))})
            v.assign_syntax("Packages/JavaScript/JSON.sublime-syntax")
            v.set_read_only(True)
        w.focus_group(1)
        w.open_file(user)
        w.focus_group(2)
        w.open_file(project)

    def read_only(self, view, tries=50):
        if view.is_loading():
            if tries > 0:
                sublime.set_timeout(lambda: self.read_only(view, tries - 1), 50)
            return
        view.set_read_only(True)


class TtsToggleSaveUsedCommand(sublime_plugin.WindowCommand):
    """Menu checkbox "Save Used Files on Build": flips save_used_on_build - in the project file when it is set there,
    else in the package's user settings."""

    def is_visible(self, hide_outside=False):
        return is_tts_project(self.window) if hide_outside else True

    def run(self, hide_outside=False):
        w = self.window
        new = not setting(w, "save_used_on_build")
        pd = w.project_data() or {}
        proj = (pd.get("settings") or {}).get("tts_editor")
        if proj is not None and "save_used_on_build" in proj:
            proj["save_used_on_build"] = new
            set_project_data_clean(w, pd)
        else:
            s = sublime.load_settings(SETTINGS_FILE)
            s.set("save_used_on_build", new)
            sublime.save_settings(SETTINGS_FILE)
        sublime.status_message("TTS: Save Used Files on Build %s" % ("on" if new else "off"))

    def is_checked(self, hide_outside=False):
        return bool(setting(self.window, "save_used_on_build"))

    def is_enabled(self, hide_outside=False):
        return is_tts_project(self.window)


class TtsListenerCommand(sublime_plugin.WindowCommand):
    """Start or stop the listener by hand (the "listener" setting decides what happens automatically)."""

    def is_enabled(self, action="toggle", start=None, stop=None, hide_outside=False):
        return is_tts_project(self.window)

    def is_visible(self, action="toggle", start=None, stop=None, hide_outside=False):
        return is_tts_project(self.window)                 # hidden outside a project in every menu (the caption is code, see description)

    def run(self, action="toggle", start=None, stop=None, hide_outside=False):
        global _deadline
        if action == "stop" or (action == "toggle" and listener_running()):
            stop_listener()
        else:
            _deadline = time.time() + 3600 * 24     # by hand: stays until stopped by hand
            start_listener()

    def description(self, action="toggle", start="Start Listener", stop="Stop Listener", hide_outside=False):
        # the caption per state comes from the menu entry's args ("start" / "stop"); these defaults are the fallback
        return stop if listener_running() else start
