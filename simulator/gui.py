"""Interactive Tkinter visualization GUI and time-ratio-preserving playback controller.

Architecture:
    - `PlaybackController` is pure Python (no GUI dependency, fully unit-testable). It wraps a
      `SimulationEngine` and converts real wall-clock time `real_dt_s` into exact fixed-`dt`
      simulation ticks scaled by `speed_multiplier` (`0.25x` .. `50x`). Because `engine.dt`,
      kinematics, door timings, and RNG order are never altered, speeding up or slowing down
      playback preserves the **exact time ratio** and produces bit-for-bit identical results
      and `output.csv` files at any speed.
    - `ElevatorVisualizerGUI` renders a full illustrated building (roof, facade windows,
      basement, lobby, dynamic elevator shafts, express zones), stick-figure passengers
      (waiting in hallways, riding inside cars, and animated walking in/out on PICKUP/DROPOFF),
      a Hebrew explanation banner of what the allocation algorithm does in real time, live
      metrics, and a chronological event log.
"""

from __future__ import annotations

import copy
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from simulator.allocator import ElevatorAllocator
from simulator.building import Building
from simulator.call import Call, _is_strict_number
from simulator.excel_report import build_elevator_activity_rows
from simulator.request_generator import RequestGenerator
from simulator.simulation_engine import SimulationEngine


@dataclass
class PassengerTransfer:
    """Represents an active animated passenger entering (`IN`) or exiting (`OUT`) an elevator.

    Progress is measured strictly in virtual simulation time so walking animations stay
    perfectly synchronized with the playback speed multiplier.
    """

    request_id: str
    elevator_id: str
    floor: int
    direction: str  # "IN" for PICKUP (boarding), "OUT" for DROPOFF (exiting)
    start_time_s: float
    duration_s: float
    dst: int

    def progress(self, current_time_s: float) -> float:
        """Return normalized animation progress in `[0.0, 1.0]` at `current_time_s`."""
        if self.duration_s <= 0:
            return 1.0
        raw = (current_time_s - self.start_time_s) / self.duration_s
        return max(0.0, min(1.0, raw))

    def is_active(self, current_time_s: float) -> bool:
        """Return True while this boarding/exiting animation is still visible."""
        return self.start_time_s <= current_time_s <= (self.start_time_s + self.duration_s)


def describe_event_hebrew(record: dict) -> str:
    """Format a concise Hebrew explanation of the algorithm's latest action for the GUI banner.

    Args:
        record: An `OutputCsvRow` event dict (`ASSIGN`, `PICKUP`, or `DROPOFF`).

    Returns:
        Human-readable Hebrew status string describing what happened.
    """
    ev = record["event"]
    req_id = record["request_id"]
    el_id = record["elevator_id"]
    src = record["src"]
    dst = record["dst"]
    floor = record["floor"]

    if ev == "ASSIGN":
        return (
            f"הקצאה חכמה: בקשה {req_id} (קומה {src} אל {dst}) הוקצתה למעלית {el_id} "
            f"כי היא ממזערת את תוספת זמן ההמתנה והנסיעה הכולל"
        )
    if ev == "PICKUP":
        return (
            f"כניסת נוסע: {req_id} נכנס למעלית {el_id} בקומה {floor} בדרכו לקומה {dst}"
        )
    if ev == "DROPOFF":
        return (
            f"יציאת נוסע: {req_id} יצא ממעלית {el_id} והגיע ליעד בקומה {floor}"
        )
    return f"אירוע {ev}: {req_id} במעלית {el_id} בקומה {floor}"


class PlaybackController:
    """Manages play/pause, stepping, reset, and exact time-ratio speed scaling.

    Time-ratio guarantee:
        For any real elapsed time `real_dt_s` and playback multiplier `M = speed_multiplier`,
        virtual simulation time advances by `M * real_dt_s` using exact discrete ticks of
        `engine.dt` (accumulating sub-tick remainders in `_sim_budget_s`). Physics, door
        cycles, and RNG draws are never modified by `M`.
    """

    MIN_SPEED = 0.25
    MAX_SPEED = 50.0
    # Cap wall-clock delta per frame so OS hiccups or window drags never cause huge leaps
    MAX_REAL_DT_S = 0.25

    def __init__(
        self,
        engine_factory: Callable[[], SimulationEngine],
        initial_speed: float = 1.0,
    ) -> None:
        """Initialize the playback controller with a fresh `SimulationEngine`.

        Args:
            engine_factory: Zero-argument callable returning a fresh `SimulationEngine`
                starting at `t = 0.0` (used both initially and on `reset()`).
            initial_speed: Initial playback speed multiplier (`0.25` to `50.0`, default `1.0`).

        Raises:
            ValueError: If `initial_speed` is outside `[MIN_SPEED, MAX_SPEED]`.
        """
        self._engine_factory: Callable[[], SimulationEngine] = engine_factory
        self.speed_multiplier: float = 1.0
        self.set_speed(initial_speed)

        self.engine: SimulationEngine = self._engine_factory()
        self.is_playing: bool = False
        self._sim_budget_s: float = 0.0
        self.recent_events: list[dict] = []
        self.active_transfers: list[PassengerTransfer] = []
        self.last_action_hebrew: str = (
            "ממתין לתחילת הסימולציה — לחץ Play כדי לראות את האלגוריתם מקצה מעליות בזמן אמת"
        )

    def set_speed(self, multiplier: float) -> float:
        """Update the playback speed multiplier while preserving exact simulation time ratios.

        Args:
            multiplier: Desired speed ratio (virtual sim seconds per 1 real wall-clock second).

        Returns:
            The validated float multiplier stored on the controller.

        Raises:
            ValueError: If `multiplier` is not a finite number within `[MIN_SPEED, MAX_SPEED]`.
        """
        if not _is_strict_number(multiplier):
            raise ValueError(
                f"speed_multiplier must be a finite number, got {multiplier!r}."
            )
        value = float(multiplier)
        if not (self.MIN_SPEED <= value <= self.MAX_SPEED):
            raise ValueError(
                f"speed_multiplier ({value}) must be between {self.MIN_SPEED} and {self.MAX_SPEED}."
            )
        self.speed_multiplier = value
        return self.speed_multiplier

    def play(self) -> None:
        """Start or resume real-time playback (unless the simulation has already finished)."""
        if not self.engine.is_finished():
            self.is_playing = True

    def pause(self) -> None:
        """Pause real-time playback without losing accumulated simulation state."""
        self.is_playing = False

    def toggle_play(self) -> bool:
        """Toggle between playing and paused; returns the new `is_playing` state."""
        if self.is_playing:
            self.pause()
        else:
            self.play()
        return self.is_playing

    def reset(self) -> None:
        """Reset the simulation back to `t = 0.0` using a fresh engine from `engine_factory`."""
        self.is_playing = False
        self._sim_budget_s = 0.0
        self.recent_events.clear()
        self.active_transfers.clear()
        self.last_action_hebrew = (
            "הסימולציה אופסה — לחץ Play כדי לראות את האלגוריתם מקצה מעליות בזמן אמת"
        )
        self.engine = self._engine_factory()

    def _register_events(self, events: list[dict]) -> None:
        """Record newly emitted events, update Hebrew status line, and spawn walking animations."""
        if not events:
            return

        self.recent_events.extend(events)
        for rec in events:
            self.last_action_hebrew = describe_event_hebrew(rec)
            ev = rec["event"]
            if ev in ("PICKUP", "DROPOFF"):
                el = self.engine.building.get_elevator(rec["elevator_id"])
                anim_duration = max(1.2, el.boarding_time_mean + el.door_close_s * 0.6)
                self.active_transfers.append(
                    PassengerTransfer(
                        request_id=rec["request_id"],
                        elevator_id=rec["elevator_id"],
                        floor=rec["floor"],
                        direction="IN" if ev == "PICKUP" else "OUT",
                        start_time_s=float(rec["time_s"]),
                        duration_s=anim_duration,
                        dst=rec["dst"],
                    )
                )

    def _prune_transfers(self) -> None:
        """Remove completed boarding/exiting animations that have finished."""
        now_sim = self.engine.current_time
        self.active_transfers = [
            tr for tr in self.active_transfers if tr.is_active(now_sim)
        ]

    def step_single(self) -> list[dict]:
        """Pause playback and advance the simulation by exactly one `engine.dt` tick."""
        self.is_playing = False
        self._sim_budget_s = 0.0
        events = self.engine.step_once(fast_forward_idle=False)
        self._register_events(events)
        self._prune_transfers()
        return events

    def advance_real_time(
        self,
        real_dt_s: float,
        *,
        max_wall_time_s: float | None = None,
    ) -> list[dict]:
        """Advance the simulation proportionally to real wall-clock time `real_dt_s`.

        Converts `real_dt_s * self.speed_multiplier` into whole `engine.dt` ticks so all
        relative durations (travel, acceleration, doors, boarding, waiting) keep their
        exact ratio regardless of playback speed.

        Args:
            real_dt_s: Non-negative real wall-clock seconds elapsed since the previous frame.
            max_wall_time_s: Optional per-frame wall-clock work cap (seconds) used by the
                GUI loop to guarantee the UI thread never freezes during heavy call bursts
                or high playback speeds. `None` (default) drains the entire budget.

        Returns:
            List of `OutputCsvRow` events emitted during this frame.

        Raises:
            ValueError: If `real_dt_s` is negative or non-finite.
        """
        if not _is_strict_number(real_dt_s) or real_dt_s < 0:
            raise ValueError(
                f"real_dt_s must be a non-negative finite number, got {real_dt_s!r}."
            )

        if not self.is_playing or self.engine.is_finished():
            return []

        clamped_real_dt = min(float(real_dt_s), self.MAX_REAL_DT_S)
        self._sim_budget_s += clamped_real_dt * self.speed_multiplier

        emitted: list[dict] = []
        dt = self.engine.dt
        eps = 1e-12
        wall_start = time.perf_counter() if max_wall_time_s is not None else 0.0
        ticks_executed = 0

        while self._sim_budget_s + eps >= dt and not self.engine.is_finished():
            tick_events = self.engine.step_once(fast_forward_idle=False)
            emitted.extend(tick_events)
            self._sim_budget_s = max(0.0, self._sim_budget_s - dt)
            ticks_executed += 1

            if (
                max_wall_time_s is not None
                and ticks_executed >= 1
                and (time.perf_counter() - wall_start) >= max_wall_time_s
            ):
                # Cap carry-over budget to prevent backlog death-spiral on slow bursts
                self._sim_budget_s = min(self._sim_budget_s, dt * 6.0)
                break

        self._register_events(emitted)
        self._prune_transfers()

        if self.engine.is_finished():
            self.is_playing = False
            self._sim_budget_s = 0.0
            self.last_action_hebrew = (
                "הסימולציה הסתיימה — כל הנוסעים הגיעו ליעדם! ניתן לפתוח 'טבלת מעליות' או לייצא ל-Excel"
            )

        return emitted


class ElevatorVisualizerGUI:
    """Real-time Tkinter dashboard & illustrated building visualizer for Smart Elevator runs."""

    # Color palette (night-sky city + illuminated building aesthetic)
    BG_SKY = "#0b132b"
    BG_PANEL = "#16213e"
    BG_CARD = "#1f2e4d"
    BORDER = "#334155"
    BUILDING_WALL = "#1e293b"
    BUILDING_BASEMENT = "#172030"
    BUILDING_ROOF = "#334155"
    WINDOW_LIT = "#334b6b"
    GROUND_COLOR = "#1e3a2f"
    TEXT_PRIMARY = "#f8fafc"
    TEXT_MUTED = "#94a3b8"
    FLOOR_LINE = "#3b4c66"
    LOBBY_BG = "#332c19"
    UNSERVED_BG = "#101829"
    SHAFT_BG = "#0f172a"

    STATE_COLORS = {
        "IDLE": "#3b82f6",       # Blue
        "UP": "#10b981",         # Emerald green
        "DOWN": "#f59e0b",       # Amber
        "DOORS_OPEN": "#06b6d4", # Bright cyan
    }
    EVENT_COLORS = {
        "ASSIGN": "#93c5fd",
        "PICKUP": "#6ee7b7",
        "DROPOFF": "#fcd34d",
    }
    PERSON_WAIT_COLOR = "#fde047"    # Yellow — waiting in hallway
    PERSON_RIDE_COLOR = "#f8fafc"    # White — riding inside elevator
    PERSON_ENTER_COLOR = "#34d399"   # Bright green — walking into elevator (PICKUP)
    PERSON_EXIT_COLOR = "#fb923c"    # Bright orange — walking out of elevator (DROPOFF)

    SPEED_PRESETS = (0.5, 1.0, 2.0, 5.0, 10.0, 25.0, 50.0)
    FRAME_INTERVAL_MS = 33       # ~30 FPS smooth, responsive UI without saturating Tk
    FRAME_WORK_BUDGET_S = 0.020  # Max 20ms simulation work per GUI frame (prevents freezes)
    MAX_VISIBLE_LOG_LINES = 300  # Keep Text widget snappy; full history exported to CSV/Excel

    ALGORITHM_DESC_HEBREW = (
        "איך האלגוריתם עובד (Destination Dispatch): "
        "בכל קריאה חדשה האלגוריתם מסנן רק מעליות שעוצרות גם במוצא וגם ביעד, "
        "בודק כל מיקום הכנסה אפשרי בתור העצירות (תוך שמירת קיבולת), "
        "ובוחר את המעלית שממזערת את תוספת זמן ההמתנה והנסיעה הכולל לכל הנוסעים."
    )

    def __init__(
        self,
        controller: PlaybackController,
        output_path: Path | None = None,
        on_reconfigure: Callable[[dict], PlaybackController] | None = None,
        initial_setup_defaults: dict | None = None,
    ) -> None:
        """Construct the Tkinter window bound to `controller`.

        Args:
            controller: `PlaybackController` owning the active `SimulationEngine`.
            output_path: Default destination path when clicking `Export output.csv`
                (or auto-exporting upon completion).
            on_reconfigure: Optional callback taking a setup result dict from
                `prompt_simulation_setup` and returning a new `PlaybackController` so the
                user can change floors/elevators live via the "⚙ שנה בניין" button.
            initial_setup_defaults: Optional defaults dict pre-filling the reconfigure dialog.
        """
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk

        self._tk = tk
        self._ttk = ttk
        self._filedialog = filedialog
        self._messagebox = messagebox

        self.controller = controller
        self.output_path = output_path or (Path("output") / "output.csv")
        self._on_reconfigure = on_reconfigure
        self._setup_defaults: dict = dict(initial_setup_defaults or {})
        self._last_frame_perf: float | None = None
        self._logged_event_count: int = 0
        self._auto_exported: bool = False
        self._static_layout_key: tuple | None = None
        self._layout_cache: dict = {}
        self._last_rendered_state_key: tuple | None = None

        self.root = tk.Tk()
        self.root.title(
            f"סימולטור מעליות חכם — {self.controller.engine.building.name}"
        )
        self.root.configure(bg=self.BG_SKY)
        self.root.geometry("1340x860")
        self.root.minsize(1060, 700)

        self._build_ui()
        self._render_all()
        self._schedule_next_frame()

    def _build_ui(self) -> None:
        """Build the Hebrew algorithm banner, building canvas, playback controls, and telemetry."""
        tk = self._tk
        building = self.controller.engine.building

        # --- Top Header Bar ---
        header = tk.Frame(self.root, bg=self.BG_PANEL, padx=16, pady=8)
        header.pack(fill=tk.X)

        self.title_lbl = tk.Label(
            header,
            text=self._format_header_title(building),
            bg=self.BG_PANEL,
            fg=self.TEXT_PRIMARY,
            font=("Segoe UI", 12, "bold"),
        )
        self.title_lbl.pack(side=tk.LEFT)

        if self._on_reconfigure is not None:
            tk.Button(
                header,
                text="⚙ שנה בניין / מעליות",
                command=self._on_reconfigure_clicked,
                bg="#4f46e5",
                fg=self.TEXT_PRIMARY,
                font=("Segoe UI", 9, "bold"),
                relief=tk.FLAT,
                padx=10,
                pady=3,
                cursor="hand2",
            ).pack(side=tk.LEFT, padx=(14, 0))

        self.status_label = tk.Label(
            header,
            text="PAUSED",
            bg="#334155",
            fg=self.TEXT_PRIMARY,
            font=("Segoe UI", 10, "bold"),
            padx=10,
            pady=3,
        )
        self.status_label.pack(side=tk.RIGHT, padx=(8, 0))

        self.clock_label = tk.Label(
            header,
            text="t = 0.00 s",
            bg=self.BG_PANEL,
            fg="#38bdf8",
            font=("Consolas", 13, "bold"),
        )
        self.clock_label.pack(side=tk.RIGHT, padx=12)

        # --- Hebrew Algorithm Explanation & Live Decision Banner ---
        algo_banner = tk.Frame(
            self.root,
            bg="#1b2a4a",
            padx=16,
            pady=8,
            highlightbackground="#38bdf8",
            highlightthickness=1,
        )
        algo_banner.pack(fill=tk.X, padx=12, pady=(8, 0))

        tk.Label(
            algo_banner,
            text=self.ALGORITHM_DESC_HEBREW,
            bg="#1b2a4a",
            fg="#e2e8f0",
            font=("Segoe UI", 9),
            anchor=tk.E,
            justify=tk.RIGHT,
        ).pack(fill=tk.X)

        self.live_action_label = tk.Label(
            algo_banner,
            text=self.controller.last_action_hebrew,
            bg="#1b2a4a",
            fg="#38bdf8",
            font=("Segoe UI", 10, "bold"),
            anchor=tk.E,
            justify=tk.RIGHT,
        )
        self.live_action_label.pack(fill=tk.X, pady=(3, 0))

        # --- Main Body: Illustrated Building Canvas (Left) + Dashboard (Right) ---
        body = tk.Frame(self.root, bg=self.BG_SKY, padx=12, pady=10)
        body.pack(fill=tk.BOTH, expand=True)

        # Left: Full Fit-to-Screen Building Canvas (ALL floors & ALL elevators visible without scrolling)
        canvas_frame = tk.Frame(
            body, bg=self.BG_PANEL, highlightbackground=self.BORDER, highlightthickness=1
        )
        canvas_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 12))

        self.canvas = tk.Canvas(
            canvas_frame,
            bg=self.BG_SKY,
            highlightthickness=0,
        )
        self.canvas.pack(fill=tk.BOTH, expand=True, padx=6, pady=(6, 2))
        self.canvas.bind("<Configure>", self._on_canvas_resize)

        # Compact, non-overlapping Legend Strip at bottom of building view
        legend = tk.Frame(canvas_frame, bg=self.BG_PANEL, padx=8, pady=5)
        legend.pack(fill=tk.X)
        legend_items = [
            ("ממתין", self.PERSON_WAIT_COLOR),
            ("נכנס (PICKUP)", self.PERSON_ENTER_COLOR),
            ("יוצא (DROPOFF)", self.PERSON_EXIT_COLOR),
            ("נוסע במעלית", self.PERSON_RIDE_COLOR),
            ("עולה", self.STATE_COLORS["UP"]),
            ("יורד", self.STATE_COLORS["DOWN"]),
            ("דלתות פתוחות", self.STATE_COLORS["DOORS_OPEN"]),
        ]
        for text, color in legend_items:
            chip = tk.Frame(legend, bg=self.BG_PANEL)
            chip.pack(side=tk.RIGHT, padx=(6, 4))
            tk.Label(
                chip, text="●", bg=self.BG_PANEL, fg=color, font=("Segoe UI", 9, "bold")
            ).pack(side=tk.RIGHT, padx=(2, 0))
            tk.Label(
                chip, text=text, bg=self.BG_PANEL, fg=self.TEXT_MUTED, font=("Segoe UI", 8)
            ).pack(side=tk.RIGHT)

        # Right: Controls + Telemetry Sidebar
        sidebar = tk.Frame(body, bg=self.BG_SKY, width=400)
        sidebar.pack(side=tk.RIGHT, fill=tk.Y)
        sidebar.pack_propagate(False)

        self._build_controls_panel(sidebar)
        self._build_metrics_panel(sidebar)
        self._build_elevator_cards_panel(sidebar)
        self._build_event_log_panel(sidebar)

    def _build_controls_panel(self, parent) -> None:
        """Build Play/Pause, Step, Reset, Export, and exact time-ratio speed controls."""
        tk = self._tk

        panel = tk.Frame(
            parent, bg=self.BG_PANEL, padx=12, pady=10,
            highlightbackground=self.BORDER, highlightthickness=1,
        )
        panel.pack(fill=tk.X, pady=(0, 8))

        tk.Label(
            panel, text="שליטה בסימולציה ובמהירות", bg=self.BG_PANEL,
            fg=self.TEXT_PRIMARY, font=("Segoe UI", 10, "bold"),
        ).pack(anchor=tk.E, pady=(0, 8))

        btn_row = tk.Frame(panel, bg=self.BG_PANEL)
        btn_row.pack(fill=tk.X, pady=(0, 10))

        self.play_btn = tk.Button(
            btn_row, text="▶ Play", command=self._on_toggle_play,
            bg="#10b981", fg="#042f2e", font=("Segoe UI", 9, "bold"),
            relief=tk.FLAT, padx=10, pady=5, cursor="hand2",
        )
        self.play_btn.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 4))

        tk.Button(
            btn_row, text="⏭ Step", command=self._on_step,
            bg="#334155", fg=self.TEXT_PRIMARY, font=("Segoe UI", 9, "bold"),
            relief=tk.FLAT, padx=8, pady=5, cursor="hand2",
        ).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=4)

        tk.Button(
            btn_row, text="↺ Reset", command=self._on_reset,
            bg="#334155", fg=self.TEXT_PRIMARY, font=("Segoe UI", 9, "bold"),
            relief=tk.FLAT, padx=8, pady=5, cursor="hand2",
        ).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=4)

        tk.Button(
            btn_row, text="💾 CSV", command=self._on_export_csv,
            bg="#0284c7", fg=self.TEXT_PRIMARY, font=("Segoe UI", 9, "bold"),
            relief=tk.FLAT, padx=8, pady=5, cursor="hand2",
        ).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 0))

        # --- Per-Elevator Report & Excel Export Row ---
        report_row = tk.Frame(panel, bg=self.BG_PANEL)
        report_row.pack(fill=tk.X, pady=(0, 8))

        self.excel_btn = tk.Button(
            report_row,
            text="📊 ייצוא דוח Excel (.xlsx)",
            command=self._on_export_excel,
            bg="#0f766e",
            fg=self.TEXT_PRIMARY,
            font=("Segoe UI", 9, "bold"),
            relief=tk.FLAT,
            padx=8,
            pady=5,
            cursor="hand2",
        )
        self.excel_btn.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 4))

        self.report_table_btn = tk.Button(
            report_row,
            text="📋 טבלת תיעוד מעליות",
            command=self._on_open_elevator_report,
            bg="#3730a3",
            fg=self.TEXT_PRIMARY,
            font=("Segoe UI", 9, "bold"),
            relief=tk.FLAT,
            padx=8,
            pady=5,
            cursor="hand2",
        )
        self.report_table_btn.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 0))

        # --- Speed Ratio Slider + Presets ---
        speed_hdr = tk.Frame(panel, bg=self.BG_PANEL)
        speed_hdr.pack(fill=tk.X)

        self.speed_label = tk.Label(
            speed_hdr,
            text=f"מהירות: {self.controller.speed_multiplier:g}x",
            bg=self.BG_PANEL,
            fg="#38bdf8",
            font=("Segoe UI", 9, "bold"),
        )
        self.speed_label.pack(side=tk.RIGHT)

        tk.Label(
            speed_hdr,
            text=f"שומר על יחס זמן מדויק (dt={self.controller.engine.dt:g}s)",
            bg=self.BG_PANEL,
            fg=self.TEXT_MUTED,
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT)

        self.speed_var = tk.DoubleVar(value=self.controller.speed_multiplier)
        self.speed_slider = tk.Scale(
            panel,
            from_=0.5,
            to=50.0,
            resolution=0.5,
            orient=tk.HORIZONTAL,
            variable=self.speed_var,
            command=self._on_speed_slider,
            bg=self.BG_PANEL,
            fg=self.TEXT_PRIMARY,
            troughcolor=self.BG_SKY,
            highlightthickness=0,
            showvalue=False,
        )
        self.speed_slider.pack(fill=tk.X, pady=(2, 6))

        presets_row = tk.Frame(panel, bg=self.BG_PANEL)
        presets_row.pack(fill=tk.X)
        for mult in self.SPEED_PRESETS:
            label = f"{mult:g}x"
            tk.Button(
                presets_row,
                text=label,
                command=lambda m=mult: self._set_speed_value(m),
                bg=self.BG_CARD,
                fg=self.TEXT_PRIMARY,
                font=("Segoe UI", 8, "bold"),
                relief=tk.FLAT,
                padx=4,
                pady=2,
                cursor="hand2",
            ).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=1)

    def _build_metrics_panel(self, parent) -> None:
        """Build the live Contract Section 12 performance metrics panel."""
        tk = self._tk

        panel = tk.Frame(
            parent, bg=self.BG_PANEL, padx=12, pady=8,
            highlightbackground=self.BORDER, highlightthickness=1,
        )
        panel.pack(fill=tk.X, pady=(0, 8))

        tk.Label(
            panel, text="מדדי ביצועים בזמן אמת", bg=self.BG_PANEL,
            fg=self.TEXT_PRIMARY, font=("Segoe UI", 10, "bold"),
        ).pack(anchor=tk.E, pady=(0, 5))

        self.metric_labels: dict[str, tk.Label] = {}
        fields = [
            ("completed", "הושלמו / סה\"כ בקשות"),
            ("avg_wait", "זמן המתנה ממוצע"),
            ("avg_ride", "זמן נסיעה ממוצע"),
            ("avg_sys", "זמן כולל ממוצע (מטרה)"),
            ("total_sys", "סך זמן מערכת כולל"),
        ]
        for key, caption in fields:
            row = tk.Frame(panel, bg=self.BG_PANEL)
            row.pack(fill=tk.X, pady=1)
            tk.Label(
                row, text=caption, bg=self.BG_PANEL,
                fg=self.TEXT_MUTED, font=("Segoe UI", 9),
            ).pack(side=tk.RIGHT)
            val_lbl = tk.Label(
                row, text="0.00 s", bg=self.BG_PANEL,
                fg=self.TEXT_PRIMARY, font=("Consolas", 9, "bold"),
            )
            val_lbl.pack(side=tk.LEFT)
            self.metric_labels[key] = val_lbl

    def _build_elevator_cards_panel(self, parent) -> None:
        """Build compact real-time status cards for every elevator in the building."""
        tk = self._tk

        panel = tk.Frame(
            parent, bg=self.BG_PANEL, padx=12, pady=8,
            highlightbackground=self.BORDER, highlightthickness=1,
        )
        panel.pack(fill=tk.X, pady=(0, 8))

        tk.Label(
            panel, text="מצב המעליות", bg=self.BG_PANEL,
            fg=self.TEXT_PRIMARY, font=("Segoe UI", 10, "bold"),
        ).pack(anchor=tk.E, pady=(0, 5))

        self._elevator_cards_outer = tk.Frame(panel, bg=self.BG_PANEL)
        self._elevator_cards_outer.pack(fill=tk.X)
        self._elevator_cards_container = tk.Frame(self._elevator_cards_outer, bg=self.BG_PANEL)
        self._elevator_cards_container.pack(fill=tk.X)
        self.elevator_labels: dict[str, tk.Label] = {}
        self._rebuild_elevator_cards()

    def _rebuild_elevator_cards(self) -> None:
        """Rebuild compact per-elevator status card labels (capped height for many elevators)."""
        tk = self._tk
        for child in self._elevator_cards_outer.winfo_children():
            child.destroy()
        self.elevator_labels.clear()

        elevators = self.controller.engine.building.elevators
        if len(elevators) > 4:
            # Keep sidebar balanced when there are 5..20 elevators
            cards_canvas = tk.Canvas(
                self._elevator_cards_outer, bg=self.BG_PANEL, height=136, highlightthickness=0
            )
            sb = tk.Scrollbar(
                self._elevator_cards_outer, orient=tk.VERTICAL, command=cards_canvas.yview
            )
            cards_canvas.configure(yscrollcommand=sb.set)
            sb.pack(side=tk.RIGHT, fill=tk.Y)
            cards_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            inner = tk.Frame(cards_canvas, bg=self.BG_PANEL)
            win_id = cards_canvas.create_window((0, 0), window=inner, anchor="nw")
            inner.bind(
                "<Configure>",
                lambda _e, c=cards_canvas: c.configure(scrollregion=c.bbox("all")),
            )
            cards_canvas.bind(
                "<Configure>",
                lambda e, c=cards_canvas, w=win_id: c.itemconfigure(w, width=e.width),
            )
            container = inner
        else:
            container = tk.Frame(self._elevator_cards_outer, bg=self.BG_PANEL)
            container.pack(fill=tk.X)

        self._elevator_cards_container = container
        for elevator in elevators:
            lbl = tk.Label(
                container,
                text="",
                bg=self.BG_CARD,
                fg=self.TEXT_PRIMARY,
                font=("Consolas", 8),
                anchor=tk.W,
                justify=tk.LEFT,
                padx=8,
                pady=3,
            )
            lbl.pack(fill=tk.X, pady=2)
            self.elevator_labels[elevator.elevator_id] = lbl

    @staticmethod
    def _format_header_title(building: Building) -> str:
        """Format the header summary line for `building`."""
        return (
            f"בניין: {building.name}  |  קומות: {building.min_floor}..{building.max_floor} "
            f"({len(building.floors)})  |  מעליות: {len(building.elevators)}  |  Seed: {building.seed}"
        )

    def _on_reconfigure_clicked(self) -> None:
        """Open the Hebrew building setup dialog to change floors/elevators live."""
        if self._on_reconfigure is None:
            return

        tk = self._tk
        self.controller.pause()
        self._last_frame_perf = None

        setup = prompt_simulation_setup(
            parent=self.root,
            defaults=self._setup_defaults,
        )
        if setup is None:
            return

        self._setup_defaults.update(setup)
        self.controller = self._on_reconfigure(setup)
        self._logged_event_count = 0
        self._auto_exported = False
        self._static_layout_key = None
        self._last_rendered_state_key = None

        # Sync window title, header, speed slider, elevator cards, and event log
        building = self.controller.engine.building
        self.root.title(f"סימולטור מעליות חכם — {building.name}")
        self.title_lbl.configure(text=self._format_header_title(building))
        self.speed_var.set(self.controller.speed_multiplier)
        self.speed_label.configure(
            text=f"מהירות: {self.controller.speed_multiplier:g}x"
        )
        self._rebuild_elevator_cards()
        self.event_text.configure(state=tk.NORMAL)
        self.event_text.delete("1.0", tk.END)
        self.event_text.configure(state=tk.DISABLED)
        self._render_all()

    def _build_event_log_panel(self, parent) -> None:
        """Build the scrolling chronological event log (ASSIGN / PICKUP / DROPOFF)."""
        tk = self._tk

        panel = tk.Frame(
            parent, bg=self.BG_PANEL, padx=12, pady=8,
            highlightbackground=self.BORDER, highlightthickness=1,
        )
        panel.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            panel, text="יומן אירועים (output.csv)", bg=self.BG_PANEL,
            fg=self.TEXT_PRIMARY, font=("Segoe UI", 10, "bold"),
        ).pack(anchor=tk.E, pady=(0, 5))

        self.event_text = tk.Text(
            panel,
            bg=self.BG_SKY,
            fg=self.TEXT_PRIMARY,
            font=("Consolas", 8),
            relief=tk.FLAT,
            state=tk.DISABLED,
            wrap=tk.NONE,
        )
        self.event_text.pack(fill=tk.BOTH, expand=True)
        for ev_name, color in self.EVENT_COLORS.items():
            self.event_text.tag_configure(ev_name, foreground=color)

    # --- Event Handlers ---

    def _on_toggle_play(self) -> None:
        """Handle Play / Pause button click."""
        playing = self.controller.toggle_play()
        self._last_frame_perf = time.perf_counter() if playing else None
        self._update_play_button()

    def _on_step(self) -> None:
        """Advance exactly one virtual `dt` tick while paused."""
        self.controller.step_single()
        self._last_frame_perf = None
        self._render_all()

    def _on_reset(self) -> None:
        """Reset simulation back to t = 0.0 and clear event log."""
        tk = self._tk
        self.controller.reset()
        self._last_frame_perf = None
        self._logged_event_count = 0
        self._auto_exported = False
        self._static_layout_key = None
        self._last_rendered_state_key = None
        self.event_text.configure(state=tk.NORMAL)
        self.event_text.delete("1.0", tk.END)
        self.event_text.configure(state=tk.DISABLED)
        self._render_all()

    def _on_speed_slider(self, value_str: str) -> None:
        """Update playback speed when the user drags the speed slider."""
        self.controller.set_speed(float(value_str))
        self.speed_label.configure(
            text=f"מהירות: {self.controller.speed_multiplier:g}x"
        )

    def _set_speed_value(self, multiplier: float) -> None:
        """Set playback speed from a preset button and sync the slider."""
        self.controller.set_speed(multiplier)
        self.speed_var.set(multiplier)
        self.speed_label.configure(text=f"מהירות: {multiplier:g}x")

    def _on_export_csv(self) -> None:
        """Prompt for a file path and export the current simulation `output.csv`."""
        chosen = self._filedialog.asksaveasfilename(
            title="ייצוא output.csv",
            initialdir=str(self.output_path.parent),
            initialfile=self.output_path.name,
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not chosen:
            return
        self.controller.engine.export_output(chosen)
        self._messagebox.showinfo("הייצוא הושלם", f"קובץ output.csv נשמר בהצלחה:\n{chosen}")

    def _on_export_excel(self, parent=None) -> None:
        """Prompt for a file path and export a multi-sheet per-elevator Excel (`.xlsx`) workbook."""
        default_name = f"{self.output_path.stem}_elevators_report.xlsx"
        chosen = self._filedialog.asksaveasfilename(
            parent=parent or self.root,
            title="שמירת דוח תיעוד מעליות ל-Excel",
            initialdir=str(self.output_path.parent),
            initialfile=default_name,
            defaultextension=".xlsx",
            filetypes=[("Excel Workbook", "*.xlsx"), ("All files", "*.*")],
        )
        if not chosen:
            return
        saved_path = self.controller.engine.export_excel_report(chosen)
        self._messagebox.showinfo(
            "דוח Excel נשמר בהצלחה",
            (
                f"דוח התיעוד המלא (גיליון סיכום + יומן מלא + גיליון נפרד לכל מעלית) נשמר ב:\n"
                f"{saved_path}"
            ),
            parent=parent or self.root,
        )

    def _on_open_elevator_report(self) -> None:
        """Open an interactive multi-tab window showing every elevator's full activity table."""
        tk = self._tk
        ttk = self._ttk
        engine = self.controller.engine
        building = engine.building
        sorted_records = sorted(engine.output_records, key=lambda r: r["time_s"])
        all_rows, rows_by_elevator, summary_rows = build_elevator_activity_rows(
            building, sorted_records
        )

        win = tk.Toplevel(self.root)
        win.title(f"דוח תיעוד מעליות — {building.name}")
        win.configure(bg=self.BG_SKY)
        win.geometry("1160x660")
        win.minsize(900, 480)
        win.transient(self.root)

        # Header + Direct Excel Export Button
        top_bar = tk.Frame(win, bg=self.BG_PANEL, padx=14, pady=10)
        top_bar.pack(fill=tk.X)

        tk.Label(
            top_bar,
            text=f"תיעוד מפורט לפי מעלית — {building.name} ({len(all_rows)} אירועים)",
            bg=self.BG_PANEL,
            fg=self.TEXT_PRIMARY,
            font=("Segoe UI", 12, "bold"),
        ).pack(side=tk.RIGHT)

        tk.Button(
            top_bar,
            text="📊 שמור הכל ל-Excel (.xlsx)",
            command=lambda: self._on_export_excel(parent=win),
            bg="#10b981",
            fg="#042f2e",
            font=("Segoe UI", 10, "bold"),
            relief=tk.FLAT,
            padx=14,
            pady=6,
            cursor="hand2",
        ).pack(side=tk.LEFT)

        # Styled dark ttk Notebook & Treeview
        style = ttk.Style(win)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Report.TNotebook", background=self.BG_SKY, borderwidth=0)
        style.configure(
            "Report.TNotebook.Tab",
            background=self.BG_PANEL,
            foreground=self.TEXT_PRIMARY,
            padding=(12, 6),
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "Report.TNotebook.Tab",
            background=[("selected", "#0284c7")],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Report.Treeview",
            background="#0f172a",
            fieldbackground="#0f172a",
            foreground=self.TEXT_PRIMARY,
            rowheight=24,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Report.Treeview.Heading",
            background="#1e293b",
            foreground="#38bdf8",
            font=("Segoe UI", 9, "bold"),
        )

        notebook = ttk.Notebook(win, style="Report.TNotebook")
        notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        def add_table_tab(
            tab_title: str,
            columns: list[tuple[str, str, int, str]],
            data_rows: list[tuple],
            tags_per_row: list[str] | None = None,
        ) -> None:
            tab = tk.Frame(notebook, bg=self.BG_SKY)
            notebook.add(tab, text=tab_title)

            col_ids = [c[0] for c in columns]
            tree = ttk.Treeview(
                tab,
                columns=col_ids,
                show="headings",
                style="Report.Treeview",
            )
            vsb = tk.Scrollbar(tab, orient=tk.VERTICAL, command=tree.yview)
            hsb = tk.Scrollbar(tab, orient=tk.HORIZONTAL, command=tree.xview)
            tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

            vsb.pack(side=tk.RIGHT, fill=tk.Y)
            hsb.pack(side=tk.BOTTOM, fill=tk.X)
            tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

            for cid, heading, col_w, anchor in columns:
                tree.heading(cid, text=heading)
                tree.column(cid, width=col_w, minwidth=60, anchor=anchor)

            tree.tag_configure("ASSIGN", foreground="#93c5fd")
            tree.tag_configure("PICKUP", foreground="#6ee7b7")
            tree.tag_configure("DROPOFF", foreground="#fcd34d")
            tree.tag_configure("TOTAL", background="#1e293b", foreground="#38bdf8")

            for idx, vals in enumerate(data_rows):
                row_tag = (tags_per_row[idx],) if tags_per_row else ()
                tree.insert("", tk.END, values=vals, tags=row_tag)

        # Tab 1: Per-elevator Summary
        summary_cols = [
            ("el", "מעלית", 95, "center"),
            ("floors", "קומות שירות", 130, "center"),
            ("assigned", "קריאות", 80, "center"),
            ("pickups", "איסופים", 80, "center"),
            ("dropoffs", "הורדות", 80, "center"),
            ("peak", "שיא נוסעים", 95, "center"),
            ("cap", "קיבולת", 80, "center"),
            ("wait", "המתנה ממוצעת (שנ')", 135, "center"),
            ("ride", "נסיעה ממוצעת (שנ')", 135, "center"),
            ("tot", "זמן כולל ממוצע (שנ')", 145, "center"),
        ]
        summary_data = [
            (
                s["elevator_id"],
                s["served_floors"],
                s["assigned_count"],
                s["pickups_count"],
                s["dropoffs_count"],
                s["peak_persons"],
                s["max_persons"],
                f"{s['avg_waiting_s']:.2f}",
                f"{s['avg_ride_s']:.2f}",
                f"{s['avg_total_s']:.2f}",
            )
            for s in summary_rows
        ]
        summary_tags = [""] * max(0, len(summary_data) - 1) + (["TOTAL"] if summary_data else [])
        add_table_tab("סיכום מעליות", summary_cols, summary_data, summary_tags)

        # Detail columns shared by Combined Log + Individual Elevator tabs
        detail_cols = [
            ("time", "זמן (שנ')", 78, "center"),
            ("el", "מעלית", 68, "center"),
            ("action", "פעולה", 105, "center"),
            ("req", "בקשה", 72, "center"),
            ("floor", "קומה", 62, "center"),
            ("route", "מוצא → יעד", 90, "center"),
            ("inside", "אנשים במעלית", 105, "center"),
            ("waiting", "ממתינים בקומה", 110, "center"),
            ("wait_t", "המתנה (שנ')", 90, "center"),
            ("desc", "תיאור מלא", 410, "e"),
        ]

        def to_detail_table(rows: list[dict]) -> tuple[list[tuple], list[str]]:
            vals = [
                (
                    f"{r['time_s']:.2f}",
                    r["elevator_id"],
                    r["action_he"],
                    r["request_id"],
                    r["floor"],
                    f"{r['src']} → {r['dst']}",
                    f"{r['persons_inside']}/{r['max_persons']}",
                    r["waiting_on_floor"],
                    "" if r["waiting_time_s"] is None else f"{r['waiting_time_s']:.2f}",
                    r["description_he"],
                )
                for r in rows
            ]
            tags = [r["event"] for r in rows]
            return vals, tags

        # Tab 2: Combined Log
        all_vals, all_tags = to_detail_table(all_rows)
        add_table_tab("יומן מלא", detail_cols, all_vals, all_tags)

        # Tabs 3..N: Dedicated Tab per Elevator
        for el in building.elevators:
            el_vals, el_tags = to_detail_table(rows_by_elevator.get(el.elevator_id, []))
            add_table_tab(f"מעלית {el.elevator_id} ({len(el_vals)})", detail_cols, el_vals, el_tags)

    def _update_play_button(self) -> None:
        """Synchronize the Play/Pause button, header status badge, and finish highlights."""
        if self.controller.engine.is_finished():
            self.play_btn.configure(text="✓ הסתיים", bg="#64748b", fg=self.TEXT_PRIMARY)
            self.status_label.configure(text="הסתיים", bg="#059669")
            self.excel_btn.configure(bg="#10b981", fg="#042f2e")
            self.report_table_btn.configure(bg="#6366f1", fg="#ffffff")
        elif self.controller.is_playing:
            self.play_btn.configure(text="⏸ Pause", bg="#f59e0b", fg="#1e1b4b")
            self.status_label.configure(
                text=f"רץ ({self.controller.speed_multiplier:g}x)", bg="#0284c7"
            )
            self.excel_btn.configure(bg="#0f766e", fg=self.TEXT_PRIMARY)
            self.report_table_btn.configure(bg="#3730a3", fg=self.TEXT_PRIMARY)
        else:
            self.play_btn.configure(text="▶ Play", bg="#10b981", fg="#042f2e")
            self.status_label.configure(text="מושהה", bg="#334155")
            self.excel_btn.configure(bg="#0f766e", fg=self.TEXT_PRIMARY)
            self.report_table_btn.configure(bg="#3730a3", fg=self.TEXT_PRIMARY)

    def _on_canvas_resize(self, _event=None) -> None:
        """Invalidate cached static layer and redraw immediately when the window resizes."""
        self._static_layout_key = None
        self._render_canvas()

    # --- Drawing Helpers ---

    def _draw_person(
        self,
        cx: float,
        foot_y: float,
        height: float,
        color: str,
        label: str | None = None,
        tags: str = "dynamic",
    ) -> None:
        """Draw a compact stick-figure passenger standing at `(cx, foot_y)` on the canvas."""
        canvas = self.canvas
        h = max(9.0, min(height, 24.0))
        head_r = max(2.0, h * 0.16)
        head_cy = foot_y - h + head_r
        neck_y = head_cy + head_r
        hip_y = foot_y - h * 0.34
        arm_y = neck_y + (hip_y - neck_y) * 0.35
        arm_span = h * 0.24
        leg_span = h * 0.20

        canvas.create_oval(
            cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r,
            fill=color, outline="", tags=tags,
        )
        canvas.create_line(cx, neck_y, cx, hip_y, fill=color, width=1.5, tags=tags)
        canvas.create_line(cx - arm_span, arm_y, cx + arm_span, arm_y, fill=color, width=1.3, tags=tags)
        canvas.create_line(cx, hip_y, cx - leg_span, foot_y, fill=color, width=1.4, tags=tags)
        canvas.create_line(cx, hip_y, cx + leg_span, foot_y, fill=color, width=1.4, tags=tags)

        if label:
            canvas.create_text(
                cx,
                head_cy - head_r - 5,
                text=label,
                fill=color,
                font=("Consolas", 7, "bold"),
                tags=tags,
            )

    # --- Frame Loop & Layered Rendering ---

    def _schedule_next_frame(self) -> None:
        """Schedule the next animation frame (~30 FPS)."""
        self.root.after(self.FRAME_INTERVAL_MS, self._tick_frame)

    def _tick_frame(self) -> None:
        """Measure wall-clock delta, advance controller with frame time budget, and redraw."""
        now = time.perf_counter()
        if self.controller.is_playing:
            if self._last_frame_perf is not None:
                real_dt = max(0.0, now - self._last_frame_perf)
                self.controller.advance_real_time(
                    real_dt, max_wall_time_s=self.FRAME_WORK_BUDGET_S
                )
            self._last_frame_perf = time.perf_counter()
        else:
            self._last_frame_perf = None

        # Auto-export output.csv once when simulation finishes
        if self.controller.engine.is_finished() and not self._auto_exported:
            self.controller.engine.export_output(self.output_path)
            self._auto_exported = True

        engine = self.controller.engine
        state_key = (
            engine.current_time,
            len(engine.output_records),
            self.controller.is_playing,
            len(self.controller.active_transfers),
        )
        if state_key != self._last_rendered_state_key or self._static_layout_key is None:
            self._render_all()
            self._last_rendered_state_key = state_key

        self._schedule_next_frame()

    def _render_all(self) -> None:
        """Refresh header, Hebrew action banner, building canvas, metrics, and event log."""
        engine = self.controller.engine
        self.clock_label.configure(text=f"t = {engine.current_time:7.2f} s")
        self.live_action_label.configure(text=self.controller.last_action_hebrew)
        self._update_play_button()
        self._render_canvas()
        self._render_telemetry()

    def _render_static_background(self, width: int, height: int) -> dict:
        """Draw the entire static building shell fitted to `(width, height)` with ZERO overlap.

        Cached under Canvas tag `"static"` and only rebuilt on window resize or building change,
        eliminating thousands of redundant per-frame Canvas allocations.
        """
        canvas = self.canvas
        canvas.delete("static")

        building = self.controller.engine.building
        min_f = building.min_floor
        max_f = building.max_floor
        num_floors = max(1, max_f - min_f + 1)
        elevators = building.elevators
        lobby_floor = building.metadata.get("lobby_floor", 0 if 0 in building.floors else min_f)

        # Fit ALL floors and ALL elevators cleanly inside the viewport (NO scrollbar!)
        # Two dedicated non-overlapping roof bands:
        #   Row 1 (y: 14..36): Centered building title banner
        #   Row 2 (y: 38..58): Individual elevator shaft ID badges (E1, E2, ...)
        title_band_top = 14
        title_band_bot = 36
        shaft_hdr_top = 38
        bldg_top = 60
        ground_h = 16
        bldg_bottom = max(bldg_top + 120, height - ground_h)
        usable_h = bldg_bottom - bldg_top
        floor_h = usable_h / num_floors

        bldg_left = 68
        bldg_right = max(bldg_left + 320, width - 16)
        facade_w = 44 if (bldg_right - bldg_left) >= 480 else 28
        hallway_w = max(145, min(250, int((bldg_right - bldg_left) * 0.28)))
        shafts_left = bldg_left + facade_w
        shafts_right = max(shafts_left + 120, bldg_right - hallway_w)
        shafts_area_w = shafts_right - shafts_left
        shaft_slot_w = shafts_area_w / max(1, len(elevators))
        shaft_w = max(18.0, min(92.0, shaft_slot_w * 0.80))

        def floor_top_y(floor_val: float) -> float:
            return bldg_top + (max_f - floor_val) * floor_h

        def floor_center_y(floor_val: float) -> float:
            return floor_top_y(floor_val) + floor_h * 0.5

        # 1. Ground strip & building exterior
        canvas.create_rectangle(
            0, bldg_bottom, width, height, fill=self.GROUND_COLOR, outline="", tags="static"
        )

        # Roof Row 1: Building Title Banner (completely separate from elevator IDs!)
        canvas.create_rectangle(
            bldg_left - 4, title_band_top, bldg_right + 4, title_band_bot,
            fill="#24344d", outline="#475569", width=1, tags="static",
        )
        mid_bldg = (bldg_left + bldg_right) / 2
        canvas.create_line(
            mid_bldg, title_band_top, mid_bldg, 4, fill="#94a3b8", width=2, tags="static"
        )
        canvas.create_oval(
            mid_bldg - 3, 2, mid_bldg + 3, 8, fill="#ef4444", outline="", tags="static"
        )
        canvas.create_text(
            mid_bldg,
            (title_band_top + title_band_bot) / 2,
            text=f"{building.name}  ({num_floors} קומות | {len(elevators)} מעליות)",
            fill=self.TEXT_PRIMARY,
            font=("Segoe UI", 9, "bold"),
            tags="static",
        )

        # Roof Row 2: Dedicated Shaft Header Strip (zero collision with building title)
        canvas.create_rectangle(
            bldg_left - 4, shaft_hdr_top, bldg_right + 4, bldg_top,
            fill=self.BUILDING_ROOF, outline="#475569", width=1, tags="static",
        )
        canvas.create_text(
            (shafts_right + bldg_right) / 2,
            (shaft_hdr_top + bldg_top) / 2,
            text="מסדרון ממתינים",
            fill=self.TEXT_MUTED,
            font=("Segoe UI", 8, "bold"),
            tags="static",
        )

        # Building exterior box
        canvas.create_rectangle(
            bldg_left, bldg_top, bldg_right, bldg_bottom,
            fill=self.BUILDING_WALL, outline="#64748b", width=2, tags="static",
        )

        # 2. Floor slabs, lobby/basement tint, windows (LOD), and non-overlapping floor labels
        # Guarantee at least 15px vertical spacing between floor labels so zero text overlaps
        label_step = max(1, math.ceil(15.0 / max(floor_h, 0.5)))
        line_step = 1 if floor_h >= 6.0 else max(2, math.ceil(5.0 / max(floor_h, 0.5)))
        special_floors = {min_f, max_f, lobby_floor}
        special_ys = [floor_center_y(sf) for sf in special_floors]

        # Highlight lobby & basement bands cleanly
        if min_f < 0:
            bsmt_top = floor_top_y(-1)
            canvas.create_rectangle(
                bldg_left + 2, bsmt_top, bldg_right - 2, bldg_bottom - 1,
                fill=self.BUILDING_BASEMENT, outline="", tags="static",
            )
        lobby_y0 = floor_top_y(lobby_floor)
        canvas.create_rectangle(
            bldg_left + 2,
            lobby_y0,
            bldg_right - 2,
            lobby_y0 + max(floor_h, 3.0),
            fill=self.LOBBY_BG,
            outline="",
            tags="static",
        )

        for fl in range(min_f, max_f + 1):
            y0 = floor_top_y(fl)
            y1 = y0 + floor_h
            ymid = (y0 + y1) * 0.5

            # Floor slab line (spaced cleanly on 100+ floor towers)
            if fl in special_floors or (fl - min_f) % line_step == 0:
                canvas.create_line(
                    bldg_left, y1, bldg_right, y1,
                    fill="#64748b" if fl == lobby_floor else self.FLOOR_LINE,
                    tags="static",
                )

            # Left facade decorative windows only when floor height permits crisp drawing
            if floor_h >= 12.0 and facade_w >= 40:
                win_pad_y = max(2.0, floor_h * 0.22)
                if fl == lobby_floor:
                    canvas.create_rectangle(
                        bldg_left + 10, y0 + win_pad_y, bldg_left + facade_w - 10, y1 - 1,
                        fill="#fbbf24", outline="#f59e0b", width=1, tags="static",
                    )
                elif fl >= 0:
                    for w_i in range(2):
                        wx0 = bldg_left + 7 + w_i * 16
                        canvas.create_rectangle(
                            wx0, y0 + win_pad_y, wx0 + 11, y1 - win_pad_y,
                            fill=self.WINDOW_LIT, outline="#475569", width=1, tags="static",
                        )
                else:
                    canvas.create_text(
                        bldg_left + facade_w / 2, ymid,
                        text="P", fill="#64748b", font=("Consolas", 7, "bold"), tags="static",
                    )

            # Non-overlapping floor axis label on the left of the building
            draw_label = False
            if fl in special_floors:
                # Avoid colliding min_f / max_f with lobby_floor if adjacent on tall buildings
                if fl == lobby_floor or abs(ymid - floor_center_y(lobby_floor)) >= 13.0:
                    draw_label = True
            elif (fl % label_step == 0) and all(abs(ymid - sy) >= 13.5 for sy in special_ys):
                draw_label = True

            if draw_label:
                if fl == lobby_floor:
                    label_text = f"L ({fl})"
                    label_color = "#fbbf24"
                elif fl < 0:
                    label_text = f"B{abs(fl)} ({fl})"
                    label_color = "#64748b"
                else:
                    label_text = f"קומה {fl}" if floor_h >= 14 else f"F{fl}"
                    label_color = self.TEXT_MUTED

                canvas.create_text(
                    bldg_left - 7,
                    ymid,
                    text=label_text,
                    anchor="e",
                    fill=label_color,
                    font=("Segoe UI", 8, "bold" if fl == lobby_floor else "normal"),
                    tags="static",
                )

        # 3. Elevator shafts, consolidated unserved-zone rectangles, and dedicated ID badges
        shaft_centers: dict[str, float] = {}
        shaft_bounds: dict[str, tuple[float, float]] = {}
        id_font_size = 9 if shaft_slot_w >= 48 else (8 if shaft_slot_w >= 32 else 7)

        for idx, el in enumerate(elevators):
            cx = shafts_left + (idx + 0.5) * shaft_slot_w
            sx0 = cx - shaft_w / 2
            sx1 = cx + shaft_w / 2
            shaft_centers[el.elevator_id] = cx
            shaft_bounds[el.elevator_id] = (sx0, sx1)

            # Shaft background
            canvas.create_rectangle(
                sx0, bldg_top, sx1, bldg_bottom,
                fill=self.SHAFT_BG, outline=self.BORDER, width=1, tags="static",
            )

            # Merge contiguous unserved floors into single rectangles (fast even at 100+ floors!)
            fl = min_f
            while fl <= max_f:
                if fl not in el.floors:
                    run_start = fl
                    while fl + 1 <= max_f and (fl + 1) not in el.floors:
                        fl += 1
                    run_end = fl
                    ry0 = floor_top_y(run_end) + 1
                    ry1 = floor_top_y(run_start) + floor_h - 1
                    canvas.create_rectangle(
                        sx0 + 1, ry0, sx1 - 1, ry1,
                        fill=self.UNSERVED_BG, outline="", tags="static",
                    )
                    if ry1 - ry0 >= 18:
                        canvas.create_text(
                            cx, (ry0 + ry1) / 2, text="—", fill="#1e293b",
                            font=("Consolas", 8), tags="static",
                        )
                fl += 1

            # Elevator ID pill cleanly inside Roof Row 2
            pill_half_w = min(shaft_w * 0.48, 26.0)
            canvas.create_rectangle(
                cx - pill_half_w, shaft_hdr_top + 2, cx + pill_half_w, bldg_top - 2,
                fill="#0f172a", outline="#38bdf8", width=1, tags="static",
            )
            canvas.create_text(
                cx, (shaft_hdr_top + bldg_top) / 2,
                text=el.elevator_id,
                fill="#38bdf8",
                font=("Consolas", id_font_size, "bold"),
                tags="static",
            )

        return {
            "width": width,
            "height": height,
            "min_f": min_f,
            "max_f": max_f,
            "bldg_top": bldg_top,
            "bldg_bottom": bldg_bottom,
            "bldg_right": bldg_right,
            "floor_h": floor_h,
            "shafts_right": shafts_right,
            "shaft_w": shaft_w,
            "shaft_centers": shaft_centers,
            "shaft_bounds": shaft_bounds,
        }

    def _render_canvas(self) -> None:
        """Render the cached static building shell and lightweight dynamic cars/passengers."""
        canvas = self.canvas
        width = max(canvas.winfo_width(), 520)
        height = max(canvas.winfo_height(), 460)

        engine = self.controller.engine
        building = engine.building
        layout_key = (width, height, id(building))

        if layout_key != self._static_layout_key:
            self._layout_cache = self._render_static_background(width, height)
            self._static_layout_key = layout_key

        # Clear ONLY lightweight dynamic layer (cars, passengers, transfers)
        canvas.delete("dynamic")

        L = self._layout_cache
        min_f: int = L["min_f"]
        max_f: int = L["max_f"]
        bldg_top: float = L["bldg_top"]
        bldg_bottom: float = L["bldg_bottom"]
        bldg_right: float = L["bldg_right"]
        floor_h: float = L["floor_h"]
        shafts_right: float = L["shafts_right"]
        shaft_w: float = L["shaft_w"]
        shaft_centers: dict[str, float] = L["shaft_centers"]
        shaft_bounds: dict[str, tuple[float, float]] = L["shaft_bounds"]

        def floor_top_y(floor_val: float) -> float:
            return bldg_top + (max_f - floor_val) * floor_h

        def floor_center_y(floor_val: float) -> float:
            return floor_top_y(floor_val) + floor_h * 0.5

        # 1. Dynamic elevator cars & passengers riding INSIDE each car
        car_h = max(14.0, min(floor_h - 2.0, 36.0))
        show_inside_stick_figs = floor_h >= 24.0 and shaft_w >= 46.0

        for el in building.elevators:
            cx = shaft_centers[el.elevator_id]
            sx0, sx1 = shaft_bounds[el.elevator_id]

            # Center car smoothly on exact continuous `current_floor`, clamped inside shaft
            cy = floor_center_y(el.current_floor)
            car_y0 = max(bldg_top + 1.0, min(bldg_bottom - car_h - 1.0, cy - car_h * 0.5))
            car_y1 = car_y0 + car_h
            car_color = self.STATE_COLORS.get(el.state, "#3b82f6")

            canvas.create_rectangle(
                sx0 + 2, car_y0, sx1 - 2, car_y1,
                fill=car_color, outline="#ffffff", width=1.4, tags="dynamic",
            )

            # Open doors backdrop when DOORS_OPEN
            if el.state == "DOORS_OPEN":
                door_gap = max(6.0, (sx1 - sx0 - 10) * 0.55)
                canvas.create_rectangle(
                    cx - door_gap / 2, car_y0 + 2, cx + door_gap / 2, car_y1 - 2,
                    fill="#0b132b", outline="#67e8f9", width=1, tags="dynamic",
                )

            arrow = {"UP": "▲", "DOWN": "▼", "DOORS_OPEN": "⇔"}.get(el.state, "•")
            if show_inside_stick_figs:
                # Draw stick-figure passengers inside the lower portion + clean occupancy tag at top
                if el.persons > 0:
                    visible_pax = min(el.persons, 4)
                    inner_w = (sx1 - sx0) - 16
                    spacing = inner_w / max(1, visible_pax)
                    for p_i in range(visible_pax):
                        px = (sx0 + 8) + (p_i + 0.5) * spacing
                        self._draw_person(
                            cx=px,
                            foot_y=car_y1 - 2,
                            height=max(9.0, (car_y1 - car_y0) * 0.58),
                            color=self.PERSON_RIDE_COLOR,
                            tags="dynamic",
                        )
                canvas.create_text(
                    cx,
                    car_y0 + 6,
                    text=f"{arrow}{el.persons}/{el.max_persons}",
                    fill="#ffffff",
                    font=("Consolas", 7, "bold"),
                    tags="dynamic",
                )
            else:
                # Compact high-visibility car label directly inside car (zero external overlap!)
                badge_txt = (
                    f"{arrow}{el.persons}/{el.max_persons}"
                    if shaft_w >= 40
                    else f"{el.persons}"
                )
                canvas.create_text(
                    cx,
                    (car_y0 + car_y1) * 0.5,
                    text=badge_txt,
                    fill="#ffffff",
                    font=("Consolas", 7, "bold"),
                    tags="dynamic",
                )

        # 2. Waiting passengers in the right hallway (adaptive LOD so labels NEVER overlap)
        waiting_by_floor = engine.get_waiting_calls_by_floor()
        hallway_start_x = shafts_right + 12
        hallway_avail_w = max(40.0, bldg_right - hallway_start_x - 8)

        if floor_h >= 22.0:
            for fl, waiting_calls in waiting_by_floor.items():
                if not (min_f <= fl <= max_f):
                    continue
                foot_y = floor_top_y(fl) + floor_h - 2
                max_icons = min(len(waiting_calls), max(1, int(hallway_avail_w // 28)))
                step_x = min(30.0, max(20.0, (hallway_avail_w - 28) / max(1, max_icons)))
                for i, call in enumerate(waiting_calls[:max_icons]):
                    px = hallway_start_x + 8 + i * step_x
                    badge = (
                        f"{call.assigned_elevator or ''}→{call.dst}"
                        if step_x >= 28 and floor_h >= 28
                        else f"→{call.dst}"
                    )
                    self._draw_person(
                        cx=px,
                        foot_y=foot_y,
                        height=floor_h * 0.62,
                        color=self.PERSON_WAIT_COLOR,
                        label=badge,
                        tags="dynamic",
                    )
                if len(waiting_calls) > max_icons:
                    canvas.create_text(
                        hallway_start_x + 8 + max_icons * step_x + 4,
                        foot_y - floor_h * 0.4,
                        text=f"+{len(waiting_calls) - max_icons}",
                        anchor="w",
                        fill=self.PERSON_WAIT_COLOR,
                        font=("Consolas", 8, "bold"),
                        tags="dynamic",
                    )
        else:
            # Compact tall-building mode: clean glowing hallway waiting bars + spaced count labels
            last_label_y = -1e9
            for fl in sorted(waiting_by_floor.keys(), reverse=True):
                if not (min_f <= fl <= max_f):
                    continue
                waiting_calls = waiting_by_floor[fl]
                ymid = floor_center_y(fl)
                bar_h = max(3.0, min(floor_h - 1.0, 9.0))
                bar_w = min(hallway_avail_w * 0.45, 8.0 + len(waiting_calls) * 8.0)
                canvas.create_rectangle(
                    hallway_start_x,
                    ymid - bar_h * 0.5,
                    hallway_start_x + bar_w,
                    ymid + bar_h * 0.5,
                    fill=self.PERSON_WAIT_COLOR,
                    outline="",
                    tags="dynamic",
                )
                if abs(ymid - last_label_y) >= 12.0:
                    sample = waiting_calls[0]
                    extra = f" (+{len(waiting_calls) - 1})" if len(waiting_calls) > 1 else ""
                    canvas.create_text(
                        hallway_start_x + bar_w + 5,
                        ymid,
                        text=f"F{fl}: {len(waiting_calls)}→{sample.dst}{extra}",
                        anchor="w",
                        fill=self.PERSON_WAIT_COLOR,
                        font=("Consolas", 7, "bold"),
                        tags="dynamic",
                    )
                    last_label_y = ymid

        # 3. Animated boarding (PICKUP -> IN) and exiting (DROPOFF -> OUT) passengers
        now_sim = engine.current_time
        for tr in self.controller.active_transfers:
            if tr.elevator_id not in shaft_centers or not (min_f <= tr.floor <= max_f):
                continue
            prog = tr.progress(now_sim)
            door_x = shaft_centers[tr.elevator_id]
            hall_x = shafts_right + 24

            if tr.direction == "IN":
                cur_x = hall_x + (door_x - hall_x) * prog
                color = self.PERSON_ENTER_COLOR
                tag_lbl = "←נכנס"
            else:
                cur_x = door_x + (hall_x + 30 - door_x) * prog
                color = self.PERSON_EXIT_COLOR
                tag_lbl = "יצא→"

            if floor_h >= 20.0:
                foot_y = floor_top_y(tr.floor) + floor_h - 2
                self._draw_person(
                    cx=cur_x,
                    foot_y=foot_y,
                    height=floor_h * 0.66,
                    color=color,
                    label=tag_lbl if floor_h >= 28.0 else None,
                    tags="dynamic",
                )
            else:
                ymid = floor_center_y(tr.floor)
                r = 3.5
                canvas.create_oval(
                    cur_x - r, ymid - r, cur_x + r, ymid + r,
                    fill=color, outline="#ffffff", width=1, tags="dynamic",
                )

    def _render_telemetry(self) -> None:
        """Update metrics, per-elevator cards, and batch-append new events to the log."""
        tk = self._tk
        engine = self.controller.engine
        metrics = engine.get_metrics()

        reissue_note = (
            f" (+{metrics['reissued_requests']} retry)"
            if metrics["reissued_requests"] > 0
            else ""
        )
        self.metric_labels["completed"].configure(
            text=f"{metrics['completed_requests']} / {metrics['total_requests']}{reissue_note}"
        )
        self.metric_labels["avg_wait"].configure(
            text=f"{metrics['avg_waiting_time_s']:.2f} s"
        )
        self.metric_labels["avg_ride"].configure(
            text=f"{metrics['avg_ride_time_s']:.2f} s"
        )
        self.metric_labels["avg_sys"].configure(
            text=f"{metrics['avg_system_time_s']:.2f} s"
        )
        self.metric_labels["total_sys"].configure(
            text=f"{metrics['total_system_time_s']:.2f} s"
        )

        for el in engine.building.elevators:
            lbl = self.elevator_labels.get(el.elevator_id)
            if lbl is not None:
                q_preview = (
                    f"{el.stop_queue[:6]}..." if len(el.stop_queue) > 6 else f"{el.stop_queue}"
                )
                lbl.configure(
                    text=(
                        f"{el.elevator_id} | {el.state:<10} | F{el.current_floor:5.1f} "
                        f"| pax {el.persons}/{el.max_persons}\n"
                        f"   queue: {q_preview}"
                    )
                )

        # Batch-append only newly emitted events and cap visible widget lines for zero lag
        all_records = engine.output_records
        if len(all_records) > self._logged_event_count:
            new_records = all_records[self._logged_event_count :]
            self.event_text.configure(state=tk.NORMAL)
            for rec in new_records:
                ev = rec["event"]
                line = (
                    f"{rec['time_s']:7.2f}s | {ev:<7} | {rec['request_id']:<6} "
                    f"| {rec['elevator_id']} | F{rec['floor']} ({rec['src']}→{rec['dst']})\n"
                )
                self.event_text.insert(tk.END, line, ev)

            # Trim oldest lines from the visual log widget if above MAX_VISIBLE_LOG_LINES
            total_lines = int(self.event_text.index("end-1c").split(".")[0])
            if total_lines > self.MAX_VISIBLE_LOG_LINES:
                excess = total_lines - self.MAX_VISIBLE_LOG_LINES
                self.event_text.delete("1.0", f"{excess + 1}.0")

            self.event_text.see(tk.END)
            self.event_text.configure(state=tk.DISABLED)
            self._logged_event_count = len(all_records)

    def run(self) -> None:
        """Enter the Tkinter event loop until the window is closed."""
        self.root.mainloop()


def prompt_simulation_setup(
    parent=None,
    defaults: dict | None = None,
) -> dict | None:
    """Display a Hebrew Tkinter startup dialog asking for floors, elevators, calls, and profile.

    Lets the user either specify custom building dimensions (e.g., 100 floors & 5 elevators)
    or load an existing contract JSON file (`data/building_config.json`, `data/skyscraper_100.json`,
    etc.).

    Args:
        parent: Optional parent `tk.Tk` window (creates a modal `Toplevel` if provided,
            otherwise creates a standalone startup `Tk` window).
        defaults: Optional dictionary of initial form values (`num_floors`, `min_floor`,
            `num_elevators`, `max_persons`, `num_calls`, `duration`, `profile`, `speed`,
            `seed`, `smart_zoning`).

    Returns:
        Dictionary with keys `config` (valid `SimulationConfig` dict), `num_calls`, `duration`,
        `profile`, `speed`, `num_floors`, `min_floor`, `num_elevators`, `max_persons`, `seed`,
        `smart_zoning`, or `None` if the user closed/canceled the dialog.
    """
    import tkinter as tk
    from tkinter import filedialog, messagebox

    d = defaults or {}
    standalone = parent is None
    win = tk.Tk() if standalone else tk.Toplevel(parent)
    win.title("הגדרת סימולציית מעליות חכמה")
    win.configure(bg="#0f172a")
    win.resizable(False, False)
    if not standalone:
        win.transient(parent)
        win.grab_set()

    result: dict | None = None
    loaded_json_config: dict | None = None

    # Form variables
    floors_var = tk.StringVar(value=str(d.get("num_floors", 20)))
    min_floor_var = tk.StringVar(value=str(d.get("min_floor", 0)))
    elevators_var = tk.StringVar(value=str(d.get("num_elevators", 3)))
    capacity_var = tk.StringVar(value=str(d.get("max_persons", 12)))
    calls_var = tk.StringVar(value=str(d.get("num_calls", 50)))
    duration_var = tk.StringVar(value=str(d.get("duration", 300)))
    profile_var = tk.StringVar(value=str(d.get("profile", "UP_PEAK")))
    speed_var = tk.StringVar(value=str(d.get("speed", 2.0)))
    seed_var = tk.StringVar(value=str(d.get("seed", 42)))
    zoning_var = tk.BooleanVar(value=bool(d.get("smart_zoning", True)))
    json_status_var = tk.StringVar(value="מצב נוכחי: בניין מותאם אישית")

    outer = tk.Frame(win, bg="#0f172a", padx=20, pady=16)
    outer.pack(fill=tk.BOTH, expand=True)

    tk.Label(
        outer,
        text="הגדרת הבניין והסימולציה",
        bg="#0f172a",
        fg="#f8fafc",
        font=("Segoe UI", 14, "bold"),
    ).pack(anchor=tk.E, pady=(0, 4))

    tk.Label(
        outer,
        text="בחר כמה קומות וכמה מעליות ליצור, או טען קובץ JSON קיים",
        bg="#0f172a",
        fg="#94a3b8",
        font=("Segoe UI", 9),
    ).pack(anchor=tk.E, pady=(0, 12))

    # --- Quick Presets Row ---
    presets = tk.Frame(outer, bg="#0f172a")
    presets.pack(fill=tk.X, pady=(0, 12))

    def apply_preset(nf: int, mf: int, ne: int, nc: int, dur: int, prof: str, spd: float) -> None:
        nonlocal loaded_json_config
        loaded_json_config = None
        floors_var.set(str(nf))
        min_floor_var.set(str(mf))
        elevators_var.set(str(ne))
        calls_var.set(str(nc))
        duration_var.set(str(dur))
        profile_var.set(prof)
        speed_var.set(str(spd))
        json_status_var.set(f"מצב נוכחי: בניין מותאם ({nf} קומות, {ne} מעליות)")

    def load_json_file() -> None:
        nonlocal loaded_json_config
        chosen = filedialog.askopenfilename(
            parent=win,
            title="בחר קובץ SimulationConfig JSON",
            initialdir=str(Path("data")),
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not chosen:
            return
        try:
            raw = json.loads(Path(chosen).read_text(encoding="utf-8"))
            bld = Building(raw)
        except Exception as exc:
            messagebox.showerror("שגיאה בטעינת JSON", f"הקובץ אינו תקין לפי החוזה:\n{exc}", parent=win)
            return

        loaded_json_config = raw
        floors_var.set(str(len(bld.floors)))
        min_floor_var.set(str(bld.min_floor))
        elevators_var.set(str(len(bld.elevators)))
        seed_var.set(str(bld.seed))
        json_status_var.set(
            f"נטען מקובץ: {Path(chosen).name} ({bld.name}: {len(bld.floors)} קומות, {len(bld.elevators)} מעליות)"
        )

    tk.Button(
        presets,
        text="בניין 20 קומות / 3 מעליות",
        command=lambda: apply_preset(20, 0, 3, 50, 300, "UP_PEAK", 2.0),
        bg="#1e293b", fg="#e2e8f0", font=("Segoe UI", 8, "bold"),
        relief=tk.FLAT, padx=8, pady=5, cursor="hand2",
    ).pack(side=tk.RIGHT, padx=(4, 0))

    tk.Button(
        presets,
        text="מגדל 100 קומות / 5 מעליות",
        command=lambda: apply_preset(100, 0, 5, 150, 400, "UP_PEAK", 10.0),
        bg="#1e293b", fg="#38bdf8", font=("Segoe UI", 8, "bold"),
        relief=tk.FLAT, padx=8, pady=5, cursor="hand2",
    ).pack(side=tk.RIGHT, padx=4)

    tk.Button(
        presets,
        text="📂 טען JSON...",
        command=load_json_file,
        bg="#334155", fg="#f8fafc", font=("Segoe UI", 8, "bold"),
        relief=tk.FLAT, padx=8, pady=5, cursor="hand2",
    ).pack(side=tk.LEFT)

    # --- Form Fields Card ---
    form = tk.Frame(outer, bg="#16213e", padx=14, pady=12, highlightbackground="#334155", highlightthickness=1)
    form.pack(fill=tk.X, pady=(0, 10))

    def clear_loaded_json(*_args) -> None:
        nonlocal loaded_json_config
        if loaded_json_config is not None:
            loaded_json_config = None
            json_status_var.set("מצב נוכחי: בניין מותאם אישית")

    fields_spec = [
        ("מספר קומות בבניין (2–200):", floors_var, True),
        ("קומת מינימום (למשל 0 או -2 למרתף):", min_floor_var, True),
        ("מספר מעליות (1–20):", elevators_var, True),
        ("קיבולת נוסעים בכל מעלית:", capacity_var, True),
        ("מספר קריאות נוסעים להגריל:", calls_var, False),
        ("טווח זמן הגרלת קריאות (שניות):", duration_var, False),
        ("מהירות התחלתית (0.25x–50x):", speed_var, False),
        ("Seed אקראיות (לשחזור זהה):", seed_var, True),
    ]

    for row_idx, (label_text, var, resets_json) in enumerate(fields_spec):
        tk.Label(
            form, text=label_text, bg="#16213e", fg="#e2e8f0",
            font=("Segoe UI", 9), anchor=tk.E,
        ).grid(row=row_idx, column=1, sticky="e", padx=(12, 0), pady=4)
        entry = tk.Entry(
            form, textvariable=var, width=14, justify="center",
            bg="#0f172a", fg="#f8fafc", insertbackground="#38bdf8",
            relief=tk.FLAT, font=("Consolas", 10, "bold"),
        )
        entry.grid(row=row_idx, column=0, sticky="w", pady=4)
        if resets_json:
            entry.bind("<KeyRelease>", clear_loaded_json)

    # Profile selector row
    prof_row = len(fields_spec)
    tk.Label(
        form, text="פרופיל תנועה:", bg="#16213e", fg="#e2e8f0",
        font=("Segoe UI", 9), anchor=tk.E,
    ).grid(row=prof_row, column=1, sticky="e", padx=(12, 0), pady=4)
    prof_menu = tk.OptionMenu(form, profile_var, "UP_PEAK", "UNIFORM", "DOWN_PEAK")
    prof_menu.configure(
        bg="#0f172a", fg="#38bdf8", activebackground="#1e293b", activeforeground="#f8fafc",
        highlightthickness=0, relief=tk.FLAT, font=("Consolas", 9, "bold"), width=11,
    )
    prof_menu.grid(row=prof_row, column=0, sticky="w", pady=4)

    # Smart zoning checkbox
    tk.Checkbutton(
        form,
        text="חלוקה חכמה למעליות מקומיות + אקספרס (בבניינים עם 20+ קומות ו-3+ מעליות)",
        variable=zoning_var,
        command=clear_loaded_json,
        bg="#16213e",
        fg="#cbd5e1",
        selectcolor="#0f172a",
        activebackground="#16213e",
        activeforeground="#f8fafc",
        font=("Segoe UI", 8),
    ).grid(row=prof_row + 1, column=0, columnspan=2, sticky="e", pady=(8, 2))

    tk.Label(
        outer,
        textvariable=json_status_var,
        bg="#0f172a",
        fg="#38bdf8",
        font=("Segoe UI", 8, "bold"),
    ).pack(anchor=tk.E, pady=(0, 10))

    # --- Action Buttons ---
    def on_start() -> None:
        nonlocal result
        try:
            nf = int(floors_var.get().strip())
            mf = int(min_floor_var.get().strip())
            ne = int(elevators_var.get().strip())
            cap = int(capacity_var.get().strip())
            nc = int(calls_var.get().strip())
            dur = float(duration_var.get().strip())
            spd = float(speed_var.get().strip())
            sd = int(seed_var.get().strip())
            prof = profile_var.get().strip()

            if not (2 <= nf <= 200):
                raise ValueError("מספר הקומות חייב להיות בין 2 ל-200.")
            if not (1 <= ne <= 20):
                raise ValueError("מספר המעליות חייב להיות בין 1 ל-20.")
            if cap < 1:
                raise ValueError("קיבולת המעלית חייבת להיות לפחות 1.")
            if nc < 0 or dur < 0:
                raise ValueError("מספר הקריאות ומשך הזמן חייבים להיות אי-שליליים.")
            if not (PlaybackController.MIN_SPEED <= spd <= PlaybackController.MAX_SPEED):
                raise ValueError(
                    f"המהירות חייבת להיות בין {PlaybackController.MIN_SPEED} ל-{PlaybackController.MAX_SPEED}."
                )

            if loaded_json_config is not None:
                sim_cfg = copy.deepcopy(loaded_json_config)
            else:
                sim_cfg = Building.create_custom_config(
                    num_floors=nf,
                    num_elevators=ne,
                    min_floor=mf,
                    seed=sd,
                    smart_zoning=zoning_var.get(),
                    max_persons=cap,
                )
            # Validate full contract compliance before closing dialog
            Building(sim_cfg)
        except Exception as exc:
            messagebox.showerror("קלט לא תקין", str(exc), parent=win)
            return

        result = {
            "config": sim_cfg,
            "num_floors": nf,
            "min_floor": mf,
            "num_elevators": ne,
            "max_persons": cap,
            "num_calls": nc,
            "duration": dur,
            "profile": prof,
            "speed": spd,
            "seed": sd,
            "smart_zoning": zoning_var.get(),
        }
        win.destroy()

    btn_bar = tk.Frame(outer, bg="#0f172a")
    btn_bar.pack(fill=tk.X)

    tk.Button(
        btn_bar,
        text="▶ הפעל סימולציה",
        command=on_start,
        bg="#10b981",
        fg="#042f2e",
        font=("Segoe UI", 11, "bold"),
        relief=tk.FLAT,
        padx=18,
        pady=8,
        cursor="hand2",
    ).pack(side=tk.RIGHT, expand=True, fill=tk.X, padx=(6, 0))

    tk.Button(
        btn_bar,
        text="ביטול",
        command=win.destroy,
        bg="#334155",
        fg="#f8fafc",
        font=("Segoe UI", 10),
        relief=tk.FLAT,
        padx=14,
        pady=8,
        cursor="hand2",
    ).pack(side=tk.LEFT)

    win.bind("<Return>", lambda _e: on_start())
    win.bind("<Escape>", lambda _e: win.destroy())

    if standalone:
        win.mainloop()
    else:
        win.wait_window()

    return result


def launch_gui(
    config_path: str | Path | None = None,
    calls_template: list[Call] | None = None,
    dt: float = 0.1,
    initial_speed: float = 1.0,
    output_path: str | Path | None = None,
    mode: str = "LOCAL",
    esp32_endpoint: str | None = None,
    *,
    esp32_timeout_s: float = 5.0,
    fallback_to_local: bool = False,
    config_dict: dict | None = None,
    prompt_on_start: bool = False,
    setup_defaults: dict | None = None,
) -> dict:
    """Launch the interactive Tkinter visualizer and return final simulation metrics on close.

    Supports three launch styles:
        1. `prompt_on_start=True`: Opens the Hebrew setup dialog first so the user picks
           how many floors, elevators, calls, and traffic profile they want.
        2. `config_dict=...`: Starts directly with an in-memory `SimulationConfig` dict
           (e.g., from `--floors 100 --elevators 5`).
        3. `config_path=...`: Starts directly from a `SimulationConfig` JSON file.

    In all modes, the user can click `"⚙ שנה בניין / מעליות"` inside the visualizer at any
    time to change floors/elevators live.

    Returns:
        Final metrics dictionary from `controller.engine.get_metrics()` when the window closes
        (or `{}` if the user canceled the startup dialog).
    """
    out_path = Path(output_path) if output_path is not None else Path("output") / "output.csv"
    defaults = dict(setup_defaults or {})
    defaults.setdefault("speed", initial_speed)

    active_config: dict
    active_calls: list[Call]
    active_speed = initial_speed

    if prompt_on_start:
        setup = prompt_simulation_setup(parent=None, defaults=defaults)
        if setup is None:
            return {}
        active_config = setup["config"]
        defaults.update(setup)
        active_speed = setup["speed"]
        preview_building = Building(active_config)
        active_calls = RequestGenerator(preview_building).generate(
            num_calls=setup["num_calls"],
            duration=setup["duration"],
            profile=setup["profile"],
        )
    else:
        if config_dict is not None:
            active_config = copy.deepcopy(config_dict)
        elif config_path is not None:
            active_config = json.loads(Path(config_path).read_text(encoding="utf-8"))
        else:
            raise ValueError("Either config_dict, config_path, or prompt_on_start=True is required.")

        preview_building = Building(active_config)
        defaults.setdefault("num_floors", len(preview_building.floors))
        defaults.setdefault("min_floor", preview_building.min_floor)
        defaults.setdefault("num_elevators", len(preview_building.elevators))
        defaults.setdefault("seed", preview_building.seed)
        if calls_template is not None:
            active_calls = [Call(c.request_id, c.time_s, c.src, c.dst) for c in calls_template]
            defaults.setdefault("num_calls", len(active_calls))
        else:
            active_calls = RequestGenerator(preview_building).generate(
                num_calls=int(defaults.get("num_calls", 50)),
                duration=float(defaults.get("duration", 300.0)),
                profile=str(defaults.get("profile", "UNIFORM")),
            )

    def build_controller(sim_cfg: dict, calls_src: list[Call], spd: float) -> PlaybackController:
        frozen_cfg = copy.deepcopy(sim_cfg)
        frozen_calls = [Call(c.request_id, c.time_s, c.src, c.dst) for c in calls_src]

        def make_engine() -> SimulationEngine:
            building = Building(copy.deepcopy(frozen_cfg))
            fresh_calls = [Call(c.request_id, c.time_s, c.src, c.dst) for c in frozen_calls]
            allocator = ElevatorAllocator(
                mode=mode,
                esp32_endpoint=esp32_endpoint,
                esp32_timeout_s=esp32_timeout_s,
                fallback_to_local=fallback_to_local,
            )
            return SimulationEngine(building=building, allocator=allocator, calls=fresh_calls, dt=dt)

        return PlaybackController(engine_factory=make_engine, initial_speed=spd)

    def reconfigure_from_dialog(setup: dict) -> PlaybackController:
        bld = Building(setup["config"])
        new_calls = RequestGenerator(bld).generate(
            num_calls=setup["num_calls"],
            duration=setup["duration"],
            profile=setup["profile"],
        )
        return build_controller(setup["config"], new_calls, setup["speed"])

    controller = build_controller(active_config, active_calls, active_speed)
    app = ElevatorVisualizerGUI(
        controller=controller,
        output_path=out_path,
        on_reconfigure=reconfigure_from_dialog,
        initial_setup_defaults=defaults,
    )
    app.run()
    return app.controller.engine.get_metrics()
