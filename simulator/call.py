from __future__ import annotations


class Call:
    """Represents a single passenger elevator request in a Destination Dispatch system."""

    def __init__(self, call_id: int, time: float, src: int, target: int) -> None:
        if time < 0:
            raise ValueError(f"Call time must be non-negative, got {time}.")
        if src == target:
            raise ValueError(
                f"Origin floor (src={src}) and destination floor (target={target}) must differ."
            )

        self.call_id: int = call_id
        self.time: float = float(time)
        self.src: int = src
        self.target: int = target

        self.assigned_elevator: int | None = None
        self.pickup_time: float | None = None
        self.arrival_time: float | None = None

    def direction(self) -> int:
        """Returns 1 for UP (target > src) or -1 for DOWN (target < src)."""
        return 1 if self.target > self.src else -1

    def waiting_time(self) -> float | None:
        """Returns pickup_time - time once picked up, or None if not yet picked up."""
        if self.pickup_time is None:
            return None
        return self.pickup_time - self.time

    def total_time(self) -> float | None:
        """Returns arrival_time - time once completed, or None if not yet arrived."""
        if self.arrival_time is None:
            return None
        return self.arrival_time - self.time

    def to_dict(self) -> dict:
        """Serializes the call for JSON logging or ESP32 transmission."""
        return {
            "call_id": self.call_id,
            "time": self.time,
            "src": self.src,
            "target": self.target,
            "direction": self.direction(),
            "assigned_elevator": self.assigned_elevator,
            "pickup_time": self.pickup_time,
            "arrival_time": self.arrival_time,
        }

    def __repr__(self) -> str:
        return (
            f"Call(call_id={self.call_id}, time={self.time}, "
            f"src={self.src}, target={self.target}, "
            f"assigned_elevator={self.assigned_elevator})"
        )
