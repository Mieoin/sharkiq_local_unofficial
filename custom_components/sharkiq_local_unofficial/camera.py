"""Camera platform for Shark IQ (Local): the live map."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from sharklocal.models import VacuumMap, VacuumMode

from .const import CONF_NAME, DOMAIN
from .coordinator import JobTarget, SharkCoordinator
from .entity import SharkBaseEntity
from .floor_plan import FloorPlan
from .map_render import Canvas, render_map

MAP_FRAME_INTERVAL = 2.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the map camera (MQTT only: maps are never served over REST)."""
    coordinator: SharkCoordinator = hass.data[DOMAIN][entry.entry_id]
    if coordinator.use_mqtt and coordinator.capabilities.has_map:
        cameras: list[Camera] = [SharkMapCamera(coordinator, entry.data[CONF_NAME])]
        if coordinator.floor_plan is not None:
            cameras.append(SharkFloorPlanCamera(coordinator, entry.data[CONF_NAME], coordinator.floor_plan))
        async_add_entities(cameras)


class SharkMapCamera(SharkBaseEntity, Camera):
    """The map as the robot last published it, with the path cleaned so far.

    The camera's stable ``idle`` state avoids recording every map frame. A live
    camera viewer receives an MJPEG still-image stream at the robot's normal map
    cadence; a still-image request receives the most recent rendered map.
    """

    _attr_frame_interval = MAP_FRAME_INTERVAL
    _attr_translation_key = "map"

    def __init__(self, coordinator: SharkCoordinator, entry_title: str) -> None:
        """Initialize."""
        SharkBaseEntity.__init__(self, coordinator, entry_title)
        Camera.__init__(self)
        self.content_type = "image/png"
        self._attr_unique_id = f"{coordinator.unique_id}_map"
        self._drawn: _Picture | None = None
        self._png: bytes | None = None
        self._track_map()

    def _current(self) -> _Picture | None:
        data = self.coordinator.data
        if data is None or data.map is None:
            return None
        status = data.status
        target = self.coordinator.job_target
        return _Picture(
            data.map,
            data.persisted_map,
            target,
            # The app hides the robot on its dock, and shows a whole-home job
            # (one with no rooms or zone) in purple.
            docked=status.is_docked,
            whole_home=status.mode == VacuumMode.CLEANING and target is None,
        )

    @callback
    def _track_map(self) -> None:
        # Status frames arrive every few seconds; only a new map object (or a
        # new job target) is a new picture, and rendering waits until something
        # asks for it.
        current = self._current()
        if current is not None and (
            self._drawn is None or not current.same_as(self._drawn)
        ):
            self._drawn = current
            self._png = None

    @callback
    def _handle_coordinator_update(self) -> None:
        self._track_map()
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Calibration for vacuum map cards: map metres to picture pixels."""
        if self._drawn is None:
            return None
        canvas = Canvas.fit(self._drawn.vacuum_map, self._drawn.rooms_from)
        return {"calibration_points": canvas.calibration_points()}

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return the rendered map, drawing it on first request."""
        if self._drawn is None:
            return None
        if self._png is None:
            drawn = self._drawn
            png = await self.hass.async_add_executor_job(drawn.render)
            if drawn is self._drawn:
                self._png = png
            return png
        return self._png


@dataclass(frozen=True)
class _Picture:
    """Everything the picture depends on."""

    vacuum_map: VacuumMap
    rooms_from: VacuumMap | None
    target: JobTarget | None
    docked: bool
    whole_home: bool

    def same_as(self, other: _Picture) -> bool:
        # Maps compare by identity: a new frame is a new object, and comparing
        # the rasters themselves every few seconds would be wasted work.
        return (
            self.vacuum_map is other.vacuum_map
            and self.rooms_from is other.rooms_from
            and (self.target, self.docked, self.whole_home)
            == (other.target, other.docked, other.whole_home)
        )

    def render(self) -> bytes:
        return render_map(
            self.vacuum_map,
            self.rooms_from,
            self.target,
            docked=self.docked,
            whole_home=self.whole_home,
        )


class SharkFloorPlanCamera(SharkBaseEntity, Camera):
    """The owner's floor plan with the cleaned area, the path, the robot and its dock drawn on it.

    Like the map camera: a stable ``idle`` state, the picture redrawn only when a new map frame (or job
    target, or dock state) arrives, and only when something asks for it.
    """

    _attr_frame_interval = MAP_FRAME_INTERVAL
    _attr_translation_key = "floor_plan"

    def __init__(self, coordinator: SharkCoordinator, entry_title: str, floor_plan: FloorPlan) -> None:
        """Initialize."""
        SharkBaseEntity.__init__(self, coordinator, entry_title)
        Camera.__init__(self)
        self.content_type = "image/png"
        self._attr_unique_id = f"{coordinator.unique_id}_floor_plan"
        self._plan = floor_plan
        self._key: tuple[Any, ...] | None = None
        self._png: bytes | None = None

    def _current(self) -> tuple[Any, ...]:
        data = self.coordinator.data
        vacuum_map = data.map if data is not None else None
        persisted = data.persisted_map if data is not None else None
        docked = data is not None and data.status.is_docked
        return (vacuum_map, persisted, self.coordinator.job_target, docked, self.coordinator.position_known)

    @callback
    def _handle_coordinator_update(self) -> None:
        current = self._current()
        if self._key is None or any(a is not b for a, b in zip(current, self._key)):
            self._key, self._png = current, None
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The reference points, so map cards can place things on the plan."""
        return {"calibration_points": self._plan.calibration_points()}

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        """Return the plan, drawing it on first request."""
        key = self._current()
        if self._png is None or self._key is None or any(a is not b for a, b in zip(key, self._key)):
            self._key = key
            self._png = await self.hass.async_add_executor_job(self._draw, key)
        return self._png

    def _draw(self, key: tuple[Any, ...]) -> bytes:
        vacuum_map, persisted, target, docked, position_known = key
        dock = persisted.dock if persisted is not None else None
        if vacuum_map is None:
            return self._plan.render(None, dock=dock, robot=dock)
        # The robot's own answer while it has one; otherwise (after a restart, on the dock) whether the
        # map's floor lands on the plan at all.
        lined_up = position_known if position_known is not None else self._plan.covers(vacuum_map)
        robot = dock if docked or vacuum_map.robot is None else vacuum_map.robot
        return self._plan.render(
            vacuum_map, rooms_from=persisted, target=target, robot=robot, dock=dock, lined_up=lined_up
        )
