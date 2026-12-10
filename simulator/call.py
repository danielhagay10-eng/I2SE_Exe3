from __future__ import annotations

import math


def _is_strict_int(value: object) -> bool:
    """Return True only for real integers (excluding bool, which subclasses int in Python)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strict_number(value: object) -> bool:
    """Return True only for finite int/float numbers (excluding bool, NaN, and infinity)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


class Call:
    """Represents a single passenger elevator request (Contract: Request) and its lifecycle.

    Lifecycle stages (matching output.csv events):
        1. ASSIGN  -> request created at `time_s`, assigned to `assigned_elevator`.
        2. PICKUP  -> elevator doors open at `src` (`pickup_time`).
        3. DROPOFF -> elevator doors open at `dst` (`arrival_time`).
    """

    # Exact keys allowed by the shared JSON schema for Request (additionalProperties: false).
    _REQUEST_KEYS = frozenset({"request_id", "time_s", "src", "dst"})

    def __init__(self, request_id: str, time_s: float, src: int, dst: int) -> None:
        """Initialize and validate a passenger request according to the shared contract.

        Args:
            request_id: Unique non-empty request identifier (e.g., "R1").
            time_s: Request timestamp in seconds from simulation start (must be >= 0).
            src: Origin floor where the passenger is waiting (integer).
            dst: Destination floor selected by the passenger (integer, must differ from src).

        Raises:
            ValueError: If any field violates schema types/ranges or if src == dst.
        """
        if not isinstance(request_id, str) or len(request_id) < 1:
            raise ValueError(
                f"request_id must be a non-empty string, got {request_id!r}."
            )
        if not _is_strict_number(time_s) or time_s < 0:
            raise ValueError(f"time_s must be a non-negative number, got {time_s!r}.")
        if not _is_strict_int(src):
            raise ValueError(f"src must be an integer, got {src!r}.")
        if not _is_strict_int(dst):
            raise ValueError(f"dst must be an integer, got {dst!r}.")
        if src == dst:
            raise ValueError(
                f"Origin floor (src={src}) and destination floor (dst={dst}) must differ."
            )

        # Static request fields defined at creation time
        self.request_id: str = request_id
        self.time_s: float = float(time_s)
        self.src: int = src
        self.dst: int = dst

        # Dynamic tracking fields populated during simulation
        self.assigned_elevator: str | None = None
        self.pickup_time: float | None = None
        self.arrival_time: float | None = None

    @classmethod
    def from_request_dict(cls, data: dict) -> Call:
        """Create a Call from a JSON-decoded contract Request dictionary.

        Enforces strict schema compliance: all required keys must exist and no extra keys
        are allowed (additionalProperties: false).

        Args:
            data: Dictionary containing exactly {"request_id", "time_s", "src", "dst"}.

        Returns:
            A validated Call instance.

        Raises:
            ValueError: If `data` is not a dict, is missing required keys, or has extra keys.
        """
        if not isinstance(data, dict):
            raise ValueError(f"Request payload must be a dict, got {type(data).__name__}.")

        keys = set(data.keys())
        missing = cls._REQUEST_KEYS - keys
        extra = keys - cls._REQUEST_KEYS
        if missing:
            raise ValueError(f"Request payload missing required keys: {sorted(missing)}.")
        if extra:
            raise ValueError(
                f"Request payload contains forbidden extra keys: {sorted(extra)}."
            )

        return cls(
            request_id=data["request_id"],
            time_s=data["time_s"],
            src=data["src"],
            dst=data["dst"],
        )

    def direction(self) -> int:
        """Return the travel direction of the request: 1 for UP (dst > src), -1 for DOWN (dst < src)."""
        return 1 if self.dst > self.src else -1

    def waiting_time(self) -> float | None:
        """Return waiting time in seconds (PICKUP - ASSIGN), or None if not yet picked up."""
        if self.pickup_time is None:
            return None
        return self.pickup_time - self.time_s

    def ride_time(self) -> float | None:
        """Return ride time in seconds (DROPOFF - PICKUP), or None until both timestamps exist."""
        if self.pickup_time is None or self.arrival_time is None:
            return None
        return self.arrival_time - self.pickup_time

    def total_time(self) -> float | None:
        """Return total system time in seconds (DROPOFF - ASSIGN), or None if not yet arrived.

        This is the primary objective metric minimized by the allocation algorithm.
        """
        if self.arrival_time is None:
            return None
        return self.arrival_time - self.time_s

    def to_request_dict(self) -> dict:
        """Serialize this call strictly as a contract Request JSON object (no extra keys)."""
        return {
            "request_id": self.request_id,
            "time_s": self.time_s,
            "src": self.src,
            "dst": self.dst,
        }

    def to_response_dict(self) -> dict:
        """Serialize the elevator allocation strictly as a contract Response JSON object.

        Raises:
            ValueError: If no elevator has been assigned yet (assigned_elevator is None).
        """
        if self.assigned_elevator is None:
            raise ValueError(
                f"Call {self.request_id!r} has not been assigned to an elevator yet."
            )
        return {
            "request_id": self.request_id,
            "elevator_id": self.assigned_elevator,
        }

    def to_dict(self) -> dict:
        """Return a full dictionary of all request and lifecycle fields for internal debugging/logging."""
        return {
            "request_id": self.request_id,
            "time_s": self.time_s,
            "src": self.src,
            "dst": self.dst,
            "direction": self.direction(),
            "assigned_elevator": self.assigned_elevator,
            "pickup_time": self.pickup_time,
            "arrival_time": self.arrival_time,
        }

    def __repr__(self) -> str:
        """Return a concise developer-friendly string representation for debugging."""
        return (
            f"Call(request_id={self.request_id!r}, time_s={self.time_s}, "
            f"src={self.src}, dst={self.dst}, "
            f"assigned_elevator={self.assigned_elevator!r})"
        )
