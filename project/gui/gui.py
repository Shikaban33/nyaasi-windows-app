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
from project.downloader import download_by_magnet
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

        # Modern fonts
        self.font_title = ctk.CTkFont(family="Segoe UI", size=32, weight="bold")
        self.font_header = ctk.CTkFont(family="Segoe UI", size=16, weight="bold")
        self.font_body = ctk.CTkFont(family="Segoe UI", size=12)
        self.font_small = ctk.CTkFont(family="Segoe UI", size=11)

        # Main container
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=0)
        self.grid_rowconfigure(2, weight=0)
        self.grid_rowconfigure(3, weight=1)
        self.grid_rowconfigure(4, weight=0)
        self.grid_rowconfigure(5, weight=0)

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
        self.category_dropdown = ctk.CTkOptionMenu(
            self.filters_frame,
            values=list(self.category_names.values()),
            variable=self.category_var,
            command=self._update_subcategories,
            width=130,
            height=36,
            font=self.font_body,
            corner_radius=18,
            button_color=self.colors["primary"],
            button_hover_color="#4F46E5",
            dropdown_fg_color=self.colors["glass"],
        )
        self.category_dropdown.pack(side="left", padx=4)

        # Subcategory dropdown
        self.subcategory_var = ctk.StringVar(value=self.settings["default_subcategory"])
        self.subcategory_dropdown = ctk.CTkOptionMenu(
            self.filters_frame,
            variable=self.subcategory_var,
            width=160,
            height=36,
            font=self.font_body,
            corner_radius=18,
            button_color=self.colors["primary"],
            button_hover_color="#4F46E5",
            dropdown_fg_color=self.colors["glass"],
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
        self.limit_dropdown = ctk.CTkOptionMenu(
            self.options_frame,
            values=["10", "20", "50", "100"],
            variable=self.limit_var,
            width=70,
            height=34,
            font=self.font_small,
            corner_radius=17,
            command=self._on_limit_change,
        )
        self.limit_dropdown.pack(side="left", padx=4)

        # Sort dropdown
        self.sort_var = ctk.StringVar(value=self.settings["default_sort"])
        self.sort_dropdown = ctk.CTkOptionMenu(
            self.options_frame,
            values=["Default", "Size ↑↓", "Seeders ↑↓", "Leechers ↑↓"],
            variable=self.sort_var,
            width=110,
            height=34,
            font=self.font_small,
            corner_radius=17,
            command=self._on_sort_change,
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
        self.results_frame = ctk.CTkScrollableFrame(self, height=480, corner_radius=12)
        self.results_frame.grid(row=3, column=0, pady=10, padx=20, sticky="nsew")

        self.result_widgets = []

        # Bottom frame
        self.bottom_frame = ctk.CTkFrame(
            self, fg_color=self.colors["glass"], corner_radius=20, border_width=0
        )
        self.bottom_frame.grid(row=4, column=0, pady=(10, 20), padx=25, sticky="ew")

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
        self.status_frame.grid(row=5, column=0, pady=(0, 15), padx=25, sticky="ew")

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
        """Start download with status bar progress display only - NO POPUP."""

        def update_progress(data):
            """Update progress in status bar only."""
            status = data.get("status")
            if status == "fetching_metadata":
                self.after(
                    0,
                    lambda: self.status_label.configure(
                        text=f"📡 {name[:40]}... - Fetching metadata",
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
                    lambda: self.status_label.configure(
                        text=f"⬇ {name[:30]}... | {speed:.2f} MB/s | {progress_pct:.1f}% | {peers} peers | ETA {eta} | {downloaded:.1f}/{total:.1f} MB",
                        text_color=self.colors["primary"],
                    ),
                )
            elif status == "complete":
                self.after(
                    0,
                    lambda: self.status_label.configure(
                        text=f"✓ Done: {name[:50]}", text_color=self.colors["secondary"]
                    ),
                )

        def do_download():
            try:
                download_by_magnet(
                    magnet, path, timeout=600, progress_callback=update_progress
                )
            except Exception as e:
                self.after(
                    0,
                    lambda: self.status_label.configure(
                        text=f"❌ Error: {name[:30]}... - {e}",
                        text_color=self.colors["danger"],
                    ),
                )

        threading.Thread(target=do_download, daemon=True).start()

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
        current = ctk.get_appearance_mode()
        new_mode = "light" if current == "Dark" else "dark"
        ctk.set_appearance_mode(new_mode)
        self.theme_btn.configure(text="☀" if new_mode == "dark" else "☾")
        self.settings["theme"] = new_mode
        _save_settings(self.settings)


def main():
    app = NyaaApp()
    app.mainloop()


if __name__ == "__main__":
    main()
