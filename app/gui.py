"""
SortSense GUI: a thin window over SortSenseEngine (app/engine.py).

The engine watches folders and files documents on its own worker threads. Its
callbacks are marshalled to the Tk thread with self.after(); no file handling
happens in this module. Colours, icons and shared widgets live in app/ui_kit.py.
"""

import re
import threading
from datetime import datetime
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from app import ui_kit as ui
from app.config import settings
from app.engine import SortSenseEngine
from app.events import FileEvent
from app.intent import OrganizationMode, OrganizationPlan, OrganizationPlanItem, PlanItemStatus
from app.pipeline import SUPPORTED_EXTS as _SUPPORTED_EXTS
from app.proposals import APPROVED, EXECUTED, FAILED, PENDING

ctk.set_appearance_mode("Light")
ctk.set_default_color_theme("blue")

_PAD = 30            # space around a page
_MAX_EVENTS = 60     # rows kept in the Activity Log

_ENGINE_NAMES = {"deterministic": "offline engine", "gemma": "local AI"}

_MODES = {
    "Hybrid": "Hybrid uses the folder you choose and lets rules or document type organize its subfolders.",
    "AI-directed": "Folders are chosen from each document's type, subject and date.",
    "Manual destination": "Everything goes straight into the destination folder you choose.",
}

# engine_state() key -> dashboard card (title, value, note)
_ENGINE_CARD = {
    "deterministic": ("Offline engine", "Ready", "Works without internet or AI"),
    "gemma_active": ("Local AI", "Active", "Helps when the offline engine is unsure"),
    "model_missing": ("Local AI", "Not installed", "Using the offline engine"),
    "ollama_unavailable": ("Local AI", "Unavailable", "Using the offline engine"),
    "request_failed": ("Local AI", "Failed", "Using the offline engine"),
}


def _engine_name(source: str) -> str:
    """Plain words for the engine names used internally and in the history file."""
    return _ENGINE_NAMES.get(source, source.replace("_", " "))


def _words(value: str) -> str:
    return value.replace("_", " ").capitalize()


def _short(path: Path) -> str:
    """Folder and file name only, with the separator of this system."""
    return str(Path(path.parent.name) / path.name)


def _looks_like(evidence: list[str]) -> str:
    """'Looks like Agreement: party' -> 'Looks like an agreement'. Other evidence is shown as it is."""
    first = evidence[0] if evidence else ""
    match = re.match(r"Looks like (.+?):", first)
    if not match:
        return first
    kind = match[1].lower()
    article = "" if kind.endswith("s") else "an " if kind[0] in "aeiou" else "a "
    return f"Looks like {article}{kind}"


def _local_time(timestamp: str) -> datetime | None:
    """History is stored in UTC; people read local time."""
    try:
        return datetime.fromisoformat(timestamp).astimezone()
    except ValueError:
        return None


class SortSenseApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("SortSense — Offline File Organizer")
        self.geometry("1080x756")
        self.minsize(960, 640)
        self.configure(fg_color=ui.COLOR_BG)
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=0, minsize=228)
        self.grid_columnconfigure(1, weight=1)

        # State behind the screens
        self._processed_count = 0
        self._pending_count = 0
        self._activity: list[tuple] = []  # newest first: (time, label, tone, title, detail)
        self._events: list[tuple] = []    # newest first: (time, label, tone, file, detail)
        self._name_entries: dict = {}
        self._redraws: set[str] = set()
        self._current_page = ""

        self.engine = SortSenseEngine()
        self.rule_manager = self.engine.rules
        self.history_manager = self.engine.history
        self.planner = self.engine.planner
        self.executor = self.engine.executor
        self.proposals = self.engine.proposals
        self.academic_config = self.engine.academic_config
        self._current_plan: OrganizationPlan | None = None

        self._intent_mode_var = ctk.StringVar(value="Hybrid")
        self._manual_dest_var = ctk.StringVar(value=str(settings.sorted_base_dir))
        self._instruction_var = ctk.StringVar(value="")
        self._rule_status_var = ctk.StringVar(value="")
        self._processed_var = ctk.StringVar(value="0")
        self._pending_var = ctk.StringVar(value="0")
        self._watched_name_var = ctk.StringVar(value=self._watched_name())

        self._create_sidebar()
        self._create_top_bar()
        self.frames: dict[str, ctk.CTkFrame] = {
            "Dashboard": self._create_dashboard_frame(),
            "Review Queue": self._create_review_frame(),
            "Intent & Rules": self._create_intent_frame(),
            "Preview Plan": self._create_preview_frame(),
            "History & Undo": self._create_history_frame(),
            "Activity Log": self._create_watched_frame(),
            "Settings": self._create_settings_frame(),
        }

        self._is_shutting_down = False
        self.protocol("WM_DELETE_WINDOW", self._on_closing)
        self._set_app_icon()
        self.check_model_status_thread()
        self.start_background_watcher()
        self._update_counters()
        self._refresh_review_queue()
        self.show_dashboard()
        self.after(500, self._check_first_run)

    def _set_app_icon(self):
        """Set window icon from bundled assets if available."""
        try:
            from app.resources import get_resource_path
            ico_path = get_resource_path("assets/icon.ico")
            if ico_path.exists():
                self.iconbitmap(str(ico_path))
        except Exception:
            pass

    def _on_closing(self):
        """Clean shutdown protocol when application window is closed."""
        self._is_shutting_down = True
        try:
            self.engine.stop(timeout=1.0)
        except Exception:
            pass
        self.destroy()

    def _check_first_run(self):
        """Check if this is the user's first launch and display Welcome modal."""
        marker_file = Path.home() / ".sortsense" / ".first_run_completed"
        if not marker_file.exists():
            self._show_welcome_dialog(marker_file)

    def _show_welcome_dialog(self, marker_file: Path):
        """First-run introduction, shown over the window."""
        overlay = ctk.CTkFrame(self, corner_radius=0, fg_color=ui.COLOR_OVERLAY)
        overlay.place(x=0, y=0, relwidth=1, relheight=1)
        overlay.lift()
        card = ctk.CTkFrame(overlay, fg_color=ui.COLOR_CARD, corner_radius=18)
        card.place(relx=0.5, rely=0.5, anchor="center")

        ui.tile(card, "folder", size=56).pack(pady=(28, 12))
        ui.label(card, "Welcome to SortSense", 24, True).pack()
        ui.label(card, "A private file organizer that works offline.", 13, color=ui.COLOR_TEXT_SOFT).pack(pady=(4, 12))
        for icon_name, title, text in (
            ("folder", "Organize your way", "Route files with folders and reusable rules. Preview moves before applying them."),
            ("shield", "Keep everything on this device",
             "Files, text, and metadata stay local. No accounts, telemetry, or API keys."),
            ("sparkle", "Ready without AI", "Read, rename, and match files offline. Local AI is optional in Settings."),
        ):
            item = ui.row(card)
            item.pack(fill="x", padx=30, pady=6)
            ui.tile(item, icon_name, size=30).pack(side="left", padx=(0, 12))
            text_box = ui.row(item)
            text_box.pack(side="left")
            ui.label(text_box, title, 13, True).pack(anchor="w")
            ui.label(text_box, text, 12, color=ui.COLOR_TEXT_SOFT, wraplength=350).pack(anchor="w")

        ui.label(card, "●  Ready to use. Nothing else to install.", 11, True, ui.COLOR_GREEN).pack(pady=(10, 8))

        def on_get_started():
            try:
                marker_file.parent.mkdir(parents=True, exist_ok=True)
                marker_file.write_text("SortSense first run completed", encoding="utf-8")
            except OSError:
                pass  # the introduction will simply be shown again
            overlay.destroy()

        ui.button(card, "Get started", on_get_started, "primary", "arrow", height=34).pack(fill="x", padx=30, pady=(0, 28))

    # -------------------------------------------------------------------
    # Sidebar, top bar and navigation
    # -------------------------------------------------------------------

    def _create_sidebar(self):
        bar = ctk.CTkFrame(self, width=228, corner_radius=0, fg_color=ui.COLOR_SIDEBAR_BG)
        bar.grid(row=0, column=0, rowspan=2, sticky="nsew")
        bar.grid_propagate(False)
        bar.grid_columnconfigure(0, weight=1)
        bar.grid_rowconfigure(2, weight=1)

        brand = ui.row(bar)
        brand.grid(row=0, column=0, padx=20, pady=(20, 10), sticky="ew")
        ui.logo(brand).pack(side="left", padx=(0, 10))
        names = ui.row(brand)
        names.pack(side="left")
        ui.label(names, "SortSense", 17, True).pack(anchor="w")
        ui.label(names, "●  Offline · Private", 11, color=ui.COLOR_GREEN).pack(anchor="w")

        nav = ui.row(bar)
        nav.grid(row=1, column=0, padx=(14, 16), sticky="ew")
        self._nav: dict[str, tuple] = {}
        for section, items in (
            ("WORKSPACE", (("Dashboard", "grid", self.show_dashboard), ("Review Queue", "clipboard", self.show_review))),
            ("ORGANIZE", (("Intent & Rules", "sliders", self.show_intent), ("Preview Plan", "table", self.show_preview),
                          ("History & Undo", "history", self.show_history), ("Activity Log", "activity", self.show_watched))),
            ("PREFERENCES", (("Settings", "gear", self.show_settings),)),
        ):
            ui.label(nav, section, 10, True, ui.COLOR_TEXT_FAINT).pack(anchor="w", padx=10, pady=(12, 4))
            for name, icon_name, command in items:
                holder = ui.row(nav)
                holder.pack(fill="x", pady=1)
                widget = ctk.CTkButton(holder, text=f"  {name}", image=ui.icon(icon_name), anchor="w", height=35,
                                       corner_radius=7, border_spacing=6, fg_color="transparent",
                                       hover_color=ui.COLOR_NAV_HOVER, text_color=ui.COLOR_TEXT, font=ui.font(13),
                                       command=command)
                widget.pack(fill="x", padx=(3, 0))
                marker = ctk.CTkFrame(holder, width=3, height=22, corner_radius=0, fg_color=ui.COLOR_PRIMARY)
                self._nav[name] = (widget, marker, icon_name)

        self._review_badge = ctk.CTkFrame(self._nav["Review Queue"][0], fg_color=ui.COLOR_BADGE, corner_radius=6)
        ui.label(self._review_badge, "", 11, True, ui.COLOR_TEXT_SOFT, height=16, width=10, anchor="center",
                 textvariable=self._pending_var).pack(padx=6, pady=2)

        bottom = ui.row(bar)
        bottom.grid(row=3, column=0, padx=16, pady=16, sticky="ew")
        watched = ui.card(bottom)
        watched.pack(fill="x", pady=(0, 14))
        ui.label(watched, "WATCHED FOLDER", 10, True, ui.COLOR_TEXT_FAINT).pack(anchor="w", padx=12, pady=(10, 2))
        ctk.CTkLabel(watched, textvariable=self._watched_name_var, image=ui.icon("folder", ui.COLOR_PRIMARY_TEXT),
                     compound="left", padx=6, height=24, anchor="w", font=ui.font(13, True),
                     text_color=ui.COLOR_TEXT).pack(anchor="w", padx=6)
        ui.label(watched, "●  Watching", 11, color=ui.COLOR_GREEN).pack(anchor="w", padx=12, pady=(2, 10))

        appearance = ui.row(bottom)
        appearance.pack(fill="x")
        ui.label(appearance, "Appearance", 12, color=ui.COLOR_TEXT_SOFT).pack(side="left", padx=(4, 0))
        self.appearance_mode_optionemenu = ctk.CTkOptionMenu(
            appearance, values=["Light", "Dark", "System"], command=self.change_appearance_mode_event,
            width=92, height=26, corner_radius=7, font=ui.font(12, True), dropdown_font=ui.font(12),
            fg_color=ui.COLOR_BADGE, button_color=ui.COLOR_BADGE, button_hover_color=ui.COLOR_MUTED_HOVER,
            text_color=ui.COLOR_TEXT, dropdown_fg_color=ui.COLOR_CARD, dropdown_hover_color=ui.COLOR_MUTED,
            dropdown_text_color=ui.COLOR_TEXT)
        self.appearance_mode_optionemenu.pack(side="right")

    def _create_top_bar(self):
        bar = ctk.CTkFrame(self, corner_radius=0, fg_color=ui.COLOR_CARD)
        bar.grid(row=0, column=1, sticky="ew")
        crumbs = ui.row(bar)
        crumbs.pack(fill="x", padx=_PAD, pady=11)
        ctk.CTkLabel(crumbs, text="", image=ui.icon("folder"), width=16, height=16).pack(side="left", padx=(0, 8))
        ui.label(crumbs, "SortSense   ›", 12, color=ui.COLOR_TEXT_SOFT).pack(side="left", padx=(0, 8))
        self._crumb = ui.label(crumbs, "", 12, True)
        self._crumb.pack(side="left")
        ui.pill(crumbs, "On device", "green", dot=True).pack(side="right")
        ui.line(bar).pack(fill="x")

    def _show(self, name: str):
        for other, frame in self.frames.items():
            if other != name:
                frame.grid_forget()
        for other, (widget, marker, icon_name) in self._nav.items():
            on = other == name
            widget.configure(fg_color=ui.COLOR_NAV_ACTIVE if on else "transparent",
                             hover_color=ui.COLOR_NAV_ACTIVE if on else ui.COLOR_NAV_HOVER,
                             text_color=ui.COLOR_PRIMARY_TEXT if on else ui.COLOR_TEXT, font=ui.font(13, on),
                             image=ui.icon(icon_name, ui.COLOR_PRIMARY_TEXT if on else ui.COLOR_TEXT_SOFT))
            if on:
                marker.place(x=0, rely=0.5, anchor="w")
            else:
                marker.place_forget()
        # The badge sits on a button, so its rounded corners must take the button's colour
        self._review_badge.configure(bg_color=ui.COLOR_NAV_ACTIVE if name == "Review Queue" else ui.COLOR_SIDEBAR_BG)
        self._current_page = name
        self._crumb.configure(text=name)
        self.frames[name].grid(row=1, column=1, sticky="nsew")

    def show_dashboard(self):
        self._refresh_dashboard_activity()
        self._show("Dashboard")

    def show_review(self):
        self._show("Review Queue")

    def show_intent(self):
        self._refresh_rules_list()
        self._show("Intent & Rules")

    def show_preview(self):
        self._refresh_preview_list()
        self._show("Preview Plan")

    def show_history(self):
        self._refresh_history_list()
        self._show("History & Undo")

    def show_watched(self):
        self._refresh_event_log()
        self._show("Activity Log")

    def show_settings(self):
        self._show("Settings")

    def change_appearance_mode_event(self, new_appearance_mode: str):
        ctk.set_appearance_mode(new_appearance_mode)

    def _redraw(self, page: str, draw):
        """Redraw a list once for a burst of events, and only while its page is open."""
        if page != self._current_page or page in self._redraws:
            return  # opening the page draws it anyway

        def run_once():
            self._redraws.discard(page)
            if page == self._current_page:
                draw()

        self._redraws.add(page)
        self.after(60, run_once)

    # -------------------------------------------------------------------
    # Screens
    # -------------------------------------------------------------------

    def _page(self, title: str, subtitle: str) -> ctk.CTkFrame:
        """Empty screen with its heading. Content starts at row 1."""
        frame = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        heading = ui.row(frame)
        heading.grid(row=0, column=0, padx=_PAD, pady=(22, 14), sticky="ew")
        ui.label(heading, title, 31, True).pack(anchor="w")
        ui.label(heading, subtitle, 13, color=ui.COLOR_TEXT_SOFT).pack(anchor="w", pady=(4, 0))
        return frame

    @staticmethod
    def _list(frame, at: int) -> ui.ScrollArea:
        area = ui.ScrollArea(frame)
        area.grid(row=at, column=0, padx=_PAD, pady=(0, 6), sticky="nsew")
        frame.grid_rowconfigure(at, weight=1)
        return area

    @staticmethod
    def _footer(frame, at: int, icon_name: str, **text) -> None:
        ctk.CTkLabel(frame, image=ui.icon(icon_name), compound="left", padx=6, height=20, font=ui.font(12),
                     text_color=ui.COLOR_TEXT_SOFT, **text).grid(row=at, column=0, padx=_PAD - 6, pady=(4, 16), sticky="w")

    @staticmethod
    def _empty(area, title: str, text: str) -> None:
        card = ui.card(area)
        card.grid(row=0, column=0, sticky="ew")
        ui.label(card, title, 13, True).pack(anchor="w", padx=16, pady=(14, 0))
        ui.label(card, text, 12, color=ui.COLOR_TEXT_SOFT, wraplength=ui.WRAP).pack(anchor="w", padx=16, pady=(2, 14))

    def _create_dashboard_frame(self) -> ctk.CTkFrame:
        frame = self._page("Overview", "Your local file organizer at a glance.")
        cards = ui.row(frame)
        cards.grid(row=1, column=0, padx=_PAD, sticky="ew")
        cards.grid_columnconfigure((0, 1, 2), weight=1, uniform="stats")

        def stat(column: int, icon_name: str, tone: str, title: str, note: str, **value):
            card = ui.card(cards)
            card.grid(row=0, column=column, padx=((0, 6), (6, 6), (6, 0))[column], sticky="nsew")
            top = ui.row(card)
            top.pack(fill="x", padx=16, pady=(14, 6))
            ui.tile(top, icon_name, tone, 30).pack(side="left", padx=(0, 10))
            title_label = ui.label(top, title, 13, color=ui.COLOR_TEXT_SOFT)
            title_label.pack(side="left")
            value_label = ui.label(card, size=27, bold=True, **value)
            value_label.pack(anchor="w", padx=16)
            note_label = ui.label(card, note, 11, color=ui.COLOR_TEXT_SOFT)
            note_label.pack(anchor="w", padx=16, pady=(4, 14))
            return title_label, value_label, note_label

        title, value, note = _ENGINE_CARD["deterministic"]
        self._engine_card = stat(0, "shield", "green", title, note, text=value)
        stat(1, "check", "blue", "Files processed", "Automatically organized", textvariable=self._processed_var)
        stat(2, "clock", "amber", "Pending review", "Needs a manual check", textvariable=self._pending_var)

        bar = ui.row(frame)
        bar.grid(row=2, column=0, padx=_PAD, pady=(18, 10), sticky="ew")
        ui.label(bar, "Recent activity", 17, True).pack(side="left")
        ui.button(bar, "View activity log", self.show_watched, icon_name="arrow").pack(side="right")

        self._activity_scroll = self._list(frame, 3)
        self._watching_var = ctk.StringVar()
        show = lambda *_: self._watching_var.set(f"Watching {self._watched_name_var.get()}")
        self._watched_name_var.trace_add("write", show)
        show()
        self._footer(frame, 4, "folder", textvariable=self._watching_var)
        return frame

    def _create_review_frame(self) -> ctk.CTkFrame:
        frame = self._page("Review queue", "Choose a folder and check the suggested name for each file.")
        bar = ui.row(frame)
        bar.grid(row=1, column=0, padx=_PAD, pady=(0, 10), sticky="ew")
        self._review_count = ui.label(bar, "", 13, True, ui.COLOR_TEXT_SOFT)
        self._review_count.pack(side="left")
        self._review_execute = ui.button(bar, "Execute approved", self._execute_approved_proposals, "muted")
        self._review_execute.pack(side="right")
        ui.button(bar, "Approve all ready", self._approve_all_proposals).pack(side="right", padx=8)
        # Answers the last click. Takes no space until there is something to say.
        self._review_status = ui.label(frame, "", 12, True, wraplength=ui.WRAP)
        self._review_status.grid(row=2, column=0, padx=_PAD, pady=(0, 10), sticky="w")
        self._review_status.grid_remove()
        self._review_scroll = self._list(frame, 3)
        self._footer(frame, 4, "shield", text="Nothing moves until you choose Execute approved.")
        return frame

    def _create_intent_frame(self) -> ctk.CTkFrame:
        frame = self._page("Intent & rules", "Describe how to organize your files or create a reusable rule.")
        card = ui.card(frame)
        card.grid(row=1, column=0, padx=_PAD, sticky="ew")
        ui.label(card, "Organization mode", 16, True).pack(anchor="w", padx=18, pady=(14, 0))
        self._mode_guidance_label = ui.label(card, _MODES["Hybrid"], 12, color=ui.COLOR_TEXT_SOFT)
        self._mode_guidance_label.pack(anchor="w", padx=18, pady=(2, 8))
        ui.Segmented(card, list(_MODES), self._intent_mode_var, self._on_mode_changed).pack(anchor="w", padx=18)

        ui.label(card, "Natural-language instruction", 12, True).pack(anchor="w", padx=18, pady=(12, 4))
        box, self.instruction_entry = ui.field(card, textvariable=self._instruction_var)
        box.pack(fill="x", padx=18)
        ui.label(card, "Destination folder", 12, True).pack(anchor="w", padx=18, pady=(10, 4))
        self.manual_dest_entry = self._folder_field(card, self.browse_manual_destination,
                                                    textvariable=self._manual_dest_var)

        actions = ui.row(card)
        actions.pack(fill="x", padx=18, pady=(12, 16))
        ui.button(actions, "Generate preview plan", self._generate_plan_from_ui, "primary", "arrow").pack(side="right")
        ui.button(actions, "Save as reusable rule", self._save_rule_from_ui).pack(side="right", padx=8)
        self._engine_status_label = ui.label(actions, "●  Offline engine ready", 12, True, ui.COLOR_GREEN, wraplength=270)
        self._engine_status_label.pack(side="left")

        bar = ui.row(frame)
        bar.grid(row=2, column=0, padx=_PAD, pady=(16, 8), sticky="ew")
        ui.label(bar, "Saved rules", 17, True).pack(side="left")
        ui.label(bar, "", 12, True, ui.COLOR_PRIMARY_TEXT, textvariable=self._rule_status_var,
                 wraplength=460).pack(side="right")
        self._rules_scroll = self._list(frame, 3)
        return frame

    @staticmethod
    def _folder_field(parent, browse, below: int = 0, **kw) -> ctk.CTkEntry:
        holder = ui.row(parent)
        holder.pack(fill="x", padx=18, pady=(0, below))
        ui.button(holder, "Browse…", browse, height=34).pack(side="right", padx=(8, 0))
        box, entry = ui.field(holder, "folder", **kw)
        box.pack(side="left", fill="x", expand=True)
        return entry

    def _create_preview_frame(self) -> ctk.CTkFrame:
        frame = self._page("Organization preview", "Review proposed moves before applying your plan.")
        bar = ui.row(frame)
        bar.grid(row=1, column=0, padx=_PAD, pady=(0, 10), sticky="ew")
        self._plan_summary_label = ui.label(bar, "", 13, True, ui.COLOR_TEXT_SOFT)
        self._plan_summary_label.pack(side="left")
        self._plan_execute = ui.button(bar, "Execute approved batch", self._execute_plan_batch, "muted")
        self._plan_execute.pack(side="right")
        ui.button(bar, "Approve all", self._approve_all_plan_items, "soft", "check").pack(side="right", padx=8)
        ui.button(bar, "Cancel plan", self._clear_plan).pack(side="right")
        self._preview_scroll = self._list(frame, 2)
        self._footer(frame, 3, "shield", text="No files in this plan are moved without approval.")
        return frame

    def _create_history_frame(self) -> ctk.CTkFrame:
        frame = self._page("History & undo", "See which files were moved and undo a move if needed.")
        bar = ui.row(frame)
        bar.grid(row=1, column=0, padx=_PAD, pady=(0, 10), sticky="ew")
        self._history_heading = ui.label(bar, "", 15, True)
        self._history_heading.pack(side="left")
        ui.button(bar, "Refresh history", self._refresh_history_list, icon_name="refresh").pack(side="right")
        self._history_status = ui.label(bar, "", 12, True, wraplength=340)
        self._history_status.pack(side="right", padx=12)
        self._history_scroll = self._list(frame, 2)
        return frame

    def _create_watched_frame(self) -> ctk.CTkFrame:
        frame = self._page("Activity log", "Monitor new files and sorting activity as it happens.")
        card = ui.card(frame)
        card.grid(row=1, column=0, padx=_PAD, pady=(0, 12), sticky="ew")
        ui.tile(card, "folder").pack(side="left", padx=(16, 12), pady=14)
        ui.pill(card, "Live watcher", "green").pack(side="right", padx=16)
        names = ui.row(card)
        names.pack(side="left", pady=10)
        ui.label(names, size=13, bold=True, textvariable=self._watched_name_var).pack(anchor="w")
        self._watched_path_label = ui.label(names, self._watch_text(), 11, color=ui.COLOR_TEXT_SOFT, wraplength=460)
        self._watched_path_label.pack(anchor="w")
        self._event_scroll = self._list(frame, 2)
        return frame

    def _create_settings_frame(self) -> ctk.CTkFrame:
        frame = self._page("Settings", "Manage your watched folders and sorting preferences.")
        area = self._list(frame, 1)

        def section(at: int, title: str) -> ctk.CTkFrame:
            card = ui.card(area)
            card.grid(row=at, column=0, pady=(0, 12), sticky="ew")
            top = ui.row(card)
            top.pack(fill="x", padx=18, pady=(12, 4))
            ui.label(top, title, 16, True).pack(side="left")
            card.top = top
            return card

        folders = section(0, "Folders")
        ui.label(folders, "Watched folders (separate with semicolons)", 12, True).pack(anchor="w", padx=18, pady=(0, 4))
        self.dir_entry = self._folder_field(folders, self.browse_watch_directory)
        self.dir_entry.insert(0, self._watch_text())
        ui.label(folders, "Fallback sorted folder", 12, True).pack(anchor="w", padx=18, pady=(8, 4))
        self.sorted_entry = self._folder_field(folders, self.browse_sorted_directory, below=16)
        self.sorted_entry.insert(0, str(settings.sorted_base_dir))

        sorting = section(1, "Sorting & recognition")

        def switch(title: str, text: str, on: bool, last: bool = False) -> ui.Switch:
            holder = ui.row(sorting)
            holder.pack(fill="x", padx=18, pady=(4, 12 if last else 6))
            widget = ui.Switch(holder, on)
            widget.pack(side="right")
            ui.label(holder, title, 13, True).pack(anchor="w")
            ui.label(holder, text, 12, color=ui.COLOR_TEXT_SOFT).pack(anchor="w")
            if not last:
                ui.line(sorting).pack(fill="x", padx=18)
            return widget

        self.auto_switch = switch("Move recognized files automatically", "When off, all files wait for review.",
                                  settings.auto_organize)
        self.ocr_switch = switch("Read scanned documents", "Extract text from scanned PDFs and photos.", settings.ocr)
        self.ai_switch = switch("Use optional local AI", "Use Gemma via Ollama when the offline engine is unsure.",
                                settings.enable_ai, last=True)

        ai = section(2, "Local AI configuration")
        ui.pill(ai.top, "Optional").pack(side="right")
        pair = ui.row(ai)
        pair.pack(fill="x", padx=18, pady=(0, 16))
        pair.grid_columnconfigure((0, 1), weight=1, uniform="ai")

        def ai_field(column: int, title: str, value: str) -> ctk.CTkEntry:
            pad = (0, 5) if column == 0 else (5, 0)
            ui.label(pair, title, 12, True).grid(row=0, column=column, padx=pad, pady=(0, 4), sticky="w")
            box, entry = ui.field(pair)
            box.grid(row=1, column=column, padx=pad, sticky="ew")
            entry.insert(0, value)
            return entry

        self.model_entry = ai_field(0, "Gemma model", settings.gemma_model)
        self.host_entry = ai_field(1, "Ollama host", settings.ollama_host)

        bottom = ui.row(frame)
        bottom.grid(row=2, column=0, padx=_PAD, pady=(2, 14), sticky="ew")
        ui.button(bottom, "Save settings", self.save_settings, "primary").pack(side="right")
        self._settings_status = ui.label(bottom, "Settings are saved for the next launch.", 12,
                                         color=ui.COLOR_TEXT_SOFT, wraplength=ui.WRAP)
        self._settings_status.pack(side="left")
        return frame

    # -------------------------------------------------------------------
    # Intent, rules and the preview plan
    # -------------------------------------------------------------------

    def _on_mode_changed(self, value: str):
        self._mode_guidance_label.configure(text=_MODES[value])

    def _get_current_mode(self) -> OrganizationMode:
        val = self._intent_mode_var.get().lower()
        if "ai" in val:
            return OrganizationMode.AI_DIRECTED
        if "manual" in val:
            return OrganizationMode.MANUAL_DESTINATION
        return OrganizationMode.HYBRID

    def browse_manual_destination(self):
        directory = filedialog.askdirectory(title="Select Destination Folder")
        if directory:
            self._manual_dest_var.set(directory)

    def _save_rule_from_ui(self):
        instr = self._instruction_var.get().strip()
        if not instr:
            self._rule_status_var.set("Please enter an instruction.")
            return

        # The destination box starts out as the general sorted folder; only a folder the user
        # picked there should become part of the rule.
        chosen = self._manual_dest_var.get().strip()
        default = chosen if chosen and Path(chosen) != Path(settings.sorted_base_dir) else None
        rule, clarification = self.engine.add_instruction(instr, default_destination=default)
        if clarification or not rule:
            self._rule_status_var.set(clarification or "Instruction was ambiguous.")
            return

        self._rule_status_var.set(f"Saved rule: '{rule.rule_name}'")
        self._refresh_rules_list()

    def _generate_plan_from_ui(self):
        """Scan watched directories or prompt user for files, then build preview plan."""
        watch_dirs = list(settings.watched_dirs)
        files_to_plan: list[Path] = []
        for wd in watch_dirs:
            if wd.exists():
                for f in wd.iterdir():
                    if f.is_file() and f.suffix.lower() in _SUPPORTED_EXTS:
                        files_to_plan.append(f)

        if not files_to_plan:
            # Let user select files
            chosen = filedialog.askopenfilenames(
                title="Select Files to Organize",
                filetypes=[("Documents", " ".join(f"*{e}" for e in sorted(_SUPPORTED_EXTS))), ("All Files", "*.*")],
            )
            if chosen:
                files_to_plan = [Path(p) for p in chosen]

        if not files_to_plan:
            self._rule_status_var.set("No files found to organize.")
            return

        mode = self._get_current_mode()
        instr = self._instruction_var.get().strip()
        manual_dest = self._manual_dest_var.get().strip() or None
        if manual_dest and mode != OrganizationMode.MANUAL_DESTINATION and Path(manual_dest) == Path(settings.sorted_base_dir):
            manual_dest = None  # untouched default: let rules and existing folders decide

        self._rule_status_var.set(f"Analyzing {len(files_to_plan)} file(s)...")

        def plan_worker():
            try:
                plan = self.planner.create_plan(
                    file_paths=files_to_plan,
                    mode=mode,
                    instruction=instr,
                    manual_destination=manual_dest,
                )
                self.after(0, self._on_plan_created, plan)
            except Exception as exc:
                self.after(0, self._rule_status_var.set, f"Plan creation failed: {exc}")

        threading.Thread(target=plan_worker, daemon=True).start()

    def _on_plan_created(self, plan: OrganizationPlan):
        self._current_plan = plan
        self._rule_status_var.set(plan.clarification or f"Plan created: {plan.total_count} file(s).")
        self.show_preview()

    def _refresh_rules_list(self):
        self._rules_scroll.clear()
        rules = self.rule_manager.get_all_rules()
        if not rules:
            self._empty(self._rules_scroll, "No saved rules yet", "Write an instruction above and save it as a reusable rule.")
            return
        for i, r in enumerate(rules):
            card = ui.card(self._rules_scroll)
            card.grid(row=i, column=0, pady=(0, 8), sticky="ew")
            card.grid_columnconfigure(1, weight=1)
            ui.tile(card, "sliders").grid(row=0, column=0, padx=(16, 12), pady=12)

            details = []
            if r.conditions.document_types:
                details.append("Type: " + ", ".join(map(_words, r.conditions.document_types)))
            if r.conditions.subjects:
                details.append("Subject: " + ", ".join(r.conditions.subjects))
            if r.conditions.academic_year:
                details.append(f"Year: {r.conditions.academic_year}")
            if r.destination.root:
                details.append(f"Destination: {r.destination.root}")
            if r.destination.group_by:
                details.append("Group by " + " and ".join(g.lstrip("=").replace("_", " ") for g in r.destination.group_by))
            text = ui.row(card)
            text.grid(row=0, column=1, pady=10, sticky="w")
            ui.label(text, r.rule_name, 13, True, wraplength=ui.WRAP - 140).pack(anchor="w")
            ui.label(text, "  ·  ".join(details) or "General matching rule", 11, color=ui.COLOR_TEXT_SOFT,
                     wraplength=ui.WRAP - 140).pack(anchor="w")

            ui.Switch(card, r.enabled, lambda on, rule_id=r.id: self.rule_manager.set_rule_enabled(rule_id, on)).grid(
                row=0, column=2, padx=8)
            ui.button(card, "Delete", lambda rule_id=r.id: self._delete_rule(rule_id), "danger").grid(
                row=0, column=3, padx=(4, 16))

    def _delete_rule(self, rule_id: str):
        self.rule_manager.delete_rule(rule_id)
        self._refresh_rules_list()

    def _refresh_preview_list(self):
        self._preview_scroll.clear()
        plan = self._current_plan
        ui.style_button(self._plan_execute, "primary" if plan and plan.approved_count else "muted")
        if not plan or not plan.items:
            self._plan_summary_label.configure(text="No active plan", text_color=ui.COLOR_TEXT_SOFT)
            self._empty(self._preview_scroll, "Nothing to preview", "Generate a preview plan from Intent & Rules.")
            return
        proposed = sum(it.status == PlanItemStatus.PROPOSED for it in plan.items)
        self._plan_summary_label.configure(
            text=f"{proposed} proposed · {plan.approved_count} approved · {plan.rejected_count} rejected",
            text_color=ui.COLOR_TEXT_SOFT)

        tones = {PlanItemStatus.PROPOSED: "amber", PlanItemStatus.APPROVED: "green", PlanItemStatus.EXECUTED: "green",
                 PlanItemStatus.REJECTED: "red", PlanItemStatus.FAILED: "red"}
        for i, item in enumerate(plan.items):
            facts = [_words(item.detected_document_type), item.detected_subject, item.detected_academic_year,
                     f"{item.confidence:.0%} confidence"]
            card = self._file_card(self._preview_scroll, i, item.original_filename, " · ".join(f for f in facts if f),
                                   _words(item.status.value), tones.get(item.status, "neutral"))

            target = ctk.CTkFrame(card, fg_color=ui.COLOR_FIELD, corner_radius=7)
            target.pack(fill="x", padx=16, pady=(2, 8))
            ctk.CTkLabel(target, text="", image=ui.icon("folder", ui.COLOR_PRIMARY_TEXT), width=16).pack(
                side="left", padx=(12, 10))
            names = ui.row(target)
            names.pack(side="left", pady=6)
            ui.label(names, str(item.proposed_destination), 11, color=ui.COLOR_TEXT_SOFT, wraplength=ui.WRAP).pack(anchor="w")
            ui.label(names, item.proposed_filename, 12, True, wraplength=ui.WRAP).pack(anchor="w")

            actions = ui.row(card)
            actions.pack(fill="x", padx=16, pady=(0, 12))
            ui.button(actions, "Approve", lambda it=item: self._approve_plan_item(it), "soft", "check").pack(side="right")
            ui.button(actions, "Reject", lambda it=item: self._reject_plan_item(it), "danger").pack(side="right", padx=8)
            ui.button(actions, "Edit target", lambda it=item: self._edit_item_destination(it)).pack(side="right")
            warnings = list(item.warnings)
            if item.confidence < settings.confidence_threshold:
                warnings.append("Not sure about this file. Check the name and folder.")
            if warnings:
                ui.label(actions, "; ".join(warnings), 11, True, ui.COLOR_AMBER, wraplength=300).pack(side="left")

    @staticmethod
    def _file_card(area, at: int, name: str, facts: str, status: str, tone: str) -> ctk.CTkFrame:
        """Card for one file waiting for a decision: icon, name, what was recognized, status."""
        card = ui.card(area)
        card.grid(row=at, column=0, pady=(0, 12), sticky="ew")
        top = ui.row(card)
        top.pack(fill="x", padx=16, pady=(12, 4))
        ui.tile(top, "file").pack(side="left", padx=(0, 10))
        ui.pill(top, status, tone).pack(side="right")
        names = ui.row(top)
        names.pack(side="left")
        ui.label(names, name, 13, True, wraplength=ui.WRAP - 120).pack(anchor="w")
        ui.label(names, facts, 11, color=ui.COLOR_TEXT_SOFT, wraplength=ui.WRAP - 120).pack(anchor="w")
        return card

    def _approve_plan_item(self, item: OrganizationPlanItem):
        item.status = PlanItemStatus.APPROVED
        self._refresh_preview_list()

    def _reject_plan_item(self, item: OrganizationPlanItem):
        item.status = PlanItemStatus.REJECTED
        self._refresh_preview_list()

    def _edit_item_destination(self, item: OrganizationPlanItem):
        new_dir = filedialog.askdirectory(title=f"New destination for {item.original_filename}")
        if new_dir:
            item.proposed_destination = Path(new_dir)
            self._refresh_preview_list()

    def _approve_all_plan_items(self):
        if self._current_plan:
            for it in self._current_plan.items:
                it.status = PlanItemStatus.APPROVED
            self._refresh_preview_list()

    def _clear_plan(self):
        self._current_plan = None
        self._refresh_preview_list()

    def _execute_plan_batch(self):
        if not self._current_plan:
            return

        plan = self._current_plan
        if not plan.approved_count:
            self._plan_summary_label.configure(text="Approve at least one file first.", text_color=ui.COLOR_RED)
            return

        def worker():
            s_cnt, f_cnt, errs = self.executor.execute_plan(plan, only_approved=True)
            self.after(0, self._on_batch_executed, s_cnt, f_cnt, errs)

        threading.Thread(target=worker, daemon=True).start()

    def _on_batch_executed(self, success_cnt: int, fail_cnt: int, errors: list[str]):
        self._processed_count += success_cnt
        self._update_counters()
        self._log_raw(f"[Preview] Moved {success_cnt} file(s)" + (f", {fail_cnt} failed" if fail_cnt else ""))
        for err in errors:
            self._log_raw(f"[Preview] {err}")
        self.show_history()
        self._history_status.configure(
            text=f"{fail_cnt} file(s) could not be moved. See Activity Log." if fail_cnt else "", text_color=ui.COLOR_RED)

    # -------------------------------------------------------------------
    # History
    # -------------------------------------------------------------------

    def _refresh_history_list(self):
        self._history_scroll.clear()
        self._history_status.configure(text="")
        records = self.history_manager.get_records()
        if not records:
            self._history_heading.configure(text="")
            self._empty(self._history_scroll, "No files moved yet", "Every file SortSense moves is listed here, and can be moved back.")
            return

        tones = {"success": ("check", "green"), "failed": ("alert", "red")}
        day_shown, card, at = None, None, 0
        for r in records:
            when = _local_time(r.timestamp)
            day = f"{when:%B} {when.day}, {when.year}" if when else "Unknown date"
            if day != day_shown:
                if day_shown is None:
                    self._history_heading.configure(text=day)  # the newest day sits next to the Refresh button
                else:
                    ui.label(self._history_scroll, day, 15, True).grid(row=at, column=0, pady=(14, 10), sticky="w")
                    at += 1
                card = ui.card(self._history_scroll)
                card.grid(row=at, column=0, sticky="ew")
                at += 1
            else:
                ui.line(card).pack(fill="x", padx=1)
            day_shown = day

            item = ui.row(card)
            item.pack(fill="x", padx=16, pady=9)
            icon_name, tone = tones.get(r.status, ("undo", "neutral"))
            ui.tile(item, icon_name, tone).pack(side="left", padx=(0, 12))
            if r.can_undo and r.status == "success":
                ui.button(item, "Undo move", lambda op_id=r.operation_id: self._undo_operation(op_id),
                          icon_name="undo").pack(side="right", padx=(10, 0))
            ui.pill(item, _words(r.status), tone).pack(side="right")
            facts = [f"{when:%H:%M:%S}" if when else "", _words(_engine_name(r.mode)),
                     f"Rule: {r.rule_name}" if r.rule_name else ""]
            text = ui.row(item)
            text.pack(side="left")
            ui.label(text, f"{Path(r.original_path).name} → {Path(r.destination_path).parent.name}", 13, True,
                     wraplength=350).pack(anchor="w")
            ui.label(text, "  ·  ".join(f for f in facts if f), 11, color=ui.COLOR_TEXT_SOFT, wraplength=350).pack(anchor="w")

    def _undo_operation(self, op_id: str):
        success, msg = self.engine.undo(op_id)
        self._log_raw(f"[Undo] {msg}")
        self._refresh_history_list()
        if not success:
            self._history_status.configure(text=msg, text_color=ui.COLOR_RED)

    # -------------------------------------------------------------------
    # Settings callbacks
    # -------------------------------------------------------------------

    def browse_watch_directory(self):
        """Open native folder picker to choose a watched directory."""
        directory = filedialog.askdirectory(title="Select Watched Directory")
        if directory:
            self._set_entry(self.dir_entry, directory)

    def browse_sorted_directory(self):
        directory = filedialog.askdirectory(title="Select Sorted Folder")
        if directory:
            self._set_entry(self.sorted_entry, directory)

    @staticmethod
    def _set_entry(entry, text: str):
        entry.delete(0, "end")
        entry.insert(0, text)

    @staticmethod
    def _watched_name() -> str:
        names = sorted(d.name for d in settings.watched_dirs)
        return (names[0] if names else "Downloads") + (f" +{len(names) - 1}" if len(names) > 1 else "")

    @staticmethod
    def _watch_text() -> str:
        return "; ".join(sorted(str(d) for d in settings.watched_dirs))

    def save_settings(self):
        """Validate, remember for the next launch, and apply to the running engine."""
        changes = {
            "enable_ai": bool(self.ai_switch.get()),
            "auto_organize": bool(self.auto_switch.get()),
            "ocr": bool(self.ocr_switch.get()),
            "gemma_model": self.model_entry.get(),
            "ollama_host": self.host_entry.get(),
            "sorted_base_dir": self.sorted_entry.get(),
        }
        folders = [d.strip() for d in self.dir_entry.get().split(";") if d.strip()]
        if not folders:
            changes["watch_dirs"] = None  # back to detecting the browsers' folders
        elif self.dir_entry.get().strip() != self._watch_text():
            changes["watch_dirs"] = folders  # untouched text keeps automatic detection
        # Only what differs, so an untouched value is not frozen into the settings file
        changes = {k: v for k, v in changes.items() if k == "watch_dirs" or v != self._as_shown(k)}
        old_sorted = str(settings.sorted_base_dir)
        try:
            settings.save(**changes)
        except (ValueError, OSError) as exc:
            errors = getattr(exc, "errors", None)
            reason = "; ".join(e["msg"] for e in errors()) if callable(errors) else str(exc)
            self._settings_status.configure(text=f"Not saved: {reason}", text_color=ui.COLOR_RED)
            return
        if self._manual_dest_var.get() == old_sorted:
            self._manual_dest_var.set(str(settings.sorted_base_dir))
        self._set_entry(self.dir_entry, self._watch_text())
        self._watched_name_var.set(self._watched_name())
        self._watched_path_label.configure(text=self._watch_text())

        overridden = sorted({v for k in changes if (v := settings.env_override(k))})
        note = f" At the next launch {', '.join(overridden)} will take precedence." if overridden else ""
        self._settings_status.configure(text=f"Settings saved.{note}", text_color=ui.COLOR_GREEN)
        self._log_raw(f"[Settings] Saved: {', '.join(changes) or 'nothing changed'}\n")
        # Off the Tk thread: waiting for the old watcher must never freeze the window
        threading.Thread(target=self._apply_settings_worker, daemon=True).start()

    @staticmethod
    def _as_shown(name: str):
        value = getattr(settings, name)
        return str(value) if isinstance(value, Path) else value

    def _apply_settings_worker(self):
        try:
            self.engine.apply_settings()
            message = f"[Settings] Watching: {self._watch_text()}\n"
        except Exception as exc:
            message = f"[Settings] Could not restart watching: {exc}\n"
        if not self._is_shutting_down:
            self.after(0, self._log_raw, message)

    # -------------------------------------------------------------------
    # Engine status
    # -------------------------------------------------------------------

    def check_model_status_thread(self):
        def update_ui(key: str, engine_text: str):
            if getattr(self, "_is_shutting_down", False):
                return
            for widget, text in zip(self._engine_card, _ENGINE_CARD.get(key, _ENGINE_CARD["deterministic"])):
                widget.configure(text=text)
            ok = key in ("deterministic", "gemma_active")
            self._engine_status_label.configure(text=f"●  {engine_text}", text_color=ui.COLOR_GREEN if ok else ui.COLOR_AMBER)

        def check_status():
            if getattr(self, "_is_shutting_down", False):
                return
            try:
                from app.analyzer import OllamaServiceManager
                key, text = OllamaServiceManager.engine_state()
            except Exception:
                key, text = "deterministic", "Offline Engine Ready"
            if key == "deterministic":
                text = text.replace("Offline Engine Ready", "Offline engine ready")
            elif key == "model_missing":
                text = f"AI model not installed. Run: ollama pull {settings.gemma_model}"
            if getattr(self, "_is_shutting_down", False):
                return
            try:
                self.after(0, update_ui, key, text)
                self.after(10000, self.check_model_status_thread)
            except Exception:
                pass

        threading.Thread(target=check_status, daemon=True).start()

    # -------------------------------------------------------------------
    # Watcher and engine events
    # -------------------------------------------------------------------

    def start_background_watcher(self):
        """Start the engine. Its callbacks arrive on worker threads and are handed to the Tk thread."""
        def on_tk(handler):
            def forward(*args):
                if not getattr(self, "_is_shutting_down", False):
                    self.after(0, handler, *args)
            return forward

        self.engine.on_event = on_tk(self._on_file_detected)
        self.engine.on_result = on_tk(self._on_proposal)
        self.engine.on_skipped = on_tk(self._on_file_skipped)
        try:
            self.engine.start()
        except Exception as exc:
            self.after(0, self._log_raw, f"ERROR: Failed to start watcher: {exc}\n")

    def _on_file_detected(self, event: FileEvent):
        self._add_event("Detected", "neutral", event.file_name, f"{_words(event.event_type)} in {event.path.parent.name}",
                        f"{event.timestamp:%H:%M:%S}")

    def _on_file_skipped(self, path: Path, reason: str):
        self._add_event("Skipped", "neutral", path.name, reason)

    def _update_counters(self):
        """Counters reflect real state: pending = awaiting approval or execution, processed = moved."""
        counts = self.proposals.counts()
        self._pending_count = counts[PENDING] + counts[APPROVED] + counts[FAILED]
        self._pending_var.set(str(self._pending_count))
        self._processed_var.set(str(self._processed_count))
        if self._pending_count:
            self._review_badge.place(relx=1, x=-8, rely=0.5, anchor="e")
        else:
            self._review_badge.place_forget()

    def _on_proposal(self, proposal):
        """Tk thread: show what the engine did with a file."""
        sure = f"{proposal.confidence:.0%}"
        if proposal.rule:
            sure += f" · Rule: {proposal.rule.rule_name}"
        if proposal.status == EXECUTED:
            self._processed_count += 1
            label, tone, detail, extra = "Organized", "green", _short(proposal.executed_path), sure
        elif proposal.status == FAILED:
            label, tone, detail, extra = "Failed", "red", str(proposal.error), ""
        else:
            label, tone, detail, extra = "Needs review", "amber", proposal.proposed_name, sure
        self._add_event(label, tone, proposal.original_name, f"{detail} · {extra}" if extra else detail)
        self._add_activity(label, tone, proposal.original_name, f"Suggested: {detail}" if tone == "amber" else detail)
        self._update_counters()
        self._refresh_review_queue()

    def _add_activity(self, label: str, tone: str, title: str, detail: str):
        """Recent activity on the dashboard: finished decisions only."""
        self._activity.insert(0, (f"{datetime.now():%H:%M:%S}", label, tone, title, detail))
        del self._activity[10:]
        self._redraw("Dashboard", self._refresh_dashboard_activity)

    def _refresh_dashboard_activity(self):
        self._activity_scroll.clear()
        if not self._activity:
            self._empty(self._activity_scroll, "No activity yet",
                        f"Files appear here when SortSense detects them in {self._watched_name()}.")
            return
        card = ui.card(self._activity_scroll)
        card.grid(row=0, column=0, sticky="ew")
        icons = {"green": "check", "amber": "clock", "red": "alert"}
        for i, (time, label, tone, title, detail) in enumerate(self._activity):
            if i:
                ui.line(card).pack(fill="x", padx=1)
            item = ui.row(card)
            item.pack(fill="x", padx=16, pady=8)
            ui.tile(item, icons[tone], tone).pack(side="left", padx=(0, 12))
            ui.label(item, time, 11, color=ui.COLOR_TEXT_SOFT).pack(side="right", padx=(12, 0))
            ui.pill(item, label, tone).pack(side="right")
            text = ui.row(item)
            text.pack(side="left")
            ui.label(text, title, 13, True, wraplength=ui.WRAP - 160).pack(anchor="w")
            ui.label(text, detail, 11, color=ui.COLOR_TEXT_SOFT, wraplength=ui.WRAP - 160).pack(anchor="w")

    def _add_event(self, label: str, tone: str, file: str, detail: str, time: str | None = None):
        """Activity Log: everything that happens. Tk thread only."""
        time = time or f"{datetime.now():%H:%M:%S}"
        print(f"[{time}] {label}: {' - '.join(t for t in (file, detail) if t)}")
        self._events.insert(0, (time, label, tone, file, detail))
        del self._events[_MAX_EVENTS:]
        self._redraw("Activity Log", self._refresh_event_log)

    def _refresh_event_log(self):
        self._event_scroll.clear()
        if not self._events:
            self._empty(self._event_scroll, "No activity yet",
                        f"New files in {self._watched_name()} are listed here as they arrive.")
            return
        table = ui.card(self._event_scroll)
        table.grid(row=0, column=0, sticky="ew")
        table.grid_columnconfigure(3, weight=1)
        ctk.CTkFrame(table, height=10, corner_radius=9, fg_color=ui.COLOR_FIELD).grid(
            row=0, column=0, columnspan=4, padx=1, pady=(1, 0), sticky="nsew")
        for column, name in enumerate(("TIME", "EVENT", "FILE / DETAILS")):
            ui.label(table, name, 10, True, ui.COLOR_TEXT_FAINT, bg_color=ui.COLOR_FIELD).grid(row=0, column=column, padx=(16, 0), pady=8, sticky="w")
        for i, (time, label, tone, file, detail) in enumerate(self._events):
            ui.line(table).grid(row=2 * i + 1, column=0, columnspan=4, padx=1, sticky="ew")
            at = {"row": 2 * i + 2, "padx": (16, 0), "pady": 4, "sticky": "w"}
            ui.label(table, time, 11, color=ui.COLOR_TEXT_SOFT).grid(column=0, **at)
            ui.pill(table, label, tone).grid(column=1, **at)
            if file:
                ui.label(table, file, 12, True, wraplength=170).grid(column=2, **at)
                ui.label(table, detail, 11, color=ui.COLOR_TEXT_SOFT, wraplength=360).grid(column=3, **at)
            else:
                ui.label(table, detail, 11, color=ui.COLOR_TEXT_SOFT, wraplength=500).grid(column=2, columnspan=2, **at)

    # -------------------------------------------------------------------
    # Review Queue = approval screen
    # -------------------------------------------------------------------

    def _open_proposals(self):
        return [p for p in self.proposals.items() if p.status in (PENDING, APPROVED, FAILED)]

    def _refresh_review_queue(self):
        self._review_scroll.clear()
        self._name_entries = {}
        items = self._open_proposals()
        self._review_count.configure(text=f"{len(items)} file{'' if len(items) == 1 else 's'} waiting for review")
        ui.style_button(self._review_execute, "primary" if any(p.status == APPROVED for p in items) else "muted")
        if not items:
            self._empty(self._review_scroll, "Nothing to review", "Files SortSense is unsure about wait here for you.")
            return
        tones = {PENDING: "amber", APPROVED: "green", FAILED: "red"}
        for i, p in enumerate(items):
            facts = " · ".join(f for f in (p.category, _looks_like(p.evidence)) if f)
            card = self._file_card(self._review_scroll, i, p.original_name, facts, _words(p.status), tones[p.status])
            ui.label(card, "Suggested filename", 12, True).pack(anchor="w", padx=16, pady=(0, 3))
            box, entry = ui.field(card)
            box.pack(fill="x", padx=16)
            entry.insert(0, p.proposed_name)
            entry.bind("<FocusOut>", lambda _e, pid=p.id: self._commit_name(pid), add="+")
            entry.bind("<Return>", lambda _e, pid=p.id: self._commit_name(pid))
            self._name_entries[p.id] = entry

            bottom = ui.row(card)
            bottom.pack(fill="x", padx=16, pady=(8, 12))
            ui.button(bottom, "Approve", lambda pid=p.id: self._approve_proposal(pid), "soft").pack(side="right")
            ui.button(bottom, "Reject", lambda pid=p.id: self._reject_proposal(pid), "danger").pack(side="right", padx=8)
            ui.button(bottom, "Choose folder…", lambda pid=p.id: self._choose_proposal_folder(pid),
                      icon_name="folder").pack(side="right")
            text = ui.row(bottom)
            text.pack(side="left")
            ui.label(text, str(p.destination_dir or "No destination selected"), 12, True, wraplength=310).pack(anchor="w")
            low = p.confidence < settings.confidence_threshold
            sure = f"{p.confidence:.0%} confidence"
            if low:
                sure += f" · Below the {settings.confidence_threshold:.0%} review threshold"
            ui.label(text, sure, 11, low, ui.COLOR_AMBER if low else ui.COLOR_TEXT_SOFT, wraplength=310).pack(anchor="w")
            # The two standard warnings are already said by the lines above
            other = [w for w in p.warnings if not w.startswith(("Confidence ", "Not confident enough"))]
            if other:
                ui.label(text, "; ".join(other), 11, color=ui.COLOR_AMBER, wraplength=310).pack(anchor="w")
            if p.error:
                ui.label(text, p.error, 11, color=ui.COLOR_RED, wraplength=310).pack(anchor="w")

    def _review_message(self, text: str, error: bool = False):
        """Tell the user, on the Review Queue itself, what their last click did."""
        self._review_status.configure(text=text, text_color=ui.COLOR_RED if error else ui.COLOR_GREEN)
        self._review_status.grid()
        self._log_raw(f"[Review] {text}")

    def _commit_name(self, pid: int) -> bool:
        """Store the name typed on the card. False if it is not usable."""
        entry = getattr(self, "_name_entries", {}).get(pid)
        if entry is not None:
            try:
                self.proposals.set_name(pid, entry.get())
            except (KeyError, ValueError) as exc:
                self._review_message(f"Name not accepted: {exc}", error=True)
                return False
        return True

    def _choose_proposal_folder(self, pid: int):
        p = self.proposals.get(pid)
        if p is None:
            return
        initial = str(p.destination_dir) if p.destination_dir and Path(p.destination_dir).exists() else str(Path.home())
        chosen = filedialog.askdirectory(title=f"Where should '{p.original_name}' go?", initialdir=initial)
        if not chosen:
            return  # cancelled: change nothing
        try:
            self.proposals.set_destination(pid, chosen)
        except (KeyError, ValueError) as exc:
            self._review_message(f"Folder not accepted: {exc}", error=True)
        self._refresh_review_queue()

    def _approve_proposal(self, pid: int):
        if not self._commit_name(pid):
            return  # keep the card as it is, so the name can be corrected
        try:
            p = self.proposals.approve(pid)
        except (KeyError, ValueError) as exc:
            self._review_message(f"Not approved: {exc}", error=True)
        else:
            self._review_message(f"Approved {p.original_name}. Click Execute approved to move it.")
        self._update_counters()
        self._refresh_review_queue()

    def _reject_proposal(self, pid: int):
        try:
            self.proposals.reject(pid)
        except (KeyError, ValueError) as exc:
            self._log_raw(f"[Review] {exc}\n")
        self.engine.save_queue()
        self._update_counters()
        self._refresh_review_queue()

    def _approve_all_proposals(self):
        """Approve every pending suggestion that has a destination (the user still moves them)."""
        pending = self.proposals.items(PENDING)
        named = [p for p in pending if self._commit_name(p.id)]
        ready = [p.id for p in named if p.destination_dir is not None]
        done, errors = self.proposals.approve_many(ready)
        for err in errors.values():
            self._log_raw(f"[Review] {err}\n")
        no_folder = sum(p.destination_dir is None for p in named)
        problems = [f"{n} {what}" for n, what in (
            (no_folder, "still need a folder"),
            (len(pending) - len(named), "have a name that cannot be used"),
            (len(errors), "could not be approved"),
        ) if n]
        self._review_message("; ".join([f"Approved {len(done)} file(s)", *problems]) + ".", error=bool(problems))
        self._update_counters()
        self._refresh_review_queue()

    def _execute_approved_proposals(self):
        if not self.proposals.items(APPROVED):
            self._review_message("Nothing is approved yet. Approve a file first.", error=True)
            return

        def worker():
            ok, bad, errs = self.proposals.execute_approved()
            self.engine.save_queue()
            self.after(0, self._on_proposals_executed, ok, bad, errs)
        threading.Thread(target=worker, daemon=True).start()

    def _on_proposals_executed(self, ok: int, bad: int, errors: list[str]):
        self._processed_count += ok
        self._update_counters()
        self._review_message(f"Moved {ok} file(s)" + (f", {bad} failed." if bad else "."), error=bool(bad))
        for err in errors:
            self._log_raw(f"[Review] {err}")
        self._add_activity("Failed" if bad else "Organized", "red" if bad else "green", "Approved files",
                           f"{ok} moved" + (f", {bad} failed" if bad else ""))
        self._refresh_review_queue()

    def _log_raw(self, msg: str):
        """Add a message to the Activity Log. '[Review] text' is shown as the event 'Review'."""
        text = msg.strip()
        match = re.match(r"\[(\w+)\]\s*(.*)", text, re.S)
        if match:
            self._add_event(match[1], "neutral", "", match[2])
        elif text.startswith("ERROR"):
            self._add_event("Error", "red", "", text.removeprefix("ERROR").lstrip(": "))
        else:
            self._add_event("Info", "neutral", "", text)

    def log_error(self, msg: str):
        """Alias preserved for backward compatibility."""
        self._log_raw(f"ERROR: {msg}\n")


def run() -> None:
    """Open the app, unless it is already open."""
    from app.instance import acquire
    from app.logs import setup_logging

    setup_logging()
    if not acquire():
        from tkinter import Tk, messagebox
        root = Tk()
        root.withdraw()
        messagebox.showinfo("SortSense", "SortSense is already running.")
        root.destroy()
        return
    SortSenseApp().mainloop()


if __name__ == "__main__":
    run()
