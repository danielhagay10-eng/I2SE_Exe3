from __future__ import annotations

import json
from pathlib import Path

from simulator.call import _is_strict_int
from simulator.elevator import Elevator, parse_floors


class Building:
    """Encapsulates a validated `SimulationConfig` (seed + building + elevators).

    Enforces strict schema compliance (`additionalProperties: false`) and all cross-entity
    contract rules from Section 13 of the shared class contract:
        - Rule 1: Elevator IDs are unique non-empty strings.
        - Rule 2: Every elevator's floors are a subset of the building's floors.
        - Rule 7: `metadata.lobby_floor` (if provided) belongs to the building's floors.
    """

    # Exact keys allowed by `data/elevator-contract.schema.json`
    _ROOT_KEYS = frozenset({"seed", "building"})
    _BUILDING_REQUIRED_KEYS = frozenset({"name", "floors", "elevators"})
    _BUILDING_ALLOWED_KEYS = _BUILDING_REQUIRED_KEYS | frozenset({"address", "metadata"})
    _METADATA_ALLOWED_KEYS = frozenset(
        {"building_type", "lobby_floor", "occupants", "timezone", "notes"}
    )
    _VALID_BUILDING_TYPES = frozenset(
        {"office", "residential", "hotel", "hospital", "mixed"}
    )

    def __init__(self, config: dict) -> None:
        """Initialize and validate a Building from a contract `SimulationConfig` dict.

        Args:
            config: Dictionary matching `$defs.SimulationConfig` (`{"seed", "building"}`).

        Raises:
            ValueError: If any required key is missing, any unexpected key is present,
                or any schema / Section 13 semantic constraint is violated.
        """
        if not isinstance(config, dict):
            raise ValueError(
                f"SimulationConfig must be a dict, got {type(config).__name__}."
            )

        # 1. Validate root SimulationConfig keys (`seed`, `building`)
        root_keys = set(config.keys())
        root_missing = self._ROOT_KEYS - root_keys
        root_extra = root_keys - self._ROOT_KEYS
        if root_missing:
            raise ValueError(
                f"SimulationConfig missing required keys: {sorted(root_missing)}."
            )
        if root_extra:
            raise ValueError(
                f"SimulationConfig contains forbidden extra keys: {sorted(root_extra)}."
            )

        seed = config["seed"]
        if not _is_strict_int(seed):
            raise ValueError(f"seed must be an integer, got {seed!r}.")

        building_cfg = config["building"]
        if not isinstance(building_cfg, dict):
            raise ValueError(
                f"building must be a dict, got {type(building_cfg).__name__}."
            )

        # 2. Validate Building keys (`additionalProperties: false`)
        b_keys = set(building_cfg.keys())
        b_missing = self._BUILDING_REQUIRED_KEYS - b_keys
        b_extra = b_keys - self._BUILDING_ALLOWED_KEYS
        if b_missing:
            raise ValueError(
                f"Building config missing required keys: {sorted(b_missing)}."
            )
        if b_extra:
            raise ValueError(
                f"Building config contains forbidden extra keys: {sorted(b_extra)}."
            )

        name = building_cfg["name"]
        if not isinstance(name, str) or len(name) < 1:
            raise ValueError(
                f"Building name must be a non-empty string, got {name!r}."
            )

        address: str | None = None
        if "address" in building_cfg:
            raw_address = building_cfg["address"]
            if not isinstance(raw_address, str):
                raise ValueError(
                    f"Building address must be a string, got {raw_address!r}."
                )
            address = raw_address

        # 3. Parse building floors (supports both {"min", "max"} and explicit list)
        floors = parse_floors(building_cfg["floors"])

        # 4. Validate optional BuildingMetadata (including Rule 7: lobby_floor in floors)
        metadata: dict = {}
        if "metadata" in building_cfg:
            metadata = self._parse_metadata(building_cfg["metadata"], floors)

        # 5. Parse and validate all elevators (Rules 1 & 2)
        raw_elevators = building_cfg["elevators"]
        if not isinstance(raw_elevators, list) or len(raw_elevators) < 1:
            raise ValueError("Building must define a non-empty list of elevators.")

        elevators: list[Elevator] = []
        elevators_by_id: dict[str, Elevator] = {}
        for el_cfg in raw_elevators:
            elevator = Elevator(el_cfg)

            # Contract Rule 1: Elevator IDs must be unique
            if elevator.elevator_id in elevators_by_id:
                raise ValueError(
                    f"Duplicate elevator id {elevator.elevator_id!r} in building {name!r}."
                )

            # Contract Rule 2: Elevator floors must be a subset of building floors
            invalid_floors = elevator.floors - floors
            if invalid_floors:
                raise ValueError(
                    f"Elevator {elevator.elevator_id!r} serves floors not in building "
                    f"{name!r}: {sorted(invalid_floors)}."
                )

            elevators.append(elevator)
            elevators_by_id[elevator.elevator_id] = elevator

        # Store validated attributes
        self.seed: int = seed
        self.name: str = name
        self.address: str | None = address
        self.floors: frozenset[int] = floors
        self.metadata: dict = metadata
        self.elevators: list[Elevator] = elevators
        self._elevators_by_id: dict[str, Elevator] = elevators_by_id

    @classmethod
    def _parse_metadata(cls, raw_metadata: object, building_floors: frozenset[int]) -> dict:
        """Validate an optional `BuildingMetadata` dictionary against schema & Rule 7.

        Args:
            raw_metadata: Raw JSON dict from `building.metadata`.
            building_floors: Validated set of floors belonging to this building.

        Returns:
            Shallow copy of the validated metadata dictionary.

        Raises:
            ValueError: If `raw_metadata` is not a dict, has extra keys, invalid field
                types/values, or `lobby_floor` is not in `building_floors`.
        """
        if not isinstance(raw_metadata, dict):
            raise ValueError(
                f"metadata must be a dict, got {type(raw_metadata).__name__}."
            )

        extra = set(raw_metadata.keys()) - cls._METADATA_ALLOWED_KEYS
        if extra:
            raise ValueError(
                f"BuildingMetadata contains forbidden extra keys: {sorted(extra)}."
            )

        if "building_type" in raw_metadata:
            b_type = raw_metadata["building_type"]
            if b_type not in cls._VALID_BUILDING_TYPES:
                raise ValueError(
                    f"Invalid building_type {b_type!r}; expected one of "
                    f"{sorted(cls._VALID_BUILDING_TYPES)}."
                )

        if "lobby_floor" in raw_metadata:
            lobby = raw_metadata["lobby_floor"]
            if not _is_strict_int(lobby):
                raise ValueError(f"lobby_floor must be an integer, got {lobby!r}.")
            # Contract Rule 7: lobby_floor must be one of the building's floors
            if lobby not in building_floors:
                raise ValueError(
                    f"lobby_floor ({lobby}) is not one of the building's floors."
                )

        if "occupants" in raw_metadata:
            occupants = raw_metadata["occupants"]
            if not _is_strict_int(occupants) or occupants < 0:
                raise ValueError(
                    f"occupants must be a non-negative integer, got {occupants!r}."
                )

        for text_key in ("timezone", "notes"):
            if text_key in raw_metadata and not isinstance(raw_metadata[text_key], str):
                raise ValueError(
                    f"metadata.{text_key} must be a string, got {raw_metadata[text_key]!r}."
                )

        return dict(raw_metadata)

    @classmethod
    def from_json(cls, json_path: str | Path) -> Building:
        """Load and validate a Building from a `SimulationConfig` JSON file.

        Args:
            json_path: Path to a UTF-8 JSON file (e.g., `data/building_config.json`).

        Returns:
            Validated `Building` instance with all elevators initialized at t = 0.

        Raises:
            FileNotFoundError: If `json_path` does not exist.
            json.JSONDecodeError: If the file is not valid JSON.
            ValueError: If the JSON content violates the shared contract.
        """
        path = Path(json_path)
        with path.open("r", encoding="utf-8") as handle:
            config = json.load(handle)
        return cls(config)

    @property
    def min_floor(self) -> int:
        """Return the lowest floor index in the building."""
        return min(self.floors)

    @property
    def max_floor(self) -> int:
        """Return the highest floor index in the building."""
        return max(self.floors)

    def get_elevator(self, elevator_id: str) -> Elevator:
        """Retrieve an elevator instance by its unique string ID in O(1) time.

        Args:
            elevator_id: String ID of the elevator (e.g., `"E1"`).

        Returns:
            The matching `Elevator` instance.

        Raises:
            KeyError: If no elevator with `elevator_id` exists in this building.
        """
        if elevator_id not in self._elevators_by_id:
            raise KeyError(
                f"Elevator {elevator_id!r} does not exist in building {self.name!r}."
            )
        return self._elevators_by_id[elevator_id]

    def get_capable_elevators(self, src: int, dst: int) -> list[Elevator]:
        """Return all elevators capable of serving a trip from `src` to `dst`.

        Used by `ElevatorAllocator` (Rule 8) and `RequestGenerator` (Rule 6) to ensure
        requests and assignments only target elevators that stop at both `src` and `dst`.

        Args:
            src: Origin floor integer.
            dst: Destination floor integer.

        Returns:
            List of `Elevator` instances whose `floors` contain both `src` and `dst`.
        """
        return [
            elevator
            for elevator in self.elevators
            if elevator.can_serve(src) and elevator.can_serve(dst)
        ]

    def get_all_snapshots(
        self, time_s: float, include_sensors: bool = True
    ) -> list[dict]:
        """Collect strict contract `ElevatorState` snapshots from all elevators.

        Args:
            time_s: Current simulation timestamp in seconds (>= 0).
            include_sensors: Whether to include optional `persons` field in each snapshot.

        Returns:
            List of JSON-serializable `ElevatorState` dicts, one per elevator.
        """
        return [
            elevator.get_state_snapshot(time_s=time_s, include_sensors=include_sensors)
            for elevator in self.elevators
        ]

    def __repr__(self) -> str:
        """Return a concise developer-friendly summary of the building."""
        return (
            f"Building(name={self.name!r}, floors={self.min_floor}..{self.max_floor} "
            f"({len(self.floors)} total), elevators={len(self.elevators)}, seed={self.seed})"
        )
