import _tkinter
import json
import os
import re
import threading
from tkinter import filedialog, messagebox

import customtkinter as ctk

from project.category_handler import (
    get_categories,
    get_categories_names,
    get_subcategories,
)
from project.downloader import DownloadManager, download_by_magnet
from project.nyaasi_handler import search_by_category

SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".nyaatorrent_settings.json")

DEFAULT_SETTINGS = {
    "theme": "dark",
    "default_category": "Anime",
    "default_subcategory": "English-translated",
    "default_limit": "20",
    "default_sort": "Default",
    "sort_ascending": False,
    "download_path": os.path.join(os.path.expanduser("~"), "Downloads"),
}


def _load_settings():
    """Load user settings from file."""
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r") as f:
                return {**DEFAULT_SETTINGS, **json.load(f)}
        except:
            return DEFAULT_SETTINGS
    return DEFAULT_SETTINGS


def _save_settings(settings):
    """Save user settings to file."""
    try:
        with open(SETTINGS_FILE, "w") as f:
            json.dump(settings, f, indent=2)
    except:
        pass


def _parse_size(size_str: str) -> float:
    """Convert size string like '1.2 GiB' to MB for sorting."""
    if not size_str:
        return 0
    # Normalize non-breaking spaces and lowercase for robust matching
    normalized = str(size_str).replace("\xa0", " ").strip()
    units = {
        "kib": 1 / 1024,
        "mib": 1,
        "gib": 1024,
        "tib": 1024 * 1024,
        "kb": 1 / 1024,
        "mb": 1,
        "gb": 1024,
        "tb": 1024 * 1024,
        "b": 1 / (1024 * 1024),
    }
    match = re.match(r"([\d.]+)\s*(\w+)", normalized)
    if match:
        val, unit = float(match.group(1)), match.group(2).lower()
        return val * units.get(unit, 1)
    return 0


class CustomDropdown(ctk.CTkFrame):
    """A themed dropdown menu with rounded corners and no native border."""

    def __init__(
        self,
        master,
        values=None,
        variable=None,
        command=None,
        width=140,
        height=36,
        font=None,
        colors=None,
        **kwargs,
    ):
        super().__init__(master, fg_color="transparent", **kwargs)
        self._values = values or []
        self._variable = variable
        self._command = command
        self._width = width
        self._height = height
        self._font = font or ctk.CTkFont(family="Segoe UI", size=12)
        self._colors = colors or {
            "primary": "#6366F1",
            "primary_hover": "#4F46E5",
            "menu_bg": ("#FFFFFF", "#2D2D44"),
            "item_hover": ("#E8E8E8", "#3D3D5C"),
            "text": ("#000000", "#FFFFFF"),
        }
        self._popup = None
        self._option_buttons = []

        # Main button - text includes arrow with spacing
        current = (
            self._variable.get()
            if self._variable
            else (self._values[0] if self._values else "")
        )
        display_text = f"{current}   ⌄"
        self.button = ctk.CTkButton(
            self,
            text=display_text,
            width=width,
            height=height,
            font=self._font,
            corner_radius=height // 2,
            fg_color=self._colors["primary"],
            hover_color=self._colors["primary_hover"],
            command=self._toggle_popup,
        )
        self.button.pack()

        if self._variable:
            self._variable.trace_add("write", self._on_var_change)

    def _on_var_change(self, *args):
        try:
            val = self._variable.get()
            self.button.configure(text=f"{val}   ⌄")
        except Exception:
            pass

    def _bind_smooth_hover(self, frame, label, normal_color, hover_color, text_color):
        """Bind smooth hover color transition to a frame."""
        is_dark = ctk.get_appearance_mode() == "Dark"

        # Parse hex colors to RGB
        def hex_to_rgb(hex_color):
            hex_color = hex_color.lstrip("#")
            return tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))

        def rgb_to_hex(rgb):
            return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"

        def interpolate_color(start_rgb, end_rgb, factor):
            return tuple(
                int(start_rgb[i] + (end_rgb[i] - start_rgb[i]) * factor)
                for i in range(3)
            )

        hover_rgb = hex_to_rgb(hover_color.lstrip("#"))
        normal_rgb = (45, 45, 68) if is_dark else (232, 232, 232)

        def animate_in(step=0):
            if step > 10:
                frame.configure(fg_color=hover_color)
                return
            factor = step / 10
            color = rgb_to_hex(interpolate_color(normal_rgb, hover_rgb, factor))
            frame.configure(fg_color=color)
            frame.after(8, lambda: animate_in(step + 1))

        def animate_out(step=0):
            if step > 10:
                frame.configure(fg_color="transparent")
                return
            factor = 1 - (step / 10)
            color = rgb_to_hex(interpolate_color(normal_rgb, hover_rgb, factor))
            frame.configure(fg_color=color)
            frame.after(8, lambda: animate_out(step + 1))

        frame.bind("<Enter>", lambda e: animate_in(0))
        frame.bind("<Leave>", lambda e: animate_out(0))

    def _toggle_popup(self):
        if self._popup and self._popup.winfo_exists():
            self._close_popup()
        else:
            self._open_popup()

    def _open_popup(self):
        # Get current theme
        is_dark = ctk.get_appearance_mode() == "Dark"
        bg_color = self._colors["menu_bg"][1] if is_dark else self._colors["menu_bg"][0]
        text_color = self._colors["text"][1] if is_dark else self._colors["text"][0]
        hover_color = (
            self._colors["item_hover"][1] if is_dark else self._colors["item_hover"][0]
        )

        # Position below the button
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self._height + 4

        self._popup = ctk.CTkToplevel(self)
        self._popup.overrideredirect(True)
        self._popup.attributes("-topmost", True)
        self._popup.configure(fg_color=bg_color)

        # Container with rounded corners
        container = ctk.CTkFrame(
            self._popup,
            fg_color=bg_color,
            corner_radius=12,
            border_width=0,
        )
        container.pack(fill="both", expand=True, padx=4, pady=4)

        self._option_buttons = []
        for value in self._values:
            # Use frame + label for smooth hover animation
            item = ctk.CTkFrame(
                container,
                fg_color="transparent",
                corner_radius=6,
                height=28,
            )
            item.pack(fill="x", padx=4, pady=1)
            item.pack_propagate(False)

            lbl = ctk.CTkLabel(
                item,
                text=value,
                font=self._font,
                text_color=text_color,
                fg_color="transparent",
                anchor="w",
            )
            lbl.pack(fill="both", expand=True, padx=8)

            # Smooth hover animation
            self._bind_smooth_hover(item, lbl, "transparent", hover_color, text_color)

            # Make clickable
            for widget in (item, lbl):
                widget.bind("<Button-1>", lambda e, v=value: self._select(v))
            self._option_buttons.append(item)

        # Size and position popup
        popup_width = self._width + 16
        popup_height = len(self._values) * 30 + 16
        self._popup.geometry(f"{popup_width}x{popup_height}+{x}+{y}")

        # Close when clicking outside
        self._popup.bind("<FocusOut>", lambda e: self._close_popup())
        self._popup.focus_set()

        # Also close when clicking anywhere in the main window
        def check_click_outside(event):
            if self._popup and self._popup.winfo_exists():
                popup_x = self._popup.winfo_rootx()
                popup_y = self._popup.winfo_rooty()
                popup_w = self._popup.winfo_width()
                popup_h = self._popup.winfo_height()
                if not (
                    popup_x <= event.x_root <= popup_x + popup_w
                    and popup_y <= event.y_root <= popup_y + popup_h
                ):
                    self._close_popup()

        self.winfo_toplevel().bind("<Button-1>", check_click_outside, add="+")

    def _close_popup(self):
        if self._popup and self._popup.winfo_exists():
            try:
                self._popup.destroy()
            except Exception:
                pass
        self._popup = None

    def _select(self, value):
        if self._variable:
            self._variable.set(value)
        self.button.configure(text=f"{value}   ⌄")
        self._close_popup()
        if self._command:
            self._command(value)

    def configure(self, **kwargs):
        if "values" in kwargs:
            self._values = kwargs.pop("values")
        if "colors" in kwargs:
            self._colors = kwargs.pop("colors")
        if kwargs:
            super().configure(**kwargs)

    def get(self):
        return self._variable.get() if self._variable else self.button.cget("text")

    def set(self, value):
        if self._variable:
            self._variable.set(value)
        self.button.configure(text=f"{value}   ⌄")

    def update_colors(self, colors):
        """Update colors when theme changes."""
        self._colors = colors


class NyaaApp(ctk.CTk):
    def report_callback_exception(self, exc, val, tb):
        """Suppress harmless CustomTkinter resize/destroy rendering glitches."""
        msg = str(val)
        if isinstance(val, _tkinter.TclError) and "invalid command name" in msg:
            return  # Widget was destroyed mid-render, safe to ignore
        # Log other exceptions normally
        import traceback

        traceback.print_exception(exc, val, tb)

    def __init__(self):
        super().__init__()

        # Load settings
        self.settings = _load_settings()

        self.title("⚡ NyaaTorrent")
        self.geometry("1400x900")
        self.minsize(1000, 700)
        self.configure(fg_color=("#F0F0F5", "#1A1A2E"))
        ctk.set_appearance_mode(self.settings["theme"])
        ctk.set_default_color_theme("dark-blue")

        # Modern color palette
        self.colors = {
            "primary": "#6366F1",
            "secondary": "#10B981",
            "accent": "#EC4899",
            "danger": "#EF4444",
            "warning": "#F59E0B",
            "glass": ("#FFFFFF", "#2D2D44"),
        }

        # Colors for the custom dropdown widget
        self.dropdown_colors = {
            "primary": "#6366F1",
            "primary_hover": "#4F46E5",
            "menu_bg": ("#FFFFFF", "#2D2D44"),
            "item_hover": ("#E8E8E8", "#3D3D5C"),
            "text": ("#000000", "#FFFFFF"),
        }

        # Modern fonts
        self.font_title = ctk.CTkFont(family="Segoe UI", size=32, weight="bold")
        self.font_header = ctk.CTkFont(family="Segoe UI", size=16, weight="bold")
        self.font_body = ctk.CTkFont(family="Segoe UI", size=12)
        self.font_small = ctk.CTkFont(family="Segoe UI", size=11)

        # Track active downloads
        self.active_downloads = {}
        self.download_counter = 0

        # Main container
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=0)
        self.grid_rowconfigure(2, weight=0)
        self.grid_rowconfigure(3, weight=1)
        self.grid_rowconfigure(4, weight=0)  # Downloads (collapsible)
        self.grid_rowconfigure(5, weight=0)  # Bottom
        self.grid_rowconfigure(6, weight=0)  # Status

        # Header
        self.header_frame = ctk.CTkFrame(
            self, fg_color=self.colors["glass"], corner_radius=20, border_width=0
        )
        self.header_frame.grid(row=0, column=0, pady=(20, 10), padx=25, sticky="ew")

        self.title_label = ctk.CTkLabel(
            self.header_frame,
            text="⚡ NyaaTorrent",
            font=self.font_title,
            text_color=self.colors["primary"],
        )
        self.title_label.pack(side="left", padx=20, pady=15)

        self.subtitle_label = ctk.CTkLabel(
            self.header_frame,
            text="Anime Torrent Search",
            font=self.font_body,
            text_color=("#666666", "#888888"),
        )
        self.subtitle_label.pack(side="left", padx=(0, 20), pady=(10, 0))

        # Search controls
        self.controls_frame = ctk.CTkFrame(
            self, fg_color=self.colors["glass"], corner_radius=25, border_width=0
        )
        self.controls_frame.grid(row=1, column=0, pady=15, padx=25, sticky="ew")
        self.controls_frame.grid_columnconfigure(0, weight=1)

        # Search input
        self.search_container = ctk.CTkFrame(
            self.controls_frame, fg_color="transparent"
        )
        self.search_container.pack(
            side="left", padx=15, pady=15, fill="both", expand=True
        )

        self.keyword_entry = ctk.CTkEntry(
            self.search_container,
            placeholder_text="🔍  Search anime, movies, music...",
            height=42,
            font=self.font_body,
            corner_radius=21,
            border_width=2,
            border_color=("#D1D5DB", "#4B5563"),
        )
        self.keyword_entry.pack(fill="x", expand=True)
        self.keyword_entry.bind("<Return>", lambda e: self._search())

        # Filters
        self.filters_frame = ctk.CTkFrame(self.controls_frame, fg_color="transparent")
        self.filters_frame.pack(side="left", padx=10, pady=15)

        # Category dropdown
        self.categories = get_categories()
        self.category_names = get_categories_names()
        self.category_var = ctk.StringVar(value=self.settings["default_category"])
        self.category_dropdown = CustomDropdown(
            self.filters_frame,
            values=list(self.category_names.values()),
            variable=self.category_var,
            command=self._update_subcategories,
            width=130,
            height=36,
            font=self.font_body,
            colors=self.dropdown_colors,
        )
        self.category_dropdown.pack(side="left", padx=4)

        # Subcategory dropdown
        self.subcategory_var = ctk.StringVar(value=self.settings["default_subcategory"])
        self.subcategory_dropdown = CustomDropdown(
            self.filters_frame,
            values=["All"],
            variable=self.subcategory_var,
            width=160,
            height=36,
            font=self.font_body,
            colors=self.dropdown_colors,
        )
        self.subcategory_dropdown.pack(side="left", padx=4)
        self._update_subcategories(self.settings["default_category"])

        # Search button
        self.search_btn = ctk.CTkButton(
            self.controls_frame,
            text="🔎  Search",
            command=self._search,
            width=110,
            height=40,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            fg_color=self.colors["primary"],
            hover_color="#4F46E5",
            corner_radius=20,
        )
        self.search_btn.pack(side="left", padx=12)

        # Options
        self.options_frame = ctk.CTkFrame(self.controls_frame, fg_color="transparent")
        self.options_frame.pack(side="right", padx=15, fill="y")

        # Limit dropdown
        self.limit_var = ctk.StringVar(value=self.settings["default_limit"])
        self.limit_dropdown = CustomDropdown(
            self.options_frame,
            values=["10", "20", "50", "100"],
            variable=self.limit_var,
            width=70,
            height=34,
            font=self.font_small,
            command=self._on_limit_change,
            colors=self.dropdown_colors,
        )
        self.limit_dropdown.pack(side="left", padx=4)

        # Sort dropdown
        self.sort_var = ctk.StringVar(value=self.settings["default_sort"])
        self.sort_dropdown = CustomDropdown(
            self.options_frame,
            values=["Default", "Size ↑↓", "Seeders ↑↓", "Leechers ↑↓"],
            variable=self.sort_var,
            width=110,
            height=34,
            font=self.font_small,
            command=self._on_sort_change,
            colors=self.dropdown_colors,
        )
        self.sort_dropdown.pack(side="left", padx=4)

        # Sort direction
        self.sort_ascending = self.settings["sort_ascending"]
        self.sort_dir_btn = ctk.CTkButton(
            self.options_frame,
            text="▼",
            width=34,
            height=34,
            font=self.font_body,
            corner_radius=17,
            fg_color=("#E5E7EB", "#374151"),
            hover_color=("#D1D5DB", "#4B5563"),
            command=self._toggle_sort_direction,
        )
        self.sort_dir_btn.pack(side="left", padx=4)

        # Theme toggle
        is_dark = self.settings["theme"] == "dark"
        self.theme_btn = ctk.CTkButton(
            self.options_frame,
            text="☀" if is_dark else "☾",
            width=36,
            height=36,
            font=ctk.CTkFont(size=16),
            corner_radius=18,
            fg_color=self.colors["accent"],
            hover_color="#DB2777",
            command=self._toggle_theme,
        )
        self.theme_btn.pack(side="left", padx=4)

        # Results header
        self.results_header = ctk.CTkFrame(self, fg_color="transparent")
        self.results_header.grid(row=2, column=0, pady=(5, 0), padx=20, sticky="ew")

        self.results_title = ctk.CTkLabel(
            self.results_header, text="📋 Search Results", font=self.font_header
        )
        self.results_title.pack(side="left")

        self.results_count = ctk.CTkLabel(
            self.results_header, text="", font=self.font_small, text_color="gray"
        )
        self.results_count.pack(side="left", padx=(10, 0))

        # Results frame
        self.results_frame = ctk.CTkScrollableFrame(self, height=380, corner_radius=12)
        self.results_frame.grid(row=3, column=0, pady=10, padx=20, sticky="nsew")

        self.result_widgets = []

        # Downloads panel - collapsible frame for active downloads
        self.downloads_frame = ctk.CTkFrame(
            self, fg_color=self.colors["glass"], corner_radius=16
        )
        self.downloads_frame.grid(row=4, column=0, pady=(0, 10), padx=20, sticky="ew")
        # Always visible

        self.downloads_header = ctk.CTkFrame(
            self.downloads_frame, fg_color="transparent"
        )
        self.downloads_header.pack(fill="x", padx=15, pady=(10, 5))

        self.downloads_label = ctk.CTkLabel(
            self.downloads_header,
            text="⬇ Active Downloads",
            font=self.font_header,
            text_color=self.colors["primary"],
        )
        self.downloads_label.pack(side="left")

        self.downloads_count = ctk.CTkLabel(
            self.downloads_header,
            text="(0)",
            font=self.font_small,
            text_color="gray",
        )
        self.downloads_count.pack(side="left", padx=(10, 0))

        # Scrollable area for download items
        self.downloads_scroll = ctk.CTkScrollableFrame(
            self.downloads_frame, height=120, corner_radius=8, fg_color="transparent"
        )
        self.downloads_scroll.pack(fill="x", padx=10, pady=(0, 10), expand=True)

        # Empty state message
        self.empty_label = ctk.CTkLabel(
            self.downloads_scroll,
            text="No active downloads",
            font=self.font_small,
            text_color="gray",
        )
        self.empty_label.pack(pady=20)

        # Bottom frame
        self.bottom_frame = ctk.CTkFrame(
            self, fg_color=self.colors["glass"], corner_radius=20, border_width=0
        )
        self.bottom_frame.grid(row=5, column=0, pady=(10, 20), padx=25, sticky="ew")

        self.path_label = ctk.CTkLabel(
            self.bottom_frame, text="📁 Save to", font=self.font_body
        )
        self.path_label.pack(side="left", padx=(20, 10), pady=15)

        self.path_entry = ctk.CTkEntry(
            self.bottom_frame,
            placeholder_text="Choose download folder...",
            width=400,
            height=38,
            font=self.font_body,
            corner_radius=19,
            border_width=2,
            border_color=("#D1D5DB", "#4B5563"),
        )
        self.path_entry.pack(side="left", padx=5, fill="x", expand=True)
        self.path_entry.insert(0, self.settings["download_path"])
        self.path_entry.bind("<FocusOut>", lambda e: self._save_path())

        self.browse_btn = ctk.CTkButton(
            self.bottom_frame,
            text="📂 Browse",
            command=self._browse,
            width=100,
            height=38,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            fg_color=("#6B7280", "#4B5563"),
            hover_color=("#4B5563", "#6B7280"),
            corner_radius=19,
        )
        self.browse_btn.pack(side="left", padx=(10, 20))

        # Status bar
        self.status_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.status_frame.grid(row=6, column=0, pady=(0, 15), padx=25, sticky="ew")

        self.status_label = ctk.CTkLabel(
            self.status_frame,
            text="✓ Ready to search",
            font=ctk.CTkFont(family="Segoe UI", size=14),
            text_color=self.colors["secondary"],
        )
        self.status_label.pack(side="left")

        self.progress_bar = ctk.CTkProgressBar(
            self.status_frame,
            width=220,
            height=6,
            corner_radius=3,
            progress_color=self.colors["primary"],
        )
        self.progress_bar.set(0)
        self.progress_bar.pack(side="right", padx=10)
        self.progress_bar.pack_forget()

        # Save all settings when the window is closed
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _on_close(self):
        """Persist all current settings before exiting."""
        self.settings["download_path"] = self.path_entry.get().strip()
        self.settings["default_category"] = self.category_var.get()
        self.settings["default_subcategory"] = self.subcategory_var.get()
        self.settings["default_limit"] = self.limit_var.get()
        self.settings["default_sort"] = self.sort_var.get()
        self.settings["sort_ascending"] = self.sort_ascending
        self.settings["theme"] = ctk.get_appearance_mode().lower()
        _save_settings(self.settings)
        self.destroy()

    def _update_subcategories(self, category_name):
        cat_key = list(self.category_names.keys())[
            list(self.category_names.values()).index(category_name)
        ]
        cat_id = self.categories[cat_key]
        subs = get_subcategories(cat_id)
        sub_names = list(subs.values()) if subs else ["All"]
        self.subcategory_dropdown.configure(values=sub_names)
        if sub_names:
            current = self.subcategory_var.get()
            if current in sub_names:
                self.subcategory_var.set(current)
            else:
                self.subcategory_var.set(sub_names[0])
        self.settings["default_category"] = category_name
        self.settings["default_subcategory"] = self.subcategory_var.get()
        _save_settings(self.settings)

    def _search(self):
        self.status_label.configure(
            text="🔍 Searching...", text_color=self.colors["primary"]
        )
        self.progress_bar.pack(side="right", padx=10)
        self.progress_bar.start()
        threading.Thread(target=self._do_search, daemon=True).start()

    def _clear_results(self):
        """Safely clear result widgets."""
        for w in self.result_widgets:
            try:
                w.pack_forget()
                w.destroy()
            except Exception:
                pass
        self.result_widgets.clear()
        self.results_frame.update_idletasks()
        self.update_idletasks()

    def _do_search(self):
        self._clear_results()

        keyword = self.keyword_entry.get()
        cat_name = self.category_var.get()

        cat_key = list(self.category_names.keys())[
            list(self.category_names.values()).index(cat_name)
        ]
        cat_id = self.categories[cat_key]

        sub_name = self.subcategory_var.get()
        subs = get_subcategories(cat_id)
        sub_id = 1
        for sid, sname in subs.items():
            if sname == sub_name:
                sub_id = sid
                break

        try:
            limit = int(self.limit_var.get())
            results = search_by_category(cat_id, sub_id, keyword, limit=limit)

            self.after(0, self.progress_bar.stop)
            self.after(0, self.progress_bar.pack_forget)

            if not results:
                self.after(
                    0,
                    lambda: self.status_label.configure(
                        text="⚠ No results found", text_color=self.colors["warning"]
                    ),
                )
                return

            sort_by = self.sort_var.get()
            reverse = not self.sort_ascending

            def _to_int(v):
                try:
                    return int(v)
                except (ValueError, TypeError):
                    return 0

            if sort_by.startswith("Size"):
                results = sorted(
                    results,
                    key=lambda r: _parse_size(getattr(r, "size", "")),
                    reverse=reverse,
                )
            elif sort_by.startswith("Seeders"):
                results = sorted(
                    results,
                    key=lambda r: _to_int(getattr(r, "seeders", 0)),
                    reverse=reverse,
                )
            elif sort_by.startswith("Leechers"):
                results = sorted(
                    results,
                    key=lambda r: _to_int(getattr(r, "leechers", 0)),
                    reverse=reverse,
                )

            self.after(0, lambda: self._display_results(results))
        except Exception as e:
            self.after(0, self.progress_bar.stop)
            self.after(0, self.progress_bar.pack_forget)
            self.after(
                0,
                lambda: self.status_label.configure(
                    text=f"❌ Error: {e}", text_color=self.colors["danger"]
                ),
            )

    def _display_results(self, results):
        self.results_count.configure(text=f"({len(results)} items)")
        self.after(100, lambda: self._create_result_cards(results))

    def _create_result_cards(self, results):
        """Create result card widgets on main thread."""
        for r in results:
            card = ctk.CTkFrame(
                self.results_frame,
                corner_radius=16,
                fg_color=self.colors["glass"],
            )
            card.pack(fill="x", pady=8, padx=8)

            top_row = ctk.CTkFrame(card, fg_color="transparent")
            top_row.pack(fill="x", padx=12, pady=(10, 5))

            name_text = r.name[:120] + "..." if len(r.name) > 120 else r.name
            name_label = ctk.CTkLabel(
                top_row,
                text=name_text,
                font=ctk.CTkFont(size=13, weight="bold"),
                anchor="w",
                wraplength=1100,
            )
            name_label.pack(side="left", fill="x", expand=True)

            magnet = r.magnet if hasattr(r, "magnet") else ""
            dl_btn = ctk.CTkButton(
                top_row,
                text="⬇  Download",
                width=110,
                height=32,
                font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
                fg_color=self.colors["secondary"],
                hover_color="#059669",
                corner_radius=16,
                command=lambda m=magnet, n=r.name: self._download(m, n),
            )
            dl_btn.pack(side="right", padx=(15, 0))

            stats_row = ctk.CTkFrame(card, fg_color="transparent")
            stats_row.pack(fill="x", padx=12, pady=(0, 10))

            size_str = r.size if hasattr(r, "size") else "Unknown"
            seeders = r.seeders if hasattr(r, "seeders") else 0
            leechers = r.leechers if hasattr(r, "leechers") else 0
            category = r.category if hasattr(r, "category") else ""

            size_badge = ctk.CTkLabel(
                stats_row,
                text=f"📦 {size_str}",
                font=ctk.CTkFont(size=11),
                fg_color=self.colors["accent"],
                corner_radius=6,
                text_color="white",
                padx=8,
                pady=2,
            )
            size_badge.pack(side="left", padx=(0, 8))

            seeders_badge = ctk.CTkLabel(
                stats_row,
                text=f"🌱 {seeders}",
                font=ctk.CTkFont(size=11),
                fg_color=self.colors["secondary"],
                corner_radius=6,
                text_color="white",
                padx=8,
                pady=2,
            )
            seeders_badge.pack(side="left", padx=(0, 8))

            leechers_badge = ctk.CTkLabel(
                stats_row,
                text=f"🔄 {leechers}",
                font=ctk.CTkFont(size=11),
                fg_color=self.colors["warning"],
                corner_radius=6,
                text_color="white",
                padx=8,
                pady=2,
            )
            leechers_badge.pack(side="left", padx=(0, 8))

            if category:
                cat_label = ctk.CTkLabel(
                    stats_row,
                    text=f"🏷 {category}",
                    font=ctk.CTkFont(size=10),
                    text_color="gray",
                )
                cat_label.pack(side="left")

            self.result_widgets.append(card)

        self.status_label.configure(
            text=f"✓ Found {len(results)} results", text_color=self.colors["secondary"]
        )

    def _download(self, magnet, name):
        if not magnet:
            messagebox.showerror("Error", "No magnet link available")
            return

        # Prevent duplicate downloads of the same magnet
        for dl in self.active_downloads.values():
            if dl.get("magnet") == magnet:
                self.status_label.configure(
                    text=f"⚠ Already downloading: {name[:40]}",
                    text_color=self.colors["warning"],
                )
                return

        path = self.path_entry.get()
        if not os.path.exists(path):
            try:
                os.makedirs(path, exist_ok=True)
            except Exception as e:
                messagebox.showerror("Error", f"Cannot create folder: {e}")
                return

        # Persist chosen path for next launch
        self._save_path()

        self._start_download(magnet, path, name)

    def _start_download(self, magnet, path, name):
        """Start download and add to downloads panel with individual progress."""
        # Hide empty state if visible
        self.empty_label.pack_forget()

        self.download_counter += 1
        download_id = self.download_counter

        # Create DownloadManager for this download
        manager = DownloadManager()

        # Create download item UI
        item_frame = ctk.CTkFrame(
            self.downloads_scroll, fg_color=self.colors["glass"], corner_radius=12
        )
        item_frame.pack(fill="x", pady=4, padx=4)

        # Top row with name, stop button, and status
        top_row = ctk.CTkFrame(item_frame, fg_color="transparent")
        top_row.pack(fill="x", padx=10, pady=(8, 4))

        name_label = ctk.CTkLabel(
            top_row,
            text=name[:50] + "..." if len(name) > 50 else name,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            anchor="w",
        )
        name_label.pack(side="left", fill="x", expand=True)

        # Stop button
        stop_btn = ctk.CTkButton(
            top_row,
            text="⛔",
            width=32,
            height=32,
            font=ctk.CTkFont(size=12),
            fg_color=self.colors["danger"],
            hover_color="#B91C1C",
            corner_radius=16,
        )
        stop_btn.pack(side="right", padx=(8, 0))

        status_label = ctk.CTkLabel(
            top_row,
            text="📡 Fetching metadata...",
            font=ctk.CTkFont(family="Segoe UI", size=10),
            text_color=self.colors["warning"],
        )
        status_label.pack(side="right", padx=(8, 0))

        # Progress bar row
        progress_row = ctk.CTkFrame(item_frame, fg_color="transparent")
        progress_row.pack(fill="x", padx=10, pady=(0, 8))

        progress_bar = ctk.CTkProgressBar(
            progress_row,
            width=400,
            height=6,
            corner_radius=3,
            progress_color=self.colors["primary"],
        )
        progress_bar.set(0)
        progress_bar.pack(side="left", fill="x", expand=True)

        progress_text = ctk.CTkLabel(
            progress_row,
            text="0%",
            font=ctk.CTkFont(family="Segoe UI", size=10),
            text_color="gray",
            width=50,
        )
        progress_text.pack(side="right", padx=(10, 0))

        # Show downloads panel
        self.downloads_frame.grid()

        # Store download info
        self.active_downloads[download_id] = {
            "frame": item_frame,
            "name_label": name_label,
            "status_label": status_label,
            "progress_bar": progress_bar,
            "progress_text": progress_text,
            "stop_btn": stop_btn,
            "manager": manager,
            "name": name,
            "magnet": magnet,
        }
        self._update_downloads_count()

        def stop_download():
            """Stop this download."""
            dl = self.active_downloads.get(download_id)
            if dl and dl.get("manager"):
                dl["manager"].cancel()
                stop_btn.configure(state="disabled", text="✓")
                self.after(
                    0,
                    lambda: (
                        dl["status_label"].configure(
                            text="⛔ Stopping...",
                            text_color=self.colors["danger"],
                        ),
                    ),
                )

        # Bind stop button
        stop_btn.configure(command=stop_download)

        def update_progress(data):
            """Update this specific download's progress."""
            status = data.get("status")
            dl = self.active_downloads.get(download_id)
            if not dl:
                return

            if status == "fetching_metadata":
                self.after(
                    0,
                    lambda: dl["status_label"].configure(
                        text="📡 Fetching metadata...",
                        text_color=self.colors["warning"],
                    ),
                )
            elif status == "downloading":
                progress_pct = data["progress"]
                speed = data["speed"]
                peers = data["peers"]
                eta = data["eta"]
                downloaded = data["downloaded"]
                total = data["total"]

                self.after(
                    0,
                    lambda: (
                        dl["progress_bar"].set(progress_pct / 100),
                        dl["progress_text"].configure(text=f"{progress_pct:.1f}%"),
                        dl["status_label"].configure(
                            text=f"⬇ {speed:.1f} MB/s | {peers} peers | ETA {eta} | {downloaded:.1f}/{total:.1f} MB",
                            text_color=self.colors["primary"],
                        ),
                    ),
                )
            elif status == "complete":
                self.after(
                    0,
                    lambda: (
                        dl["stop_btn"].configure(state="disabled", text="✓"),
                        dl["progress_bar"].set(1),
                        dl["progress_text"].configure(text="100%"),
                        dl["status_label"].configure(
                            text="✓ Complete",
                            text_color=self.colors["secondary"],
                        ),
                        self._remove_download_item(download_id, delay=5000),
                    ),
                )

        def do_download():
            try:
                manager.download(
                    magnet, path, timeout=600, progress_callback=update_progress
                )
            except Exception as e:
                error_msg = str(e)
                is_cancelled = "cancelled" in error_msg.lower()

                def handle_error():
                    dl = self.active_downloads.get(download_id)
                    if not dl:
                        return

                    if is_cancelled:
                        dl["status_label"].configure(
                            text="⛔ Cancelled",
                            text_color=self.colors["danger"],
                        )
                        dl["stop_btn"].configure(state="disabled", text="✓")
                    else:
                        dl["status_label"].configure(
                            text=f"❌ Error: {error_msg[:40]}",
                            text_color=self.colors["danger"],
                        )

                    self._remove_download_item(
                        download_id, delay=3000 if is_cancelled else 10000
                    )

                self.after(0, handle_error)

        threading.Thread(target=do_download, daemon=True).start()

    def _update_downloads_count(self):
        """Update the downloads count label and empty state."""
        count = len(self.active_downloads)
        self.downloads_count.configure(text=f"({count})")
        if count == 0:
            self.empty_label.pack(pady=20)
        else:
            self.empty_label.pack_forget()

    def _remove_download_item(self, download_id, delay=0):
        """Remove a download item from the panel."""

        def remove():
            dl = self.active_downloads.pop(download_id, None)
            if dl:
                try:
                    dl["frame"].pack_forget()
                    dl["frame"].destroy()
                except Exception:
                    pass
            self._update_downloads_count()

        if delay > 0:
            self.after(delay, remove)
        else:
            remove()

    def _save_path(self):
        """Persist the current download path to settings."""
        path = self.path_entry.get().strip()
        if path and path != self.settings.get("download_path"):
            self.settings["download_path"] = path
            _save_settings(self.settings)

    def _browse(self):
        folder = filedialog.askdirectory()
        if folder:
            self.path_entry.delete(0, "end")
            self.path_entry.insert(0, folder)
            self.settings["download_path"] = folder
            _save_settings(self.settings)

    def _on_limit_change(self, value):
        self.settings["default_limit"] = value
        _save_settings(self.settings)

    def _on_sort_change(self, value):
        self.settings["default_sort"] = value
        _save_settings(self.settings)
        if self.result_widgets:
            self._search()

    def _toggle_sort_direction(self):
        self.sort_ascending = not self.sort_ascending
        self.settings["sort_ascending"] = self.sort_ascending
        _save_settings(self.settings)
        self.sort_dir_btn.configure(text="▲" if self.sort_ascending else "▼")
        self._search()

    def _toggle_theme(self):
        # Save current window position
        x = self.winfo_x()
        y = self.winfo_y()

        current = ctk.get_appearance_mode()
        new_mode = "light" if current == "Dark" else "dark"

        ctk.set_appearance_mode(new_mode)
        self.theme_btn.configure(text="☀" if new_mode == "dark" else "☾")
        self.settings["theme"] = new_mode
        _save_settings(self.settings)

        # Restore window position (prevent recentering)
        self.geometry(f"+{x}+{y}")


def main():
    app = NyaaApp()
    app.mainloop()


if __name__ == "__main__":
    main()
