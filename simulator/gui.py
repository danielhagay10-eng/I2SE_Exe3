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

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from simulator.allocator import ElevatorAllocator
from simulator.building import Building
from simulator.call import Call, _is_strict_number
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

    def advance_real_time(self, real_dt_s: float) -> list[dict]:
        """Advance the simulation proportionally to real wall-clock time `real_dt_s`.

        Converts `real_dt_s * self.speed_multiplier` into whole `engine.dt` ticks so all
        relative durations (travel, acceleration, doors, boarding, waiting) keep their
        exact ratio regardless of playback speed.

        Args:
            real_dt_s: Non-negative real wall-clock seconds elapsed since the previous frame.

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

        while self._sim_budget_s + eps >= dt and not self.engine.is_finished():
            tick_events = self.engine.step_once(fast_forward_idle=False)
            emitted.extend(tick_events)
            self._sim_budget_s = max(0.0, self._sim_budget_s - dt)

        self._register_events(emitted)
        self._prune_transfers()

        if self.engine.is_finished():
            self.is_playing = False
            self._sim_budget_s = 0.0
            self.last_action_hebrew = (
                "הסימולציה הסתיימה — כל הנוסעים הגיעו ליעדם וכל המעליות פנויות"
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
    FRAME_INTERVAL_MS = 16  # ~60 FPS smooth animation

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
    ) -> None:
        """Construct the Tkinter window bound to `controller`.

        Args:
            controller: `PlaybackController` owning the active `SimulationEngine`.
            output_path: Default destination path when clicking `Export output.csv`
                (or auto-exporting upon completion).
        """
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk

        self._tk = tk
        self._ttk = ttk
        self._filedialog = filedialog
        self._messagebox = messagebox

        self.controller = controller
        self.output_path = output_path or (Path("output") / "output.csv")
        self._last_frame_perf: float | None = None
        self._logged_event_count: int = 0
        self._auto_exported: bool = False

        self.root = tk.Tk()
        self.root.title(
            f"סימולטור מעליות חכם — {self.controller.engine.building.name}"
        )
        self.root.configure(bg=self.BG_SKY)
        self.root.geometry("1280x840")
        self.root.minsize(1020, 680)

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

        title_lbl = tk.Label(
            header,
            text=(
                f"בניין: {building.name}  |  קומות: {building.min_floor}..{building.max_floor} "
                f"({len(building.floors)})  |  מעליות: {len(building.elevators)}  |  Seed: {building.seed}"
            ),
            bg=self.BG_PANEL,
            fg=self.TEXT_PRIMARY,
            font=("Segoe UI", 12, "bold"),
        )
        title_lbl.pack(side=tk.LEFT)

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

        # Left: Building Canvas + Legend
        canvas_frame = tk.Frame(
            body, bg=self.BG_PANEL, highlightbackground=self.BORDER, highlightthickness=1
        )
        canvas_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 12))

        self.canvas = tk.Canvas(
            canvas_frame, bg=self.BG_SKY, highlightthickness=0
        )
        self.canvas.pack(fill=tk.BOTH, expand=True, padx=6, pady=(6, 2))
        self.canvas.bind("<Configure>", lambda _e: self._render_canvas())

        # Color Legend Strip at bottom of building view
        legend = tk.Frame(canvas_frame, bg=self.BG_PANEL, padx=10, pady=5)
        legend.pack(fill=tk.X)
        legend_items = [
            ("ממתין בקומה", self.PERSON_WAIT_COLOR),
            ("נכנס למעלית (PICKUP)", self.PERSON_ENTER_COLOR),
            ("יוצא מהמעלית (DROPOFF)", self.PERSON_EXIT_COLOR),
            ("נוסע בתוך המעלית", self.PERSON_RIDE_COLOR),
            ("עולה", self.STATE_COLORS["UP"]),
            ("יורד", self.STATE_COLORS["DOWN"]),
            ("דלתות פתוחות", self.STATE_COLORS["DOORS_OPEN"]),
        ]
        for text, color in legend_items:
            tk.Label(
                legend, text="●", bg=self.BG_PANEL, fg=color, font=("Segoe UI", 10, "bold")
            ).pack(side=tk.RIGHT, padx=(6, 1))
            tk.Label(
                legend, text=text, bg=self.BG_PANEL, fg=self.TEXT_MUTED, font=("Segoe UI", 8)
            ).pack(side=tk.RIGHT, padx=(0, 8))

        # Right: Controls + Telemetry Sidebar
        sidebar = tk.Frame(body, bg=self.BG_SKY, width=385)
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

        self.elevator_labels: dict[str, tk.Label] = {}
        for elevator in self.controller.engine.building.elevators:
            lbl = tk.Label(
                panel,
                text="",
                bg=self.BG_CARD,
                fg=self.TEXT_PRIMARY,
                font=("Consolas", 9),
                anchor=tk.W,
                justify=tk.LEFT,
                padx=8,
                pady=4,
            )
            lbl.pack(fill=tk.X, pady=2)
            self.elevator_labels[elevator.elevator_id] = lbl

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
            title="Export output.csv",
            initialdir=str(self.output_path.parent),
            initialfile=self.output_path.name,
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not chosen:
            return
        self.controller.engine.export_output(chosen)
        self._messagebox.showinfo("Export Complete", f"Saved contract output.csv to:\n{chosen}")

    def _update_play_button(self) -> None:
        """Synchronize the Play/Pause button and header status badge."""
        if self.controller.engine.is_finished():
            self.play_btn.configure(text="✓ הסתיים", bg="#64748b", fg=self.TEXT_PRIMARY)
            self.status_label.configure(text="הסתיים", bg="#059669")
        elif self.controller.is_playing:
            self.play_btn.configure(text="⏸ Pause", bg="#f59e0b", fg="#1e1b4b")
            self.status_label.configure(
                text=f"רץ ({self.controller.speed_multiplier:g}x)", bg="#0284c7"
            )
        else:
            self.play_btn.configure(text="▶ Play", bg="#10b981", fg="#042f2e")
            self.status_label.configure(text="מושהה", bg="#334155")

    # --- Drawing Helpers ---

    def _draw_person(
        self,
        cx: float,
        foot_y: float,
        height: float,
        color: str,
        label: str | None = None,
    ) -> None:
        """Draw a compact stick-figure passenger standing at `(cx, foot_y)` on the canvas.

        Args:
            cx: Horizontal center coordinate of the person.
            foot_y: Bottom Y coordinate (floor line) where the person's feet rest.
            height: Total pixel height of the stick figure (scales cleanly with floor height).
            color: Fill/stroke color (encodes waiting / riding / entering / exiting).
            label: Optional small badge drawn above the person's head (e.g., `"→12"`).
        """
        canvas = self.canvas
        h = max(10.0, min(height, 26.0))
        head_r = max(2.2, h * 0.16)
        head_cy = foot_y - h + head_r
        neck_y = head_cy + head_r
        hip_y = foot_y - h * 0.34
        arm_y = neck_y + (hip_y - neck_y) * 0.35
        arm_span = h * 0.24
        leg_span = h * 0.20

        # Head
        canvas.create_oval(
            cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r,
            fill=color, outline="",
        )
        # Torso
        canvas.create_line(cx, neck_y, cx, hip_y, fill=color, width=1.6)
        # Arms
        canvas.create_line(cx - arm_span, arm_y, cx + arm_span, arm_y, fill=color, width=1.4)
        # Legs
        canvas.create_line(cx, hip_y, cx - leg_span, foot_y, fill=color, width=1.5)
        canvas.create_line(cx, hip_y, cx + leg_span, foot_y, fill=color, width=1.5)

        if label:
            canvas.create_text(
                cx,
                head_cy - head_r - 5,
                text=label,
                fill=color,
                font=("Consolas", 7, "bold"),
            )

    # --- Frame Loop & Rendering ---

    def _schedule_next_frame(self) -> None:
        """Schedule the next animation frame (~60 FPS)."""
        self.root.after(self.FRAME_INTERVAL_MS, self._tick_frame)

    def _tick_frame(self) -> None:
        """Measure real wall-clock delta, advance controller proportionally, and redraw."""
        now = time.perf_counter()
        if self.controller.is_playing:
            if self._last_frame_perf is not None:
                real_dt = max(0.0, now - self._last_frame_perf)
                self.controller.advance_real_time(real_dt)
            self._last_frame_perf = now
        else:
            self._last_frame_perf = None

        # Auto-export output.csv once when simulation finishes
        if self.controller.engine.is_finished() and not self._auto_exported:
            self.controller.engine.export_output(self.output_path)
            self._auto_exported = True

        self._render_all()
        self._schedule_next_frame()

    def _render_all(self) -> None:
        """Refresh header, Hebrew action banner, building canvas, metrics, and event log."""
        engine = self.controller.engine
        self.clock_label.configure(text=f"t = {engine.current_time:7.2f} s")
        self.live_action_label.configure(text=self.controller.last_action_hebrew)
        self._update_play_button()
        self._render_canvas()
        self._render_telemetry()

    def _render_canvas(self) -> None:
        """Draw the illustrated building, dynamic shafts, elevators, riding & moving people."""
        canvas = self.canvas
        canvas.delete("all")

        width = max(canvas.winfo_width(), 520)
        height = max(canvas.winfo_height(), 460)

        engine = self.controller.engine
        building = engine.building
        min_f = building.min_floor
        max_f = building.max_floor
        num_floors = max(1, max_f - min_f + 1)
        elevators = building.elevators
        lobby_floor = building.metadata.get("lobby_floor", 0 if 0 in building.floors else min_f)

        # Building geometry inside the sky canvas
        roof_h = 46
        ground_h = 20
        bldg_left = 68
        bldg_right = width - 18
        bldg_top = roof_h + 8
        bldg_bottom = height - ground_h
        usable_h = max(120, bldg_bottom - bldg_top)
        floor_h = usable_h / num_floors

        # Inside building: [left facade/windows] [elevator shafts] [hallway with waiting/moving people]
        facade_w = 54
        hallway_w = max(175, int((bldg_right - bldg_left) * 0.34))
        shafts_left = bldg_left + facade_w
        shafts_right = max(shafts_left + 140, bldg_right - hallway_w)
        shafts_area_w = shafts_right - shafts_left
        shaft_slot_w = shafts_area_w / max(1, len(elevators))
        shaft_w = min(96, shaft_slot_w * 0.76)

        def floor_top_y(floor_val: float) -> float:
            return bldg_top + (max_f - floor_val) * floor_h

        # 1. Ground strip & building outer shell + roof
        canvas.create_rectangle(
            0, bldg_bottom, width, height, fill=self.GROUND_COLOR, outline=""
        )
        # Roof parapet + subtle spire & building sign
        canvas.create_rectangle(
            bldg_left - 6, bldg_top - 26, bldg_right + 6, bldg_top,
            fill=self.BUILDING_ROOF, outline="#475569", width=1.5,
        )
        mid_bldg = (bldg_left + bldg_right) / 2
        canvas.create_line(
            mid_bldg, bldg_top - 26, mid_bldg, bldg_top - 42, fill="#94a3b8", width=2
        )
        canvas.create_oval(
            mid_bldg - 3, bldg_top - 45, mid_bldg + 3, bldg_top - 39,
            fill="#ef4444", outline="",
        )
        canvas.create_text(
            mid_bldg,
            bldg_top - 13,
            text=building.name,
            fill=self.TEXT_PRIMARY,
            font=("Segoe UI", 10, "bold"),
        )

        # Building exterior box
        canvas.create_rectangle(
            bldg_left, bldg_top, bldg_right, bldg_bottom,
            fill=self.BUILDING_WALL, outline="#64748b", width=2,
        )

        # 2. Floor slabs, basement/lobby styling, facade windows, and floor numbers
        for fl in range(min_f, max_f + 1):
            y0 = floor_top_y(fl)
            y1 = y0 + floor_h

            # Floor background tint
            if fl == lobby_floor:
                canvas.create_rectangle(
                    bldg_left + 2, y0, bldg_right - 2, y1, fill=self.LOBBY_BG, outline=""
                )
            elif fl < 0:
                canvas.create_rectangle(
                    bldg_left + 2, y0, bldg_right - 2, y1, fill=self.BUILDING_BASEMENT, outline=""
                )

            # Floor slab line
            canvas.create_line(bldg_left, y1, bldg_right, y1, fill=self.FLOOR_LINE)

            # Left facade: decorative building windows (or entrance door on lobby floor)
            win_pad_y = max(2.5, floor_h * 0.2)
            if fl == lobby_floor:
                # Lobby glass entrance arch
                canvas.create_rectangle(
                    bldg_left + 12, y0 + win_pad_y, bldg_left + facade_w - 12, y1 - 1,
                    fill="#fbbf24", outline="#f59e0b", width=1,
                )
            elif fl >= 0:
                # Two office/apartment windows per floor
                for w_i in range(2):
                    wx0 = bldg_left + 8 + w_i * 20
                    wx1 = wx0 + 13
                    canvas.create_rectangle(
                        wx0, y0 + win_pad_y, wx1, y1 - win_pad_y,
                        fill=self.WINDOW_LIT, outline="#475569", width=1,
                    )
            else:
                # Basement parking label
                canvas.create_text(
                    bldg_left + facade_w / 2, (y0 + y1) / 2,
                    text="P", fill="#64748b", font=("Consolas", 8, "bold"),
                )

            # Floor label to the left of the building
            if fl == lobby_floor:
                label_text = f"L ({fl})"
                label_color = "#fbbf24"
            elif fl < 0:
                label_text = f"B{abs(fl)} ({fl})"
                label_color = "#64748b"
            else:
                label_text = f"קומה {fl}"
                label_color = self.TEXT_MUTED

            canvas.create_text(
                bldg_left - 8,
                (y0 + y1) / 2,
                text=label_text,
                anchor="e",
                fill=label_color,
                font=("Segoe UI", 8, "bold" if fl == lobby_floor else "normal"),
            )

        # 3. Elevator shafts, cars, and passengers riding INSIDE each car
        shaft_centers: dict[str, float] = {}
        for idx, el in enumerate(elevators):
            cx = shafts_left + (idx + 0.5) * shaft_slot_w
            shaft_centers[el.elevator_id] = cx
            sx0 = cx - shaft_w / 2
            sx1 = cx + shaft_w / 2

            # Shaft background
            canvas.create_rectangle(
                sx0, bldg_top, sx1, bldg_bottom,
                fill=self.SHAFT_BG, outline=self.BORDER, width=1,
            )

            # Shade floors that this elevator does NOT serve (e.g., express skipped zone)
            for fl in range(min_f, max_f + 1):
                if fl not in el.floors:
                    fy0 = floor_top_y(fl)
                    canvas.create_rectangle(
                        sx0 + 1, fy0 + 1, sx1 - 1, fy0 + floor_h - 1,
                        fill=self.UNSERVED_BG, outline="",
                    )
                    canvas.create_line(
                        sx0 + 6, fy0 + floor_h / 2, sx1 - 6, fy0 + floor_h / 2,
                        fill="#1e293b", dash=(2, 3),
                    )

            # Elevator ID badge on roof above shaft
            canvas.create_text(
                cx, bldg_top - 13, text=el.elevator_id, fill="#38bdf8",
                font=("Consolas", 9, "bold"),
            )

            # Elevator car at exact continuous `current_floor`
            car_y0 = floor_top_y(el.current_floor) + 1.5
            car_y1 = car_y0 + max(15, floor_h - 3)
            car_color = self.STATE_COLORS.get(el.state, "#3b82f6")
            canvas.create_rectangle(
                sx0 + 3, car_y0, sx1 - 3, car_y1,
                fill=car_color, outline="#ffffff", width=1.5,
            )

            # Open doors backdrop when DOORS_OPEN
            if el.state == "DOORS_OPEN":
                door_gap = (sx1 - sx0 - 12) * 0.55
                canvas.create_rectangle(
                    cx - door_gap / 2, car_y0 + 2, cx + door_gap / 2, car_y1 - 2,
                    fill="#0b132b", outline="#67e8f9", width=1,
                )

            # Draw stick-figure passengers riding INSIDE the elevator car!
            riding_count = el.persons
            if riding_count > 0:
                visible_pax = min(riding_count, 5)
                inner_w = (sx1 - sx0) - 18
                spacing = inner_w / max(1, visible_pax)
                for p_i in range(visible_pax):
                    px = (sx0 + 9) + (p_i + 0.5) * spacing
                    self._draw_person(
                        cx=px,
                        foot_y=car_y1 - 2,
                        height=max(10.0, (car_y1 - car_y0) * 0.72),
                        color=self.PERSON_RIDE_COLOR,
                    )

            # Compact occupancy + direction tag on top edge of car
            arrow = {"UP": "▲", "DOWN": "▼", "DOORS_OPEN": "⇔"}.get(el.state, "•")
            canvas.create_text(
                cx,
                car_y0 - 6 if car_y0 > bldg_top + 10 else car_y1 + 7,
                text=f"{arrow} {el.persons}/{el.max_persons}",
                fill="#e2e8f0",
                font=("Consolas", 7, "bold"),
            )

        # 4. Waiting passengers standing on each floor in the right hallway
        waiting_by_floor = engine.get_waiting_calls_by_floor()
        hallway_start_x = shafts_right + 16
        for fl, waiting_calls in waiting_by_floor.items():
            if not (min_f <= fl <= max_f):
                continue
            foot_y = floor_top_y(fl) + floor_h - 2
            max_icons = min(len(waiting_calls), 6)
            step_x = min(26.0, max(16.0, (bldg_right - hallway_start_x - 32) / max(1, max_icons)))
            for i, call in enumerate(waiting_calls[:max_icons]):
                px = hallway_start_x + i * step_x
                badge = f"{call.assigned_elevator or ''}→{call.dst}" if floor_h >= 22 else f"→{call.dst}"
                self._draw_person(
                    cx=px,
                    foot_y=foot_y,
                    height=floor_h * 0.68,
                    color=self.PERSON_WAIT_COLOR,
                    label=badge,
                )
            if len(waiting_calls) > max_icons:
                canvas.create_text(
                    hallway_start_x + max_icons * step_x + 4,
                    foot_y - floor_h * 0.4,
                    text=f"+{len(waiting_calls) - max_icons}",
                    anchor="w",
                    fill=self.PERSON_WAIT_COLOR,
                    font=("Consolas", 8, "bold"),
                )

        # 5. Animated boarding (PICKUP -> IN) and exiting (DROPOFF -> OUT) passengers!
        now_sim = engine.current_time
        for tr in self.controller.active_transfers:
            if tr.elevator_id not in shaft_centers or not (min_f <= tr.floor <= max_f):
                continue
            prog = tr.progress(now_sim)
            door_x = shaft_centers[tr.elevator_id]
            hall_x = shafts_right + 28
            foot_y = floor_top_y(tr.floor) + floor_h - 2

            if tr.direction == "IN":
                # Walking from hallway INTO the open elevator doors
                cur_x = hall_x + (door_x - hall_x) * prog
                color = self.PERSON_ENTER_COLOR
                tag = f"←נכנס"
            else:
                # Walking OUT of the elevator doors into the hallway
                cur_x = door_x + (hall_x + 36 - door_x) * prog
                color = self.PERSON_EXIT_COLOR
                tag = f"יצא→"

            self._draw_person(
                cx=cur_x,
                foot_y=foot_y,
                height=floor_h * 0.72,
                color=color,
                label=tag if floor_h >= 20 else None,
            )

    def _render_telemetry(self) -> None:
        """Update metrics, per-elevator cards, and append any newly emitted events to the log."""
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
                lbl.configure(
                    text=(
                        f"{el.elevator_id} | {el.state:<10} | floor {el.current_floor:5.2f} "
                        f"| pax {el.persons}/{el.max_persons}\n"
                        f"   queue: {el.stop_queue}"
                    )
                )

        # Append only new events since the last render
        all_records = engine.output_records
        if len(all_records) > self._logged_event_count:
            self.event_text.configure(state=tk.NORMAL)
            for rec in all_records[self._logged_event_count :]:
                ev = rec["event"]
                line = (
                    f"{rec['time_s']:7.2f}s | {ev:<7} | {rec['request_id']:<6} "
                    f"| {rec['elevator_id']} | F{rec['floor']} ({rec['src']}→{rec['dst']})\n"
                )
                self.event_text.insert(tk.END, line, ev)
            self.event_text.see(tk.END)
            self.event_text.configure(state=tk.DISABLED)
            self._logged_event_count = len(all_records)

    def run(self) -> None:
        """Enter the Tkinter event loop until the window is closed."""
        self.root.mainloop()


def launch_gui(
    config_path: str | Path,
    calls_template: list[Call],
    dt: float = 0.1,
    initial_speed: float = 1.0,
    output_path: str | Path | None = None,
    mode: str = "LOCAL",
    esp32_endpoint: str | None = None,
) -> dict:
    """Launch the interactive Tkinter visualizer and return final simulation metrics on close.

    Builds a fresh `Building`, `Call` list copy, `ElevatorAllocator`, and `SimulationEngine`
    on each start/reset so the user can replay deterministically as many times as desired.

    Args:
        config_path: Path to the `SimulationConfig` JSON file.
        calls_template: Template list of `Call` objects to simulate.
        dt: Fixed virtual simulation time step in seconds.
        initial_speed: Starting playback speed multiplier (preserves exact time ratio).
        output_path: Destination path for `output.csv` export.
        mode: Allocator mode (`"LOCAL"` or `"ESP32"`).
        esp32_endpoint: Optional ESP32 endpoint.

    Returns:
        Final metrics dictionary from `controller.engine.get_metrics()` when the window closes.
    """
    cfg_path = Path(config_path)
    out_path = Path(output_path) if output_path is not None else Path("output") / "output.csv"

    def make_engine() -> SimulationEngine:
        building = Building.from_json(cfg_path)
        fresh_calls = [
            Call(c.request_id, c.time_s, c.src, c.dst) for c in calls_template
        ]
        allocator = ElevatorAllocator(mode=mode, esp32_endpoint=esp32_endpoint)
        return SimulationEngine(building=building, allocator=allocator, calls=fresh_calls, dt=dt)

    controller = PlaybackController(engine_factory=make_engine, initial_speed=initial_speed)
    app = ElevatorVisualizerGUI(controller=controller, output_path=out_path)
    app.run()
    return controller.engine.get_metrics()
