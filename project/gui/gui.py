from __future__ import annotations

import _tkinter
import json
import os
import re
import threading
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox
from typing import Any, Callable

import customtkinter as ctk

try:
    from PIL import Image, ImageGrab, ImageTk

    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False

from project.backend.category_handler import (
    get_categories,
    get_categories_names,
    get_subcategories,
)
from project.backend.downloader import DownloadManager, download_by_magnet
from project.backend.nyaasi_handler import search_by_category

SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".nyaatorrent_settings.json")

DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "dark",
    "default_category": "Anime",
    "default_subcategory": "English-translated",
    "default_limit": "20",
    "default_sort": "Default",
    "sort_ascending": False,
    "download_path": os.path.join(os.path.expanduser("~"), "Downloads"),
}

_SIZE_UNITS: dict[str, float] = {
    "b": 1 / (1024**2),
    "kb": 1 / 1024,
    "kib": 1 / 1024,
    "mb": 1,
    "mib": 1,
    "gb": 1024,
    "gib": 1024,
    "tb": 1024**2,
    "tib": 1024**2,
}
_SIZE_RE = re.compile(r"([\d.]+)\s*(\w+)")

COLORS: dict[str, Any] = {
    "primary": "#6366F1",
    "p_hover": "#4F46E5",
    "secondary": "#10B981",
    "accent": "#EC4899",
    "danger": "#EF4444",
    "warning": "#F59E0B",
    "glass": ("#FFFFFF", "#2D2D44"),
}

DROPDOWN_COLORS: dict[str, Any] = {
    "primary": COLORS["primary"],
    "primary_hover": COLORS["p_hover"],
    "menu_bg": ("#FFFFFF", "#2D2D44"),
    "item_hover": ("#E8E8E8", "#3D3D5C"),
    "text": ("#000000", "#FFFFFF"),
}

BTN_H = 38
BTN_RADIUS = BTN_H // 2

SORT_OPTIONS = ["Default", "Size ↑↓", "Seeders ↑↓", "Leechers ↑↓"]
LIMIT_OPTIONS = ["10", "20", "50", "100"]


def _ease_out(t: float) -> float:
    return 1 - (1 - t) ** 3


def _fade(
    widget,
    start: float,
    end: float,
    duration_ms: int,
    steps: int,
    on_step: Callable[[float], None],
    on_done: Callable[[], None] | None = None,
) -> None:
    interval = max(1, duration_ms // steps)

    def _tick(step: int) -> None:
        if step > steps:
            on_step(end)
            if on_done:
                on_done()
            return
        t = step / steps
        val = start + (end - start) * _ease_out(t)
        on_step(val)
        widget.after(interval, lambda: _tick(step + 1))

    _tick(0)


def load_settings() -> dict[str, Any]:
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE) as fh:
                return {**DEFAULT_SETTINGS, **json.load(fh)}
        except Exception:
            pass
    return dict(DEFAULT_SETTINGS)


def save_settings(settings: dict[str, Any]) -> None:
    try:
        with open(SETTINGS_FILE, "w") as fh:
            json.dump(settings, fh, indent=2)
    except Exception:
        pass


def parse_size_mib(size_str: str) -> float:
    if not size_str:
        return 0.0
    m = _SIZE_RE.match(str(size_str).replace("\xa0", " ").strip())
    if m:
        return float(m.group(1)) * _SIZE_UNITS.get(m.group(2).lower(), 1.0)
    return 0.0


def safe_int(value: Any) -> int:
    try:
        return int(value)
    except (ValueError, TypeError):
        return 0


def pick(pair: tuple, dark: bool):
    return pair[1] if dark else pair[0]


def truncate(text: str, limit: int) -> str:
    return text[:limit] + "..." if len(text) > limit else text


def _name_to_key(names: dict, name: str) -> Any:
    return next(k for k, v in names.items() if v == name)


def _sub_id_for_name(cat_id: Any, sub_name: str) -> int:
    subs = get_subcategories(cat_id) or {}
    return next((sid for sid, sname in subs.items() if sname == sub_name), 1)


class CustomDropdown(ctk.CTkFrame):
    _OPEN: set = set()
    _ARROW_OPEN = ["▼", "▾", "▴", "▲"]
    _ARROW_CLOSE = ["▲", "▴", "▾", "▼"]

    def __init__(
        self,
        master,
        values: list[str] | None = None,
        variable: ctk.StringVar | None = None,
        command: Callable | None = None,
        width: int = 140,
        height: int = BTN_H,
        font: ctk.CTkFont | None = None,
        colors: dict | None = None,
        **kwargs,
    ) -> None:
        super().__init__(master, fg_color="transparent", **kwargs)
        self._values = values or []
        self._variable = variable
        self._command = command
        self._width = width
        self._height = height
        self._font = font or ctk.CTkFont(family="Segoe UI", size=13)
        self._colors = colors or DROPDOWN_COLORS
        self._popup: ctk.CTkToplevel | None = None
        self._closing = False
        self._arrow_job = None
        # FIX #8: always initialised so _close_popup never hits AttributeError
        self._outside_click_id: str | None = None
        # FIX #1: per-row state {frame_id: {"job": after_id|None, "current_rgb": tuple}}
        self._hover_state: dict[int, dict] = {}

        initial = (
            variable.get() if variable else (self._values[0] if self._values else "")
        )
        self._current_label = initial

        self.button = ctk.CTkButton(
            self,
            text=self._label(initial, False),
            width=width,
            height=height,
            font=self._font,
            corner_radius=height // 2,
            fg_color=self._colors["primary"],
            hover_color=self._colors["primary_hover"],
            command=self._toggle_popup,
        )
        self.button.pack()

        if variable:
            variable.trace_add("write", self._on_var_change)

    @staticmethod
    def _label(text: str, open_state: bool) -> str:
        return f"{text}  {'▲' if open_state else '▼'}"

    def _on_var_change(self, *_) -> None:
        try:
            self.button.configure(
                text=self._label(self._variable.get(), self._is_open())
            )
            self._current_label = self._variable.get()
        except Exception:
            pass

    def _animate_arrow(self, frames: list[str], step: int = 0) -> None:
        if self._arrow_job is not None:
            try:
                self.button.after_cancel(self._arrow_job)
            except Exception:
                pass
            self._arrow_job = None
        if step >= len(frames):
            return
        try:
            self.button.configure(text=f"{self._current_label}  {frames[step]}")
        except Exception:
            return
        if step < len(frames) - 1:
            self._arrow_job = self.button.after(
                40, lambda: self._animate_arrow(frames, step + 1)
            )

    @staticmethod
    def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
        h = hex_color.lstrip("#")
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)

    @staticmethod
    def _lerp_rgb(a: tuple, b: tuple, t: float) -> str:
        r, g, b_ = (int(a[i] + (b[i] - a[i]) * t) for i in range(3))
        return f"#{r:02x}{g:02x}{b_:02x}"

    def _bind_hover_animation(
        self, frame: ctk.CTkFrame, hover_hex: str, lbl: ctk.CTkLabel
    ) -> None:
        # FIX #1: track current_rgb per frame so Leave always starts from actual
        # current colour, not the original normal_rgb captured at bind-time.
        is_dark = ctk.get_appearance_mode() == "Dark"
        normal_rgb = (45, 45, 68) if is_dark else (232, 232, 232)
        hover_rgb = self._hex_to_rgb(hover_hex.lstrip("#"))
        fid = id(frame)
        self._hover_state[fid] = {"job": None, "current_rgb": normal_rgb}

        def _cancel() -> None:
            job = self._hover_state[fid]["job"]
            if job is not None:
                try:
                    frame.after_cancel(job)
                except Exception:
                    pass
                self._hover_state[fid]["job"] = None

        def _animate(target_rgb: tuple, final_hex: str, step: int) -> None:
            if not frame.winfo_exists():
                return
            start_rgb = self._hover_state[fid]["current_rgb"]
            if step > 10:
                self._hover_state[fid]["current_rgb"] = target_rgb
                frame.configure(fg_color=final_hex)
                self._hover_state[fid]["job"] = None
                return
            t = _ease_out(step / 10)
            mixed = tuple(
                int(start_rgb[i] + (target_rgb[i] - start_rgb[i]) * t) for i in range(3)
            )
            color = f"#{mixed[0]:02x}{mixed[1]:02x}{mixed[2]:02x}"
            self._hover_state[fid]["current_rgb"] = mixed
            frame.configure(fg_color=color)
            self._hover_state[fid]["job"] = frame.after(
                10, lambda: _animate(target_rgb, final_hex, step + 1)
            )

        def _on_enter(_=None) -> None:
            _cancel()
            _animate(hover_rgb, hover_hex, 0)

        def _on_leave(_=None) -> None:
            _cancel()
            _animate(normal_rgb, "transparent", 0)

        frame.bind("<Enter>", _on_enter)
        frame.bind("<Leave>", _on_leave)
        lbl.bind("<Enter>", _on_enter)
        lbl.bind("<Leave>", _on_leave)

    def _is_open(self) -> bool:
        return (
            self._popup is not None and self._popup.winfo_exists() and not self._closing
        )

    def _toggle_popup(self) -> None:
        if self._is_open():
            self._close_popup()
        elif not self._closing:
            self._open_popup()

    def _open_popup(self) -> None:
        for dd in list(self._OPEN):
            if dd is not self:
                dd._close_popup()
        self._OPEN.add(self)

        self._closing = False
        self._animate_arrow(self._ARROW_OPEN)

        is_dark = ctk.get_appearance_mode() == "Dark"
        bg = pick(self._colors["menu_bg"], is_dark)
        text_c = pick(self._colors["text"], is_dark)
        hover_c = pick(self._colors["item_hover"], is_dark)

        x = self.winfo_rootx()
        y = self.winfo_rooty() + self._height + 4

        popup = ctk.CTkToplevel(self)
        popup.overrideredirect(True)
        popup.attributes("-topmost", True)
        popup.configure(fg_color=bg)
        popup.attributes("-alpha", 0.0)
        self._popup = popup

        container = ctk.CTkFrame(
            popup,
            fg_color=bg,
            corner_radius=12,
            border_width=1,
            border_color=("#D1D5DB", "#3D3D5C"),
        )
        container.pack(fill="both", expand=True, padx=3, pady=3)

        for value in self._values:
            # FIX #7: full pill radius — rows are rounded, not flat rectangles
            row = ctk.CTkFrame(
                container, fg_color="transparent", corner_radius=BTN_RADIUS, height=34
            )
            row.pack(fill="x", padx=6, pady=2)
            row.pack_propagate(False)

            lbl = ctk.CTkLabel(
                row,
                text=value,
                font=ctk.CTkFont(family="Segoe UI", size=13),
                text_color=text_c,
                fg_color="transparent",
                anchor="w",
            )
            lbl.pack(fill="both", expand=True, padx=14)

            self._bind_hover_animation(row, hover_c, lbl)
            for widget in (row, lbl):
                widget.bind("<Button-1>", lambda _, v=value: self._select(v))

        popup_w = self._width + 24
        popup_h = len(self._values) * 38 + 16
        popup.geometry(f"{popup_w}x{popup_h}+{x}+{y}")

        _fade(
            popup,
            0.0,
            1.0,
            150,
            15,
            on_step=lambda a: (
                popup.attributes("-alpha", a) if popup.winfo_exists() else None
            ),
        )

        # FIX #2: store binding id so it can be cleanly unbound on close
        root = self.winfo_toplevel()
        self._outside_click_id = root.bind(
            "<ButtonPress>", self._on_outside_press, add="+"
        )

    def _on_outside_press(self, event) -> None:
        if not self._is_open():
            return
        popup = self._popup
        px, py = popup.winfo_rootx(), popup.winfo_rooty()
        pw, ph = popup.winfo_width(), popup.winfo_height()
        bx, by = self.button.winfo_rootx(), self.button.winfo_rooty()
        bw, bh = self.button.winfo_width(), self.button.winfo_height()
        in_popup = px <= event.x_root <= px + pw and py <= event.y_root <= py + ph
        on_button = bx <= event.x_root <= bx + bw and by <= event.y_root <= by + bh
        if not in_popup and not on_button:
            self._close_popup()

    def _close_popup(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._animate_arrow(self._ARROW_CLOSE)

        # FIX #8: _outside_click_id is always initialised in __init__ — no AttributeError
        if self._outside_click_id is not None:
            try:
                self.winfo_toplevel().unbind("<ButtonPress>", self._outside_click_id)
            except Exception:
                pass
            self._outside_click_id = None

        popup = self._popup

        def _destroy() -> None:
            self._OPEN.discard(self)
            self._hover_state.clear()
            if popup is not None:
                try:
                    popup.destroy()
                except Exception:
                    pass
            self._popup = None
            self._closing = False

        if popup and popup.winfo_exists():
            _fade(
                popup,
                1.0,
                0.0,
                120,
                12,
                on_step=lambda a: (
                    popup.attributes("-alpha", a) if popup.winfo_exists() else None
                ),
                on_done=lambda: self.after(10, _destroy),
            )
        else:
            self.after(10, _destroy)

    def _select(self, value: str) -> None:
        if self._variable:
            self._variable.set(value)
        self._current_label = value
        self.button.configure(text=self._label(value, False))
        self._close_popup()
        if self._command:
            self._command(value)

    def configure(self, **kwargs) -> None:
        self._values = kwargs.pop("values", self._values)
        self._colors = kwargs.pop("colors", self._colors)
        if kwargs:
            super().configure(**kwargs)

    def get(self) -> str:
        return self._variable.get() if self._variable else self._current_label

    def set(self, value: str) -> None:
        self._current_label = value
        if self._variable:
            self._variable.set(value)
        else:
            self.button.configure(text=self._label(value, False))

    def update_colors(self, colors: dict) -> None:
        self._colors = colors


class NyaaApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        self.settings = load_settings()

        self.title("NyaaTorrent")
        self.geometry("1400x900")
        self.minsize(1000, 700)
        self.configure(fg_color=("#F0F0F5", "#1A1A2E"))
        ctk.set_appearance_mode(self.settings["theme"])
        ctk.set_default_color_theme("dark-blue")

        self.font_title = ctk.CTkFont(family="Segoe UI", size=22, weight="bold")
        self.font_section = ctk.CTkFont(family="Segoe UI", size=14, weight="bold")
        self.font_body = ctk.CTkFont(family="Segoe UI", size=13)
        self.font_btn = ctk.CTkFont(family="Segoe UI", size=13, weight="bold")
        self.font_label = ctk.CTkFont(family="Segoe UI", size=11)

        self.active_downloads: dict[int, dict[str, Any]] = {}
        self.download_counter = 0
        self.result_widgets: list[ctk.CTkFrame] = []
        self.sort_ascending = self.settings["sort_ascending"]
        self._theme_transitioning = False

        self.categories = get_categories()
        self.category_names = get_categories_names()

        self._configure_grid()
        self._build_header()
        self._build_controls()
        self._build_results_header()
        self._build_results_frame()
        self._build_downloads_panel()
        self._build_bottom_bar()

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _configure_grid(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        for row, weight in enumerate([0, 0, 0, 1, 0, 0]):
            self.grid_rowconfigure(row, weight=weight)

    def _build_header(self) -> None:
        frame = ctk.CTkFrame(
            self, fg_color=COLORS["glass"], corner_radius=16, border_width=0
        )
        frame.grid(row=0, column=0, pady=(16, 8), padx=20, sticky="ew")
        ctk.CTkLabel(
            frame,
            text="⚡ NyaaTorrent",
            font=self.font_title,
            text_color=COLORS["primary"],
        ).pack(side="left", padx=20, pady=12)
        ctk.CTkLabel(
            frame,
            text="Anime Torrent Search",
            font=self.font_label,
            text_color=("#888888", "#888888"),
        ).pack(side="left", padx=(0, 16), pady=(14, 0))

    def _build_controls(self) -> None:
        frame = ctk.CTkFrame(
            self, fg_color=COLORS["glass"], corner_radius=16, border_width=0
        )
        frame.grid(row=1, column=0, pady=8, padx=20, sticky="ew")

        inner = ctk.CTkFrame(frame, fg_color="transparent")
        inner.pack(fill="x", padx=16, pady=12)

        self.keyword_entry = ctk.CTkEntry(
            inner,
            placeholder_text="Search anime, movies, music...",
            height=BTN_H,
            font=self.font_body,
            corner_radius=BTN_RADIUS,
            border_width=1,
            border_color=("#D1D5DB", "#3D3D5C"),
        )
        self.keyword_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.keyword_entry.bind("<Return>", lambda _: self._search())

        self.category_var = ctk.StringVar(value=self.settings["default_category"])
        self.category_dropdown = CustomDropdown(
            inner,
            values=list(self.category_names.values()),
            variable=self.category_var,
            command=self._update_subcategories,
            width=130,
            height=BTN_H,
            font=self.font_body,
            colors=DROPDOWN_COLORS,
        )
        self.category_dropdown.pack(side="left", padx=4)

        self.subcategory_var = ctk.StringVar(value=self.settings["default_subcategory"])
        self.subcategory_dropdown = CustomDropdown(
            inner,
            values=["All"],
            variable=self.subcategory_var,
            width=160,
            height=BTN_H,
            font=self.font_body,
            colors=DROPDOWN_COLORS,
        )
        self.subcategory_dropdown.pack(side="left", padx=4)
        self._update_subcategories(self.settings["default_category"])

        ctk.CTkButton(
            inner,
            text="Search",
            command=self._search,
            width=100,
            height=BTN_H,
            font=self.font_btn,
            fg_color=COLORS["primary"],
            hover_color=COLORS["p_hover"],
            corner_radius=BTN_RADIUS,
        ).pack(side="left", padx=(8, 0))

        self.limit_var = ctk.StringVar(value=self.settings["default_limit"])
        CustomDropdown(
            inner,
            values=LIMIT_OPTIONS,
            variable=self.limit_var,
            width=72,
            height=BTN_H,
            font=self.font_body,
            command=self._on_limit_change,
            colors=DROPDOWN_COLORS,
        ).pack(side="left", padx=(12, 4))

        self.sort_var = ctk.StringVar(value=self.settings["default_sort"])
        CustomDropdown(
            inner,
            values=SORT_OPTIONS,
            variable=self.sort_var,
            width=130,
            height=BTN_H,
            font=self.font_body,
            command=self._on_sort_change,
            colors=DROPDOWN_COLORS,
        ).pack(side="left", padx=4)

        self.sort_dir_btn = ctk.CTkButton(
            inner,
            text="▼",
            width=BTN_H,
            height=BTN_H,
            font=self.font_body,
            corner_radius=BTN_RADIUS,
            fg_color=("#E5E7EB", "#374151"),
            hover_color=("#D1D5DB", "#4B5563"),
            command=self._toggle_sort_direction,
        )
        self.sort_dir_btn.pack(side="left", padx=4)

        self.theme_btn = ctk.CTkButton(
            inner,
            text="☀" if self.settings["theme"] == "dark" else "☾",
            width=BTN_H,
            height=BTN_H,
            font=ctk.CTkFont(size=15),
            corner_radius=BTN_RADIUS,
            fg_color=COLORS["accent"],
            hover_color="#DB2777",
            command=self._toggle_theme,
        )
        self.theme_btn.pack(side="left", padx=4)

    def _build_results_header(self) -> None:
        frame = ctk.CTkFrame(self, fg_color="transparent")
        frame.grid(row=2, column=0, pady=(8, 2), padx=20, sticky="ew")
        ctk.CTkLabel(frame, text="Search Results", font=self.font_section).pack(
            side="left"
        )
        self.results_count = ctk.CTkLabel(
            frame,
            text="",
            font=self.font_label,
            text_color=("#888888", "#888888"),
        )
        self.results_count.pack(side="left", padx=(8, 0))

    def _build_results_frame(self) -> None:
        self.results_frame = ctk.CTkScrollableFrame(self, corner_radius=12)
        self.results_frame.grid(row=3, column=0, pady=(4, 8), padx=20, sticky="nsew")

    def _build_downloads_panel(self) -> None:
        panel = ctk.CTkFrame(self, fg_color=COLORS["glass"], corner_radius=16)
        panel.grid(row=4, column=0, pady=(0, 8), padx=20, sticky="ew")
        self.downloads_frame = panel

        header = ctk.CTkFrame(panel, fg_color="transparent")
        header.pack(fill="x", padx=16, pady=(10, 4))
        ctk.CTkLabel(
            header,
            text="Active Downloads",
            font=self.font_section,
            text_color=COLORS["primary"],
        ).pack(side="left")
        self.downloads_count = ctk.CTkLabel(
            header,
            text="(0)",
            font=self.font_label,
            text_color=("#888888", "#888888"),
        )
        self.downloads_count.pack(side="left", padx=(8, 0))

        self.downloads_scroll = ctk.CTkScrollableFrame(
            panel, height=120, corner_radius=8, fg_color="transparent"
        )
        self.downloads_scroll.pack(fill="x", padx=10, pady=(0, 10), expand=True)

        self.empty_label = ctk.CTkLabel(
            self.downloads_scroll,
            text="No active downloads",
            font=self.font_label,
            text_color=("#888888", "#888888"),
        )
        self.empty_label.pack(pady=16)

    def _build_bottom_bar(self) -> None:
        frame = ctk.CTkFrame(
            self, fg_color=COLORS["glass"], corner_radius=16, border_width=0
        )
        frame.grid(row=5, column=0, pady=(0, 16), padx=20, sticky="ew")

        inner = ctk.CTkFrame(frame, fg_color="transparent")
        inner.pack(fill="x", padx=16, pady=10)

        ctk.CTkLabel(
            inner,
            text="Save to",
            font=self.font_body,
            text_color=("#444444", "#AAAAAA"),
        ).pack(side="left", padx=(0, 10))

        self.path_entry = ctk.CTkEntry(
            inner,
            placeholder_text="Choose download folder...",
            height=BTN_H,
            font=self.font_body,
            corner_radius=BTN_RADIUS,
            border_width=1,
            border_color=("#D1D5DB", "#3D3D5C"),
        )
        self.path_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.path_entry.insert(0, self.settings["download_path"])
        self.path_entry.bind("<FocusOut>", lambda _: self._save_path())

        ctk.CTkButton(
            inner,
            text="Browse",
            command=self._browse,
            width=90,
            height=BTN_H,
            font=self.font_btn,
            fg_color=("#6B7280", "#4B5563"),
            hover_color=("#4B5563", "#6B7280"),
            corner_radius=BTN_RADIUS,
        ).pack(side="left")

    # ------------------------------------------------------------------ theme

    def _toggle_theme(self) -> None:
        if self._theme_transitioning:
            return
        self._theme_transitioning = True
        current = ctk.get_appearance_mode()
        new_mode = "light" if current == "Dark" else "dark"
        if _PIL_AVAILABLE:
            self._theme_crossfade(new_mode)
        else:
            self._theme_instant(new_mode)

    def _theme_instant(self, new_mode: str) -> None:
        geo = self.wm_geometry()
        ctk.set_appearance_mode(new_mode)
        self.theme_btn.configure(text="☀" if new_mode == "dark" else "☾")
        self.settings["theme"] = new_mode
        save_settings(self.settings)
        self.after(1, lambda: self.wm_geometry(geo))
        self._theme_transitioning = False

    def _theme_crossfade(self, new_mode: str) -> None:
        self.update_idletasks()
        geo = self.wm_geometry()
        x, y = self.winfo_rootx(), self.winfo_rooty()
        w, h = self.winfo_width(), self.winfo_height()
        try:
            shot = ImageGrab.grab(bbox=(x, y, x + w, y + h))
        except Exception:
            self._theme_instant(new_mode)
            return

        ctk.set_appearance_mode(new_mode)
        self.theme_btn.configure(text="☀" if new_mode == "dark" else "☾")
        self.settings["theme"] = new_mode
        save_settings(self.settings)
        self.after(1, lambda: self.wm_geometry(geo))
        self.update_idletasks()

        overlay = tk.Toplevel(self)
        overlay.overrideredirect(True)
        overlay.attributes("-topmost", True)
        overlay.geometry(f"{w}x{h}+{x}+{y}")
        overlay.attributes("-alpha", 1.0)

        tk_img = ImageTk.PhotoImage(shot)
        canvas = tk.Canvas(overlay, width=w, height=h, highlightthickness=0, bd=0)
        canvas.pack()
        canvas.create_image(0, 0, anchor="nw", image=tk_img)
        canvas.image = tk_img

        def _done() -> None:
            try:
                overlay.destroy()
            except Exception:
                pass
            self._theme_transitioning = False

        _fade(
            self,
            1.0,
            0.0,
            300,
            20,
            on_step=lambda a: (
                overlay.attributes("-alpha", a) if overlay.winfo_exists() else None
            ),
            on_done=_done,
        )

    # --------------------------------------------------------------- helpers

    def _resolve_category(self, cat_name: str) -> tuple[Any, Any]:
        key = _name_to_key(self.category_names, cat_name)
        return key, self.categories[key]

    def _update_subcategories(self, category_name: str) -> None:
        _, cat_id = self._resolve_category(category_name)
        subs = get_subcategories(cat_id) or {}
        sub_names = list(subs.values()) or ["All"]
        self.subcategory_dropdown.configure(values=sub_names)
        current = self.subcategory_var.get()
        self.subcategory_var.set(current if current in sub_names else sub_names[0])
        self.settings.update(
            default_category=category_name,
            default_subcategory=self.subcategory_var.get(),
        )
        save_settings(self.settings)

    def _on_limit_change(self, _value: str) -> None:
        self.settings["default_limit"] = self.limit_var.get()
        save_settings(self.settings)

    def _on_sort_change(self, _value: str) -> None:
        self.settings["default_sort"] = self.sort_var.get()
        save_settings(self.settings)

    def _toggle_sort_direction(self) -> None:
        self.sort_ascending = not self.sort_ascending
        self.sort_dir_btn.configure(text="▲" if self.sort_ascending else "▼")
        self.settings["sort_ascending"] = self.sort_ascending
        save_settings(self.settings)

    # --------------------------------------------------------------- search

    def _search(self) -> None:
        threading.Thread(target=self._do_search, daemon=True).start()

    def _clear_results(self) -> None:
        # FIX #3: only ever called via self.after() — runs on main thread
        for w in self.result_widgets:
            try:
                w.pack_forget()
                w.destroy()
            except Exception:
                pass
        self.result_widgets.clear()

    def _sort_results(self, results: list, sort_by: str) -> list:
        reverse = not self.sort_ascending
        if sort_by.startswith("Size"):
            return sorted(
                results,
                key=lambda r: parse_size_mib(getattr(r, "size", "")),
                reverse=reverse,
            )
        if sort_by.startswith("Seeders"):
            return sorted(
                results,
                key=lambda r: safe_int(getattr(r, "seeders", 0)),
                reverse=reverse,
            )
        if sort_by.startswith("Leechers"):
            return sorted(
                results,
                key=lambda r: safe_int(getattr(r, "leechers", 0)),
                reverse=reverse,
            )
        return results

    def _do_search(self) -> None:
        # FIX #3: schedule clear on main thread, not directly from worker thread
        self.after(0, self._clear_results)
        keyword = self.keyword_entry.get()
        cat_name = self.category_var.get()
        _, cat_id = self._resolve_category(cat_name)
        sub_id = _sub_id_for_name(cat_id, self.subcategory_var.get())
        try:
            limit = int(self.limit_var.get())
            results = search_by_category(cat_id, sub_id, keyword, limit=limit)
            if not results:
                return
            results = self._sort_results(results, self.sort_var.get())
            self.after(0, lambda: self._display_results(results))
        except Exception:
            pass

    def _display_results(self, results: list) -> None:
        self.results_count.configure(text=f"{len(results)} results")
        self.after(30, lambda: self._create_result_cards(results))

    def _make_badge(self, parent, text: str, color: str) -> ctk.CTkLabel:
        return ctk.CTkLabel(
            parent,
            text=text,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            fg_color=color,
            corner_radius=10,
            text_color="white",
            padx=8,
            pady=2,
        )

    def _create_result_cards(self, results: list) -> None:
        is_dark = ctk.get_appearance_mode() == "Dark"
        # FIX #5: plain hex strings for animation; COLORS["glass"] tuple restored at end
        final_hex = "#2D2D44" if is_dark else "#FFFFFF"
        bg_hex = "#1A1A2E" if is_dark else "#F0F0F5"

        for i, r in enumerate(results):
            card = ctk.CTkFrame(
                self.results_frame, corner_radius=14, fg_color=final_hex
            )
            card.pack(fill="x", pady=5, padx=6)

            top = ctk.CTkFrame(card, fg_color="transparent")
            top.pack(fill="x", padx=14, pady=(10, 4))

            ctk.CTkLabel(
                top,
                text=truncate(r.name, 120),
                font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                anchor="w",
                wraplength=1080,
            ).pack(side="left", fill="x", expand=True)

            magnet = getattr(r, "magnet", "")
            ctk.CTkButton(
                top,
                text="Download",
                width=96,
                height=30,
                font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
                fg_color=COLORS["secondary"],
                hover_color="#059669",
                corner_radius=15,
                command=lambda m=magnet, n=r.name: self._download(m, n),
            ).pack(side="right", padx=(12, 0))

            stats = ctk.CTkFrame(card, fg_color="transparent")
            stats.pack(fill="x", padx=14, pady=(0, 10))

            self._make_badge(
                stats, getattr(r, "size", "Unknown"), COLORS["accent"]
            ).pack(side="left", padx=(0, 6))
            self._make_badge(
                stats, f"▲ {getattr(r, 'seeders', 0)}", COLORS["secondary"]
            ).pack(side="left", padx=(0, 6))
            self._make_badge(
                stats, f"▼ {getattr(r, 'leechers', 0)}", COLORS["warning"]
            ).pack(side="left", padx=(0, 6))

            category = getattr(r, "category", "")
            if category:
                ctk.CTkLabel(
                    stats,
                    text=category,
                    font=ctk.CTkFont(family="Segoe UI", size=11),
                    text_color=("#888888", "#888888"),
                ).pack(side="left", padx=(4, 0))

            self.result_widgets.append(card)
            stagger = min(i, 10) * 40
            self._fade_in_card(card, bg_hex=bg_hex, final_hex=final_hex, delay=stagger)

    def _fade_in_card(
        self, card: ctk.CTkFrame, bg_hex: str, final_hex: str, delay: int = 0
    ) -> None:
        # FIX #4: only change fg_color — never touch pack_configure so scrollframe stays stable
        # FIX #5: restore COLORS["glass"] tuple at end so theme switching works post-animation
        bg_rgb = CustomDropdown._hex_to_rgb(bg_hex)
        final_rgb = CustomDropdown._hex_to_rgb(final_hex)
        STEPS = 14
        card.configure(fg_color=bg_hex)

        def _tick(step: int) -> None:
            if not card.winfo_exists():
                return
            if step > STEPS:
                card.configure(fg_color=COLORS["glass"])
                return
            t = _ease_out(step / STEPS)
            mixed = tuple(
                int(bg_rgb[i] + (final_rgb[i] - bg_rgb[i]) * t) for i in range(3)
            )
            card.configure(fg_color=f"#{mixed[0]:02x}{mixed[1]:02x}{mixed[2]:02x}")
            card.after(12, lambda: _tick(step + 1))

        card.after(delay, lambda: _tick(0))

    # ------------------------------------------------------------ downloads

    def _download(self, magnet: str, name: str) -> None:
        if not magnet:
            messagebox.showerror("Error", "No magnet link available")
            return
        if any(dl.get("magnet") == magnet for dl in self.active_downloads.values()):
            return
        path = self.path_entry.get()
        try:
            os.makedirs(path, exist_ok=True)
        except Exception as exc:
            messagebox.showerror("Error", f"Cannot create folder: {exc}")
            return
        self._save_path()
        self._start_download(magnet, path, name)

    def _start_download(self, magnet: str, path: str, name: str) -> None:
        self.empty_label.pack_forget()
        self.download_counter += 1
        dl_id = self.download_counter
        manager = DownloadManager()

        # FIX #6: rounded outer card (corner_radius=14), all inner frames transparent
        # — no nested coloured boxes overlapping inside the card
        item = ctk.CTkFrame(
            self.downloads_scroll, fg_color=COLORS["glass"], corner_radius=14
        )
        item.pack(fill="x", pady=4, padx=4)

        top = ctk.CTkFrame(item, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(10, 4))

        ctk.CTkLabel(
            top,
            text=truncate(name, 50),
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        stop_btn = ctk.CTkButton(
            top,
            text="Stop",
            width=52,
            height=26,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            fg_color=COLORS["danger"],
            hover_color="#B91C1C",
            corner_radius=13,
        )
        stop_btn.pack(side="right", padx=(8, 0))

        status_lbl = ctk.CTkLabel(
            top,
            text="Fetching metadata...",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=COLORS["warning"],
        )
        status_lbl.pack(side="right", padx=(8, 0))

        prog_row = ctk.CTkFrame(item, fg_color="transparent")
        prog_row.pack(fill="x", padx=14, pady=(0, 10))

        prog_bar = ctk.CTkProgressBar(
            prog_row, height=6, corner_radius=3, progress_color=COLORS["primary"]
        )
        prog_bar.set(0)
        prog_bar.pack(side="left", fill="x", expand=True)

        prog_text = ctk.CTkLabel(
            prog_row,
            text="0%",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=("#888888", "#888888"),
            width=42,
        )
        prog_text.pack(side="right", padx=(8, 0))

        self.active_downloads[dl_id] = {
            "frame": item,
            "status_label": status_lbl,
            "progress_bar": prog_bar,
            "progress_text": prog_text,
            "stop_btn": stop_btn,
            "manager": manager,
            "name": name,
            "magnet": magnet,
        }
        self._update_downloads_count()

        def stop_download() -> None:
            manager.cancel()
            stop_btn.configure(state="disabled", text="✓")
            self.after(
                0,
                lambda: status_lbl.configure(
                    text="Stopping...", text_color=COLORS["danger"]
                ),
            )

        stop_btn.configure(command=stop_download)

        def update_progress(data: dict) -> None:
            if dl_id not in self.active_downloads:
                return
            status = data.get("status")
            if status == "fetching_metadata":
                self.after(
                    0,
                    lambda: status_lbl.configure(
                        text="Fetching metadata...", text_color=COLORS["warning"]
                    ),
                )
            elif status == "downloading":
                pct = data["progress"]
                info = (
                    f"{data['speed']:.1f} MB/s  ·  {data['peers']} peers  ·  "
                    f"ETA {data['eta']}  ·  {data['downloaded']:.1f}/{data['total']:.1f} MB"
                )
                self.after(
                    0,
                    lambda p=pct, i=info: (
                        prog_bar.set(p / 100),
                        prog_text.configure(text=f"{p:.1f}%"),
                        status_lbl.configure(text=i, text_color=COLORS["primary"]),
                    ),
                )
            elif status == "complete":
                self.after(
                    0,
                    lambda: (
                        stop_btn.configure(state="disabled", text="✓"),
                        prog_bar.set(1),
                        prog_text.configure(text="100%"),
                        status_lbl.configure(
                            text="Complete", text_color=COLORS["secondary"]
                        ),
                        self._remove_download_item(dl_id, delay=5000),
                    ),
                )

        def do_download() -> None:
            try:
                manager.download(
                    magnet, path, timeout=600, progress_callback=update_progress
                )
            except Exception as exc:
                error_msg = str(exc)
                cancelled = "cancelled" in error_msg.lower()

                def _handle() -> None:
                    if dl_id not in self.active_downloads:
                        return
                    if cancelled:
                        status_lbl.configure(
                            text="Cancelled", text_color=COLORS["danger"]
                        )
                        stop_btn.configure(state="disabled", text="✓")
                    else:
                        status_lbl.configure(
                            text=f"Error: {truncate(error_msg, 40)}",
                            text_color=COLORS["danger"],
                        )
                    self._remove_download_item(
                        dl_id, delay=3000 if cancelled else 10000
                    )

                self.after(0, _handle)

        threading.Thread(target=do_download, daemon=True).start()

    def _update_downloads_count(self) -> None:
        count = len(self.active_downloads)
        self.downloads_count.configure(text=f"({count})")
        if count == 0:
            self.empty_label.pack(pady=16)
        else:
            self.empty_label.pack_forget()

    def _remove_download_item(self, dl_id: int, delay: int = 0) -> None:
        def _remove() -> None:
            dl = self.active_downloads.pop(dl_id, None)
            if dl:
                try:
                    dl["frame"].pack_forget()
                    dl["frame"].destroy()
                except Exception:
                    pass
            self._update_downloads_count()

        if delay:
            self.after(delay, _remove)
        else:
            _remove()

    def _save_path(self) -> None:
        path = self.path_entry.get().strip()
        if path and path != self.settings.get("download_path"):
            self.settings["download_path"] = path
            save_settings(self.settings)

    def _browse(self) -> None:
        folder = filedialog.askdirectory()
        if folder:
            self.path_entry.delete(0, "end")
            self.path_entry.insert(0, folder)
            self._save_path()

    def _on_close(self) -> None:
        self.settings.update(
            theme=ctk.get_appearance_mode().lower(),
            default_category=self.category_var.get(),
            default_subcategory=self.subcategory_var.get(),
            default_limit=self.limit_var.get(),
            default_sort=self.sort_var.get(),
            sort_ascending=self.sort_ascending,
            download_path=self.path_entry.get(),
        )
        save_settings(self.settings)
        self.destroy()

    def report_callback_exception(self, exc_type, exc_val, exc_tb) -> None:
        traceback.print_exception(exc_type, exc_val, exc_tb)


if __name__ == "__main__":
    app = NyaaApp()
    app.mainloop()
