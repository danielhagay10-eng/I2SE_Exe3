from __future__ import annotations

import csv
import random
from pathlib import Path

from simulator.building import Building
from simulator.call import Call, _is_strict_int, _is_strict_number


class RequestGenerator:
    """Generates and persists contract-compliant passenger requests (`requests.csv`).

    Ensures every generated or loaded request satisfies the shared class contract:
        - `request_id` is a unique non-empty string (e.g., `"R1"`, `"R2"`, ...).
        - `src != dst`, and at least one elevator in `building` serves both `src` and `dst`
          (Contract Section 13 Rule 6).
        - `requests.csv` uses UTF-8 encoding, `,` separator, `.` decimal point, exact header
          `request_id,time_s,src,dst`, and rows sorted by `(time_s, request_id)`
          (Contract Section 11).
    """

    CSV_HEADER = ("request_id", "time_s", "src", "dst")
    _VALID_PROFILES = frozenset({"UNIFORM", "UP_PEAK", "DOWN_PEAK"})
    # Probability of drawing a lobby-directed trip during UP_PEAK / DOWN_PEAK profiles
    _PEAK_LOBBY_PROBABILITY = 0.8

    def __init__(self, building: Building, seed: int | None = None) -> None:
        """Initialize the request generator for a validated `Building`.

        Args:
            building: Validated `Building` instance defining floors, elevators, and metadata.
            seed: Optional random seed override. Defaults to `building.seed` for full
                cross-component reproducibility.

        Raises:
            ValueError: If `building` is not a `Building` or `seed` is not an integer.
        """
        if not isinstance(building, Building):
            raise ValueError(
                f"Expected a Building instance, got {type(building).__name__}."
            )

        resolved_seed = building.seed if seed is None else seed
        if not _is_strict_int(resolved_seed):
            raise ValueError(f"seed must be an integer, got {resolved_seed!r}.")

        self.building: Building = building
        self.seed: int = resolved_seed

        # Precompute all valid (src, dst) pairs where src != dst and >= 1 elevator serves both.
        # Sorted into a list so random.choice() is 100% deterministic across Python processes.
        self._serviceable_pairs: list[tuple[int, int]] = self._compute_serviceable_pairs()

    def _compute_serviceable_pairs(self) -> list[tuple[int, int]]:
        """Collect all ordered `(src, dst)` floor pairs served by at least one elevator.

        Returns:
            Sorted list of unique `(src, dst)` tuples satisfying Contract Rule 6.
        """
        pairs: set[tuple[int, int]] = set()
        for elevator in self.building.elevators:
            sorted_floors = sorted(elevator.floors)
            for src in sorted_floors:
                for dst in sorted_floors:
                    if src != dst:
                        pairs.add((src, dst))
        return sorted(pairs)

    def _resolve_lobby_floor(self) -> int:
        """Determine the building's primary lobby floor for peak traffic profiles.

        Uses `building.metadata["lobby_floor"]` when available, otherwise floor `0` if it
        exists in the building, otherwise the building's lowest floor (`min_floor`).
        """
        if "lobby_floor" in self.building.metadata:
            return self.building.metadata["lobby_floor"]
        if 0 in self.building.floors:
            return 0
        return self.building.min_floor

    def _pick_pair_for_profile(
        self,
        rng: random.Random,
        profile: str,
        up_peak_pairs: list[tuple[int, int]],
        down_peak_pairs: list[tuple[int, int]],
    ) -> tuple[int, int]:
        """Select a single serviceable `(src, dst)` pair according to `profile`.

        Args:
            rng: Deterministic `random.Random` instance.
            profile: One of `"UNIFORM"`, `"UP_PEAK"`, `"DOWN_PEAK"`.
            up_peak_pairs: Pre-filtered pairs leaving the lobby upward.
            down_peak_pairs: Pre-filtered pairs heading down to the lobby.

        Returns:
            A valid `(src, dst)` tuple served by at least one elevator in `self.building`.
        """
        if profile == "UP_PEAK" and up_peak_pairs:
            if rng.random() < self._PEAK_LOBBY_PROBABILITY:
                return rng.choice(up_peak_pairs)
        elif profile == "DOWN_PEAK" and down_peak_pairs:
            if rng.random() < self._PEAK_LOBBY_PROBABILITY:
                return rng.choice(down_peak_pairs)

        return rng.choice(self._serviceable_pairs)

    def generate(
        self,
        num_calls: int,
        duration: float,
        profile: str = "UNIFORM",
    ) -> list[Call]:
        """Generate a deterministic, chronologically sorted list of `Call` requests.

        Requests are assigned sequential string IDs (`"R1"`, `"R2"`, ...) in chronological
        order and returned sorted by `(call.time_s, call.request_id)` per Contract Section 11.

        Args:
            num_calls: Number of passenger requests to generate (`>= 0`).
            duration: Time horizon in seconds over which calls arrive (`>= 0`).
            profile: Traffic pattern — `"UNIFORM"`, `"UP_PEAK"`, or `"DOWN_PEAK"`.

        Returns:
            List of validated `Call` objects sorted by `(time_s, request_id)`.

        Raises:
            ValueError: If parameters are invalid or the building has no serviceable floor pairs.
        """
        if not _is_strict_int(num_calls) or num_calls < 0:
            raise ValueError(
                f"num_calls must be a non-negative integer, got {num_calls!r}."
            )
        if not _is_strict_number(duration) or duration < 0:
            raise ValueError(
                f"duration must be a non-negative number, got {duration!r}."
            )
        if profile not in self._VALID_PROFILES:
            raise ValueError(
                f"Invalid traffic profile {profile!r}; expected one of "
                f"{sorted(self._VALID_PROFILES)}."
            )

        if num_calls == 0:
            return []

        if not self._serviceable_pairs:
            raise ValueError(
                f"Building {self.building.name!r} has no serviceable (src, dst) floor pairs."
            )

        rng = random.Random(self.seed)
        lobby = self._resolve_lobby_floor()

        # Pre-filter lobby-centric pools for UP_PEAK / DOWN_PEAK profiles
        up_peak_pairs = [p for p in self._serviceable_pairs if p[0] == lobby and p[1] > lobby]
        if not up_peak_pairs:
            up_peak_pairs = [p for p in self._serviceable_pairs if p[0] == lobby]

        down_peak_pairs = [p for p in self._serviceable_pairs if p[1] == lobby and p[0] > lobby]
        if not down_peak_pairs:
            down_peak_pairs = [p for p in self._serviceable_pairs if p[1] == lobby]

        raw_requests: list[tuple[float, int, int]] = []
        duration_f = float(duration)
        for _ in range(num_calls):
            t = 0.0 if duration_f == 0.0 else round(rng.uniform(0.0, duration_f), 2)
            src, dst = self._pick_pair_for_profile(
                rng, profile, up_peak_pairs, down_peak_pairs
            )
            raw_requests.append((t, src, dst))

        # Sort chronologically before assigning sequential request IDs R1..RN
        raw_requests.sort(key=lambda item: item[0])

        calls = [
            Call(request_id=f"R{idx}", time_s=t, src=src, dst=dst)
            for idx, (t, src, dst) in enumerate(raw_requests, start=1)
        ]

        # Enforce exact Contract Section 11 sort order: (time_s ascending, request_id ascending)
        calls.sort(key=lambda c: (c.time_s, c.request_id))
        return calls

    @staticmethod
    def _format_time_s(time_s: float) -> str:
        """Format `time_s` with 2 decimal places when exact, or losslessly otherwise."""
        if abs(time_s - round(time_s, 2)) < 1e-9:
            return f"{time_s:.2f}"
        return repr(time_s)

    def save_calls_csv(self, calls: list[Call], output_path: str | Path) -> None:
        """Export `calls` to UTF-8 `requests.csv` strictly matching Contract Section 11.

        Writes exact header `request_id,time_s,src,dst` and rows sorted by
        `(time_s, request_id)` using `,` delimiter and `.` decimal separator.

        Args:
            calls: List of `Call` objects to write.
            output_path: Destination CSV file path (parent directories are created if needed).

        Raises:
            ValueError: If `calls` contains non-`Call` items or duplicate `request_id`s.
        """
        seen_ids: set[str] = set()
        for call in calls:
            if not isinstance(call, Call):
                raise ValueError(
                    f"Every item in calls must be a Call, got {type(call).__name__}."
                )
            if call.request_id in seen_ids:
                raise ValueError(f"Duplicate request_id {call.request_id!r} in calls.")
            seen_ids.add(call.request_id)

        sorted_calls = sorted(calls, key=lambda c: (c.time_s, c.request_id))
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, delimiter=",")
            writer.writerow(self.CSV_HEADER)
            for call in sorted_calls:
                writer.writerow(
                    [
                        call.request_id,
                        self._format_time_s(call.time_s),
                        call.src,
                        call.dst,
                    ]
                )

    def load_calls_csv(
        self,
        input_path: str | Path,
        validate_building: bool = True,
    ) -> list[Call]:
        """Load and validate a `requests.csv` file into a sorted list of `Call` objects.

        Enforces exact CSV header (`request_id,time_s,src,dst`), unique `request_id`s,
        valid numeric/integer values, `src != dst`, and (when `validate_building=True`)
        Contract Rule 6 (at least one elevator serves both `src` and `dst`).

        Args:
            input_path: Path to an existing UTF-8 `requests.csv` file.
            validate_building: If True, verifies every request is serviceable by `self.building`.

        Returns:
            List of validated `Call` objects sorted by `(time_s, request_id)`.

        Raises:
            FileNotFoundError: If `input_path` does not exist.
            ValueError: If the header, row format, IDs, or building serviceability are invalid.
        """
        path = Path(input_path)
        calls: list[Call] = []
        seen_ids: set[str] = set()

        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle, delimiter=",")
            header = next(reader, None)
            if header is None or tuple(header) != self.CSV_HEADER:
                raise ValueError(
                    f"Invalid requests.csv header {header!r}; expected {list(self.CSV_HEADER)!r}."
                )

            for line_num, row in enumerate(reader, start=2):
                if not row:
                    continue
                if len(row) != len(self.CSV_HEADER):
                    raise ValueError(
                        f"Line {line_num} in {path}: expected 4 columns, got {len(row)}."
                    )

                raw_id, raw_time, raw_src, raw_dst = row
                try:
                    time_s = float(raw_time)
                    src = int(raw_src)
                    dst = int(raw_dst)
                except ValueError as exc:
                    raise ValueError(
                        f"Line {line_num} in {path}: invalid numeric field in row {row!r}."
                    ) from exc

                if raw_id in seen_ids:
                    raise ValueError(
                        f"Line {line_num} in {path}: duplicate request_id {raw_id!r}."
                    )
                seen_ids.add(raw_id)

                call = Call(request_id=raw_id, time_s=time_s, src=src, dst=dst)

                if validate_building and not self.building.get_capable_elevators(
                    call.src, call.dst
                ):
                    raise ValueError(
                        f"Line {line_num} in {path}: no elevator in building "
                        f"{self.building.name!r} can serve {call.request_id!r} "
                        f"(src={call.src}, dst={call.dst})."
                    )

                calls.append(call)

        calls.sort(key=lambda c: (c.time_s, c.request_id))
        return calls

    def __repr__(self) -> str:
        """Return a concise developer-friendly summary of the request generator."""
        return (
            f"RequestGenerator(building={self.building.name!r}, "
            f"seed={self.seed}, serviceable_pairs={len(self._serviceable_pairs)})"
        )
