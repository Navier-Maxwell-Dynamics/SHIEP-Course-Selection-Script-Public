"""SHIEP 选课助手 GUI（Tkinter）。

懒人流程：自动打开浏览器登录 → 自动识别全部选课批次、Cookie 和 API 参数 →
自动写入 config.toml → 在界面里查询课程、添加课程、检查余量并一键抢课。
"""

from __future__ import annotations

import copy
import ctypes
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

import launcher
import plan_tools

ROOT = Path(__file__).resolve().parent
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
GUI_QUERY = ROOT / "gui_query.py"
AUTO_IMPORT = ROOT / "auto_import.py"
META_FILE = ROOT / ".shiep_batch_titles.json"
IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

BG = "#f3f6fb"
CARD = "#ffffff"
INK = "#17233b"
MUTED = "#65758b"
PRIMARY = "#2563eb"
PRIMARY_DARK = "#1d4ed8"
ACCENT = "#ea580c"
ACCENT_DARK = "#c2410c"
DANGER = "#dc2626"
SUCCESS = "#059669"
BORDER = "#d8e1ee"
HEADER_BG = "#10233f"
LOG_BG = "#0b1324"
LOG_FG = "#dbeafe"

FONT = ("Microsoft YaHei UI", 10)
FONT_BOLD = ("Microsoft YaHei UI", 10, "bold")
FONT_SMALL = ("Microsoft YaHei UI", 9)
FONT_SMALL_BOLD = ("Microsoft YaHei UI", 9, "bold")
FONT_TITLE = ("Microsoft YaHei UI", 20, "bold")
FONT_SECTION = ("Microsoft YaHei UI", 11, "bold")
FONT_MONO = ("Consolas", 10)

COURSE_COLUMNS = [
    ("check", "选择", 48, False),
    ("id", "课程ID", 88, False),
    ("no", "课程号", 90, False),
    ("name", "课程名", 175, True),
    ("type", "类型", 112, True),
    ("plan", "培养计划", 138, True),
    ("credits", "学分", 44, False),
    ("teacher", "教师", 95, True),
    ("schedule", "上课安排", 170, True),
    ("seats", "已选/容量", 78, False),
]
CENTERED_COLUMNS = {"check", "credits", "seats"}
WEEKDAY_NAMES = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
WEEKDAY_SHORT = ("一", "二", "三", "四", "五", "六", "日")
MAX_WEEK_OPTIONS = 20
PERIOD_OPTIONS = 13


def enable_dpi_awareness() -> None:
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def center_window(window: tk.Tk | tk.Toplevel, width: int, height: int) -> None:
    window.update_idletasks()
    screen_w = window.winfo_screenwidth()
    screen_h = window.winfo_screenheight()
    width = min(width, max(720, screen_w - 80))
    height = min(height, max(560, screen_h - 90))
    x = max(0, (screen_w - width) // 2)
    y = max(0, (screen_h - height) // 2 - 16)
    window.geometry(f"{width}x{height}+{x}+{y}")


def ensure_environment() -> tuple[bool, str]:
    if sys.version_info < (3, 12):
        return False, "需要 Python 3.12 或更高版本，请安装后再运行。"
    if not launcher.ensure_venv():
        return False, "创建 Python 虚拟环境失败，请确认 Python 安装完整。"
    if not launcher.ensure_dependencies():
        return False, "依赖安装失败，请检查网络连接后重新打开本程序。"
    if not launcher.ensure_config():
        return False, "无法创建 config.toml，请确认脚本目录可写。"
    return True, ""


class CourseApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.proc: subprocess.Popen[str] | None = None
        self.running_title = ""
        self.stop_requested = False
        self.run_buttons: list[ttk.Button] = []
        self.all_courses: list[dict] | None = None
        self.filtered_courses: list[dict] = []
        self.query_running = False
        self.query_output_path: str | None = None
        self.auto_proc: subprocess.Popen[str] | None = None
        self.auto_import_running = False
        self.auto_output_path: str | None = None
        self._refreshing_batches = False
        self.course_checks: dict[tuple[str, str], bool] = {}
        self.course_checks_dirty = False
        self.selected_week = 1
        self.slot_filter: tuple[int, int] | None = None
        self.cell_labels: dict[tuple[int, int], tk.Label] = {}
        self.current_conflicts: list[dict] = []
        self.plan: dict | None = None
        self.completion: dict | None = None
        self.plan_bundle: dict | None = None
        self.plan_error = ""
        self.plan_only_initialized = False
        self.target_semester = 2
        self.current_pid = ""
        self.tables: list[dict] = []
        self._load_state()
        self._configure_root()
        self._build_ui()
        self._refresh_batch_tree()
        self._update_target_semester_from_titles()
        self._refresh_timetable()
        self._poll_events()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Control-s>", lambda _event: self.save_config_from_form(show_message=True))
        self.root.bind("<F5>", lambda _event: self.fetch_courses())

        if self.auto_open_login and os.environ.get("SHIEP_GUI_NO_BROWSER") != "1":
            has_cookies = bool(self.initial["jsessionid"] and self.initial["servername"])
            if has_cookies and not launcher.is_placeholder(self.initial["jsessionid"]) and not launcher.is_placeholder(self.initial["servername"]):
                self.root.after(700, self.start_cookie_discovery)
            else:
                self.root.after(900, self.start_auto_import)

    # ------------------------------------------------------------------
    # 初始状态与窗口样式
    # ------------------------------------------------------------------

    def _load_state(self) -> None:
        raw_cfg = launcher.load_config_data()
        needs_setup = launcher.config_needs_setup()
        cfg = None if needs_setup else raw_cfg
        self.loaded_cfg = cfg
        raw_api = cfg["ENROLLMENT_DATA_API_PARAMS"] if cfg else {}
        api_valid = str(raw_api.get("projectId", "")).isdigit() and str(raw_api.get("semesterId", "")).isdigit()
        self.auto_open_login = needs_setup or (cfg is not None and not api_valid)

        user = cfg["USER_CONFIGS"][0] if cfg and cfg["USER_CONFIGS"] else None
        cookies = user["cookies"] if user else {}
        api = cfg["ENROLLMENT_DATA_API_PARAMS"] if cfg else {}
        inquiry = cfg["INQUIRY_USER_DATA"] if cfg else {}

        tables: list[dict] = []
        saved_titles = self._load_saved_titles()
        if user:
            for table in user["tables"]:
                profile_id = launcher.normalize_profile_id(table["profileId"]) or table["profileId"]
                if profile_id and not any(item["profileId"] == profile_id for item in tables):
                    tables.append(
                        {
                            "profileId": profile_id,
                            "title": saved_titles.get(profile_id, ""),
                            "course_ids": list(table["course_ids"]),
                        }
                    )
        self.initial = {
            "label": user["label"] if user else "我的账号",
            "jsessionid": cookies.get("JSESSIONID", ""),
            "servername": cookies.get("SERVERNAME", ""),
            "project_id": api.get("projectId", ""),
            "semester_id": api.get("semesterId", ""),
            "tables": tables,
            "use_proxy": bool(cfg["USE_PROXY"]) if cfg else False,
            "proxy_url": cfg["proxies"].get("all", "") if cfg else "",
            "inquiry_label": inquiry.get("label") or "DefaultInquiryUser",
        }
        self.tables = tables
        self.current_pid = tables[0]["profileId"] if tables else ""

    def _configure_root(self) -> None:
        self.root.title("SHIEP 选课助手")
        self.root.configure(bg=BG)
        center_window(self.root, 1220, 1440)
        self.root.minsize(940, 660)

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(".", font=FONT, background=BG, foreground=INK)
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=INK)
        style.configure(
            "TEntry",
            fieldbackground="#ffffff",
            foreground=INK,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            insertcolor=INK,
            padding=7,
        )
        style.map(
            "TEntry",
            bordercolor=[("focus", PRIMARY)],
            lightcolor=[("focus", PRIMARY)],
            darkcolor=[("focus", PRIMARY)],
            fieldbackground=[("disabled", "#eef2f7")],
            foreground=[("disabled", "#7b8798")],
        )
        style.configure(
            "TButton",
            font=FONT,
            padding=(12, 7),
            background="#e8eef8",
            foreground=INK,
            borderwidth=0,
            focusthickness=0,
        )
        style.map(
            "TButton",
            background=[("active", "#dbe6f8"), ("disabled", "#eef2f7")],
            foreground=[("disabled", "#9aa6b5")],
        )
        style.configure("Primary.TButton", background=PRIMARY, foreground="#ffffff", font=FONT_BOLD)
        style.map(
            "Primary.TButton",
            background=[("active", PRIMARY_DARK), ("disabled", "#a7bce6")],
            foreground=[("disabled", "#ffffff")],
        )
        style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", font=FONT_BOLD)
        style.map(
            "Accent.TButton",
            background=[("active", ACCENT_DARK), ("disabled", "#f0c2a4")],
            foreground=[("disabled", "#ffffff")],
        )
        style.configure("Danger.TButton", background="#fee2e2", foreground=DANGER, font=FONT_BOLD)
        style.map(
            "Danger.TButton",
            background=[("active", "#fecaca"), ("disabled", "#f3f4f6")],
            foreground=[("disabled", "#a3adba")],
        )
        style.configure("Small.TButton", font=FONT_SMALL, padding=(10, 5))
        style.configure("TCheckbutton", background=CARD, foreground=INK, font=FONT)
        style.map("TCheckbutton", background=[("active", CARD)])
        style.configure(
            "TCombobox",
            padding=5,
            fieldbackground="#ffffff",
            background="#ffffff",
            foreground=INK,
            arrowcolor=INK,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", "#ffffff"), ("disabled", "#eef2f7")],
            foreground=[("readonly", INK), ("disabled", "#7b8798")],
            selectbackground=[("readonly", "#ffffff")],
            selectforeground=[("readonly", INK)],
            background=[("readonly", "#ffffff"), ("active", "#f2f6fc")],
            bordercolor=[("focus", PRIMARY)],
        )
        style.configure("TScrollbar", background="#cfdaea", troughcolor="#eef2f7", borderwidth=0)
        style.configure(
            "TNotebook",
            background=BG,
            borderwidth=0,
            tabmargins=(10, 8, 10, 0),
        )
        style.configure(
            "TNotebook.Tab",
            padding=(18, 9),
            font=FONT_BOLD,
            background="#e5ecf6",
            foreground=MUTED,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", CARD), ("active", "#eef4fc")],
            foreground=[("selected", PRIMARY), ("active", INK)],
        )
        style.configure(
            "Treeview",
            rowheight=29,
            font=FONT_SMALL,
            background="#ffffff",
            fieldbackground="#ffffff",
            foreground=INK,
            bordercolor=BORDER,
        )
        style.map("Treeview", background=[("selected", "#dbeafe")], foreground=[("selected", INK)])
        style.configure(
            "Treeview.Heading",
            font=FONT_SMALL_BOLD,
            background="#eef3fa",
            foreground=INK,
            relief="flat",
            padding=(6, 6),
        )
        style.map("Treeview.Heading", background=[("active", "#e2eaf6")])

    # ------------------------------------------------------------------
    # 界面搭建
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        header = tk.Frame(self.root, bg=HEADER_BG, height=76)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        title_box = tk.Frame(header, bg=HEADER_BG)
        title_box.pack(side="left", padx=22, pady=11)
        tk.Label(
            title_box,
            text="SHIEP 选课助手",
            bg=HEADER_BG,
            fg="#ffffff",
            font=FONT_TITLE,
        ).pack(anchor="w")
        tk.Label(
            title_box,
            text="打开浏览器登录 · 自动导入配置 · 一键查询与抢课",
            bg=HEADER_BG,
            fg="#aac2e3",
            font=FONT_SMALL,
        ).pack(anchor="w", pady=(2, 0))
        tk.Label(
            header,
            text="懒人模式 · 本地运行",
            bg="#1b3559",
            fg="#d6e4f8",
            font=FONT_SMALL_BOLD,
            padx=12,
            pady=6,
        ).pack(side="right", padx=22)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.grid(row=1, column=0, sticky="nsew")

        self._build_config_tab()
        self._build_query_tab()
        self._build_log_tab()
        self._build_action_bar()
        self._build_status_bar()

    def _build_config_tab(self) -> None:
        self.tab_config = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_config, text="① 账号与配置")

        self.config_canvas = tk.Canvas(self.tab_config, bg=BG, highlightthickness=0, bd=0)
        scrollbar = ttk.Scrollbar(self.tab_config, orient="vertical", command=self.config_canvas.yview)
        self.config_canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.config_canvas.pack(side="left", fill="both", expand=True)

        inner = tk.Frame(self.config_canvas, bg=BG)
        self._config_window_id = self.config_canvas.create_window((0, 0), anchor="nw", window=inner)
        inner.bind("<Configure>", lambda _e: self.config_canvas.configure(scrollregion=self.config_canvas.bbox("all")))
        self.config_canvas.bind(
            "<Configure>",
            lambda event: self.config_canvas.itemconfigure(self._config_window_id, width=event.width),
        )

        def on_mousewheel(event: tk.Event) -> None:
            self.config_canvas.yview_scroll(int(-event.delta / 120), "units")

        self.config_canvas.bind(
            "<Enter>",
            lambda _e: self.config_canvas.bind_all("<MouseWheel>", on_mousewheel),
        )
        self.config_canvas.bind("<Leave>", lambda _e: self.config_canvas.unbind_all("<MouseWheel>"))

        # 变量
        self.label_var = tk.StringVar(value=self.initial["label"])
        self.js_var = tk.StringVar(value=self.initial["jsessionid"])
        self.sn_var = tk.StringVar(value=self.initial["servername"])
        self.project_var = tk.StringVar(value=self.initial["project_id"])
        self.semester_var = tk.StringVar(value=self.initial["semester_id"])
        self.use_proxy_var = tk.BooleanVar(value=self.initial["use_proxy"])
        self.proxy_var = tk.StringVar(value=self.initial["proxy_url"])
        self.auto_status_var = tk.StringVar(
            value="推荐：点「打开浏览器登录并自动识别」，登录成功后会自动填入 Cookie、全部选课批次和 API 参数。"
        )

        # ---------------- 卡片 1：登录与 Cookie ----------------
        card1 = self._make_card(inner, top_pady=14)
        body1 = tk.Frame(card1, bg=CARD)
        body1.pack(fill="x", padx=18, pady=14)
        tk.Label(body1, text="① 登录教务系统，自动导入全部信息", bg=CARD, fg=INK, font=FONT_SECTION).pack(
            anchor="w"
        )

        button_row = tk.Frame(body1, bg=CARD)
        button_row.pack(fill="x", pady=(10, 6))
        self.auto_import_btn = ttk.Button(
            button_row,
            text="打开浏览器登录并自动识别",
            style="Primary.TButton",
            command=self.start_auto_import,
        )
        self.auto_import_btn.pack(side="left")
        ttk.Button(
            button_row,
            text="从剪贴板导入 Cookie",
            command=self.import_cookie_from_clipboard,
        ).pack(side="left", padx=(8, 0))
        ttk.Button(
            button_row,
            text="仅打开登录页",
            style="Small.TButton",
            command=self.open_login,
        ).pack(side="left", padx=(8, 0))
        ttk.Button(
            button_row,
            text="怎么复制？",
            style="Small.TButton",
            command=self.show_cookie_help,
        ).pack(side="left", padx=(8, 0))

        tk.Label(
            body1,
            textvariable=self.auto_status_var,
            bg=CARD,
            fg=PRIMARY,
            font=FONT_SMALL_BOLD,
            justify="left",
            anchor="w",
            wraplength=820,
        ).pack(fill="x", pady=(2, 5))

        cookie_grid = tk.Frame(body1, bg=CARD)
        cookie_grid.pack(fill="x", pady=(4, 0))
        cookie_grid.columnconfigure(1, weight=1)
        tk.Label(cookie_grid, text="JSESSIONID", bg=CARD, fg=INK, font=FONT_SMALL_BOLD).grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=5
        )
        self.js_entry = ttk.Entry(cookie_grid, textvariable=self.js_var)
        self.js_entry.grid(row=0, column=1, sticky="ew", pady=5)
        tk.Label(cookie_grid, text="SERVERNAME", bg=CARD, fg=INK, font=FONT_SMALL_BOLD).grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=5
        )
        self.sn_entry = ttk.Entry(cookie_grid, textvariable=self.sn_var)
        self.sn_entry.grid(row=1, column=1, sticky="ew", pady=5)
        self.js_entry.bind("<FocusOut>", self._normalize_cookie_fields)
        self.sn_entry.bind("<FocusOut>", self._normalize_cookie_fields)

        # ---------------- 卡片 2：参数与全部选课批次 ----------------
        card2 = self._make_card(inner)
        body2 = tk.Frame(card2, bg=CARD)
        body2.pack(fill="x", padx=18, pady=14)
        tk.Label(body2, text="② 选课批次与查询参数（一次导入全部批次）", bg=CARD, fg=INK, font=FONT_SECTION).pack(
            anchor="w"
        )

        param_grid = tk.Frame(body2, bg=CARD)
        param_grid.pack(fill="x", pady=(10, 0))
        param_grid.columnconfigure(1, weight=1)
        param_grid.columnconfigure(3, weight=1)
        param_grid.columnconfigure(5, weight=1)

        def add_param(row: int, col: int, label: str, var: tk.StringVar, width: int = 18) -> ttk.Entry:
            tk.Label(param_grid, text=label, bg=CARD, fg=INK, font=FONT_SMALL_BOLD).grid(
                row=row, column=col, sticky="w", padx=(0 if col == 0 else 16, 8), pady=5
            )
            entry = ttk.Entry(param_grid, textvariable=var, width=width)
            entry.grid(row=row, column=col + 1, sticky="ew", pady=5)
            return entry

        add_param(0, 0, "账号标签", self.label_var)
        self.project_entry = add_param(0, 2, "projectId", self.project_var)
        self.semester_entry = add_param(0, 4, "semesterId", self.semester_var)

        self.project_entry.bind("<FocusOut>", self._normalize_param_fields)
        self.semester_entry.bind("<FocusOut>", self._normalize_param_fields)

        tk.Label(
            body2,
            text="projectId、semesterId 会自动填入，也可粘贴完整网址或参数行。",
            bg=CARD,
            fg=MUTED,
            font=FONT_SMALL,
            justify="left",
            anchor="w",
            wraplength=900,
        ).pack(fill="x", pady=(4, 0))

        batch_header = tk.Frame(body2, bg=CARD)
        batch_header.pack(fill="x", pady=(10, 2))
        tk.Label(batch_header, text="选课批次（全部会导入，不需要一个个填）", bg=CARD, fg=INK, font=FONT_SMALL_BOLD).pack(
            side="left"
        )
        ttk.Button(
            batch_header,
            text="删除选中批次",
            style="Small.TButton",
            command=self.remove_selected_batch,
        ).pack(side="right")
        ttk.Button(
            batch_header,
            text="手动添加批次",
            style="Small.TButton",
            command=self.add_batch_manual,
        ).pack(side="right", padx=(0, 6))
        self.cookie_discover_btn = ttk.Button(
            batch_header,
            text="用当前 Cookie 识别批次",
            style="Small.TButton",
            command=self.start_cookie_discovery,
        )
        self.cookie_discover_btn.pack(side="right", padx=(0, 6))

        batch_frame = tk.Frame(body2, bg=CARD)
        batch_frame.pack(fill="x", pady=(4, 0))
        batch_frame.rowconfigure(0, weight=1)
        batch_frame.columnconfigure(0, weight=1)
        self.batch_tree = ttk.Treeview(
            batch_frame,
            columns=("pid", "title", "count"),
            show="headings",
            height=4,
            selectmode="browse",
        )
        self.batch_tree.heading("pid", text="profileId", anchor="w")
        self.batch_tree.heading("title", text="选课批次名称", anchor="w")
        self.batch_tree.heading("count", text="已选课程", anchor="center")
        self.batch_tree.column("pid", width=120, minwidth=90, stretch=False, anchor="w")
        self.batch_tree.column("title", width=560, minwidth=260, stretch=True, anchor="w")
        self.batch_tree.column("count", width=86, minwidth=70, stretch=False, anchor="center")
        batch_scroll = ttk.Scrollbar(batch_frame, orient="vertical", command=self.batch_tree.yview)
        self.batch_tree.configure(yscrollcommand=batch_scroll.set)
        self.batch_tree.grid(row=0, column=0, sticky="ew")
        batch_scroll.grid(row=0, column=1, sticky="ns")
        self.batch_tree.bind("<<TreeviewSelect>>", self._on_batch_select)

        tk.Label(
            body2,
            text="自动识别会导入入口页上的全部批次；选中批次后在下方编辑课程 ID，查询页加课会自动归入对应批次。",
            bg=CARD,
            fg=MUTED,
            font=FONT_SMALL,
            justify="left",
            anchor="w",
            wraplength=900,
        ).pack(fill="x", pady=(5, 0))

        self.preserve_note = tk.Label(
            body2,
            text="",
            bg=CARD,
            fg=PRIMARY,
            font=FONT_SMALL,
            justify="left",
            anchor="w",
            wraplength=820,
        )
        self.preserve_note.pack(fill="x")
        self._update_preserve_note()

        # ---------------- 卡片 3：课程 ID 与网络 ----------------
        card3 = self._make_card(inner, bottom_pady=14)
        body3 = tk.Frame(card3, bg=CARD)
        body3.pack(fill="x", padx=18, pady=14)
        tk.Label(body3, text="③ 当前批次的课程 ID 与网络", bg=CARD, fg=INK, font=FONT_SECTION).pack(anchor="w")
        self.current_batch_label = tk.Label(
            body3,
            text="当前编辑批次：尚未导入选课批次",
            bg=CARD,
            fg=PRIMARY,
            font=FONT_SMALL_BOLD,
            anchor="w",
            justify="left",
            wraplength=820,
        )
        self.current_batch_label.pack(fill="x", pady=(4, 0))
        tk.Label(
            body3,
            text="只编辑当前选中批次；多个课程 ID 用逗号分隔，也可在「查询课程」页勾选后一键应用。",
            bg=CARD,
            fg=MUTED,
            font=FONT_SMALL,
            anchor="w",
            justify="left",
            wraplength=900,
        ).pack(fill="x", pady=(2, 6))

        self.course_text = tk.Text(
            body3,
            height=3,
            wrap="word",
            font=FONT_MONO,
            bg="#ffffff",
            fg=INK,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=PRIMARY,
            padx=8,
            pady=6,
        )
        self.course_text.pack(fill="x")
        self._set_course_text([])

        proxy_row = tk.Frame(body3, bg=CARD)
        proxy_row.pack(fill="x", pady=(10, 0))
        ttk.Checkbutton(
            proxy_row,
            text="使用 SOCKS5 代理（校园网/学校官方 VPN 一般不用勾）",
            variable=self.use_proxy_var,
            command=self._toggle_proxy_entry,
        ).pack(side="left")
        self.proxy_entry = ttk.Entry(proxy_row, textvariable=self.proxy_var, width=34)
        self.proxy_entry.pack(side="left", padx=(12, 0), fill="x", expand=True)
        self._toggle_proxy_entry()

        save_row = tk.Frame(body3, bg=CARD)
        save_row.pack(fill="x", pady=(12, 0))
        tk.Label(
            save_row,
            text="保存后立即生效；验证、查询、抢课时也会自动保存。",
            bg=CARD,
            fg=MUTED,
            font=FONT_SMALL,
        ).pack(side="left")
        self.save_btn = ttk.Button(
            save_row,
            text="保存配置（Ctrl+S）",
            style="Primary.TButton",
            command=lambda: self.save_config_from_form(show_message=True),
        )
        self.save_btn.pack(side="right")

    def _make_card(self, parent: tk.Widget, *, top_pady: int = 0, bottom_pady: int = 10) -> tk.Frame:
        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="x", padx=16, pady=(top_pady, bottom_pady))
        return card

    def _build_query_tab(self) -> None:
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="② 查询课程")

        self.search_field_var = tk.StringVar(value="课程名")
        self.search_text_var = tk.StringVar()
        self.query_status_var = tk.StringVar(value="尚未查询课程")
        self.result_var = tk.StringVar(value="共 0 门课程")
        self.check_summary_var = tk.StringVar(value="已勾选 0 门")
        self.week_var = tk.StringVar(value="第 1 周")
        self.slot_label_var = tk.StringVar(value="点击课表中的任意格子，展开该天该节次的可选课程")
        self.conflict_summary_var = tk.StringVar(value="尚未勾选课程")
        self.plan_summary_var = tk.StringVar(value="培养计划：读取课程列表时自动读取")
        self.plan_only_var = tk.BooleanVar(value=False)

        control_card = tk.Frame(tab, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        control_card.pack(fill="x", padx=16, pady=(12, 8))
        control_body = tk.Frame(control_card, bg=CARD)
        control_body.pack(fill="x", padx=16, pady=12)

        top = tk.Frame(control_body, bg=CARD)
        top.pack(fill="x")
        tk.Label(top, text="搜索字段", bg=CARD, fg=INK, font=FONT_SMALL_BOLD).pack(side="left")
        self.field_combo = ttk.Combobox(
            top,
            textvariable=self.search_field_var,
            values=("课程名", "教师", "课程号", "课程类型"),
            state="readonly",
            width=10,
        )
        self.field_combo.pack(side="left", padx=(6, 10))
        self.search_entry = ttk.Entry(top, textvariable=self.search_text_var, width=30)
        self.search_entry.pack(side="left")
        self.search_entry.bind("<Return>", lambda _e: self.on_search_clicked())
        self.search_btn = ttk.Button(
            top,
            text="搜索课程",
            style="Primary.TButton",
            command=self.on_search_clicked,
        )
        self.search_btn.pack(side="left", padx=(8, 0))
        self.show_all_btn = ttk.Button(top, text="显示全部", command=self.on_show_all)
        self.show_all_btn.pack(side="left", padx=(6, 0))
        self.refetch_btn = ttk.Button(top, text="重新获取", command=self.fetch_courses)
        self.refetch_btn.pack(side="left", padx=(6, 0))

        tk.Label(
            control_body,
            text="点击下方课表格子，只看该天该节次的可选课程；勾选 ☐ 后点「应用勾选到配置」，红色格子表示时间冲突，需取消冲突课程后才能应用。",
            bg=CARD,
            fg=MUTED,
            font=FONT_SMALL,
            justify="left",
            anchor="w",
            wraplength=1000,
        ).pack(fill="x", pady=(8, 4))
        tk.Label(
            control_body,
            textvariable=self.query_status_var,
            bg=CARD,
            fg=PRIMARY,
            font=FONT_SMALL_BOLD,
            anchor="w",
            justify="left",
            wraplength=1100,
        ).pack(fill="x")

        # ---------------- 课表视图 ----------------
        timetable_card = tk.Frame(tab, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        timetable_card.pack(fill="x", padx=16, pady=(0, 8))
        tt_body = tk.Frame(timetable_card, bg=CARD)
        tt_body.pack(fill="x", padx=14, pady=10)

        toolbar = tk.Frame(tt_body, bg=CARD)
        toolbar.pack(fill="x")
        tk.Label(toolbar, text="课表视图", bg=CARD, fg=INK, font=FONT_SECTION).pack(side="left")
        tk.Label(toolbar, text="周次", bg=CARD, fg=MUTED, font=FONT_SMALL_BOLD).pack(
            side="left", padx=(16, 4)
        )
        ttk.Button(
            toolbar,
            text="◀",
            style="Small.TButton",
            width=3,
            command=lambda: self._step_week(-1),
        ).pack(side="left")
        self.week_combo = ttk.Combobox(
            toolbar,
            textvariable=self.week_var,
            values=[f"第 {week} 周" for week in range(1, MAX_WEEK_OPTIONS + 1)],
            state="readonly",
            width=8,
        )
        self.week_combo.pack(side="left", padx=4)
        self.week_combo.bind("<<ComboboxSelected>>", self._on_week_changed)
        ttk.Button(
            toolbar,
            text="▶",
            style="Small.TButton",
            width=3,
            command=lambda: self._step_week(1),
        ).pack(side="left")
        ttk.Button(
            toolbar,
            text="清除时段筛选",
            style="Small.TButton",
            command=self._clear_slot_filter,
        ).pack(side="right")

        plan_row = tk.Frame(tt_body, bg=CARD)
        plan_row.pack(fill="x", pady=(6, 0))
        tk.Label(
            plan_row,
            textvariable=self.plan_summary_var,
            bg=CARD,
            fg=PRIMARY,
            font=FONT_SMALL_BOLD,
            anchor="w",
        ).pack(side="left")
        self.plan_req_btn = ttk.Button(
            plan_row,
            text="培养计划要求",
            style="Small.TButton",
            command=self.show_plan_requirements,
        )
        self.plan_req_btn.pack(side="right")
        self.plan_recommend_btn = ttk.Button(
            plan_row,
            text="按计划推荐勾选",
            style="Small.TButton",
            command=self.recommend_plan_checks,
        )
        self.plan_recommend_btn.pack(side="right", padx=(0, 8))
        self.plan_only_check = ttk.Checkbutton(
            plan_row,
            text="只看计划内待选",
            variable=self.plan_only_var,
            command=self._on_plan_filter_changed,
            state="disabled",
        )
        self.plan_only_check.pack(side="right", padx=(0, 8))

        info_row = tk.Frame(tt_body, bg=CARD)
        info_row.pack(fill="x", pady=(6, 6))
        tk.Label(
            info_row,
            textvariable=self.slot_label_var,
            bg=CARD,
            fg=PRIMARY,
            font=FONT_SMALL_BOLD,
            anchor="w",
        ).pack(side="left")
        self.conflict_label = tk.Label(
            info_row,
            textvariable=self.conflict_summary_var,
            bg=CARD,
            fg=MUTED,
            font=FONT_SMALL_BOLD,
            anchor="e",
        )
        self.conflict_label.pack(side="right")

        grid_frame = tk.Frame(tt_body, bg=CARD)
        grid_frame.pack(fill="x")
        grid_frame.columnconfigure(0, weight=0, minsize=64)
        for col in range(1, 8):
            grid_frame.columnconfigure(col, weight=1, uniform="weekday")
        for row in range(0, PERIOD_OPTIONS + 1):
            grid_frame.rowconfigure(row, minsize=26)

        cell_font = ("Microsoft YaHei UI", 8)
        header_font = ("Microsoft YaHei UI", 8, "bold")
        tk.Label(
            grid_frame,
            text="节次\\星期",
            bg="#e3ecf9",
            fg=INK,
            font=header_font,
        ).grid(row=0, column=0, sticky="nsew", padx=1, pady=1)
        for day_index, day_name in enumerate(WEEKDAY_NAMES, start=1):
            tk.Label(
                grid_frame,
                text=day_name,
                bg="#e3ecf9",
                fg=INK,
                font=header_font,
            ).grid(row=0, column=day_index, sticky="nsew", padx=1, pady=1)
        for period in range(1, PERIOD_OPTIONS + 1):
            tk.Label(
                grid_frame,
                text=f"第{period}节",
                bg="#eef3fa",
                fg=MUTED,
                font=FONT_SMALL_BOLD,
            ).grid(row=period, column=0, sticky="nsew", padx=1, pady=1)
            for day_index in range(1, 8):
                cell = tk.Label(
                    grid_frame,
                    text="",
                    bg="#f8fafc",
                    fg="#94a3b8",
                    font=cell_font,
                    highlightthickness=1,
                    highlightbackground=BORDER,
                    cursor="hand2",
                )
                cell.grid(row=period, column=day_index, sticky="nsew", padx=1, pady=1)
                cell.bind("<Button-1>", lambda _e, d=day_index, p=period: self.on_slot_click(d, p))
                self.cell_labels[(day_index, period)] = cell

        tree_card = tk.Frame(tab, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        tree_card.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        tree_card.rowconfigure(0, weight=1)
        tree_card.columnconfigure(0, weight=1)

        self.tree = ttk.Treeview(
            tree_card,
            columns=[column[0] for column in COURSE_COLUMNS],
            show="headings",
            selectmode="extended",
            height=4,
        )
        for key, title, width, stretch in COURSE_COLUMNS:
            anchor = "center" if key in CENTERED_COLUMNS else "w"
            self.tree.heading(key, text=title, anchor=anchor)
            self.tree.column(key, width=width, minwidth=40, stretch=stretch, anchor=anchor)
        self.tree.tag_configure("muted", foreground="#94a3b8")
        self.tree.tag_configure("elective", foreground="#1d4ed8")
        self.tree.tag_configure("required", foreground=INK)
        tree_scroll = ttk.Scrollbar(tree_card, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(1, 0), pady=1)
        tree_scroll.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<Button-1>", self.on_tree_click)
        self.tree.bind("<Double-1>", self.on_tree_double_click)
        self.tree.bind("<space>", self.on_tree_space)

        bottom = tk.Frame(tab, bg=BG)
        # Reserve the action row before the expanding course table, so the
        # Apply/Clear buttons stay visible even on short/maximized screens.
        bottom.pack(side="bottom", fill="x", padx=16, pady=(0, 10), before=tree_card)
        left_info = tk.Frame(bottom, bg=BG)
        left_info.pack(side="left")
        tk.Label(left_info, textvariable=self.result_var, bg=BG, fg=MUTED, font=FONT_SMALL).pack(side="left")
        tk.Label(
            left_info,
            textvariable=self.check_summary_var,
            bg=BG,
            fg=PRIMARY,
            font=FONT_SMALL_BOLD,
        ).pack(side="left", padx=(14, 0))

        self.apply_checks_btn = ttk.Button(
            bottom,
            text="应用勾选到配置",
            style="Primary.TButton",
            command=self.apply_course_checks,
        )
        self.apply_checks_btn.pack(side="right")
        self.clear_checks_btn = ttk.Button(
            bottom,
            text="清空勾选",
            command=self.clear_all_checks,
        )
        self.clear_checks_btn.pack(side="right", padx=(0, 8))

    def _build_log_tab(self) -> None:
        self.tab_log = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_log, text="③ 运行日志")

        top = tk.Frame(self.tab_log, bg=BG)
        top.pack(fill="x", padx=16, pady=(12, 8))
        tk.Label(top, text="运行日志（实时）", bg=BG, fg=INK, font=FONT_SECTION).pack(side="left")
        ttk.Button(top, text="清空日志", style="Small.TButton", command=self.clear_log).pack(side="right")

        log_frame = tk.Frame(self.tab_log, bg=LOG_BG, highlightbackground="#1e2d4d", highlightthickness=1)
        log_frame.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)

        self.log_text = tk.Text(
            log_frame,
            bg=LOG_BG,
            fg=LOG_FG,
            insertbackground="#ffffff",
            relief="flat",
            font=FONT_MONO,
            wrap="word",
            padx=10,
            pady=8,
            state="disabled",
            highlightthickness=0,
        )
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll.grid(row=0, column=1, sticky="ns")

        hint = (
            "「验证登录」「检查余量」「开始抢课」的输出会实时显示在这里。"
            "循环抢课时可随时点下方的「停止任务」。"
        )
        tk.Label(
            self.tab_log,
            text=hint,
            bg=BG,
            fg=MUTED,
            font=FONT_SMALL,
            anchor="w",
            justify="left",
            wraplength=900,
        ).pack(fill="x", padx=16, pady=(0, 8))

    def _build_action_bar(self) -> None:
        bar = tk.Frame(self.root, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        bar.grid(row=2, column=0, sticky="ew")
        inner = tk.Frame(bar, bg=CARD)
        inner.pack(fill="x", padx=16, pady=10)

        tk.Label(inner, text="快捷操作", bg=CARD, fg=MUTED, font=FONT_SMALL_BOLD).pack(
            side="left", padx=(0, 10)
        )

        self.validate_btn = ttk.Button(
            inner,
            text="验证登录",
            command=lambda: self.run_operation(["--validate"], "验证登录"),
        )
        self.validate_btn.pack(side="left")
        self.check_btn = ttk.Button(
            inner,
            text="检查余量",
            command=lambda: self.run_operation(["--check"], "检查余量"),
        )
        self.check_btn.pack(side="left", padx=(6, 0))
        self.start_btn = ttk.Button(
            inner,
            text="开始抢课",
            style="Primary.TButton",
            command=lambda: self.run_operation(
                ["--start"],
                "开始抢课",
                confirm_message="将按当前配置提交一次选课请求，确定开始吗？",
            ),
        )
        self.start_btn.pack(side="left", padx=(10, 0))
        self.endless_btn = ttk.Button(
            inner,
            text="循环抢课",
            style="Accent.TButton",
            command=lambda: self.run_operation(
                ["--start", "--endless"],
                "循环抢课",
                confirm_message="循环抢课会持续重试直到成功或你点「停止任务」，确定开始吗？",
            ),
        )
        self.endless_btn.pack(side="left", padx=(6, 0))
        self.stop_btn = ttk.Button(
            inner,
            text="停止任务",
            style="Danger.TButton",
            command=self.stop_running_task,
            state="disabled",
        )
        self.stop_btn.pack(side="left", padx=(12, 0))
        self.run_buttons = [self.validate_btn, self.check_btn, self.start_btn, self.endless_btn]

        tk.Label(
            inner,
            text="先验证 → 查课 → 抢课",
            bg=CARD,
            fg=MUTED,
            font=FONT_SMALL,
        ).pack(side="right")

    def _build_status_bar(self) -> None:
        self.status_var = tk.StringVar(value="就绪")
        self.env_var = tk.StringVar(value="Python 环境已就绪 · 配置保存到 config.toml")

        bar = tk.Frame(self.root, bg="#e7eef8", height=28)
        bar.grid(row=3, column=0, sticky="ew")
        bar.grid_propagate(False)
        tk.Label(bar, textvariable=self.status_var, bg="#e7eef8", fg=INK, font=FONT_SMALL, anchor="w").pack(
            side="left", padx=14, pady=4
        )
        tk.Label(bar, textvariable=self.env_var, bg="#e7eef8", fg=MUTED, font=FONT_SMALL).pack(
            side="right", padx=14, pady=4
        )

    # ------------------------------------------------------------------
    # 通用小工具
    # ------------------------------------------------------------------

    def _set_course_text(self, course_ids: list[str]) -> None:
        self.course_text.configure(state="normal")
        self.course_text.delete("1.0", "end")
        if course_ids:
            self.course_text.insert("1.0", ", ".join(course_ids))
        if self.current_pid:
            self.course_text.configure(state="normal", bg="#ffffff")
        else:
            self.course_text.configure(state="disabled", bg="#eef2f7")

    def _get_course_text(self) -> str:
        return self.course_text.get("1.0", "end-1c").strip()

    def set_status(self, text: str) -> None:
        self.status_var.set(text)

    def _toggle_proxy_entry(self) -> None:
        self.proxy_entry.configure(state="normal" if self.use_proxy_var.get() else "disabled")

    def _find_table(self, profile_id: str) -> dict | None:
        for table in self.tables:
            if table["profileId"] == profile_id:
                return table
        return None

    def _load_saved_titles(self) -> dict[str, str]:
        try:
            data = json.loads(META_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(key): str(value) for key, value in data.items() if value}

    def _update_target_semester_from_titles(self) -> None:
        counts: dict[int, int] = {}
        for table in self.tables:
            for match in re.finditer(r"(\d+)\s*学期", str(table.get("title", ""))):
                semester = int(match.group(1))
                if 1 <= semester <= 12:
                    counts[semester] = counts.get(semester, 0) + 1
        if counts:
            self.target_semester = max(counts, key=lambda semester: counts[semester])

    def _save_saved_titles(self) -> None:
        titles = self._load_saved_titles()
        changed = False
        for table in self.tables:
            title = str(table.get("title", "") or "").strip()
            if title and title != "手动添加" and not title.startswith("选课批次 ") and titles.get(table["profileId"]) != title:
                titles[table["profileId"]] = title
                changed = True
        if not changed:
            return
        try:
            META_FILE.write_text(json.dumps(titles, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _store_current_course_text(self) -> None:
        if not self.current_pid:
            return
        table = self._find_table(self.current_pid)
        if table is not None:
            table["course_ids"] = launcher.parse_course_ids(self._get_course_text())

    def _update_current_batch_label(self) -> None:
        table = self._find_table(self.current_pid) if self.current_pid else None
        if table:
            title = table.get("title") or "未命名批次"
            self.current_batch_label.configure(
                text=f"当前编辑批次：{table['profileId']} · {title}"
            )
        else:
            self.current_batch_label.configure(text="当前编辑批次：尚未导入选课批次")

    def _load_course_text_for_pid(self, profile_id: str) -> None:
        table = self._find_table(profile_id) if profile_id else None
        self._set_course_text(list(table["course_ids"]) if table else [])
        self._update_current_batch_label()

    def _refresh_batch_tree(self, select_pid: str | None = None) -> None:
        if not hasattr(self, "batch_tree"):
            return
        self._store_current_course_text()
        self._refreshing_batches = True
        self.batch_tree.delete(*self.batch_tree.get_children())
        pid_set = {table["profileId"] for table in self.tables}
        if select_pid in pid_set:
            chosen = select_pid
        elif self.current_pid in pid_set:
            chosen = self.current_pid
        elif self.tables:
            chosen = self.tables[0]["profileId"]
        else:
            chosen = ""

        for table in self.tables:
            pid = table["profileId"]
            title = table.get("title") or "未命名批次"
            self.batch_tree.insert(
                "",
                "end",
                iid=pid,
                values=(pid, title, f"{len(table.get('course_ids', []))} 门"),
            )
        if chosen:
            self.batch_tree.selection_set(chosen)
            self.batch_tree.see(chosen)
        self.current_pid = chosen
        self._load_course_text_for_pid(chosen)
        self._refreshing_batches = False

    def _update_batch_row(self, profile_id: str) -> None:
        table = self._find_table(profile_id)
        if table is not None and self.batch_tree.exists(profile_id):
            self.batch_tree.item(
                profile_id,
                values=(profile_id, table.get("title") or "未命名批次", f"{len(table['course_ids'])} 门"),
            )

    def _on_batch_select(self, _event: tk.Event | None = None) -> None:
        if self._refreshing_batches:
            return
        selected = self.batch_tree.selection()
        if not selected:
            return
        new_pid = selected[0]
        if new_pid == self.current_pid:
            self._update_current_batch_label()
            return
        self._store_current_course_text()
        old_pid = self.current_pid
        if old_pid:
            self._update_batch_row(old_pid)
        self.current_pid = new_pid
        self._load_course_text_for_pid(new_pid)
        self.set_status(f"正在编辑批次 {new_pid} 的课程")

    def add_batch_manual(self) -> None:
        raw = simpledialog.askstring(
            "手动添加批次",
            "请输入 profileId（也可以粘贴含 profileId= 或 electionProfile.id= 的网址）：",
            parent=self.root,
        )
        if raw is None:
            return
        profile_id = launcher.normalize_profile_id(raw)
        if not profile_id or profile_id in {"114514", "1919810", "233"}:
            messagebox.showerror("profileId 无效", "请填写真实的 profileId 数字，或粘贴带参数的完整网址。", parent=self.root)
            return
        if self._find_table(profile_id):
            messagebox.showinfo("批次已存在", f"批次 {profile_id} 已经在列表里了。", parent=self.root)
            return
        self._store_current_course_text()
        self.tables.append({"profileId": profile_id, "title": "手动添加", "course_ids": []})
        self._refresh_batch_tree(select_pid=profile_id)
        self.set_status(f"已添加批次 {profile_id}，保存后生效")

    def remove_selected_batch(self) -> None:
        selected = self.batch_tree.selection()
        if not selected:
            messagebox.showinfo("未选择批次", "请先在上方列表中选中要删除的批次。", parent=self.root)
            return
        profile_id = selected[0]
        if not messagebox.askyesno(
            "删除批次",
            f"确定从配置中删除批次 {profile_id} 以及它下面的课程 ID 吗？",
            parent=self.root,
        ):
            return
        self._store_current_course_text()
        self.tables = [table for table in self.tables if table["profileId"] != profile_id]
        self.current_pid = ""
        self._refresh_batch_tree()
        self.set_status(f"已删除批次 {profile_id}，保存后生效")

    def _update_preserve_note(self) -> None:
        text = ""
        if self.loaded_cfg and self.loaded_cfg["USER_CONFIGS"]:
            extra_users = max(0, len(self.loaded_cfg["USER_CONFIGS"]) - 1)
            if extra_users:
                text = f"提示：现有配置中另有 {extra_users} 个账号，保存时会原样保留。"
        self.preserve_note.configure(text=text)

    def _normalize_cookie_fields(self, _event: tk.Event | None = None) -> None:
        js_raw = self.js_var.get().strip()
        sn_raw = self.sn_var.get().strip()
        js = launcher.extract_cookie_value(js_raw, "JSESSIONID") if js_raw else ""
        sn = launcher.extract_cookie_value(sn_raw, "SERVERNAME") if sn_raw else ""
        if js_raw and not sn:
            sn = launcher.extract_cookie_value(js_raw, "SERVERNAME")
        if sn_raw and not js:
            js = launcher.extract_cookie_value(sn_raw, "JSESSIONID")
        if js:
            self.js_var.set(js)
        if sn:
            self.sn_var.set(sn)

    def _normalize_param_fields(self, _event: tk.Event | None = None) -> None:
        if self.project_var.get().strip():
            value = launcher.normalize_api_param(self.project_var.get(), "projectId")
            if value:
                self.project_var.set(value)
        if self.semester_var.get().strip():
            value = launcher.normalize_api_param(self.semester_var.get(), "semesterId")
            if value:
                self.semester_var.set(value)

    # ------------------------------------------------------------------
    # 登录与 Cookie
    # ------------------------------------------------------------------

    def open_login(self) -> None:
        opened = launcher.open_login_browser()
        if opened:
            self.set_status("已打开教务系统登录页：登录并进入选课页面后，可复制 Cookie 整行再点「从剪贴板导入 Cookie」")
        else:
            messagebox.showwarning(
                "未能自动打开浏览器",
                f"请手动在浏览器打开：\n{launcher.LOGIN_URL}",
                parent=self.root,
            )

    def show_cookie_help(self) -> None:
        messagebox.showinfo(
            "如何复制 Cookie",
            "1. 在弹出的浏览器里登录教务系统，并进入选课页面。\n"
            "2. 按 F12 打开开发者工具，切换到 Network（网络）标签。\n"
            "3. 刷新页面，点任意一个发往 jw.shiep.edu.cn 的请求。\n"
            "4. 在 Request Headers（请求标头）里找到 Cookie 这一行，复制整行。\n"
            "5. 回到本程序，点「从剪贴板导入 Cookie」。\n\n"
            "它会自动识别 JSESSIONID 和 SERVERNAME。\n"
            "如果只找到单个值，也可以在下方输入框分别粘贴。",
            parent=self.root,
        )

    def import_cookie_from_clipboard(self) -> None:
        try:
            raw = self.root.clipboard_get()
        except tk.TclError:
            messagebox.showwarning("剪贴板为空", "剪贴板里没有文字，请先复制 Cookie 整行。", parent=self.root)
            return
        if not raw.strip():
            messagebox.showwarning("剪贴板为空", "剪贴板里没有文字，请先复制 Cookie 整行。", parent=self.root)
            return

        js = launcher.extract_cookie_value(raw, "JSESSIONID")
        sn = launcher.extract_cookie_value(raw, "SERVERNAME")
        if not js and not sn:
            messagebox.showwarning(
                "没有识别到 Cookie",
                "剪贴板里没有找到 JSESSIONID 或 SERVERNAME。\n\n"
                "请在 F12 → Network（网络）里复制包含 Cookie: JSESSIONID=...; SERVERNAME=... 的整行内容，再试一次。",
                parent=self.root,
            )
            return

        if js:
            self.js_var.set(js)
        if sn:
            self.sn_var.set(sn)

        if js and sn:
            self.auto_status_var.set("已从剪贴板导入 Cookie，正在自动识别全部选课批次和参数...")
            self.set_status("已导入 Cookie，开始自动识别批次")
            self.root.after(80, self.start_cookie_discovery)
        else:
            missing = "SERVERNAME" if js else "JSESSIONID"
            messagebox.showinfo(
                "已导入一部分",
                f"已导入其中一个 Cookie；剪贴板里没有识别到 {missing}。\n"
                f"请到 F12 → Application（应用）→ Cookies → jw.shiep.edu.cn 找到 {missing}，"
                "复制值后粘贴到对应输入框。",
                parent=self.root,
            )

    # ------------------------------------------------------------------
    # 自动打开浏览器 / 自动识别全部信息
    # ------------------------------------------------------------------

    def _set_auto_ui(self, running: bool) -> None:
        self.auto_import_running = running
        self.auto_import_btn.configure(state="disabled" if running else "normal")
        if hasattr(self, "cookie_discover_btn"):
            self.cookie_discover_btn.configure(state="disabled" if running else "normal")

    def start_auto_import(self) -> None:
        if self.auto_import_running:
            messagebox.showinfo("正在识别", "自动识别正在进行中，请在弹出的浏览器里完成登录。", parent=self.root)
            return
        if self.proc is not None and self.proc.poll() is None:
            messagebox.showinfo("任务运行中", "当前有抢课/检查任务正在运行，请先停止或等待结束。", parent=self.root)
            return

        fd, output_path = tempfile.mkstemp(prefix="shiep_auto_", suffix=".json")
        os.close(fd)
        self.auto_output_path = output_path
        self._set_auto_ui(True)
        self.auto_status_var.set("正在打开独立浏览器窗口，请稍候...")
        self.set_status("正在打开浏览器：登录后会自动识别全部信息")

        env = launcher.child_env()
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        cmd = [str(VENV_PY), str(AUTO_IMPORT), output_path]
        try:
            self.auto_proc = subprocess.Popen(
                cmd,
                cwd=str(ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            self._set_auto_ui(False)
            self.auto_status_var.set(f"自动识别启动失败：{exc}")
            messagebox.showerror("启动失败", f"无法启动自动识别：{exc}", parent=self.root)
            return

        threading.Thread(
            target=self._auto_import_worker,
            args=(self.auto_proc, output_path, [output_path]),
            daemon=True,
        ).start()

    def start_cookie_discovery(self) -> None:
        if self.auto_import_running:
            messagebox.showinfo("正在识别", "自动识别正在进行中，请稍候。", parent=self.root)
            return
        if self.proc is not None and self.proc.poll() is None:
            messagebox.showinfo("任务运行中", "当前有抢课/检查任务正在运行，请先停止或等待结束。", parent=self.root)
            return

        js, sn = self._normalized_cookie_values()
        if not js or not sn or launcher.is_placeholder(js) or launcher.is_placeholder(sn):
            messagebox.showwarning(
                "缺少 Cookie",
                "请先点「打开浏览器登录并自动识别」，或从浏览器复制 Cookie 后点「从剪贴板导入 Cookie」。",
                parent=self.root,
            )
            return

        fd_in, cookies_path = tempfile.mkstemp(prefix="shiep_cookie_", suffix=".json")
        os.close(fd_in)
        Path(cookies_path).write_text(
            json.dumps({"JSESSIONID": js, "SERVERNAME": sn}, ensure_ascii=False),
            encoding="utf-8",
        )
        fd_out, output_path = tempfile.mkstemp(prefix="shiep_cookie_auto_", suffix=".json")
        os.close(fd_out)
        self.auto_output_path = output_path
        self._set_auto_ui(True)
        self.auto_status_var.set("正在用当前 Cookie 自动识别全部选课批次和参数...")
        self.set_status("正在自动识别选课批次和 API 参数...")

        env = launcher.child_env()
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        cmd = [str(VENV_PY), str(AUTO_IMPORT), "--cookie-only", cookies_path, output_path]
        try:
            self.auto_proc = subprocess.Popen(
                cmd,
                cwd=str(ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            self._set_auto_ui(False)
            self.auto_status_var.set(f"自动识别启动失败：{exc}")
            messagebox.showerror("启动失败", f"无法启动自动识别：{exc}", parent=self.root)
            return

        threading.Thread(
            target=self._auto_import_worker,
            args=(self.auto_proc, output_path, [output_path, cookies_path]),
            daemon=True,
        ).start()

    def _auto_import_worker(
        self,
        proc: subprocess.Popen[str],
        output_path: str,
        cleanup_paths: list[str],
    ) -> None:
        data: dict
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    text = line.rstrip("\r\n")
                    if text.startswith("STATUS:"):
                        self.events.put(("auto_status", text[7:].strip()))
            code = proc.wait()
            result_text = ""
            try:
                result_text = Path(output_path).read_text(encoding="utf-8")
            except OSError:
                pass
            if result_text.strip():
                data = json.loads(result_text)
            else:
                data = {"ok": False, "error": f"自动识别没有返回结果（退出码 {code}）。"}
        except Exception as exc:
            data = {"ok": False, "error": f"自动识别异常：{type(exc).__name__}: {exc}"}
        finally:
            for path in cleanup_paths:
                try:
                    Path(path).unlink(missing_ok=True)
                except OSError:
                    pass
        self.events.put(("auto_done", data))

    def _handle_auto_status(self, message: str) -> None:
        if message:
            self.auto_status_var.set(message)
            self.set_status(message)

    def _handle_auto_done(self, data: dict) -> None:
        self._set_auto_ui(False)
        self.auto_proc = None
        self.auto_output_path = None

        if not data.get("ok"):
            error = str(data.get("error") or "自动识别失败")
            self.auto_status_var.set(f"自动识别未完成：{error}")
            self.set_status("自动识别未完成")
            messagebox.showwarning(
                "自动识别未完成",
                f"{error}\n\n可以重试「打开浏览器登录并自动识别」，或使用「仅打开登录页」后点「从剪贴板导入 Cookie」。",
                parent=self.root,
            )
            return

        cookie_data = data.get("cookies") or {}
        js = str(cookie_data.get("JSESSIONID") or "").strip()
        sn = str(cookie_data.get("SERVERNAME") or "").strip()
        if js:
            self.js_var.set(js)
        if sn:
            self.sn_var.set(sn)

        self._store_current_course_text()
        old_course_map = {table["profileId"]: list(table["course_ids"]) for table in self.tables}
        new_tables: list[dict] = []
        seen: set[str] = set()
        for profile in data.get("profiles") or []:
            profile_id = launcher.normalize_profile_id(str(profile.get("profileId", "")))
            if not profile_id or profile_id in seen:
                continue
            seen.add(profile_id)
            title = str(profile.get("title") or f"选课批次 {profile_id}").strip()[:90]
            new_tables.append(
                {
                    "profileId": profile_id,
                    "title": title,
                    "course_ids": old_course_map.get(profile_id, []),
                }
            )

        if not new_tables:
            error = "识别到了 Cookie，但没有找到任何选课批次。"
            self.auto_status_var.set(error)
            messagebox.showwarning("未识别到批次", error, parent=self.root)
            return

        self.tables = new_tables
        self.current_pid = ""
        self._refresh_batch_tree()
        self._save_saved_titles()
        self._update_target_semester_from_titles()

        project_id = str(data.get("projectId") or "").strip()
        semester_id = str(data.get("semesterId") or "").strip()
        if project_id:
            self.project_var.set(project_id)
        if semester_id:
            self.semester_var.set(semester_id)

        cfg = self.save_config_from_form(show_message=False)
        if cfg is None:
            return
        self._reset_course_view()

        parts = [f"已自动识别 {len(new_tables)} 个选课批次和 Cookie"]
        if project_id and semester_id:
            parts.append("已填入 projectId / semesterId" if data.get("params_verified") else "已填入 projectId / semesterId（待验证）")
        elif self.project_var.get().strip() and self.semester_var.get().strip():
            parts.append("沿用已填写的 projectId / semesterId")
        else:
            parts.append("projectId / semesterId 未识别，请手动补充")
        warnings = [str(item) for item in data.get("warnings") or [] if item]
        if warnings:
            parts.append(warnings[0])

        message = "；".join(parts)
        self.auto_status_var.set(message)
        self.set_status(message)
        messagebox.showinfo(
            "自动识别完成",
            f"{message}\n\n配置已自动保存。接下来可切到「查询课程」，搜索并勾选课程，再点「应用勾选到配置」。",
            parent=self.root,
        )

    # ------------------------------------------------------------------
    # 保存配置
    # ------------------------------------------------------------------

    def _normalized_cookie_values(self) -> tuple[str, str]:
        js_raw = self.js_var.get().strip()
        sn_raw = self.sn_var.get().strip()
        js = launcher.extract_cookie_value(js_raw, "JSESSIONID") if js_raw else ""
        sn = launcher.extract_cookie_value(sn_raw, "SERVERNAME") if sn_raw else ""
        if js_raw:
            if not sn:
                sn = launcher.extract_cookie_value(js_raw, "SERVERNAME")
        if sn_raw:
            if not js:
                js = launcher.extract_cookie_value(sn_raw, "JSESSIONID")
        return js, sn

    def save_config_from_form(self, *, show_message: bool = False) -> dict | None:
        js, sn = self._normalized_cookie_values()
        if not js or launcher.is_placeholder(js):
            messagebox.showerror(
                "JSESSIONID 无效",
                "请先点「打开浏览器登录并自动识别」，或登录后点「从剪贴板导入 Cookie」。",
                parent=self.root,
            )
            return None
        if not sn or launcher.is_placeholder(sn):
            messagebox.showerror(
                "SERVERNAME 无效",
                "请先点「打开浏览器登录并自动识别」，或登录后点「从剪贴板导入 Cookie」。",
                parent=self.root,
            )
            return None

        label = self.label_var.get().strip() or "我的账号"

        self._store_current_course_text()
        if not self.tables:
            messagebox.showerror(
                "缺少选课批次",
                "还没有任何选课批次。\n请点「打开浏览器登录并自动识别」，或点「用当前 Cookie 识别批次」/「手动添加批次」。",
                parent=self.root,
            )
            return None

        normalized_tables: list[dict] = []
        seen_pids: set[str] = set()
        for table in self.tables:
            profile_id = launcher.normalize_profile_id(str(table.get("profileId", "")))
            if not profile_id or profile_id in {"114514", "1919810", "233"}:
                messagebox.showerror(
                    "选课批次无效",
                    f"批次 profileId「{table.get('profileId', '')}」看起来不正确，请删除它后重新自动识别或手动添加。",
                    parent=self.root,
                )
                return None
            if profile_id in seen_pids:
                continue
            seen_pids.add(profile_id)
            normalized_ids = launcher.parse_course_ids(" ".join(str(cid) for cid in table.get("course_ids", [])))
            normalized_tables.append(
                {
                    "profileId": profile_id,
                    "title": str(table.get("title", "") or "").strip(),
                    "course_ids": normalized_ids,
                }
            )
        self.tables = normalized_tables

        project_raw = self.project_var.get().strip()
        project = launcher.normalize_api_param(project_raw, "projectId") if project_raw else ""
        if project_raw and not project:
            messagebox.showerror(
                "projectId 无效",
                "projectId 只需填一个值，或粘贴包含 projectId= 的完整网址；不确定可以先留空。",
                parent=self.root,
            )
            return None

        semester_raw = self.semester_var.get().strip()
        semester = launcher.normalize_api_param(semester_raw, "semesterId") if semester_raw else ""
        if semester_raw and not semester:
            messagebox.showerror(
                "semesterId 无效",
                "semesterId 只需填一个值，或粘贴包含 semesterId= 的完整网址；不确定可以先留空。",
                parent=self.root,
            )
            return None

        use_proxy = bool(self.use_proxy_var.get())
        proxy_url = self.proxy_var.get().strip()
        if use_proxy and not proxy_url.startswith(("socks5://", "socks5h://", "socks4://")):
            messagebox.showerror(
                "代理地址无效",
                "代理地址需要以 socks5:// 开头，例如 socks5://127.0.0.1:1080。",
                parent=self.root,
            )
            return None

        base = copy.deepcopy(self.loaded_cfg) if self.loaded_cfg else None
        if base and base["USER_CONFIGS"]:
            first = base["USER_CONFIGS"][0]
            extra_users = copy.deepcopy(base["USER_CONFIGS"][1:])
            old_first_pids = {table["profileId"] for table in first["tables"]}
            old_inquiry = base["INQUIRY_USER_DATA"]
            old_inquiry_extra_pids = [
                pid for pid in old_inquiry.get("profileId", []) if pid and pid not in old_first_pids
            ]
            inquiry_label = old_inquiry.get("label") or "DefaultInquiryUser"
            preserve_inquiry_cookie = bool(extra_users) and launcher.cookie_pair_ready(
                old_inquiry.get("cookies", {})
            )
            inquiry_cookies = (
                dict(old_inquiry["cookies"])
                if preserve_inquiry_cookie
                else {"JSESSIONID": js, "SERVERNAME": sn}
            )
        else:
            extra_users = []
            old_inquiry_extra_pids = []
            inquiry_label = "DefaultInquiryUser"
            inquiry_cookies = {"JSESSIONID": js, "SERVERNAME": sn}

        new_user = {
            "label": label,
            "tables": [
                {"profileId": table["profileId"], "course_ids": list(table["course_ids"])}
                for table in self.tables
            ],
            "cookies": {"JSESSIONID": js, "SERVERNAME": sn},
        }

        inquiry_pids: list[str] = []
        for pid in [table["profileId"] for table in self.tables] + old_inquiry_extra_pids:
            if pid and pid not in inquiry_pids:
                inquiry_pids.append(pid)

        cfg = {
            "USE_PROXY": use_proxy,
            "proxies": {"all": proxy_url},
            "USER_CONFIGS": [new_user] + extra_users,
            "INQUIRY_USER_DATA": {
                "label": inquiry_label,
                "profileId": inquiry_pids,
                "cookies": inquiry_cookies,
            },
            "ENROLLMENT_DATA_API_PARAMS": {"projectId": project, "semesterId": semester},
        }

        try:
            launcher.save_config(cfg)
        except launcher.ConfigWriteError as exc:
            messagebox.showerror("保存失败", str(exc), parent=self.root)
            return None

        self.loaded_cfg = cfg
        self.auto_open_login = False
        self.label_var.set(label)
        self.js_var.set(js)
        self.sn_var.set(sn)
        self.project_var.set(project)
        self.semester_var.set(semester)
        if self.current_pid not in {table["profileId"] for table in self.tables}:
            self.current_pid = self.tables[0]["profileId"] if self.tables else ""
        current_table = self._find_table(self.current_pid)
        self._set_course_text(list(current_table["course_ids"]) if current_table else [])
        for table in self.tables:
            self._update_batch_row(table["profileId"])
        self._update_current_batch_label()
        self._update_preserve_note()

        if show_message:
            self.set_status(f"配置已保存到 config.toml（{len(self.tables)} 个选课批次）")
        return cfg

    # ------------------------------------------------------------------
    # 课程查询
    # ------------------------------------------------------------------

    def on_search_clicked(self) -> None:
        if self.slot_filter is not None:
            self.slot_filter = None
            self._update_slot_label()
            self._refresh_timetable()
        if self.all_courses is None:
            self.fetch_courses()
        else:
            self.filter_and_show_courses()

    def on_show_all(self) -> None:
        self.search_text_var.set("")
        if self.slot_filter is not None:
            self.slot_filter = None
            self._update_slot_label()
            self._refresh_timetable()
        if self.all_courses is None:
            self.fetch_courses()
        else:
            self.filter_and_show_courses()

    def _set_query_controls_state(self, state: str) -> None:
        self.search_btn.configure(state=state)
        self.show_all_btn.configure(state=state)
        self.refetch_btn.configure(state=state)

    def fetch_courses(self) -> None:
        if self.query_running:
            return
        if self.auto_import_running:
            messagebox.showinfo("正在识别", "自动识别正在进行中，请等它完成后再查询课程。", parent=self.root)
            return
        if self.course_checks_dirty and self.all_courses is not None:
            if not messagebox.askyesno(
                "重新获取课程",
                "当前有尚未应用的勾选修改，重新获取会重置勾选状态，确定继续吗？",
                parent=self.root,
            ):
                return
        cfg = self.save_config_from_form(show_message=False)
        if cfg is None:
            return
        if not launcher.api_complete(cfg):
            messagebox.showwarning(
                "缺少 API 参数",
                "查询课程需要 projectId 和 semesterId。\n"
                "请在「账号与配置」页填好（可在 F12 → Network 的选课请求参数里找到），保存后再搜索。",
                parent=self.root,
            )
            return

        fd, output_path = tempfile.mkstemp(prefix="shiep_query_", suffix=".json")
        os.close(fd)
        self.query_output_path = output_path
        self.query_running = True
        self._set_query_controls_state("disabled")
        self.query_status_var.set("正在连接教务系统获取课程列表和余量，请稍候...")
        self.set_status("正在获取课程列表...")
        self.notebook.select(1)
        thread = threading.Thread(target=self._query_worker, args=(output_path,), daemon=True)
        thread.start()

    def _query_worker(self, output_path: str) -> None:
        data: dict
        try:
            env = launcher.child_env()
            env["PYTHONUTF8"] = "1"
            env["PYTHONUNBUFFERED"] = "1"
            proc = subprocess.run(
                [str(VENV_PY), str(GUI_QUERY), output_path],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            text = ""
            try:
                text = Path(output_path).read_text(encoding="utf-8")
            except OSError:
                pass
            if text.strip():
                data = json.loads(text)
            else:
                detail = (proc.stderr or proc.stdout or f"查询脚本退出码 {proc.returncode}").strip()
                data = {"ok": False, "error": detail[-1500:] or "查询脚本没有返回结果"}
        except Exception as exc:
            data = {"ok": False, "error": f"查询失败：{type(exc).__name__}: {exc}"}
        finally:
            try:
                Path(output_path).unlink(missing_ok=True)
            except OSError:
                pass
        self.events.put(("query_done", data))

    def _handle_query_done(self, data: dict) -> None:
        self.query_running = False
        self.query_output_path = None
        self._set_query_controls_state("normal")

        if not data.get("ok"):
            self.query_status_var.set("查询失败")
            self.set_status("课程查询失败")
            messagebox.showerror("查询失败", data.get("error", "未知错误"), parent=self.root)
            return

        self.all_courses = list(data.get("courses", []))
        plan_notes = self._apply_plan_bundle(data.get("plan"), self.all_courses)
        self._init_course_checks_from_tables()
        now = time.strftime("%H:%M:%S")
        missing_batches: list[str] = []
        other_warnings: list[str] = []
        for item in data.get("warnings") or []:
            text = str(item)
            if text.startswith("profileId ") and "未获取到课程数据" in text:
                missing_batches.append(text.split()[1])
            elif text:
                other_warnings.append(text)
        warnings = list(other_warnings)
        if missing_batches:
            warnings.insert(0, f"批次 {'、'.join(missing_batches)} 暂无课程数据")
        warnings.extend(plan_notes)
        status = f"已获取 {len(self.all_courses)} 门课程（{now}）。"
        if self.plan is not None or self.completion is not None:
            suggested_count = sum(1 for course in self.all_courses if (course.get("plan") or {}).get("suggested"))
            hidden = [course for course in self.all_courses if not (course.get("plan") or {}).get("suggested")]
            status += f"计划内待选 {suggested_count} 门"
            if hidden:
                english_hidden = sum(
                    1
                    for course in hidden
                    if (course.get("plan") or {}).get("status") in ("english_done", "other_level")
                )
                other_hidden = len(hidden) - english_hidden
                reasons: list[str] = []
                if english_hidden:
                    reasons.append(f"其他英语分级 {english_hidden} 个班")
                if other_hidden:
                    reasons.append(f"其他 {other_hidden} 门")
                status += (
                    f"，已折叠 {len(hidden)} 门（{'、'.join(reasons)}）"
                    "；取消勾选「只看计划内待选」可查看全部。"
                )
        if warnings:
            status += " " + "；".join(warnings)
        status += " 勾选后点右下角「应用勾选到配置」保存。"
        self.query_status_var.set(status)
        self.filter_and_show_courses()
        self._refresh_timetable()
        self._update_check_summary()
        self.set_status(f"课程列表已更新（{len(self.all_courses)} 门）")

    def _apply_plan_bundle(self, bundle: object, courses: list[dict]) -> list[str]:
        notes: list[str] = []
        self.plan = None
        self.completion = None
        self.plan_bundle = bundle if isinstance(bundle, dict) else None
        self.plan_error = ""
        if (
            isinstance(bundle, dict)
            and bundle.get("ok")
            and (isinstance(bundle.get("plan"), dict) or isinstance(bundle.get("completion"), dict))
        ):
            plan = bundle.get("plan")
            completion = bundle.get("completion")
            self.plan = plan if isinstance(plan, dict) else None
            self.completion = completion if isinstance(completion, dict) else None
            for course in courses:
                course["plan"] = plan_tools.annotate_course(
                    course, self.plan, self.completion, self.target_semester
                )
            notes.extend(str(item) for item in (bundle.get("warnings") or []))
            self._update_plan_controls(True)
        else:
            if isinstance(bundle, dict):
                self.plan_error = str(bundle.get("error") or "未读取到培养计划")
            else:
                self.plan_error = "未读取到培养计划"
            for course in courses:
                course["plan"] = {
                    "in_plan": False,
                    "category": "",
                    "semesters": [],
                    "status": "unknown",
                    "label": "未读取计划",
                    "detail": self.plan_error,
                    "suggested": True,
                }
            notes.append(f"培养计划读取失败：{self.plan_error}")
            self._update_plan_controls(False)
        self._update_plan_summary()
        return notes

    def _update_plan_controls(self, available: bool) -> None:
        if not hasattr(self, "plan_only_check"):
            return
        state = "normal" if available else "disabled"
        self.plan_only_check.configure(state=state)
        self.plan_recommend_btn.configure(state=state)
        if available:
            if not self.plan_only_initialized:
                self.plan_only_var.set(True)
                self.plan_only_initialized = True
        else:
            self.plan_only_var.set(False)

    def _update_plan_summary(self) -> None:
        if not hasattr(self, "plan_summary_var"):
            return
        if not self.plan and not self.completion:
            message = self.plan_error or "尚未读取"
            if len(message) > 46:
                message = message[:45] + "…"
            self.plan_summary_var.set(f"培养计划：未读取（{message}）")
            return
        info = (self.completion or {}).get("info") or {}
        major = str(info.get("专业/方向") or "").strip()
        grade = str(info.get("年级") or "").strip()
        head = "培养计划" if self.plan else "培养计划完成情况"
        parts = [head]
        if grade or major:
            parts.append(f"{grade}级 {major}".strip())
        elif self.plan and self.plan.get("title"):
            parts.append(str(self.plan.get("title"))[:48])
        total = (self.completion or {}).get("total_required")
        if total is None and self.plan:
            total = self.plan.get("total_required")
        earned = (self.completion or {}).get("earned")
        if total is not None:
            parts.append(f"应修{float(total):g}分")
        if earned is not None:
            parts.append(f"已修{float(earned):g}分")
        parts.append(f"目标第{self.target_semester}学期")
        self.plan_summary_var.set(" · ".join(parts))

    def _on_plan_filter_changed(self) -> None:
        if self.all_courses is None:
            return
        self.filter_and_show_courses()
        if self.plan_only_var.get():
            self.set_status("已筛选为只看计划内待选课程（取消勾选可查看全部）")
        else:
            self.set_status("已显示全部课程（含英语分级在读/无需选的课程）")

    def _course_key(self, course: dict) -> tuple[str, str]:
        profile_id = launcher.normalize_profile_id(str(course.get("profileId", ""))) or self.current_pid
        course_id = str(course.get("id", "")).strip()
        return profile_id, course_id

    def _is_course_checked(self, course: dict) -> bool:
        return bool(self.course_checks.get(self._course_key(course), False))

    def _init_course_checks_from_tables(self) -> None:
        checks: dict[tuple[str, str], bool] = {}
        for course in self.all_courses or []:
            profile_id, course_id = self._course_key(course)
            if not profile_id or not course_id:
                continue
            table = self._find_table(profile_id)
            checks[(profile_id, course_id)] = bool(table and course_id in table["course_ids"])
        self.course_checks = checks
        self.course_checks_dirty = False

    # ---------------------- 课表与时间冲突 ----------------------

    def _arrangements(self, course: dict) -> list[dict]:
        result: list[dict] = []
        raw_items = course.get("arrange") or []
        if not isinstance(raw_items, list):
            return result
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            try:
                day = int(raw.get("weekDay"))
                start = int(raw.get("startUnit"))
                end = int(raw.get("endUnit"))
            except (TypeError, ValueError):
                continue
            if not (1 <= day <= 7 and 1 <= start <= end <= PERIOD_OPTIONS):
                continue
            weeks_raw = raw.get("weeks")
            weeks: list[int] = []
            if isinstance(weeks_raw, list):
                for item in weeks_raw:
                    try:
                        week = int(item)
                    except (TypeError, ValueError):
                        continue
                    if week > 0 and week not in weeks:
                        weeks.append(week)
            weeks.sort()
            result.append(
                {
                    "day": day,
                    "start": start,
                    "end": end,
                    "weeks": weeks,
                    "digest": str(raw.get("weekStateDigest") or "").strip(),
                    "rooms": str(raw.get("rooms") or "").strip(),
                }
            )
        return result

    @staticmethod
    def _format_weeks_compact(weeks: list[int]) -> str:
        clean = sorted({int(week) for week in weeks if int(week) > 0})
        if not clean:
            return ""
        ranges: list[str] = []
        start = prev = clean[0]
        for week in clean[1:]:
            if week == prev + 1:
                prev = week
                continue
            ranges.append(str(start) if start == prev else f"{start}-{prev}")
            start = prev = week
        ranges.append(str(start) if start == prev else f"{start}-{prev}")
        return ",".join(ranges) + "周"

    def _week_text(self, arrangement: dict) -> str:
        digest = arrangement.get("digest") or ""
        if digest:
            return digest if digest.endswith("周") else digest + "周"
        return self._format_weeks_compact(arrangement.get("weeks") or [])

    def _format_schedule(
        self,
        course: dict,
        *,
        day: int | None = None,
        period: int | None = None,
        week: int | None = None,
    ) -> str:
        arrangements = self._arrangements(course)
        if day is not None and period is not None:
            matched = [
                item
                for item in arrangements
                if item["day"] == day
                and item["start"] <= period <= item["end"]
                and (week is None or not item["weeks"] or week in item["weeks"])
            ]
            if not matched:
                return "—"
            parts: list[str] = []
            for item in matched[:2]:
                unit = (
                    f"{item['start']}-{item['end']}节"
                    if item["start"] != item["end"]
                    else f"第{item['start']}节"
                )
                week_text = self._week_text(item)
                room = f" {item['rooms']}" if item["rooms"] else ""
                text = f"周{WEEKDAY_SHORT[item['day'] - 1]}{unit} {week_text}{room}".strip()
                if text not in parts:
                    parts.append(text)
            suffix = f" 等{len(matched)}段" if len(matched) > 2 else ""
            return "；".join(parts) + suffix

        if not arrangements:
            return "暂无排课"
        first = arrangements[0]
        unit = (
            f"{first['start']}-{first['end']}节"
            if first["start"] != first["end"]
            else f"第{first['start']}节"
        )
        room = f" {first['rooms']}" if first["rooms"] else ""
        text = f"周{WEEKDAY_SHORT[first['day'] - 1]}{unit} {self._week_text(first)}{room}".strip()
        if len(arrangements) > 1:
            text += f" 等{len(arrangements)}段"
        return text

    def _course_meets_slot(self, course: dict, day: int, period: int, week: int) -> bool:
        for item in self._arrangements(course):
            if item["day"] != day:
                continue
            if not (item["start"] <= period <= item["end"]):
                continue
            if item["weeks"] and week not in item["weeks"]:
                continue
            return True
        return False

    def _find_conflicts(self, selected_courses: list[dict] | None = None) -> list[dict]:
        if selected_courses is None:
            selected_courses = []
            seen: set[tuple[str, str]] = set()
            for course in self.all_courses or []:
                key = self._course_key(course)
                if not key[0] or not key[1] or key in seen:
                    continue
                if self.course_checks.get(key, False):
                    seen.add(key)
                    selected_courses.append(course)

        entries: list[tuple[tuple[str, str], dict, list[dict]]] = []
        for course in selected_courses:
            key = self._course_key(course)
            arrangements = self._arrangements(course)
            if key[0] and key[1] and arrangements:
                entries.append((key, course, arrangements))

        conflicts: list[dict] = []
        for index, (key_a, course_a, arrangements_a) in enumerate(entries):
            for key_b, course_b, arrangements_b in entries[index + 1 :]:
                if key_a == key_b:
                    continue
                found = None
                for arr_a in arrangements_a:
                    for arr_b in arrangements_b:
                        if arr_a["day"] != arr_b["day"]:
                            continue
                        overlap_start = max(arr_a["start"], arr_b["start"])
                        overlap_end = min(arr_a["end"], arr_b["end"])
                        if overlap_start > overlap_end:
                            continue
                        weeks_a = set(arr_a["weeks"])
                        weeks_b = set(arr_b["weeks"])
                        if weeks_a and weeks_b:
                            shared = weeks_a & weeks_b
                            if not shared:
                                continue
                        else:
                            shared = weeks_a | weeks_b
                        found = {
                            "a": course_a,
                            "b": course_b,
                            "day": arr_a["day"],
                            "start": overlap_start,
                            "end": overlap_end,
                            "weeks": sorted(shared),
                        }
                        break
                    if found:
                        break
                if found:
                    conflicts.append(found)
        return conflicts

    def _conflict_description(self, conflict: dict) -> str:
        unit_text = (
            f"第{conflict['start']}节"
            if conflict["start"] == conflict["end"]
            else f"第{conflict['start']}-{conflict['end']}节"
        )
        weeks_text = self._format_weeks_compact(conflict.get("weeks") or [])
        if not weeks_text:
            weeks_text = "周次重叠"
        def course_label(course: dict) -> str:
            no = str(course.get("no") or "").strip()
            return f"《{course.get('name', '')}》" + (f"({no})" if no else "")

        return (
            f"{course_label(conflict['a'])} 与 {course_label(conflict['b'])}"
            f"：{WEEKDAY_NAMES[conflict['day'] - 1]} {unit_text}，{weeks_text}"
        )

    @staticmethod
    def _short_course_name(name: str, limit: int = 10) -> str:
        text = re.sub(r"\s+", "", str(name or ""))
        if len(text) <= limit:
            return text
        return text[: limit - 1] + "…"

    def _update_slot_label(self) -> None:
        if self.slot_filter is not None:
            day, period = self.slot_filter
            self.slot_label_var.set(
                f"当前时段：{WEEKDAY_NAMES[day - 1]} 第{period}节（第{self.selected_week}周）→ 下方为该时段可选课程"
            )
        else:
            self.slot_label_var.set(
                f"点击课表中的任意格子，展开该天该节次的可选课程（当前第{self.selected_week}周）"
            )

    def _refresh_timetable(self) -> None:
        if not hasattr(self, "cell_labels") or not self.cell_labels:
            return

        selected: dict[tuple[str, str], dict] = {}
        for course in self.all_courses or []:
            key = self._course_key(course)
            if not key[0] or not key[1] or key in selected:
                continue
            if self.course_checks.get(key, False):
                selected[key] = course

        self.current_conflicts = self._find_conflicts(list(selected.values())) if selected else []

        cell_data: dict[tuple[int, int], dict[tuple[str, str], dict]] = {}
        for key, course in selected.items():
            for item in self._arrangements(course):
                if item["weeks"] and self.selected_week not in item["weeks"]:
                    continue
                for period in range(item["start"], item["end"] + 1):
                    cell_data.setdefault((item["day"], period), {})[key] = course

        for (day, period), cell in self.cell_labels.items():
            courses = cell_data.get((day, period), {})
            items = list(courses.values())
            if len(items) >= 2:
                text = f"⚠ 冲突×{len(items)}"
                bg, fg = "#fee2e2", "#b91c1c"
            elif len(items) == 1:
                text = self._short_course_name(str(items[0].get("name", "")), 10)
                bg, fg = "#dbeafe", "#1e3a8a"
            else:
                text = ""
                bg, fg = "#f8fafc", "#94a3b8"
            active = self.slot_filter == (day, period)
            cell.configure(
                text=text,
                bg=bg,
                fg=fg,
                highlightbackground=ACCENT if active else BORDER,
                highlightthickness=2 if active else 1,
            )

        if not hasattr(self, "conflict_label"):
            return
        if self.current_conflicts:
            self.conflict_summary_var.set(
                f"⚠ 当前勾选有 {len(self.current_conflicts)} 处时间冲突，需取消冲突课程后才能应用"
            )
            self.conflict_label.configure(fg=DANGER)
        elif selected:
            self.conflict_summary_var.set("✓ 当前勾选的课程没有时间冲突")
            self.conflict_label.configure(fg=SUCCESS)
        else:
            self.conflict_summary_var.set("尚未勾选课程")
            self.conflict_label.configure(fg=MUTED)

    def _on_week_changed(self, _event: tk.Event | None = None) -> None:
        match = re.search(r"\d+", self.week_var.get())
        week = int(match.group()) if match else 1
        week = max(1, min(MAX_WEEK_OPTIONS, week))
        self.selected_week = week
        self.week_var.set(f"第 {week} 周")
        self._update_slot_label()
        self._refresh_timetable()
        if self.slot_filter is not None and self.all_courses is not None:
            self.filter_and_show_courses()

    def _step_week(self, delta: int) -> None:
        week = max(1, min(MAX_WEEK_OPTIONS, self.selected_week + delta))
        if week == self.selected_week:
            return
        self.week_var.set(f"第 {week} 周")
        self._on_week_changed()

    def on_slot_click(self, day: int, period: int) -> None:
        self.slot_filter = (day, period)
        self.search_text_var.set("")
        self._update_slot_label()
        self._refresh_timetable()
        if self.all_courses is None:
            if not self.query_running:
                self.fetch_courses()
            return
        self.filter_and_show_courses()

    def _clear_slot_filter(self) -> None:
        if self.slot_filter is None:
            return
        self.slot_filter = None
        self._update_slot_label()
        self._refresh_timetable()
        if self.all_courses is not None:
            self.filter_and_show_courses()

    def show_plan_requirements(self) -> None:
        if not self.plan and not self.completion:
            messagebox.showwarning(
                "尚未读取培养计划",
                self.plan_error
                or "请先在「查询课程」页点「搜索课程」或「重新获取」，读取培养计划后再查看要求。",
                parent=self.root,
            )
            return

        win = tk.Toplevel(self.root)
        win.title("培养计划要求")
        win.configure(bg=BG)
        win.transient(self.root)
        win.geometry(f"940x650+{self.root.winfo_rootx() + 100}+{self.root.winfo_rooty() + 50}")

        info = (self.completion or {}).get("info") or {}
        major = str(info.get("专业/方向") or "").strip()
        grade = str(info.get("年级") or "").strip()
        header = "培养计划要求"
        if grade or major:
            header += f" · {grade}级 {major}".rstrip()
        tk.Label(win, text=header, bg=BG, fg=INK, font=FONT_SECTION).pack(anchor="w", padx=16, pady=(14, 4))

        summary_parts: list[str] = []
        total = (self.completion or {}).get("total_required")
        if total is None:
            total = self.plan.get("total_required") if self.plan else None
        earned = (self.completion or {}).get("earned")
        if total is not None:
            summary_parts.append(f"要求总学分：{float(total):g}")
        if earned is not None:
            summary_parts.append(f"已修学分：{float(earned):g}")
        if (self.completion or {}).get("gpa") is not None:
            summary_parts.append(f"GPA：{float(self.completion['gpa']):g}")
        summary_parts.append(f"当前目标学期：第{self.target_semester}学期")
        if not self.completion:
            summary_parts.append("（未读取到“计划完成情况”，只显示培养方案要求）")
        tk.Label(
            win,
            text=" · ".join(summary_parts),
            bg=BG,
            fg=PRIMARY,
            font=FONT_SMALL_BOLD,
            anchor="w",
            justify="left",
            wraplength=880,
        ).pack(fill="x", padx=16, pady=(0, 8))

        table_frame = tk.Frame(win, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        table_frame.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        columns = ("item", "required", "completed", "remainder")
        tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=18)
        for column, title, width, anchor in (
            ("item", "模块 / 要求项目", 420, "w"),
            ("required", "要求学分", 110, "center"),
            ("completed", "已修学分", 110, "center"),
            ("remainder", "缺口 / 状态", 250, "w"),
        ):
            tree.heading(column, text=title, anchor=anchor)
            tree.column(column, width=width, minwidth=70, stretch=column in ("item", "remainder"), anchor=anchor)
        tree.tag_configure("sub", foreground="#475569")
        tree.tag_configure("warn", foreground="#b45309")
        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=0, column=0, sticky="nsew", padx=(1, 0), pady=1)
        scroll.grid(row=0, column=1, sticky="ns")

        groups = (self.completion or {}).get("groups") or []
        if groups:
            for group in groups:
                section = str(group.get("section") or "")
                sub = str(group.get("sub") or "")
                label = ("    " + sub) if sub else (section or "")
                required = group.get("required")
                completed = group.get("completed")
                required_text = f"{float(required):g}" if isinstance(required, (int, float)) else ""
                completed_text = f"{float(completed):g}" if isinstance(completed, (int, float)) else ""
                remainder = str(group.get("remainder") or "")
                tags: tuple[str, ...] = ()
                if sub:
                    tags += ("sub",)
                if isinstance(required, (int, float)) and required > 0 and isinstance(completed, (int, float)) and completed < required:
                    if "缺" in remainder:
                        tags += ("warn",)
                tree.insert("", "end", values=(label, required_text, completed_text, remainder), tags=tags)
        elif self.plan:
            for requirement in self.plan.get("requirements", []):
                category = str(requirement.get("category") or "")
                label = str(requirement.get("label") or "")
                credits = requirement.get("credits")
                credits_text = f"{float(credits):g}" if isinstance(credits, (int, float)) else ""
                tree.insert("", "end", values=(f"{category} · {label}", credits_text, "", "培养方案要求"))

        tk.Label(
            win,
            text=(
                "说明：要求来自教务系统「计划完成情况」；带“在读”的课程通过后会自动计入已修学分。"
                "“按计划推荐勾选”会避开已修、在读、英语分级已满足以及非培养计划课程，并自动避开时间冲突。"
            ),
            bg=BG,
            fg=MUTED,
            font=FONT_SMALL,
            justify="left",
            anchor="w",
            wraplength=900,
        ).pack(fill="x", padx=16, pady=(0, 6))

        ttk.Button(win, text="关闭", command=win.destroy).pack(anchor="e", padx=16, pady=(0, 12))

    # ---------------------- 培养计划推荐勾选 ----------------------

    def _arrangements_conflict(self, first: list[dict], second: list[dict]) -> bool:
        for arr_a in first:
            for arr_b in second:
                if arr_a["day"] != arr_b["day"]:
                    continue
                if max(arr_a["start"], arr_b["start"]) > min(arr_a["end"], arr_b["end"]):
                    continue
                weeks_a = set(arr_a["weeks"])
                weeks_b = set(arr_b["weeks"])
                if weeks_a and weeks_b and not (weeks_a & weeks_b):
                    continue
                return True
        return False

    @staticmethod
    def _int_or_none(value: object) -> int | None:
        try:
            return int(float(str(value)))
        except (TypeError, ValueError):
            return None

    def _section_penalty(self, course: dict) -> int:
        enrolled = self._int_or_none(course.get("enrolled"))
        limit = self._int_or_none(course.get("limit"))
        if enrolled is not None and limit is not None and limit > 0 and enrolled >= limit:
            return 1
        return 0

    def _section_sort_key(self, course: dict) -> tuple[int, int, str]:
        return (self._section_penalty(course), len(self._arrangements(course)), str(course.get("id", "")))

    def _course_credit_value(self, course: dict) -> float:
        plan_info = course.get("plan") or {}
        value = plan_info.get("credits")
        if isinstance(value, (int, float)) and float(value) > 0:
            return float(value)
        try:
            return float(str(course.get("credits", "0")).strip() or 0)
        except ValueError:
            return 0.0

    def recommend_plan_checks(self) -> None:
        if not self.all_courses:
            messagebox.showinfo(
                "还没有课程",
                "请先点「搜索课程」或「重新获取」，读取课程和培养计划后再使用推荐。",
                parent=self.root,
            )
            return
        if self.plan is None and self.completion is None:
            messagebox.showwarning(
                "未读取培养计划完成情况",
                self.plan_error or "请先点「重新获取」读取培养计划和计划完成情况。",
                parent=self.root,
            )
            return
        if self.course_checks_dirty:
            if not messagebox.askyesno(
                "重新按计划推荐",
                "当前有尚未应用的勾选修改。按培养计划推荐会覆盖当前勾选（不会立即保存），继续吗？",
                parent=self.root,
            ):
                return

        current_checked_keys = {key for key, checked in self.course_checks.items() if checked}

        def candidate_sort_key(course: dict) -> tuple:
            key = self._course_key(course)
            return (0 if key in current_checked_keys else 1, *self._section_sort_key(course))

        fixed_groups: dict[str, list[dict]] = {}
        pe_candidates: list[dict] = []
        energy_groups: dict[str, list[dict]] = {}

        for course in self.all_courses:
            info = course.get("plan") or {}
            status = info.get("status")
            code = str(course.get("no", "")).split(".")[0].strip()
            if status in ("required_now", "required_remaining"):
                fixed_groups.setdefault(code, []).append(course)
            elif status == "pe":
                pe_candidates.append(course)
            elif status == "elective" and "能源电力特色类" in str(info.get("category", "")):
                energy_groups.setdefault(code, []).append(course)

        groups: list[dict] = []
        for code, candidates in fixed_groups.items():
            groups.append(
                {
                    "code": code,
                    "name": str(candidates[0].get("name", "") or code),
                    "candidates": sorted(candidates, key=candidate_sort_key),
                }
            )
        if pe_candidates:
            groups.append(
                {
                    "code": "__PE__",
                    "name": "大学体育",
                    "candidates": sorted(pe_candidates, key=candidate_sort_key),
                }
            )
        groups.sort(key=lambda item: (len(item["candidates"]), item["code"]))

        # Choose one section per fixed course group (+ one PE section), allowing
        # groups to be skipped when all sections conflict; keep the solution
        # with the largest number of selected groups.
        best_fixed: dict[str, object] = {"score": (-1, -10**9), "chosen": []}
        state_counter = {"fixed": 0}

        def fixed_dfs(
            index: int,
            chosen: list[dict],
            chosen_arrs: list[list[dict]],
            penalty: int,
            kept: int,
        ) -> None:
            state_counter["fixed"] += 1
            if state_counter["fixed"] > 60000:
                return
            if index == len(groups):
                score = (len(chosen), kept, -penalty)
                if score > best_fixed["score"]:
                    best_fixed["score"] = score
                    best_fixed["chosen"] = list(chosen)
                return
            group = groups[index]
            for course in group["candidates"]:
                arrangements = self._arrangements(course)
                if any(self._arrangements_conflict(arrangements, selected) for selected in chosen_arrs):
                    continue
                chosen.append(course)
                chosen_arrs.append(arrangements)
                fixed_dfs(
                    index + 1,
                    chosen,
                    chosen_arrs,
                    penalty + self._section_penalty(course),
                    kept + (1 if self._course_key(course) in current_checked_keys else 0),
                )
                chosen_arrs.pop()
                chosen.pop()
            fixed_dfs(index + 1, chosen, chosen_arrs, penalty, kept)

        fixed_dfs(0, [], [], 0, 0)
        selected: list[dict] = list(best_fixed["chosen"])
        chosen_keys = {self._course_key(course) for course in selected}
        missing: list[str] = []
        for group in groups:
            if not any(self._course_key(course) in chosen_keys for course in group["candidates"]):
                missing.append(str(group["name"]))

        selected_arrs = [self._arrangements(course) for course in selected]
        energy_target = plan_tools.energy_credit_target(self.plan, self.completion)
        energy_selected: list[dict] = []
        energy_credits = 0.0

        if energy_target > 0 and energy_groups:
            energy_sections: list[dict] = []
            for code, candidates in energy_groups.items():
                eligible: list[tuple[dict, list[dict], float]] = []
                for course in sorted(candidates, key=candidate_sort_key):
                    arrangements = self._arrangements(course)
                    if any(self._arrangements_conflict(arrangements, selected) for selected in selected_arrs):
                        continue
                    credits = self._course_credit_value(course)
                    eligible.append((course, arrangements, credits))
                if eligible:
                    energy_sections.append(
                        {
                            "code": code,
                            "name": str(candidates[0].get("name", "") or code),
                            "eligible": eligible,
                            "credits": eligible[0][2],
                        }
                    )
            energy_sections.sort(key=lambda item: (-item["credits"], item["code"]))
            suffix_max = [0.0] * (len(energy_sections) + 1)
            for index in range(len(energy_sections) - 1, -1, -1):
                suffix_max[index] = suffix_max[index + 1] + energy_sections[index]["credits"]
            best_energy: dict[str, object] = {"score": None, "chosen": []}
            energy_states = {"count": 0}

            def energy_dfs(
                index: int,
                chosen: list[dict],
                chosen_arrs: list[list[dict]],
                credits: float,
                penalty: int,
                kept: int,
            ) -> None:
                energy_states["count"] += 1
                if energy_states["count"] > 60000:
                    return
                if credits >= energy_target - 1e-9:
                    score = (len(chosen), round(credits - energy_target, 4), -kept, penalty)
                    previous = best_energy["score"]
                    if previous is None or score < previous:
                        best_energy["score"] = score
                        best_energy["chosen"] = list(chosen)
                    return
                if index >= len(energy_sections):
                    return
                if credits + suffix_max[index] < energy_target - 1e-9:
                    return
                for course, arrangements, credit_value in energy_sections[index]["eligible"]:
                    if any(self._arrangements_conflict(arrangements, selected) for selected in chosen_arrs):
                        continue
                    chosen.append(course)
                    chosen_arrs.append(arrangements)
                    energy_dfs(
                        index + 1,
                        chosen,
                        chosen_arrs,
                        credits + credit_value,
                        penalty + self._section_penalty(course),
                        kept + (1 if self._course_key(course) in current_checked_keys else 0),
                    )
                    chosen_arrs.pop()
                    chosen.pop()
                energy_dfs(index + 1, chosen, chosen_arrs, credits, penalty, kept)

            energy_dfs(0, [], [], 0.0, 0, 0)
            energy_selected = list(best_energy["chosen"])
            energy_credits = sum(self._course_credit_value(course) for course in energy_selected)
            if not energy_selected:
                missing.append(f"能源电力特色类（应修{energy_target:g}分）")
        elif energy_target > 0:
            missing.append(f"能源电力特色类（应修{energy_target:g}分）")

        selected.extend(energy_selected)
        selected_keys = {self._course_key(course) for course in selected}

        self.course_checks = {}
        for course in self.all_courses:
            key = self._course_key(course)
            if not key[0] or not key[1]:
                continue
            self.course_checks[key] = key in selected_keys
        self.course_checks_dirty = True

        # Show all recommended courses rather than leaving an old slot/search filter.
        self.slot_filter = None
        self.search_text_var.set("")
        self._update_slot_label()
        self._refresh_visible_checks()
        self._update_check_summary()
        self.filter_and_show_courses()
        self._refresh_timetable()

        remaining_conflicts = self._find_conflicts(selected)
        pe_count = sum(1 for course in selected if (course.get("plan") or {}).get("status") == "pe")
        fixed_count = len(best_fixed["chosen"]) - pe_count
        summary = (
            f"已推荐 {len(selected)} 门：计划必修/补选 {fixed_count} 门 + 体育 {pe_count} 门"
            f" + 能源特色 {len(energy_selected)} 门（{energy_credits:g} 学分）"
        )
        if remaining_conflicts:
            summary += f"，但仍有 {len(remaining_conflicts)} 处时间冲突"
        else:
            summary += "，无时间冲突"
        if missing:
            summary += "；未能自动选到：" + "、".join(missing)
        self.query_status_var.set(
            summary + "。当前只是推荐勾选，确认后点「应用勾选到配置」保存（会替换原配置中的课程）。"
        )
        self.set_status(summary)

        lines = [summary, "", "当前只是推荐勾选，尚未保存；确认后点「应用勾选到配置」，它会替换原配置中的课程。"]
        if missing:
            lines.append("")
            lines.append("以下课程未能自动选到（可能本批次未开设或时间无法避开）：")
            lines.extend(f"· {name}" for name in missing)
        if remaining_conflicts:
            lines.append("")
            lines.append("仍有时间冲突，请根据课表红色格子手动调整后再应用。")
        messagebox.showinfo("按培养计划推荐完成", "\n".join(lines), parent=self.root)

    def _reset_course_view(self) -> None:
        self.all_courses = None
        self.filtered_courses = []
        self.course_checks = {}
        self.course_checks_dirty = False
        self.slot_filter = None
        self.plan = None
        self.completion = None
        self.plan_bundle = None
        self.plan_error = ""
        self.plan_only_initialized = False
        if hasattr(self, "plan_only_var"):
            self.plan_only_var.set(False)
            self._update_plan_controls(False)
        if hasattr(self, "tree"):
            self.tree.delete(*self.tree.get_children())
        self.result_var.set("共 0 门课程")
        self.query_status_var.set("配置已更新，请重新点「搜索课程」或点击课表格子获取课程。")
        self._update_check_summary()
        self._update_slot_label()
        self._update_plan_summary()
        self._refresh_timetable()

    def _update_check_summary(self) -> None:
        checked_count = len({key for key, checked in self.course_checks.items() if checked})
        state = "有修改未应用" if self.course_checks_dirty else "与配置一致"
        self.check_summary_var.set(f"已勾选 {checked_count} 门 · {state}")

    def _refresh_visible_checks(self) -> None:
        for index, course in enumerate(self.filtered_courses):
            item_id = str(index)
            if self.tree.exists(item_id):
                self.tree.set(item_id, "check", "☑" if self._is_course_checked(course) else "☐")

    def _toggle_course_index(self, index: int) -> None:
        try:
            course = self.filtered_courses[index]
        except IndexError:
            return
        profile_id, course_id = self._course_key(course)
        if not profile_id or not course_id:
            return
        key = (profile_id, course_id)
        self.course_checks[key] = not self.course_checks.get(key, False)
        self.course_checks_dirty = True
        self.tree.set(str(index), "check", "☑" if self.course_checks[key] else "☐")
        self._update_check_summary()
        self._refresh_timetable()
        if self.current_conflicts:
            self.set_status(f"当前有 {len(self.current_conflicts)} 处时间冲突，需取消冲突课程后才能应用")
        else:
            self.set_status("已更新勾选状态（尚未应用）")

    def filter_and_show_courses(self) -> None:
        courses = self.all_courses or []
        field_map = {"课程名": "name", "教师": "teacher", "课程号": "no", "课程类型": "type"}
        field = field_map.get(self.search_field_var.get(), "name")
        keyword = self.search_text_var.get().strip().lower()
        if keyword:
            filtered = [course for course in courses if keyword in str(course.get(field, "")).lower()]
        else:
            filtered = list(courses)

        slot_day = slot_period = None
        if self.slot_filter is not None:
            slot_day, slot_period = self.slot_filter
            filtered = [
                course
                for course in filtered
                if self._course_meets_slot(course, slot_day, slot_period, self.selected_week)
            ]
        if self.plan_only_var.get() and (self.plan is not None or self.completion is not None):
            filtered = [course for course in filtered if (course.get("plan") or {}).get("suggested")]

        filtered.sort(key=lambda c: (str(c.get("type", "")), str(c.get("name", "")), str(c.get("id", ""))))
        self.filtered_courses = filtered
        self.tree.delete(*self.tree.get_children())
        for index, course in enumerate(filtered):
            seats = f"{course.get('enrolled', 'N/A')}/{course.get('limit', 'N/A')}"
            schedule_text = self._format_schedule(
                course,
                day=slot_day,
                period=slot_period,
                week=self.selected_week if slot_day is not None else None,
            )
            plan_info = course.get("plan") or {}
            plan_status = plan_info.get("status")
            if plan_status in ("elective", "pe"):
                tag = "elective"
            elif plan_status in ("required_now", "required_remaining"):
                tag = "required"
            elif plan_status in (
                "completed",
                "in_progress",
                "english_done",
                "other_level",
                "not_in_plan",
                "later",
                "elective_done",
                "not_needed",
            ):
                tag = "muted"
            else:
                tag = ""
            self.tree.insert(
                "",
                "end",
                iid=str(index),
                values=(
                    "☑" if self._is_course_checked(course) else "☐",
                    course.get("id", ""),
                    course.get("no", ""),
                    course.get("name", ""),
                    course.get("type", ""),
                    plan_info.get("label", "—"),
                    course.get("credits", ""),
                    course.get("teacher", ""),
                    schedule_text,
                    seats,
                ),
                tags=(tag,) if tag else (),
            )
        plan_suffix = "（只看计划内待选）" if self.plan_only_var.get() and (self.plan is not None or self.completion is not None) else ""
        if slot_day is not None and slot_period is not None:
            slot_desc = f"{WEEKDAY_NAMES[slot_day - 1]} 第{slot_period}节（第{self.selected_week}周）"
            if filtered:
                self.result_var.set(f"{slot_desc}：共 {len(filtered)} 门可选课程{plan_suffix}")
            else:
                self.result_var.set(f"{slot_desc}：该周没有可选课程，可切换周次或点其他格子{plan_suffix}")
        else:
            self.result_var.set(f"显示 {len(filtered)} / 共 {len(courses)} 门课程{plan_suffix}")

    def on_tree_click(self, event: tk.Event) -> str | None:
        item_id = self.tree.identify_row(event.y)
        if not item_id:
            return None
        column = self.tree.identify_column(event.x)
        if column == "#1":
            try:
                self._toggle_course_index(int(item_id))
            except ValueError:
                pass
            return "break"
        return None

    def on_tree_double_click(self, event: tk.Event) -> None:
        item_id = self.tree.identify_row(event.y)
        if not item_id:
            return
        try:
            self._toggle_course_index(int(item_id))
        except ValueError:
            pass

    def on_tree_space(self, _event: tk.Event | None = None) -> str:
        for item_id in self.tree.selection():
            try:
                self._toggle_course_index(int(item_id))
            except ValueError:
                continue
        return "break"

    def clear_all_checks(self) -> None:
        if not self.all_courses:
            messagebox.showinfo("还没有课程", "请先获取课程列表。", parent=self.root)
            return
        changed = False
        for key in list(self.course_checks.keys()):
            if self.course_checks.get(key):
                self.course_checks[key] = False
                changed = True
        if not changed:
            self.set_status("当前没有勾选的课程")
            return
        self.course_checks_dirty = True
        self._refresh_visible_checks()
        self._update_check_summary()
        self._refresh_timetable()
        self.set_status("已清空全部勾选（尚未应用），点「应用勾选到配置」后生效")
        self.query_status_var.set("已清空全部勾选，尚未应用；点「应用勾选到配置」会移除这些课程。")

    def apply_course_checks(self) -> None:
        if self.all_courses is None:
            messagebox.showinfo("还没有课程", "请先搜索课程并勾选，再点「应用勾选到配置」。", parent=self.root)
            return

        conflicts = self._find_conflicts()
        if conflicts:
            self.current_conflicts = conflicts
            self._refresh_timetable()
            lines = [self._conflict_description(conflict) for conflict in conflicts[:4]]
            if len(conflicts) > 4:
                lines.append(f"……另有 {len(conflicts) - 4} 处冲突")
            messagebox.showwarning(
                "存在时间冲突",
                "当前勾选的课程有以下时间冲突，请先在课表中取消冲突课程后再应用：\n\n"
                + "\n".join(lines)
                + "\n\n课表中红色格子表示冲突时段，点击格子可查看该时段可选课程。",
                parent=self.root,
            )
            self.set_status(f"有 {len(conflicts)} 处时间冲突，暂不能应用")
            return

        self._store_current_course_text()
        snapshot = copy.deepcopy(self.tables)
        added = 0
        removed = 0
        touched: set[str] = set()

        for course in self.all_courses:
            profile_id, course_id = self._course_key(course)
            if not profile_id or not course_id:
                continue
            checked = bool(self.course_checks.get((profile_id, course_id), False))
            table = self._find_table(profile_id)
            if table is None:
                if not checked:
                    continue
                table = {
                    "profileId": profile_id,
                    "title": f"选课批次 {profile_id}",
                    "course_ids": [],
                }
                self.tables.append(table)
            in_config = course_id in table["course_ids"]
            if checked and not in_config:
                table["course_ids"].append(course_id)
                added += 1
                touched.add(profile_id)
            elif not checked and in_config:
                table["course_ids"].remove(course_id)
                removed += 1
                touched.add(profile_id)

        if added == 0 and removed == 0:
            self.course_checks_dirty = False
            self._update_check_summary()
            self.set_status("勾选状态与配置一致，没有需要应用的修改")
            return

        current_table = self._find_table(self.current_pid)
        if current_table is not None and self.current_pid in touched:
            self._set_course_text(list(current_table["course_ids"]))
        self._refresh_batch_tree(select_pid=self.current_pid)
        cfg = self.save_config_from_form(show_message=False)
        if cfg is None:
            self.tables = snapshot
            self._refresh_batch_tree(select_pid=self.current_pid)
            return

        self.course_checks_dirty = False
        self._update_check_summary()
        self._refresh_timetable()
        message = f"已应用勾选：新增 {added} 门，移除 {removed} 门"
        if len(touched) > 1:
            message += f"（涉及 {len(touched)} 个选课批次）"
        self.set_status(message + "，配置已保存")
        self.query_status_var.set(message + "。配置已保存，可继续点课表选课或直接开始抢课。")

    # ------------------------------------------------------------------
    # 运行选课命令
    # ------------------------------------------------------------------

    def _set_operation_buttons(self, running: bool) -> None:
        for button in self.run_buttons:
            button.configure(state="disabled" if running else "normal")
        self.stop_btn.configure(state="normal" if running else "disabled")

    def run_operation(self, args: list[str], title: str, *, confirm_message: str | None = None) -> None:
        if self.auto_import_running:
            messagebox.showinfo("正在识别", "自动识别正在进行中，请先完成登录识别。", parent=self.root)
            return
        if self.proc is not None and self.proc.poll() is None:
            messagebox.showinfo("任务运行中", "当前已有任务在运行，请先等待结束或点「停止任务」。", parent=self.root)
            return
        if args and args[0] == "--start" and self.course_checks_dirty:
            messagebox.showwarning(
                "勾选尚未应用",
                "当前课表/课程列表里有尚未应用的勾选修改。\n"
                "请先到「查询课程」页点「应用勾选到配置」；如果有红色冲突格子，需要先取消冲突课程。",
                parent=self.root,
            )
            return

        cfg = self.save_config_from_form(show_message=False)
        if cfg is None:
            return

        if args and args[0] == "--start" and not launcher.has_any_courses(cfg):
            messagebox.showwarning(
                "还没有课程 ID",
                "请先到「查询课程」页搜索并添加至少一门课程，再开始抢课。",
                parent=self.root,
            )
            return
        if args and args[0] == "--check" and not launcher.api_complete(cfg):
            messagebox.showwarning(
                "缺少 API 参数",
                "检查余量需要 projectId 和 semesterId，请先在「账号与配置」页填写。",
                parent=self.root,
            )
            return
        if confirm_message and not messagebox.askyesno(title, confirm_message, parent=self.root):
            return

        env = launcher.child_env()
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        cmd = [str(VENV_PY), str(ROOT / "main.py"), *args]

        self.notebook.select(self.tab_log)
        self.append_log("")
        self.append_log("=" * 72)
        self.append_log(f"[{time.strftime('%H:%M:%S')}] {title}  ·  main.py {' '.join(args)}")
        self.append_log("=" * 72)

        try:
            self.proc = subprocess.Popen(
                cmd,
                cwd=str(ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            self.append_log(f"[错误] 无法启动任务：{exc}")
            self.set_status("任务启动失败")
            messagebox.showerror("启动失败", f"无法启动任务：{exc}", parent=self.root)
            return

        self.running_title = title
        self.stop_requested = False
        self._set_operation_buttons(True)
        self.set_status(f"{title} 运行中...（日志在「运行日志」页）")
        worker = threading.Thread(target=self._read_process, args=(self.proc,), daemon=True)
        worker.start()

    def _read_process(self, proc: subprocess.Popen[str]) -> None:
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    self.events.put(("log", line.rstrip("\r\n")))
            code = proc.wait()
        except Exception as exc:
            self.events.put(("log", f"[读取日志异常] {exc}"))
            code = proc.poll()
            if code is None:
                code = -1
        self.events.put(("op_done", code))

    def stop_running_task(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            return
        self.stop_requested = True
        self.set_status("正在停止当前任务...")
        self.append_log(f"[{time.strftime('%H:%M:%S')}] 正在停止当前任务...")
        try:
            self.proc.terminate()
        except OSError as exc:
            self.append_log(f"[警告] 终止任务失败：{exc}")

    def append_log(self, text: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _handle_operation_done(self, code: object) -> None:
        title = self.running_title
        self.append_log("")
        if self.stop_requested:
            self.append_log(f"[{time.strftime('%H:%M:%S')}] 任务已停止。")
            self.set_status(f"{title} 已停止")
        else:
            self.append_log(f"[{time.strftime('%H:%M:%S')}] 任务结束，退出码：{code}")
            self.set_status(f"{title} 已结束（退出码 {code}）")
        self.proc = None
        self.running_title = ""
        self.stop_requested = False
        self._set_operation_buttons(False)

    # ------------------------------------------------------------------
    # 事件循环与关闭
    # ------------------------------------------------------------------

    def _poll_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "log":
                    self.append_log(event[1])
                elif kind == "op_done":
                    self._handle_operation_done(event[1])
                elif kind == "query_done":
                    self._handle_query_done(event[1])
                elif kind == "auto_status":
                    self._handle_auto_status(event[1])
                elif kind == "auto_done":
                    self._handle_auto_done(event[1])
        except queue.Empty:
            pass
        self.root.after(100, self._poll_events)

    def _on_close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            if not messagebox.askyesno("确认退出", "当前还有任务在运行，确定停止并退出吗？", parent=self.root):
                return
            try:
                self.proc.terminate()
            except OSError:
                pass
        if self.auto_proc is not None and self.auto_proc.poll() is None:
            try:
                self.auto_proc.terminate()
            except OSError:
                pass
        self.root.destroy()


def main() -> int:
    enable_dpi_awareness()

    splash = tk.Tk()
    splash.title("SHIEP 选课助手")
    splash.configure(bg=HEADER_BG)
    center_window(splash, 420, 150)
    tk.Label(
        splash,
        text="SHIEP 选课助手",
        bg=HEADER_BG,
        fg="#ffffff",
        font=("Microsoft YaHei UI", 16, "bold"),
    ).pack(pady=(28, 6))
    tk.Label(
        splash,
        text="正在检查运行环境，请稍候...",
        bg=HEADER_BG,
        fg="#bfd3ef",
        font=FONT_SMALL,
    ).pack()
    splash.update()

    ok, error = ensure_environment()
    if not ok:
        splash.withdraw()
        messagebox.showerror("启动失败", error, parent=splash)
        splash.destroy()
        return 1
    splash.destroy()

    root = tk.Tk()
    CourseApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
