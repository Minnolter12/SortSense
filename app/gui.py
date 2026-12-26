"""
SortSense GUI: a thin window over SortSenseEngine (app/engine.py).

The engine watches folders and files documents on its own worker threads. Its
callbacks are marshalled to the Tk thread with self.after(); no file handling
happens in this module.
"""

import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from app.config import settings
from app.events import FileEvent
from app.engine import SortSenseEngine
from app.pipeline import SUPPORTED_EXTS as _SUPPORTED_EXTS
from app.proposals import APPROVED, EXECUTED, FAILED, PENDING, REJECTED

from app.intent import (
    OrganizationMode,
    OrganizationPlan,
    OrganizationPlanItem,
    PlanItemStatus,
)

# Configure appearance to modern dark mode
ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

# Design palette: Obsidian & Emerald. Every colour is a (light, dark) pair, so widgets
# follow the appearance mode by themselves. Do not use single hex values for widgets.
COLOR_BG = ("#f1f5f9", "#0c0e12")
COLOR_SIDEBAR_BG = ("#ffffff", "#0f1319")
COLOR_SIDEBAR_BORDER = ("#e2e8f0", "#1a212d")
COLOR_CARD_BG = ("#ffffff", "#131821")
COLOR_CARD_BORDER = ("#dbe2ea", "#1e2634")
COLOR_CARD_HOVER = ("#e8eef4", "#18202c")
COLOR_ACCENT = ("#047857", "#10b981")
COLOR_ACCENT_HOVER = ("#065f46", "#059669")
COLOR_ACCENT_LIGHT = ("#047857", "#34d399")
COLOR_ACCENT_MUTED_BG = ("#d1fae5", "#112a24")
COLOR_ACCENT_BORDER = ("#a7f3d0", "#174338")
COLOR_TEXT_PRIMARY = ("#0f172a", "#f8fafc")
COLOR_TEXT_SECONDARY = ("#475569", "#94a3b8")
COLOR_TEXT_MUTED = ("#64748b", "#64748b")
COLOR_TEXT_ON_ACCENT = ("#ffffff", "#ffffff")
COLOR_INPUT_BG = ("#f8fafc", "#0a0e14")
COLOR_BUTTON_SECONDARY = ("#e2e8f0", "#1a222f")
COLOR_BUTTON_SECONDARY_HOVER = ("#cbd5e1", "#243042")
COLOR_BUTTON_BORDER = ("#cbd5e1", "#263345")
COLOR_LOG_TEXT = ("#334155", "#cbd5e1")
COLOR_WARNING = ("#b45309", "#fbbf24")
COLOR_WARNING_BG = ("#fef3c7", "#2b1e10")
COLOR_WARNING_BORDER = ("#fcd34d", "#78350f")
COLOR_DANGER = ("#b91c1c", "#f87171")
COLOR_DANGER_BG = ("#fee2e2", "#331414")
COLOR_DANGER_HOVER = ("#fecaca", "#4d1a1a")
COLOR_INFO = ("#0369a1", "#38bdf8")
COLOR_MOVE = ("#0369a1", "#0284c7")
COLOR_MOVE_HOVER = ("#075985", "#0369a1")

# Longest text line, in pixels, that fits a card at the minimum window size
_WRAP = 580

_ENGINE_NAMES = {"deterministic": "offline engine", "gemma": "local AI"}


def _engine_name(source: str) -> str:
    """Plain words for the engine names used internally and in the history file."""
    return _ENGINE_NAMES.get(source, source.replace("_", " "))


class SortSenseApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("SortSense — Offline File Organizer")
        self.geometry("1060x720")
        self.minsize(960, 640)
        self.configure(fg_color=COLOR_BG)

        # set grid layout 1x2
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=0, minsize=240)
        self.grid_columnconfigure(1, weight=1)

        # ---------------------------------------------------------------
        # Internal state (source of truth for all dynamic dashboard values)
        # ---------------------------------------------------------------
        self._processed_count = 0
        self._pending_count = 0
        self._activity: list[tuple] = []  # newest first: (time, label, colour, title, detail)
        self._review_items: list[tuple] = []  # (filename, reason, src_path, suggested_dir, suggested_name)

        # ---------------------------------------------------------------
        # Intent-driven system components
        # ---------------------------------------------------------------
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

        # StringVars for the dashboard cards
        self.model_status_var = ctk.StringVar(value="Checking...")
        self._processed_var = ctk.StringVar(value="0")
        self._pending_var = ctk.StringVar(value="0")

        # ---------------------------------------------------------------
        # Sidebar
        # ---------------------------------------------------------------
        self.sidebar_frame = ctk.CTkFrame(
            self,
            width=240,
            corner_radius=0,
            fg_color=COLOR_SIDEBAR_BG,
            border_color=COLOR_SIDEBAR_BORDER,
            border_width=1,
        )
        self.sidebar_frame.grid(row=0, column=0, sticky="nsew")
        self.sidebar_frame.grid_propagate(False)
        self.sidebar_frame.grid_rowconfigure(2, weight=1)
        self.sidebar_frame.grid_columnconfigure(0, weight=1)

        # Brand Header
        brand_frame = ctk.CTkFrame(self.sidebar_frame, fg_color="transparent")
        brand_frame.grid(row=0, column=0, padx=18, pady=(20, 16), sticky="ew")

        icon_badge = ctk.CTkFrame(
            brand_frame,
            width=36,
            height=36,
            corner_radius=10,
            fg_color=COLOR_ACCENT_MUTED_BG,
            border_width=1,
            border_color=COLOR_ACCENT_BORDER,
        )
        icon_badge.pack(side="left", padx=(0, 12))
        icon_badge.pack_propagate(False)
        ctk.CTkLabel(
            icon_badge,
            text="📁",
            font=ctk.CTkFont(size=16),
        ).place(relx=0.5, rely=0.5, anchor="center")

        brand_text_frame = ctk.CTkFrame(brand_frame, fg_color="transparent")
        brand_text_frame.pack(side="left", fill="both", expand=True)

        self.logo_label = ctk.CTkLabel(
            brand_text_frame,
            text="SortSense",
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        )
        self.logo_label.pack(anchor="w")

        brand_sub = ctk.CTkLabel(
            brand_text_frame,
            text="● Offline · Private",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=COLOR_ACCENT_LIGHT,
            anchor="w",
        )
        brand_sub.pack(anchor="w")

        # Navigation
        self.nav_frame = ctk.CTkFrame(self.sidebar_frame, fg_color="transparent")
        self.nav_frame.grid(row=1, column=0, padx=14, pady=0, sticky="ew")

        self.dashboard_button = self._create_nav_button("⊞   Dashboard", self.show_dashboard)
        self.dashboard_button.pack(fill="x", pady=2)

        self.intent_button = self._create_nav_button("✨   Intent & Rules", self.show_intent)
        self.intent_button.pack(fill="x", pady=2)

        self.preview_button = self._create_nav_button("🔍   Preview Plan", self.show_preview)
        self.preview_button.pack(fill="x", pady=2)

        self.history_button = self._create_nav_button("📜   History & Undo", self.show_history)
        self.history_button.pack(fill="x", pady=2)

        self.watched_button = self._create_nav_button("📋   Activity Log", self.show_watched)
        self.watched_button.pack(fill="x", pady=2)

        review_container = ctk.CTkFrame(self.nav_frame, fg_color="transparent")
        review_container.pack(fill="x", pady=2)

        self.review_button = ctk.CTkButton(
            review_container,
            text="⏳   Review Queue",
            anchor="w",
            height=38,
            corner_radius=10,
            fg_color="transparent",
            text_color=COLOR_TEXT_SECONDARY,
            hover_color=COLOR_CARD_HOVER,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            command=self.show_review,
        )
        self.review_button.pack(side="left", fill="x", expand=True)

        self.review_badge = ctk.CTkFrame(
            review_container,
            width=26,
            height=22,
            corner_radius=11,
            fg_color=COLOR_WARNING_BG,
            border_width=1,
            border_color=COLOR_WARNING_BORDER,
        )
        self.review_badge.pack(side="right", padx=(4, 6))
        self.review_badge.pack_propagate(False)
        self.review_badge_label = ctk.CTkLabel(
            self.review_badge,
            textvariable=self._pending_var,
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=COLOR_WARNING,
        )
        self.review_badge_label.place(relx=0.5, rely=0.5, anchor="center")

        self.settings_button = self._create_nav_button("⚙   Settings", self.show_settings)
        self.settings_button.pack(fill="x", pady=2)

        # Bottom Frame: Watched Folder & Appearance
        bottom_frame = ctk.CTkFrame(self.sidebar_frame, fg_color="transparent")
        bottom_frame.grid(row=3, column=0, padx=14, pady=16, sticky="sew")

        watched_label = ctk.CTkLabel(
            bottom_frame,
            text="WATCHED FOLDER",
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
        )
        watched_label.pack(anchor="w", pady=(0, 4))

        watched_card = ctk.CTkFrame(
            bottom_frame,
            corner_radius=10,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        watched_card.pack(fill="x", pady=(0, 14), ipady=6)

        watched_card_inner = ctk.CTkFrame(watched_card, fg_color="transparent")
        watched_card_inner.pack(fill="x", padx=10, pady=2)

        self._watched_name_var = ctk.StringVar(value=self._watched_name())
        ctk.CTkLabel(
            watched_card_inner,
            textvariable=self._watched_name_var,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")

        ctk.CTkLabel(
            watched_card_inner,
            text="● Watching",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=COLOR_ACCENT_LIGHT,
            anchor="w",
        ).pack(anchor="w")

        self.appearance_mode_label = ctk.CTkLabel(
            bottom_frame,
            text="Appearance Mode:",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
        )
        self.appearance_mode_label.pack(anchor="w", pady=(0, 4))

        self.appearance_mode_optionemenu = ctk.CTkOptionMenu(
            bottom_frame,
            values=["Dark", "System", "Light"],
            command=self.change_appearance_mode_event,
            fg_color=COLOR_CARD_BG,
            button_color=COLOR_BUTTON_SECONDARY,
            button_hover_color=COLOR_BUTTON_SECONDARY_HOVER,
            dropdown_fg_color=COLOR_CARD_BG,
            dropdown_hover_color=COLOR_CARD_HOVER,
            text_color=COLOR_TEXT_PRIMARY,
            corner_radius=8,
            height=32,
        )
        self.appearance_mode_optionemenu.pack(fill="x")

        # ---------------------------------------------------------------
        # Main frames
        # ---------------------------------------------------------------
        self.frames: dict[str, ctk.CTkFrame] = {}

        self.dashboard_frame = self._create_dashboard_frame()
        self.intent_frame = self._create_intent_frame()
        self.preview_frame = self._create_preview_frame()
        self.history_frame = self._create_history_frame()
        self.watched_frame = self._create_watched_frame()
        self.review_frame = self._create_review_frame()
        self.settings_frame = self._create_settings_frame()

        self.frames["Dashboard"] = self.dashboard_frame
        self.frames["Intent"] = self.intent_frame
        self.frames["Preview"] = self.preview_frame
        self.frames["History"] = self.history_frame
        self.frames["Watched"] = self.watched_frame
        self.frames["Review"] = self.review_frame
        self.frames["Settings"] = self.settings_frame

        # ---------------------------------------------------------------
        # Background tasks & Lifecycle
        # ---------------------------------------------------------------
        self._is_shutting_down = False
        self.protocol("WM_DELETE_WINDOW", self._on_closing)
        self._set_app_icon()

        self.check_model_status_thread()

        self.start_background_watcher()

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
        """Display clean first-run welcome and capability dialog."""
        dialog = ctk.CTkToplevel(self)
        dialog.title("Welcome to SortSense")
        dialog.geometry("560x440")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()
        dialog.configure(fg_color=COLOR_BG)

        # Center dialog relative to main window
        try:
            x = self.winfo_x() + (self.winfo_width() // 2) - 280
            y = self.winfo_y() + (self.winfo_height() // 2) - 220
            dialog.geometry(f"+{x}+{y}")
        except Exception:
            pass

        card = ctk.CTkFrame(dialog, fg_color=COLOR_CARD_BG, corner_radius=14, border_width=1, border_color=COLOR_CARD_BORDER)
        card.pack(fill="both", expand=True, padx=20, pady=20)

        ctk.CTkLabel(
            card,
            text="✨ Welcome to SortSense",
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
        ).pack(anchor="w", padx=24, pady=(20, 4))

        ctk.CTkLabel(
            card,
            text="Offline, Privacy-First Intelligent File Organizer",
            font=ctk.CTkFont(family="Segoe UI", size=13),
            text_color=COLOR_ACCENT_LIGHT,
        ).pack(anchor="w", padx=24, pady=(0, 16))

        info_text = (
            "• Zero-Setup Core Engine: Manual folder routing, custom rules,\n"
            "  pre-execution plan preview, and 1-click undo work immediately.\n\n"
            "• 100% Private & Offline: Your files, text, and metadata never leave\n"
            "  your machine. No cloud accounts, telemetry, or API keys.\n\n"
            "• No AI Needed: Reading, renaming, rules and folder matching are all\n"
            "  built in. Local AI is an optional extra you can enable in Settings."
        )
        ctk.CTkLabel(
            card,
            text=info_text,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=COLOR_TEXT_SECONDARY,
            justify="left",
            anchor="w",
        ).pack(anchor="w", padx=24, pady=(0, 16))

        # Status box
        status_box = ctk.CTkFrame(card, fg_color=COLOR_INPUT_BG, corner_radius=8, border_width=1, border_color=COLOR_CARD_BORDER)
        status_box.pack(fill="x", padx=24, pady=(0, 20))

        # Check Ollama status
        from app.analyzer import OllamaServiceManager
        ai_active = OllamaServiceManager.is_available()
        if ai_active:
            status_text = "🟢 Local AI Ready: Ollama is detected. Generative natural language rules are enabled."
            status_color = COLOR_ACCENT_LIGHT
        else:
            status_text = "⚡ Ready to use. Nothing else to install."
            status_color = COLOR_INFO

        ctk.CTkLabel(
            status_box,
            text=status_text,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=status_color,
            wraplength=460,
            justify="left",
        ).pack(padx=14, pady=10)

        def on_get_started():
            try:
                marker_file.parent.mkdir(parents=True, exist_ok=True)
                marker_file.write_text("SortSense first run completed", encoding="utf-8")
            except Exception:
                pass
            dialog.destroy()

        ctk.CTkButton(
            card,
            text="Get Started",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            fg_color=COLOR_ACCENT,
            hover_color=COLOR_ACCENT_HOVER,
            text_color=COLOR_BG,
            height=38,
            corner_radius=8,
            command=on_get_started,
        ).pack(anchor="e", padx=24, pady=(0, 16))

    def _create_nav_button(self, text: str, command):
        return ctk.CTkButton(
            self.nav_frame,
            text=text,
            anchor="w",
            height=40,
            corner_radius=10,
            fg_color="transparent",
            text_color=COLOR_TEXT_SECONDARY,
            hover_color=COLOR_CARD_HOVER,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            command=command,
        )

    def _set_active_nav(self, active_button):
        for btn in [
            self.dashboard_button,
            self.intent_button,
            self.preview_button,
            self.history_button,
            self.watched_button,
            self.review_button,
            self.settings_button,
        ]:
            if btn == active_button:
                btn.configure(
                    fg_color=COLOR_ACCENT_MUTED_BG,
                    text_color=COLOR_ACCENT_LIGHT,
                    border_width=1,
                    border_color=COLOR_ACCENT_BORDER,
                    font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                )
            else:
                btn.configure(
                    fg_color="transparent",
                    text_color=COLOR_TEXT_SECONDARY,
                    border_width=0,
                    font=ctk.CTkFont(family="Segoe UI", size=13),
                )

    # -------------------------------------------------------------------
    # Frame builders
    # -------------------------------------------------------------------

    def _create_dashboard_frame(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(3, weight=1)

        # Header area
        header_frame = ctk.CTkFrame(frame, fg_color="transparent")
        header_frame.grid(row=0, column=0, padx=28, pady=(24, 16), sticky="ew")

        title = ctk.CTkLabel(
            header_frame,
            text="Dashboard Overview",
            font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        )
        title.pack(anchor="w")

        subtitle = ctk.CTkLabel(
            header_frame,
            text="What SortSense has done with your files",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=COLOR_TEXT_SECONDARY,
            anchor="w",
        )
        subtitle.pack(anchor="w", pady=(2, 0))

        # Status Cards Frame (3 cards)
        cards_frame = ctk.CTkFrame(frame, fg_color="transparent")
        cards_frame.grid(row=1, column=0, padx=28, pady=8, sticky="ew")
        cards_frame.grid_columnconfigure((0, 1, 2), weight=1, uniform="stat_cards")

        # 1. Model Status Card
        model_card = ctk.CTkFrame(
            cards_frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        model_card.grid(row=0, column=0, padx=(0, 8), pady=0, sticky="nsew")

        ctk.CTkLabel(
            model_card,
            text="ENGINE",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=COLOR_TEXT_MUTED,
        ).pack(anchor="w", padx=16, pady=(14, 6))

        status_pill = ctk.CTkFrame(
            model_card,
            corner_radius=8,
            fg_color=COLOR_INPUT_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        status_pill.pack(fill="x", padx=16, pady=4, ipady=4)

        self.model_status_label = ctk.CTkLabel(
            status_pill,
            textvariable=self.model_status_var,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=COLOR_ACCENT_LIGHT,
        )
        self.model_status_label.pack(padx=10, pady=2)

        ctk.CTkLabel(
            model_card,
            text="Works without internet or AI",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=COLOR_TEXT_MUTED,
        ).pack(anchor="w", padx=16, pady=(6, 14))

        # 2. Files Processed Card
        processed_card = ctk.CTkFrame(
            cards_frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        processed_card.grid(row=0, column=1, padx=4, pady=0, sticky="nsew")

        ctk.CTkLabel(
            processed_card,
            text="FILES PROCESSED",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=COLOR_TEXT_MUTED,
        ).pack(anchor="w", padx=16, pady=(14, 6))

        ctk.CTkLabel(
            processed_card,
            textvariable=self._processed_var,
            font=ctk.CTkFont(family="Segoe UI", size=32, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
        ).pack(anchor="w", padx=16, pady=0)

        ctk.CTkLabel(
            processed_card,
            text="Moved since SortSense opened",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=COLOR_TEXT_MUTED,
        ).pack(anchor="w", padx=16, pady=(4, 14))

        # 3. Pending Review Card
        review_card = ctk.CTkFrame(
            cards_frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        review_card.grid(row=0, column=2, padx=(8, 0), pady=0, sticky="nsew")

        ctk.CTkLabel(
            review_card,
            text="PENDING REVIEW",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=COLOR_TEXT_MUTED,
        ).pack(anchor="w", padx=16, pady=(14, 6))

        ctk.CTkLabel(
            review_card,
            textvariable=self._pending_var,
            font=ctk.CTkFont(family="Segoe UI", size=32, weight="bold"),
            text_color=COLOR_WARNING,
        ).pack(anchor="w", padx=16, pady=0)

        ctk.CTkLabel(
            review_card,
            text="Waiting for your decision",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=COLOR_TEXT_MUTED,
        ).pack(anchor="w", padx=16, pady=(4, 14))

        # Recent Activity Section
        activity_section_header = ctk.CTkFrame(frame, fg_color="transparent")
        activity_section_header.grid(row=2, column=0, padx=28, pady=(22, 8), sticky="ew")

        ctk.CTkLabel(
            activity_section_header,
            text="Recent Activity",
            font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).pack(side="left")

        self._activity_scroll = ctk.CTkScrollableFrame(
            frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        self._activity_scroll.grid(row=3, column=0, padx=28, pady=(0, 20), sticky="nsew")
        self._activity_scroll.grid_columnconfigure(0, weight=1)
        self._refresh_dashboard_activity()

        return frame

    def _create_watched_frame(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(1, weight=1)

        header_frame = ctk.CTkFrame(frame, fg_color="transparent")
        header_frame.grid(row=0, column=0, padx=28, pady=(24, 16), sticky="ew")

        title = ctk.CTkLabel(
            header_frame,
            text="Activity Log",
            font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        )
        title.pack(anchor="w")

        subtitle = ctk.CTkLabel(
            header_frame,
            text="Everything SortSense notices and does, as it happens",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=COLOR_TEXT_SECONDARY,
            anchor="w",
        )
        subtitle.pack(anchor="w", pady=(2, 0))

        log_card = ctk.CTkFrame(
            frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        log_card.grid(row=1, column=0, padx=28, pady=(0, 20), sticky="nsew")
        log_card.grid_rowconfigure(1, weight=1)
        log_card.grid_columnconfigure(0, weight=1)

        log_card_header = ctk.CTkFrame(log_card, fg_color="transparent")
        log_card_header.grid(row=0, column=0, padx=16, pady=(12, 6), sticky="ew")

        ctk.CTkLabel(
            log_card_header,
            text="● Live",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=COLOR_ACCENT_LIGHT,
        ).pack(side="left")

        self.activity_textbox = ctk.CTkTextbox(
            log_card,
            corner_radius=10,
            fg_color=COLOR_INPUT_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
            text_color=COLOR_LOG_TEXT,
            font=ctk.CTkFont(family="Consolas", size=12),
        )
        self.activity_textbox.grid(row=1, column=0, padx=14, pady=(6, 14), sticky="nsew")
        watched_paths = "\n".join(f" - {d}" for d in settings.watched_dirs)
        self.activity_textbox.insert("0.0", f"Watching directories:\n{watched_paths}\n\n")
        self.activity_textbox.configure(state="disabled")

        return frame

    def _create_review_frame(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(2, weight=1)

        header_frame = ctk.CTkFrame(frame, fg_color="transparent")
        header_frame.grid(row=0, column=0, padx=28, pady=(24, 16), sticky="ew")

        title = ctk.CTkLabel(
            header_frame,
            text="Review Queue",
            font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        )
        title.pack(anchor="w")

        desc = ctk.CTkLabel(
            header_frame,
            text="New files SortSense was unsure about. Check the name and folder, approve, then click Move Approved Files.",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=COLOR_TEXT_SECONDARY,
            anchor="w",
        )
        desc.pack(anchor="w", pady=(2, 0))

        bar = ctk.CTkFrame(frame, fg_color="transparent")
        bar.grid(row=1, column=0, padx=28, pady=(0, 4), sticky="ew")
        ctk.CTkButton(bar, text="Approve all ready", width=140, height=32, corner_radius=8,
                      fg_color=COLOR_BUTTON_SECONDARY, hover_color=COLOR_BUTTON_SECONDARY_HOVER,
                      text_color=COLOR_TEXT_PRIMARY,
                      command=self._approve_all_proposals).pack(side="left", padx=(0, 8))
        ctk.CTkButton(bar, text="Move Approved Files", width=160, height=32, corner_radius=8,
                      fg_color=COLOR_ACCENT, hover_color=COLOR_ACCENT_HOVER,
                      text_color=COLOR_TEXT_ON_ACCENT,
                      command=self._execute_approved_proposals).pack(side="left")
        self._review_status = ctk.CTkLabel(bar, text="", anchor="w", justify="left", wraplength=320,
                                           font=ctk.CTkFont(family="Segoe UI", size=12))
        self._review_status.pack(side="left", padx=14)

        self._review_scroll = ctk.CTkScrollableFrame(
            frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        self._review_scroll.grid(row=2, column=0, padx=28, pady=(10, 20), sticky="nsew")
        self._review_scroll.grid_columnconfigure(0, weight=1)

        self._review_empty_label = ctk.CTkLabel(
            self._review_scroll,
            text="(Review queue is empty)",
            font=ctk.CTkFont(family="Segoe UI", size=13),
            text_color=COLOR_TEXT_MUTED,
        )
        self._review_empty_label.grid(row=0, column=0, padx=16, pady=24)

        return frame

    def _create_settings_frame(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)

        header_frame = ctk.CTkFrame(frame, fg_color="transparent")
        header_frame.grid(row=0, column=0, padx=28, pady=(24, 16), sticky="ew")

        title = ctk.CTkLabel(
            header_frame,
            text="Settings",
            font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        )
        title.pack(anchor="w")

        subtitle = ctk.CTkLabel(
            header_frame,
            text="Saved for the next launch",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=COLOR_TEXT_SECONDARY,
            anchor="w",
        )
        subtitle.pack(anchor="w", pady=(2, 0))

        card = ctk.CTkFrame(
            frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        card.grid(row=1, column=0, padx=28, pady=8, sticky="ew")
        card.grid_columnconfigure(0, weight=1)

        # Watched Directory
        dir_section = ctk.CTkFrame(card, fg_color="transparent")
        dir_section.pack(fill="x", padx=20, pady=(18, 12))
        dir_section.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            dir_section,
            text="Watched Folders (separate several with ;)",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        dir_input_row = ctk.CTkFrame(dir_section, fg_color="transparent")
        dir_input_row.grid(row=1, column=0, sticky="ew")
        dir_input_row.grid_columnconfigure(0, weight=1)

        self.dir_entry = ctk.CTkEntry(
            dir_input_row,
            corner_radius=8,
            fg_color=COLOR_INPUT_BG,
            border_color=COLOR_CARD_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
            height=38,
        )
        self.dir_entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.dir_entry.insert(0, self._watch_text())

        ctk.CTkButton(
            dir_input_row,
            text="Browse",
            width=84,
            height=38,
            corner_radius=8,
            fg_color=COLOR_BUTTON_SECONDARY,
            hover_color=COLOR_BUTTON_SECONDARY_HOVER,
            text_color=COLOR_TEXT_PRIMARY,
            border_width=1,
            border_color=COLOR_BUTTON_BORDER,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self.browse_watch_directory,
        ).grid(row=0, column=1)

        # Sorted folder
        out_section = ctk.CTkFrame(card, fg_color="transparent")
        out_section.pack(fill="x", padx=20, pady=(4, 12))
        out_section.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            out_section,
            text="Sorted Folder (used when you have no matching folder of your own)",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.sorted_entry = ctk.CTkEntry(
            out_section,
            corner_radius=8,
            fg_color=COLOR_INPUT_BG,
            border_color=COLOR_CARD_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
            height=38,
        )
        self.sorted_entry.grid(row=1, column=0, sticky="ew", padx=(0, 10))
        self.sorted_entry.insert(0, str(settings.sorted_base_dir))
        ctk.CTkButton(
            out_section,
            text="Browse",
            width=84,
            height=38,
            corner_radius=8,
            fg_color=COLOR_BUTTON_SECONDARY,
            hover_color=COLOR_BUTTON_SECONDARY_HOVER,
            text_color=COLOR_TEXT_PRIMARY,
            border_width=1,
            border_color=COLOR_BUTTON_BORDER,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self.browse_sorted_directory,
        ).grid(row=1, column=1)

        # Behaviour
        def add_switch(text: str, on: bool) -> ctk.CTkSwitch:
            switch = ctk.CTkSwitch(card, text=text, font=ctk.CTkFont(family="Segoe UI", size=12),
                                   text_color=COLOR_TEXT_PRIMARY, progress_color=COLOR_ACCENT)
            switch.pack(anchor="w", padx=20, pady=(8, 0))
            if on:
                switch.select()
            return switch

        self.auto_switch = add_switch("Move recognized files automatically (off: everything waits for review)",
                                      settings.auto_organize)
        self.ocr_switch = add_switch("Read scanned PDFs and photos of documents", settings.ocr)

        # Optional AI
        self.ai_switch = add_switch(
            "Use optional local AI (Gemma via Ollama) for documents the offline engine is unsure about",
            settings.enable_ai)

        # Gemma Model
        model_section = ctk.CTkFrame(card, fg_color="transparent")
        model_section.pack(fill="x", padx=20, pady=12)

        ctk.CTkLabel(
            model_section,
            text="Gemma Model",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w", pady=(0, 6))

        self.model_entry = ctk.CTkEntry(
            model_section,
            corner_radius=8,
            fg_color=COLOR_INPUT_BG,
            border_color=COLOR_CARD_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
            height=38,
        )
        self.model_entry.pack(fill="x")
        self.model_entry.insert(0, settings.gemma_model)

        # Ollama Host
        host_section = ctk.CTkFrame(card, fg_color="transparent")
        host_section.pack(fill="x", padx=20, pady=12)

        ctk.CTkLabel(
            host_section,
            text="Ollama Host",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w", pady=(0, 6))

        self.host_entry = ctk.CTkEntry(
            host_section,
            corner_radius=8,
            fg_color=COLOR_INPUT_BG,
            border_color=COLOR_CARD_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
            height=38,
        )
        self.host_entry.pack(fill="x")
        self.host_entry.insert(0, settings.ollama_host)

        # Save Button
        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(16, 20))

        save_btn = ctk.CTkButton(
            btn_row,
            text="Save Settings",
            height=38,
            corner_radius=8,
            fg_color=COLOR_ACCENT,
            hover_color=COLOR_ACCENT_HOVER,
            text_color=COLOR_TEXT_ON_ACCENT,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=self.save_settings,
        )
        save_btn.pack(side="right")
        self._settings_status = ctk.CTkLabel(btn_row, text="", anchor="w", justify="left", wraplength=560,
                                             font=ctk.CTkFont(family="Segoe UI", size=12),
                                             text_color=COLOR_TEXT_SECONDARY)
        self._settings_status.pack(side="left", fill="x", expand=True)

        return frame

    def _get_current_mode(self) -> OrganizationMode:
        val = self._intent_mode_var.get().lower()
        if "ai" in val:
            return OrganizationMode.AI_DIRECTED
        if "manual" in val:
            return OrganizationMode.MANUAL_DESTINATION
        return OrganizationMode.HYBRID

    def _on_mode_changed(self, value: str):
        val = value.lower()
        if "manual" in val:
            msg = "Everything goes straight into the destination folder you choose."
        elif "ai" in val:
            msg = "Folders are chosen from each document's type, subject and date."
        else:
            msg = "Your destination folder comes first; rules and document type decide the subfolders."
        if hasattr(self, "_mode_guidance_label"):
            self._mode_guidance_label.configure(text=msg)

    def browse_manual_destination(self):
        directory = filedialog.askdirectory(title="Select Destination Folder")
        if directory:
            self._manual_dest_var.set(directory)

    # -------------------------------------------------------------------
    # Intent & Rules Frame
    # -------------------------------------------------------------------

    def _create_intent_frame(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(3, weight=1)

        header_frame = ctk.CTkFrame(frame, fg_color="transparent")
        header_frame.grid(row=0, column=0, padx=28, pady=(24, 14), sticky="ew")

        ctk.CTkLabel(
            header_frame,
            text="Intent & Rules",
            font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")

        ctk.CTkLabel(
            header_frame,
            text="Say in your own words where files should go, and save it as a rule",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=COLOR_TEXT_SECONDARY,
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        # Input Card
        input_card = ctk.CTkFrame(
            frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        input_card.grid(row=1, column=0, padx=28, pady=6, sticky="ew")
        input_card.grid_columnconfigure(0, weight=1)

        # Mode Selector
        mode_row = ctk.CTkFrame(input_card, fg_color="transparent")
        mode_row.pack(fill="x", padx=18, pady=(14, 4))

        ctk.CTkLabel(
            mode_row,
            text="ORGANIZATION MODE:",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=COLOR_TEXT_MUTED,
        ).pack(side="left", padx=(0, 14))

        mode_selector = ctk.CTkSegmentedButton(
            mode_row,
            values=["Hybrid", "AI-Directed", "Manual Destination"],
            variable=self._intent_mode_var,
            command=self._on_mode_changed,
            text_color=COLOR_TEXT_PRIMARY,  # shared by all segments, so the selected one is pale in light mode
            selected_color=("#6ee7b7", COLOR_ACCENT[1]),
            selected_hover_color=("#34d399", COLOR_ACCENT_HOVER[1]),
            unselected_color=COLOR_BUTTON_SECONDARY,
            unselected_hover_color=COLOR_BUTTON_SECONDARY_HOVER,
            fg_color=COLOR_BUTTON_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        )
        mode_selector.pack(side="left")

        # Mode Guidance Label
        self._mode_guidance_label = ctk.CTkLabel(
            input_card,
            text="Your destination folder comes first; rules and document type decide the subfolders.",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
        )
        self._mode_guidance_label.pack(fill="x", padx=18, pady=(2, 6))

        # Engine Status Banner
        self._engine_status_label = ctk.CTkLabel(
            input_card,
            text="⚡ Offline engine active",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=COLOR_WARNING,
            anchor="w",
        )
        self._engine_status_label.pack(fill="x", padx=18, pady=(0, 6))

        # Instruction Entry
        instr_row = ctk.CTkFrame(input_card, fg_color="transparent")
        instr_row.pack(fill="x", padx=18, pady=6)
        instr_row.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            instr_row,
            text="YOUR INSTRUCTION:",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=COLOR_TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))

        self.instruction_entry = ctk.CTkEntry(
            instr_row,
            textvariable=self._instruction_var,
            placeholder_text="e.g. Move all examination papers from the 2026 academic year into this folder. Organize them by subject.",
            corner_radius=8,
            fg_color=COLOR_INPUT_BG,
            border_color=COLOR_CARD_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
            height=38,
        )
        self.instruction_entry.grid(row=1, column=0, sticky="ew")

        # Destination Folder Row
        dest_row = ctk.CTkFrame(input_card, fg_color="transparent")
        dest_row.pack(fill="x", padx=18, pady=6)
        dest_row.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            dest_row,
            text="DESTINATION FOLDER:",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=COLOR_TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))

        dest_input_box = ctk.CTkFrame(dest_row, fg_color="transparent")
        dest_input_box.grid(row=1, column=0, sticky="ew")
        dest_input_box.grid_columnconfigure(0, weight=1)

        self.manual_dest_entry = ctk.CTkEntry(
            dest_input_box,
            textvariable=self._manual_dest_var,
            corner_radius=8,
            fg_color=COLOR_INPUT_BG,
            border_color=COLOR_CARD_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
            height=36,
        )
        self.manual_dest_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        ctk.CTkButton(
            dest_input_box,
            text="Browse",
            width=76,
            height=36,
            corner_radius=8,
            fg_color=COLOR_BUTTON_SECONDARY,
            hover_color=COLOR_BUTTON_SECONDARY_HOVER,
            text_color=COLOR_TEXT_PRIMARY,
            command=self.browse_manual_destination,
        ).grid(row=0, column=1)

        # Buttons Row
        action_bar = ctk.CTkFrame(input_card, fg_color="transparent")
        action_bar.pack(fill="x", padx=18, pady=(10, 14))

        ctk.CTkButton(
            action_bar,
            text="✨ Save as Reusable Rule",
            height=36,
            corner_radius=8,
            fg_color=COLOR_ACCENT,
            hover_color=COLOR_ACCENT_HOVER,
            text_color=COLOR_TEXT_ON_ACCENT,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._save_rule_from_ui,
        ).pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            action_bar,
            text="🔍 Generate Preview Plan",
            height=36,
            corner_radius=8,
            fg_color=COLOR_BUTTON_SECONDARY,
            hover_color=COLOR_BUTTON_SECONDARY_HOVER,
            text_color=COLOR_TEXT_PRIMARY,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._generate_plan_from_ui,
        ).pack(side="left")

        self.rule_status_label = ctk.CTkLabel(
            action_bar,
            textvariable=self._rule_status_var,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=COLOR_ACCENT_LIGHT,
        )
        self.rule_status_label.pack(side="left", padx=14)

        # Saved Rules Header
        rules_header = ctk.CTkFrame(frame, fg_color="transparent")
        rules_header.grid(row=2, column=0, padx=28, pady=(12, 4), sticky="ew")

        ctk.CTkLabel(
            rules_header,
            text="Saved Rules",
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
        ).pack(side="left")

        self._rules_scroll = ctk.CTkScrollableFrame(
            frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        self._rules_scroll.grid(row=3, column=0, padx=28, pady=(0, 18), sticky="nsew")
        self._rules_scroll.grid_columnconfigure(0, weight=1)

        return frame

    # -------------------------------------------------------------------
    # Organization Preview Frame
    # -------------------------------------------------------------------

    def _create_preview_frame(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(2, weight=1)

        header_frame = ctk.CTkFrame(frame, fg_color="transparent")
        header_frame.grid(row=0, column=0, padx=28, pady=(24, 12), sticky="ew")

        ctk.CTkLabel(
            header_frame,
            text="Organization Preview",
            font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")

        ctk.CTkLabel(
            header_frame,
            text="A plan for files already in your watched folders. Nothing listed here moves until you approve it.",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=COLOR_TEXT_SECONDARY,
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        # Action Bar Card
        action_card = ctk.CTkFrame(
            frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        action_card.grid(row=1, column=0, padx=28, pady=6, sticky="ew")

        action_card_inner = ctk.CTkFrame(action_card, fg_color="transparent")
        action_card_inner.pack(fill="x", padx=16, pady=10)

        ctk.CTkButton(
            action_card_inner,
            text="✓ Approve All",
            height=34,
            corner_radius=8,
            fg_color=COLOR_ACCENT,
            hover_color=COLOR_ACCENT_HOVER,
            text_color=COLOR_TEXT_ON_ACCENT,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._approve_all_plan_items,
        ).pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            action_card_inner,
            text="▶ Move Approved Files",
            height=34,
            corner_radius=8,
            fg_color=COLOR_MOVE,
            hover_color=COLOR_MOVE_HOVER,
            text_color=COLOR_TEXT_ON_ACCENT,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._execute_plan_batch,
        ).pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            action_card_inner,
            text="✕ Cancel Plan",
            height=34,
            corner_radius=8,
            fg_color=COLOR_BUTTON_SECONDARY,
            hover_color=COLOR_BUTTON_SECONDARY_HOVER,
            text_color=COLOR_TEXT_PRIMARY,
            command=self._clear_plan,
        ).pack(side="left")

        self._plan_summary_label = ctk.CTkLabel(
            action_card_inner,
            text="(No active plan. Generate one from Intent & Rules or pick files)",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=COLOR_TEXT_MUTED,
        )
        self._plan_summary_label.pack(side="right", padx=10)

        # Plan Items Scrollable Frame
        self._preview_scroll = ctk.CTkScrollableFrame(
            frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        self._preview_scroll.grid(row=2, column=0, padx=28, pady=(6, 18), sticky="nsew")
        self._preview_scroll.grid_columnconfigure(0, weight=1)

        return frame

    # -------------------------------------------------------------------
    # Operation History Frame
    # -------------------------------------------------------------------

    def _create_history_frame(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(2, weight=1)

        header_frame = ctk.CTkFrame(frame, fg_color="transparent")
        header_frame.grid(row=0, column=0, padx=28, pady=(24, 12), sticky="ew")

        ctk.CTkLabel(
            header_frame,
            text="History & Undo",
            font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")

        ctk.CTkLabel(
            header_frame,
            text="Every file SortSense has moved. Undo any move with one click.",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=COLOR_TEXT_SECONDARY,
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        # Top Bar
        top_bar = ctk.CTkFrame(frame, fg_color="transparent")
        top_bar.grid(row=1, column=0, padx=28, pady=4, sticky="ew")

        ctk.CTkButton(
            top_bar,
            text="🔄 Refresh History",
            width=120,
            height=32,
            corner_radius=8,
            fg_color=COLOR_BUTTON_SECONDARY,
            hover_color=COLOR_BUTTON_SECONDARY_HOVER,
            text_color=COLOR_TEXT_PRIMARY,
            command=self._refresh_history_list,
        ).pack(side="left")

        self._history_scroll = ctk.CTkScrollableFrame(
            frame,
            corner_radius=14,
            fg_color=COLOR_CARD_BG,
            border_width=1,
            border_color=COLOR_CARD_BORDER,
        )
        self._history_scroll.grid(row=2, column=0, padx=28, pady=(6, 18), sticky="nsew")
        self._history_scroll.grid_columnconfigure(0, weight=1)

        return frame

    # -------------------------------------------------------------------
    # Intent Callbacks & Handlers
    # -------------------------------------------------------------------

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
        for widget in self._rules_scroll.winfo_children():
            widget.destroy()

        rules = self.rule_manager.get_all_rules()
        if not rules:
            ctk.CTkLabel(
                self._rules_scroll,
                text="(No saved rules yet. Enter an instruction above to create one.)",
                font=ctk.CTkFont(family="Segoe UI", size=13),
                text_color=COLOR_TEXT_MUTED,
            ).pack(padx=16, pady=24)
            return

        for r in rules:
            row = ctk.CTkFrame(
                self._rules_scroll,
                corner_radius=10,
                fg_color=COLOR_INPUT_BG,
                border_width=1,
                border_color=COLOR_CARD_BORDER,
            )
            row.pack(fill="x", padx=6, pady=4)
            row.grid_columnconfigure(1, weight=1)

            # Toggle switch
            switch_var = ctk.BooleanVar(value=r.enabled)
            switch = ctk.CTkSwitch(
                row,
                text="",
                variable=switch_var,
                width=42,
                progress_color=COLOR_ACCENT,
                command=lambda rule_id=r.id, var=switch_var: self.rule_manager.set_rule_enabled(rule_id, var.get()),
            )
            switch.grid(row=0, column=0, padx=(12, 8), pady=10)

            # Info
            info_frame = ctk.CTkFrame(row, fg_color="transparent")
            info_frame.grid(row=0, column=1, padx=4, pady=10, sticky="w")

            ctk.CTkLabel(
                info_frame,
                text=r.rule_name,
                font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                text_color=COLOR_TEXT_PRIMARY,
            ).pack(anchor="w")

            conds = []
            if r.conditions.document_types:
                conds.append(f"Types: {', '.join(r.conditions.document_types)}")
            if r.conditions.subjects:
                conds.append(f"Subject: {', '.join(r.conditions.subjects)}")
            if r.conditions.academic_year:
                conds.append(f"Year: {r.conditions.academic_year}")
            if r.destination.root:
                conds.append(f"Destination: {r.destination.root}")
            if r.destination.group_by:
                conds.append(f"Group by: {', '.join(r.destination.group_by)}")

            ctk.CTkLabel(
                info_frame,
                text=" | ".join(conds) if conds else "General matching rule",
                font=ctk.CTkFont(family="Segoe UI", size=11),
                text_color=COLOR_TEXT_MUTED,
            ).pack(anchor="w")

            # Delete button
            ctk.CTkButton(
                row,
                text="✕ Delete",
                width=76,
                height=30,
                corner_radius=8,
                fg_color=COLOR_DANGER_BG,
                hover_color=COLOR_DANGER_HOVER,
                text_color=COLOR_DANGER,
                command=lambda rule_id=r.id: (self.rule_manager.delete_rule(rule_id), self._refresh_rules_list()),
            ).grid(row=0, column=2, padx=(8, 14), pady=10)

    def _refresh_preview_list(self):
        for widget in self._preview_scroll.winfo_children():
            widget.destroy()

        if not self._current_plan or not self._current_plan.items:
            self._plan_summary_label.configure(text="(No active plan)")
            ctk.CTkLabel(
                self._preview_scroll,
                text="(No files in preview. Generate a preview plan from 'Intent & Rules'.)",
                font=ctk.CTkFont(family="Segoe UI", size=13),
                text_color=COLOR_TEXT_MUTED,
            ).pack(padx=16, pady=24)
            return

        total = self._current_plan.total_count
        approved = self._current_plan.approved_count
        self._plan_summary_label.configure(text=f"Total: {total} | Approved: {approved} | Rejected: {self._current_plan.rejected_count}")

        for item in self._current_plan.items:
            card = ctk.CTkFrame(
                self._preview_scroll,
                corner_radius=12,
                fg_color=COLOR_INPUT_BG,
                border_width=1,
                border_color=COLOR_ACCENT_BORDER if item.status == PlanItemStatus.APPROVED else COLOR_CARD_BORDER,
            )
            card.pack(fill="x", padx=6, pady=5)
            card.grid_columnconfigure(0, weight=1)

            top_row = ctk.CTkFrame(card, fg_color="transparent")
            top_row.pack(fill="x", padx=14, pady=(10, 4))

            ctk.CTkLabel(
                top_row,
                text=f"📄 {item.original_filename}",
                font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                text_color=COLOR_TEXT_PRIMARY,
            ).pack(side="left")

            status_color = COLOR_ACCENT_LIGHT if item.status == PlanItemStatus.APPROVED else (COLOR_DANGER if item.status == PlanItemStatus.REJECTED else COLOR_WARNING)
            ctk.CTkLabel(
                top_row,
                text=item.status.value.upper(),
                font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                text_color=status_color,
            ).pack(side="right")

            # Routing details
            mid_row = ctk.CTkFrame(card, fg_color="transparent")
            mid_row.pack(fill="x", padx=14, pady=2)

            details_text = f"Type: {item.detected_document_type.replace('_', ' ').capitalize()}"
            if item.detected_subject:
                details_text += f" | Subject: {item.detected_subject}"
            if item.detected_academic_year:
                details_text += f" | Year: {item.detected_academic_year}"
            details_text += f" | Confidence: {item.confidence:.0%}"

            ctk.CTkLabel(
                mid_row,
                text=details_text,
                justify="left",
                wraplength=_WRAP,
                font=ctk.CTkFont(family="Segoe UI", size=11),
                text_color=COLOR_TEXT_SECONDARY,
            ).pack(anchor="w")

            ctk.CTkLabel(
                mid_row,
                text=f"Moves to: {item.proposed_destination / item.proposed_filename}",
                justify="left",
                wraplength=_WRAP,
                font=ctk.CTkFont(family="Consolas", size=11),
                text_color=COLOR_ACCENT_LIGHT,
            ).pack(anchor="w", pady=(2, 0))

            warnings = list(item.warnings)
            if item.confidence < settings.confidence_threshold:
                warnings.append("SortSense is not sure about this file. Check the name and folder before approving.")
            if warnings:
                ctk.CTkLabel(
                    mid_row,
                    text=f"⚠️ {'; '.join(warnings)}",
                    justify="left",
                    wraplength=_WRAP,
                    font=ctk.CTkFont(family="Segoe UI", size=10),
                    text_color=COLOR_WARNING,
                ).pack(anchor="w", pady=(2, 0))

            # Buttons
            btn_row = ctk.CTkFrame(card, fg_color="transparent")
            btn_row.pack(fill="x", padx=14, pady=(6, 10))

            ctk.CTkButton(
                btn_row,
                text="Approve",
                width=76,
                height=28,
                corner_radius=6,
                fg_color=COLOR_ACCENT,
                hover_color=COLOR_ACCENT_HOVER,
                text_color=COLOR_TEXT_ON_ACCENT,
                command=lambda it=item: self._approve_plan_item(it),
            ).pack(side="left", padx=(0, 8))

            ctk.CTkButton(
                btn_row,
                text="Reject",
                width=76,
                height=28,
                corner_radius=6,
                fg_color=COLOR_DANGER_BG,
                hover_color=COLOR_DANGER_HOVER,
                text_color=COLOR_DANGER,
                command=lambda it=item: self._reject_plan_item(it),
            ).pack(side="left", padx=(0, 8))

            ctk.CTkButton(
                btn_row,
                text="Edit Target",
                width=88,
                height=28,
                corner_radius=6,
                fg_color=COLOR_BUTTON_SECONDARY,
                hover_color=COLOR_BUTTON_SECONDARY_HOVER,
                text_color=COLOR_TEXT_PRIMARY,
                command=lambda it=item: self._edit_item_destination(it),
            ).pack(side="left")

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

        def worker():
            s_cnt, f_cnt, errs = self.executor.execute_plan(plan, only_approved=True)
            self.after(0, self._on_batch_executed, s_cnt, f_cnt, errs)

        threading.Thread(target=worker, daemon=True).start()

    def _on_batch_executed(self, success_cnt: int, fail_cnt: int, errors: list[str]):
        self._processed_count += success_cnt
        self._processed_var.set(str(self._processed_count))
        self._log_raw(f"[Batch Execute] Success: {success_cnt}, Failed: {fail_cnt}\n")
        self._refresh_preview_list()
        self._refresh_history_list()
        self.show_history()

    def _refresh_history_list(self):
        for widget in self._history_scroll.winfo_children():
            widget.destroy()

        records = self.history_manager.get_records()
        if not records:
            ctk.CTkLabel(
                self._history_scroll,
                text="(No files have been moved yet.)",
                font=ctk.CTkFont(family="Segoe UI", size=13),
                text_color=COLOR_TEXT_MUTED,
            ).pack(padx=16, pady=24)
            return

        for r in records:
            card = ctk.CTkFrame(
                self._history_scroll,
                corner_radius=10,
                fg_color=COLOR_INPUT_BG,
                border_width=1,
                border_color=COLOR_CARD_BORDER,
            )
            card.pack(fill="x", padx=6, pady=4)
            card.grid_columnconfigure(0, weight=1)

            info_col = ctk.CTkFrame(card, fg_color="transparent")
            info_col.grid(row=0, column=0, padx=12, pady=10, sticky="w")

            time_str = r.timestamp.split("T")[0] + " " + r.timestamp.split("T")[1][:8] if "T" in r.timestamp else r.timestamp
            ctk.CTkLabel(
                info_col,
                text=f"[{time_str}] {Path(r.original_path).name} → {Path(r.destination_path).parent.name}",
                justify="left",
                wraplength=500,
                font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
                text_color=COLOR_TEXT_PRIMARY,
            ).pack(anchor="w")

            status_txt = f"{r.status.replace('_', ' ').capitalize()} | Decided by: {_engine_name(r.mode)}"
            if r.rule_name:
                status_txt += f" | Rule: {r.rule_name}"
            ctk.CTkLabel(
                info_col,
                text=status_txt,
                font=ctk.CTkFont(family="Segoe UI", size=11),
                text_color=COLOR_TEXT_MUTED,
            ).pack(anchor="w")

            if r.can_undo and r.status == "success":
                ctk.CTkButton(
                    card,
                    text="↩ Undo Move",
                    width=90,
                    height=28,
                    corner_radius=6,
                    fg_color=COLOR_BUTTON_SECONDARY,
                    hover_color=COLOR_BUTTON_SECONDARY_HOVER,
                    text_color=COLOR_ACCENT_LIGHT,
                    command=lambda op_id=r.operation_id: self._undo_operation(op_id),
                ).grid(row=0, column=2, padx=12, pady=10)

    def _undo_operation(self, op_id: str):
        success, msg = self.engine.undo(op_id)
        self._log_raw(f"[Undo] {msg}\n")
        self._refresh_history_list()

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
        return f"📁  {names[0] if names else 'Downloads'}" + (f" +{len(names) - 1}" if len(names) > 1 else "")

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
            self._settings_status.configure(text=f"Not saved: {reason}", text_color=COLOR_DANGER)
            return
        if self._manual_dest_var.get() == old_sorted:
            self._manual_dest_var.set(str(settings.sorted_base_dir))
        self._set_entry(self.dir_entry, self._watch_text())
        self._watched_name_var.set(self._watched_name())

        overridden = sorted({v for k in changes if (v := settings.env_override(k))})
        note = f" At the next launch {', '.join(overridden)} will take precedence." if overridden else ""
        self._settings_status.configure(text=f"Settings saved.{note}", text_color=COLOR_ACCENT_LIGHT)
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
    # Navigation
    # -------------------------------------------------------------------

    def hide_all_frames(self):
        for frame in self.frames.values():
            frame.grid_forget()

    def show_dashboard(self):
        self.hide_all_frames()
        self._set_active_nav(self.dashboard_button)
        self.dashboard_frame.grid(row=0, column=1, sticky="nsew")

    def show_watched(self):
        self.hide_all_frames()
        self._set_active_nav(self.watched_button)
        self.watched_frame.grid(row=0, column=1, sticky="nsew")

    def show_review(self):
        self.hide_all_frames()
        self._set_active_nav(self.review_button)
        self.review_frame.grid(row=0, column=1, sticky="nsew")

    def show_settings(self):
        self.hide_all_frames()
        self._set_active_nav(self.settings_button)
        self.settings_frame.grid(row=0, column=1, sticky="nsew")

    def show_intent(self):
        self.hide_all_frames()
        self._set_active_nav(self.intent_button)
        self._refresh_rules_list()
        self.intent_frame.grid(row=0, column=1, sticky="nsew")

    def show_preview(self):
        self.hide_all_frames()
        self._set_active_nav(self.preview_button)
        self._refresh_preview_list()
        self.preview_frame.grid(row=0, column=1, sticky="nsew")

    def show_history(self):
        self.hide_all_frames()
        self._set_active_nav(self.history_button)
        self._refresh_history_list()
        self.history_frame.grid(row=0, column=1, sticky="nsew")

    def change_appearance_mode_event(self, new_appearance_mode: str):
        ctk.set_appearance_mode(new_appearance_mode)

    # -------------------------------------------------------------------
    # Model status polling
    # -------------------------------------------------------------------

    def check_model_status_thread(self):
        def update_ui(status_text: str, label_color: str, engine_text: str):
            if getattr(self, "_is_shutting_down", False):
                return
            try:
                self.model_status_var.set(status_text)
                if hasattr(self, "model_status_label") and self.model_status_label.winfo_exists():
                    self.model_status_label.configure(text_color=label_color)
                if hasattr(self, "_engine_status_label") and self._engine_status_label.winfo_exists():
                    self._engine_status_label.configure(text=engine_text, text_color=label_color)
            except Exception:
                pass

        def check_status():
            if getattr(self, "_is_shutting_down", False):
                return
            colors = {"gemma_active": COLOR_ACCENT_LIGHT, "model_missing": COLOR_WARNING, "ollama_unavailable": COLOR_WARNING,
                      "deterministic": COLOR_INFO, "request_failed": COLOR_DANGER}
            try:
                from app.analyzer import OllamaServiceManager
                key, label = OllamaServiceManager.engine_state()
            except Exception:
                key, label = "deterministic", "Offline Engine Ready"
            label_color = colors.get(key, COLOR_INFO)
            status_text = label
            if key == "gemma_active":
                engine_text = f"{label} - semantic classification and instruction parsing enabled."
            elif key == "model_missing":
                engine_text = f"Ollama is running but '{settings.gemma_model}' is not pulled. Run: ollama pull {settings.gemma_model}. The offline engine is used meanwhile."
            else:
                engine_text = f"{label}. Renaming, rules and folder matching work fully offline."

            if getattr(self, "_is_shutting_down", False):
                return
            try:
                self.after(0, update_ui, status_text, label_color, engine_text)
                self.after(10000, self.check_model_status_thread)
            except Exception:
                pass

        threading.Thread(target=check_status, daemon=True).start()

    # -------------------------------------------------------------------
    # Watcher & Event pipeline wiring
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
        self._log_raw(f"[{event.timestamp:%H:%M:%S}] Detected ({event.event_type}): {event.file_name}\n")

    def _on_file_skipped(self, path: Path, reason: str):
        self._log_raw(f"[{datetime.now():%H:%M:%S}] Skipped: {path.name} ({reason})\n")

    def _update_counters(self):
        """Dashboard counters reflect real state: pending = awaiting approval/execution, processed = executed."""
        counts = self.proposals.counts()
        self._pending_count = counts[PENDING] + counts[APPROVED] + counts[FAILED]
        self._pending_var.set(str(self._pending_count))
        self._processed_var.set(str(self._processed_count))

    def _on_proposal(self, proposal):
        """Tk thread: show what the engine did with a file."""
        timestamp = f"{datetime.now():%H:%M:%S}"
        dest = proposal.destination_dir if proposal.destination_dir else "(you choose)"
        how = f"{proposal.confidence:.0%}, " + (f"rule '{proposal.rule.rule_name}'" if proposal.rule else _engine_name(proposal.engine))
        if proposal.status == EXECUTED:
            self._processed_count += 1
            self._add_activity("Filed", COLOR_ACCENT_LIGHT, proposal.original_name,
                               f"→ {proposal.executed_path.parent.name} / {proposal.executed_path.name}")
            log = f"FILED: {proposal.original_name} -> {proposal.executed_path} ({how})"
        elif proposal.status == FAILED:
            self._add_activity("Failed", COLOR_DANGER, proposal.original_name, str(proposal.error))
            log = f"ERROR moving {proposal.original_name}: {proposal.error}"
        else:
            self._add_activity("Needs review", COLOR_WARNING, proposal.original_name,
                               f"Suggested name: {proposal.proposed_name}")
            log = f"REVIEW NEEDED: {proposal.original_name} -> {dest}/{proposal.proposed_name} ({how})"
        self._log_raw(f"[{timestamp}] {log}\n")
        self._update_counters()
        self._refresh_dashboard_activity()
        self._refresh_review_queue()

    def _add_activity(self, label: str, color, title: str, detail: str):
        self._activity.insert(0, (f"{datetime.now():%H:%M}", label, color, title, detail))
        del self._activity[10:]

    def _refresh_dashboard_activity(self):
        """Redraw Recent Activity from self._activity (newest first)."""
        for widget in self._activity_scroll.winfo_children():
            widget.destroy()
        if not self._activity:
            ctk.CTkLabel(
                self._activity_scroll,
                text="No files yet. Save or download a document into a watched folder to see it here.",
                font=ctk.CTkFont(family="Segoe UI", size=13),
                text_color=COLOR_TEXT_MUTED,
            ).grid(row=0, column=0, padx=16, pady=24)
            return
        for i, (time, label, color, title, detail) in enumerate(self._activity):
            row = ctk.CTkFrame(self._activity_scroll, corner_radius=10, fg_color=COLOR_INPUT_BG,
                               border_width=1, border_color=COLOR_CARD_BORDER)
            row.grid(row=i, column=0, padx=4, pady=3, sticky="ew")
            row.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(row, text=title, anchor="w", justify="left", wraplength=_WRAP - 140, height=20,
                         font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                         text_color=COLOR_TEXT_PRIMARY).grid(row=0, column=0, padx=12, pady=(8, 0), sticky="w")
            ctk.CTkLabel(row, text=detail, anchor="w", justify="left", wraplength=_WRAP - 140, height=20,
                         font=ctk.CTkFont(family="Segoe UI", size=12),
                         text_color=COLOR_TEXT_SECONDARY).grid(row=1, column=0, padx=12, pady=(0, 8), sticky="w")
            ctk.CTkLabel(row, text=label, height=20, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
                         text_color=color).grid(row=0, column=1, padx=12, pady=(8, 0), sticky="e")
            ctk.CTkLabel(row, text=time, height=20, font=ctk.CTkFont(family="Segoe UI", size=11),
                         text_color=COLOR_TEXT_MUTED).grid(row=1, column=1, padx=12, pady=(0, 8), sticky="e")

    # -- Review Queue = approval screen ------------------------------------

    def _open_proposals(self):
        return [p for p in self.proposals.items() if p.status in (PENDING, APPROVED, FAILED)]

    def _refresh_review_queue(self):
        for widget in self._review_scroll.winfo_children():
            widget.destroy()
        self._name_entries = {}
        items = self._open_proposals()
        if not items:
            self._review_empty_label = ctk.CTkLabel(
                self._review_scroll, text="(Nothing waiting for review)",
                font=ctk.CTkFont(family="Segoe UI", size=13), text_color=COLOR_TEXT_MUTED)
            self._review_empty_label.grid(row=0, column=0, padx=16, pady=24)
            return
        status_color = {PENDING: COLOR_WARNING, APPROVED: COLOR_ACCENT_LIGHT, REJECTED: COLOR_TEXT_MUTED, FAILED: COLOR_DANGER}
        for i, p in enumerate(items):
            card = ctk.CTkFrame(self._review_scroll, corner_radius=12, fg_color=COLOR_CARD_BG,
                                border_width=1, border_color=COLOR_CARD_BORDER)
            card.grid(row=i, column=0, padx=4, pady=5, sticky="ew")
            card.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(card, text=p.original_name, anchor="w", justify="left", wraplength=_WRAP - 80,
                         font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
                         text_color=COLOR_TEXT_PRIMARY).grid(row=0, column=0, columnspan=2, padx=12, pady=(10, 2), sticky="w")
            ctk.CTkLabel(card, text=p.status.upper(), text_color=status_color.get(p.status, COLOR_TEXT_MUTED),
                         font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold")).grid(row=0, column=2, padx=12, sticky="e")

            entry = ctk.CTkEntry(card, height=30, fg_color=COLOR_INPUT_BG, border_color=COLOR_CARD_BORDER,
                                 text_color=COLOR_TEXT_PRIMARY)
            entry.insert(0, p.proposed_name)
            entry.grid(row=1, column=0, columnspan=3, padx=12, pady=2, sticky="ew")
            entry.bind("<FocusOut>", lambda _e, pid=p.id: self._commit_name(pid))
            entry.bind("<Return>", lambda _e, pid=p.id: self._commit_name(pid))
            self._name_entries[p.id] = entry

            dest = str(p.destination_dir) if p.destination_dir else "No destination yet - click Folder... to choose"
            ctk.CTkLabel(card, text=f"Folder: {dest}", anchor="w", justify="left", wraplength=_WRAP, text_color=COLOR_TEXT_SECONDARY,
                         font=ctk.CTkFont(family="Segoe UI", size=11)).grid(row=2, column=0, columnspan=3, padx=12, sticky="w")
            detail = f"{p.category} | confidence {p.confidence:.0%} | {_engine_name(p.engine)}"
            if p.evidence:
                detail += " | " + p.evidence[0]
            ctk.CTkLabel(card, text=detail, anchor="w", justify="left", wraplength=_WRAP, text_color=COLOR_TEXT_MUTED,
                         font=ctk.CTkFont(family="Segoe UI", size=11)).grid(row=3, column=0, columnspan=3, padx=12, sticky="w")
            warn = " | ".join(p.warnings + ([p.error] if p.error else []))
            if warn:
                ctk.CTkLabel(card, text=warn, anchor="w", justify="left", wraplength=_WRAP, text_color=COLOR_WARNING,
                             font=ctk.CTkFont(family="Segoe UI", size=11)).grid(row=4, column=0, columnspan=3, padx=12, sticky="w")

            btns = ctk.CTkFrame(card, fg_color="transparent")
            btns.grid(row=5, column=0, columnspan=3, padx=10, pady=(6, 10), sticky="e")
            for label, cmd, color, hover, text in (
                ("Folder...", lambda pid=p.id: self._choose_proposal_folder(pid),
                 COLOR_BUTTON_SECONDARY, COLOR_BUTTON_SECONDARY_HOVER, COLOR_TEXT_PRIMARY),
                ("Approve", lambda pid=p.id: self._approve_proposal(pid),
                 COLOR_ACCENT, COLOR_ACCENT_HOVER, COLOR_TEXT_ON_ACCENT),
                ("Reject", lambda pid=p.id: self._reject_proposal(pid),
                 COLOR_DANGER_BG, COLOR_DANGER_HOVER, COLOR_DANGER),
            ):
                ctk.CTkButton(btns, text=label, width=84, height=30, corner_radius=8, fg_color=color,
                              hover_color=hover, text_color=text,
                              command=cmd).pack(side="left", padx=4)

    def _review_message(self, text: str, error: bool = False):
        """Tell the user, on the Review Queue itself, what their last click did."""
        self._review_status.configure(text=text, text_color=COLOR_DANGER if error else COLOR_ACCENT_LIGHT)
        self._log_raw(f"[Review] {text}\n")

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
            self._review_message(f"Approved {p.original_name}. Click Move Approved Files to move it.")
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
            self._log_raw(f"[Review] {err}\n")
        self._add_activity("Failed" if bad else "Moved", COLOR_DANGER if bad else COLOR_ACCENT_LIGHT,
                           "Approved files", f"{ok} moved" + (f", {bad} failed" if bad else ""))
        self._refresh_dashboard_activity()
        self._refresh_review_queue()
        self._refresh_history_list()

    def _log_raw(self, msg: str):
        """Append a raw message to the Activity Log textbox. Tk-thread only."""
        print(msg.strip())  # Also log to terminal
        self.activity_textbox.configure(state="normal")
        self.activity_textbox.insert("end", msg)
        self.activity_textbox.see("end")
        self.activity_textbox.configure(state="disabled")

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
