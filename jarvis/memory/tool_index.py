"""Tool retrieval: send the model only the tools a request needs, not every schema.

Each tool is indexed by its description and example phrases (vector + keyword). Tools
are linked in the graph to related tools, so a request that matches one file tool also
brings the other file tools a multi-step plan may need.
"""

from __future__ import annotations

import re
from typing import Any

from jarvis.memory.fusion import FusionConfig, expand, rrf, score
from jarvis.memory.store import MemoryStore

COLLECTION = "tool_docs"
ALWAYS = ("run_powershell",)  # catch-all for anything no typed tool covers

EXAMPLES: dict[str, list[str]] = {
    "get_time": ["what time is it", "what's the date today", "what day is it"],
    "system_status": ["how much battery is left", "am I charging", "CPU and memory usage", "is the laptop plugged in"],
    "list_processes": ["what is using my memory", "which programs are running", "top processes"],
    "open_app": ["open notepad", "launch chrome", "start spotify", "run vs code", "open the calculator app"],
    "find_apps": ["what is the app called for photos", "is excel installed", "which editors do I have"],
    "close_app": ["close notepad", "quit chrome", "kill the frozen app", "exit spotify"],
    "list_windows": ["which windows are open", "what am I running on screen"],
    "save_routine": [
        "save work mode as open vs code and spotify",
        "make a routine called focus that mutes and opens notepad",
    ],
    "run_routine": ["start work mode", "run my morning routine", "set up for gaming", "do my usual setup"],
    "list_routines": ["what routines do I have", "show my routines", "what does work mode do"],
    "delete_routine": ["delete the work mode routine", "remove my gaming routine"],
    "start_recording": ["start recording a routine called evening", "watch what I do and save it as study mode"],
    "stop_recording": ["stop recording", "that's it, save the routine", "done recording"],
    "schedule_routine": [
        "run work mode every weekday at 9",
        "start my morning routine when I log in",
        "every day at 7 run news mode",
        "run work mode when I connect to the office wifi",
    ],
    "unschedule_routine": ["stop running work mode automatically", "cancel the schedule for my morning routine"],
    "read_window": [
        "what buttons are in this window",
        "what does the dialog say",
        "what's written in the name field",
        "show me the options in settings",
    ],
    "click": ["click the save button", "press OK in the dialog", "tick the remember me box", "open the File menu"],
    "type_into": [
        "type hello world in notepad",
        "write my address in the name field",
        "fill in the search box with weather",
    ],
    "select_option": [
        "choose green in the colour list",
        "set the dropdown to English",
        "pick large from the size menu",
    ],
    "press_keys": ["press control s", "hit enter", "press escape", "undo with ctrl z in word", "new tab"],
    "read_screen": [
        "read the text on my screen",
        "what does this error message say",
        "read what is in the game window",
    ],
    "add_reminder": [
        "remind me to call the bank tomorrow at 3pm",
        "set a reminder for my meeting at 10",
        "remind me in 20 minutes to check the oven",
    ],
    "list_reminders": ["what reminders do I have", "show my reminders"],
    "cancel_reminder": ["cancel the bank reminder", "delete my reminder about the oven"],
    "calendar_events": [
        "what's on my calendar today",
        "do I have any meetings tomorrow",
        "what's my next meeting",
        "am I free this afternoon",
    ],
    "look_at_screen": [
        "what colour is the icon in this window",
        "what does the picture on screen show",
        "describe what you see on my screen",
        "is there a red warning light in the app",
    ],
    "window_action": [
        "switch to chrome",
        "minimize this",
        "maximize the window",
        "snap vs code to the left",
        "show the desktop",
        "bring up docker desktop",
    ],  # fmt: skip
    "volume": ["turn the volume up", "mute", "set volume to 30", "it's too loud", "make it quieter", "louder"],
    "brightness": ["dim the screen", "brightness to 70", "screen is too bright", "make the display brighter"],
    "media_control": ["pause the music", "next song", "skip this track", "previous track", "resume playback"],
    "lock_screen": ["lock my computer", "lock the screen"],
    "screenshot": ["take a screenshot", "capture the screen"],
    "open_settings": ["open bluetooth settings", "show wifi settings", "display settings", "windows update"],
    "open_url": ["open youtube for me to watch", "show me github.com", "open gmail in my browser"],
    "browser_open": [
        "search the web and tell me the answer",
        "find out the price of a pixel phone online",
        "read the headlines on bbc news",
        "check the website for opening hours",
        "go to the shop site and add it to the basket",
        "look this up online",
    ],
    "browser_read": ["what does the web page say", "read this page to me", "summarise the website"],
    "browser_click": ["click the first search result", "click sign in on the website", "follow the next link"],
    "browser_type": ["search amazon for running shoes", "type my email on the website", "search the site for socks"],
    "browser_select": ["choose medium size on the shop page", "pick india in the country list on the site"],
    "browser_back": ["go back a page", "previous web page"],
    "list_folder": ["what's in my downloads", "show files on the desktop", "list the documents folder"],
    "search_files": ["find pdf files", "where is my resume", "search for photos from last week"],
    "open_path": ["open the report pdf", "open my downloads folder", "show this file"],
    "create_folder": ["create a folder called projects", "make a new directory on the desktop"],
    "move_path": ["rename notes.txt to ideas.txt", "move the file to documents", "put this in a folder"],
    "delete_path": ["delete old-draft.txt", "remove that file", "throw away the folder", "trash it"],
    "run_powershell": ["how much disk space is free", "what is my ip address", "uptime", "installed programs"],
    "undo_last": ["undo that", "put it back", "revert the last change"],
    "remember": [
        "remember that my manager is Priya",
        "my favourite browser is firefox",
        "note that I prefer dark mode",
        "keep in mind the project is in documents",
    ],  # fmt: skip
    "forget": ["forget that", "forget what I said about my manager", "delete that memory"],
    "recall_memory": ["what do you know about me", "what's my usual music app", "who is my manager"],
    "find_file": ["open the notes file", "find the file called report", "where is budget.xlsx"],
    "recent_files": ["what was I working on", "open the document I edited yesterday", "my recent files"],
    "shutdown_pc": ["shut down the computer", "restart my laptop", "reboot in five minutes", "turn off the pc"],
    "find_package": ["find vlc on winget", "what's the package id for firefox", "is 7zip installed as a package"],
    "install_app": ["install vlc", "install firefox with winget", "download and install 7zip"],
    "uninstall_app": ["uninstall spotify", "remove the zoom app", "get rid of that program completely"],
    "service_status": ["is the print spooler running", "status of the windows update service"],
    "set_service": ["stop the print spooler", "start the bluetooth service", "restart the audio service"],
    "firewall_status": ["is my firewall on", "check the firewall"],
    "set_firewall": ["turn off the firewall", "turn the firewall back on", "disable the firewall on public networks"],
}

BROWSER = ("browser_open", "browser_read", "browser_click", "browser_type", "browser_select", "browser_back")

GROUPS = [
    [
        "list_folder",
        "search_files",
        "open_path",
        "create_folder",
        "move_path",
        "delete_path",
        "find_file",
        "recent_files",
    ],  # fmt: skip
    ["open_app", "find_apps", "close_app", "list_windows", "window_action"],
    [
        "save_routine",
        "run_routine",
        "list_routines",
        "delete_routine",
        "start_recording",
        "stop_recording",
        "schedule_routine",
        "unschedule_routine",
    ],
    ["read_window", "click", "type_into", "select_option", "press_keys", "read_screen", "look_at_screen"],
    ["read_screen", "look_at_screen", "list_windows"],
    list(BROWSER),
    ["add_reminder", "list_reminders", "cancel_reminder", "calendar_events", "get_time"],
    ["volume", "brightness", "media_control"],
    ["remember", "forget", "recall_memory"],
    ["get_time", "system_status", "list_processes"],
    ["find_package", "install_app", "uninstall_app"],
    ["service_status", "set_service"],
    ["firewall_status", "set_firewall"],
]


# Tools useless apart: when a request is about the web, all are sent (opening a page without reading it gets nowhere).
BUNDLES = [BROWSER]
# Similarity alone confuses "the test form" with a web form, so plain cues decide which side a request is on.
WEB_CUE = re.compile(
    r"https?://|www\.|\b[\w-]+\.(com|org|net|io|in|co|uk|dev|ai|gov|edu)\b|\b(web ?site|web ?page|site|online|"
    r"internet|browser|google|bing|amazon|youtube|wikipedia|headlines|news)\b",
    re.IGNORECASE,
)
DESKTOP_CUE = re.compile(r"\b(window|app|application|dialog|form|notepad|explorer|settings|desktop)\b", re.IGNORECASE)


class ToolSelector:
    def __init__(self, store: MemoryStore, embedder: Any = None, top_k: int = 10):
        self.store = store
        self.embedder = embedder
        self.config = FusionConfig(top_k=top_k, max_depth=1, alpha=0.7, beta=0.35, gamma=0.1)
        self.known: set[str] = set()

    def index(self, tools: list[Any]) -> int:
        """(Re)index tool docs. Cheap: ~150 short texts."""
        self.store.clear(COLLECTION)
        docs: list[tuple[str, str, str]] = []  # (item id, tool name, text)
        for tool in tools:
            docs.append((f"doc:{tool.name}:desc", tool.name, f"{tool.name.replace('_', ' ')}: {tool.description}"))
            for i, example in enumerate(EXAMPLES.get(tool.name, [])):
                docs.append((f"doc:{tool.name}:{i}", tool.name, example))
        vectors = self.embedder.embed([d[2] for d in docs]) if self.embedder else [None] * len(docs)
        for (item_id, name, text), vec in zip(docs, vectors, strict=True):
            self.store.upsert(COLLECTION, item_id, text, {"tool": name}, vec)
        names = {t.name for t in tools}
        for group in GROUPS:
            members = [n for n in group if n in names]
            for a in members:
                for b in members:
                    if a != b:
                        self.store.add_edge(f"tool:{a}", "related", f"tool:{b}", 0.6)
        self.known = names
        return len(docs)

    def _rank_tools(self, hits: list[tuple[str, float]]) -> list[str]:
        order: list[str] = []
        for item_id, _ in hits:
            name = item_id.split(":")[1]
            if name not in order:
                order.append(name)
        return order

    def select(self, text: str, extra: str = "") -> list[str]:
        query = f"{text} {extra}".strip()
        keyword = self._rank_tools(self.store.search_keyword(COLLECTION, query, 40))
        vector: list[str] = []
        if self.embedder is not None:
            vector = self._rank_tools(self.store.search_vector(COLLECTION, self.embedder.embed_query(query), 40))
        seeds = {f"tool:{name}": s for name, s in rrf(vector[:12], keyword[:12]).items()}
        ranked = score(expand(seeds, self.store.successors, self.config), self.config)
        chosen = [c.id.removeprefix("tool:") for c in ranked if c.score > 0][: self.config.top_k]
        web = bool(WEB_CUE.search(text))
        for bundle in BUNDLES:
            rest = [name for name in chosen if name not in bundle]
            if web:  # the web side: the whole bundle first
                members = [name for name in bundle if name in self.known]
                chosen = (members + rest)[: max(self.config.top_k, len(members))]
            elif DESKTOP_CUE.search(text):  # an app or window, nothing about the web: no browser tools
                chosen = rest
        for name in ALWAYS:
            if name in self.known and name not in chosen:
                chosen.append(name)
        return [n for n in chosen if n in self.known]
