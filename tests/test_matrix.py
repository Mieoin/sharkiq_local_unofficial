"""Matrix (two-pass) cleaning chosen as the vacuum's fan speed, for area cleans and Start."""
from __future__ import annotations

import pytest

from homeassistant.components.vacuum import DOMAIN as VACUUM_DOMAIN
from homeassistant.core import State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache

from sharklocal.models import VacuumMode
from sharklocal.vacuum_map import encode_room_selection

from custom_components.sharkiq_local_unofficial.const import DOMAIN

from .conftest import ENTRY_DATA, decode_frame, docked_status, fixture_bytes, push

VACUUM = "vacuum.basement_shark"
ROOMS = ["Bathroom. ", "Room", "Laundry Room", "Hallway"]


async def setup(hass, **options) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, options=options, title="Basement Shark")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await push(hass, entry, docked_status(map=decode_frame("sharkiq_persisted_map_frame.b64")))
    return entry


async def fan_speed(hass, value: str) -> None:
    await hass.services.async_call(
        VACUUM_DOMAIN, "set_fan_speed", {"entity_id": VACUUM, "fan_speed": value}, blocking=True
    )


def map_bathroom_area(hass) -> str:
    area = ar.async_get(hass).async_create("Basement bathroom")
    er.async_get(hass).async_update_entity_options(
        VACUUM,
        VACUUM_DOMAIN,
        {
            "area_mapping": {area.id: ["Bathroom. "]},
            "last_seen_segments": [{"id": n, "name": n.strip(), "group": None} for n in ROOMS],
        },
    )
    return area.id


async def test_matrix_is_a_fan_speed_of_a_lidar_robot(hass, robot):
    await setup(hass)
    attrs = hass.states.get(VACUUM).attributes
    assert attrs["fan_speed_list"] == ["eco", "normal", "max", "matrix"]


async def test_robots_without_matrix_do_not_offer_it(hass, robot):
    await setup(hass, robot_type="air")
    assert "matrix" not in hass.states.get(VACUUM).attributes["fan_speed_list"]


async def test_choosing_matrix_sends_nothing(hass, robot):
    await setup(hass)
    await fan_speed(hass, "matrix")
    assert hass.states.get(VACUUM).attributes["fan_speed"] == "matrix"
    assert robot.actions == [] and robot.payloads == []


async def test_area_clean_in_matrix_mode(hass, robot):
    await setup(hass)
    area = map_bathroom_area(hass)
    await fan_speed(hass, "matrix")

    await hass.services.async_call(
        VACUUM_DOMAIN, "clean_area", {"entity_id": VACUUM, "cleaning_area_id": [area]}, blocking=True
    )

    # What the app sends for a Matrix clean of that room, and no suction change.
    assert robot.payloads == [fixture_bytes("sharkiq_cmd_room_clean_matrix.b64")]
    assert robot.actions == ["start_cleaning"]


async def test_area_clean_without_matrix_is_the_normal_one(hass, robot):
    await setup(hass)
    area = map_bathroom_area(hass)
    await hass.services.async_call(
        VACUUM_DOMAIN, "clean_area", {"entity_id": VACUUM, "cleaning_area_id": [area]}, blocking=True
    )
    assert robot.payloads == [fixture_bytes("sharkiq_cmd_room_clean.b64")]


async def test_start_in_matrix_mode_cleans_every_room_twice_over(hass, robot):
    entry = await setup(hass)
    await fan_speed(hass, "matrix")

    await hass.services.async_call(VACUUM_DOMAIN, "start", {"entity_id": VACUUM}, blocking=True)

    vacuum_map = hass.data[DOMAIN][entry.entry_id].client.last_map
    assert robot.payloads == [encode_room_selection(vacuum_map, ROOMS, deep=True)]
    assert robot.actions == ["start_cleaning"]
    assert hass.data[DOMAIN][entry.entry_id].job_target.rooms == tuple(ROOMS)


async def test_resuming_a_paused_job_in_matrix_mode_just_resumes(hass, robot):
    entry = await setup(hass)
    await fan_speed(hass, "matrix")
    await push(hass, entry, docked_status(mode=VacuumMode.PAUSED, charging=False))

    await hass.services.async_call(VACUUM_DOMAIN, "start", {"entity_id": VACUUM}, blocking=True)

    assert robot.payloads == [] and robot.actions == ["start_cleaning"]


async def test_start_in_matrix_mode_without_rooms_says_why(hass, robot):
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, title="Basement Shark")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await fan_speed(hass, "matrix")

    with pytest.raises(ServiceValidationError, match="SharkClean app"):
        await hass.services.async_call(VACUUM_DOMAIN, "start", {"entity_id": VACUUM}, blocking=True)
    assert robot.actions == []


async def test_a_suction_level_turns_matrix_off(hass, robot):
    await setup(hass)
    await fan_speed(hass, "matrix")
    await fan_speed(hass, "max")
    assert hass.states.get(VACUUM).attributes["fan_speed"] == "max"
    assert robot.actions == ["set_suction_max"]

    await fan_speed(hass, "matrix")
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.basement_shark_suction", "option": "eco"}, blocking=True
    )
    assert hass.states.get(VACUUM).attributes["fan_speed"] == "eco"


async def test_clean_rooms_follows_the_fan_speed_unless_told(hass, robot):
    await setup(hass)
    await fan_speed(hass, "matrix")

    await hass.services.async_call(DOMAIN, "clean_rooms", {"entity_id": VACUUM, "rooms": ["Bathroom"]}, blocking=True)
    await hass.services.async_call(
        DOMAIN, "clean_rooms", {"entity_id": VACUUM, "rooms": ["Bathroom"], "matrix": False}, blocking=True
    )

    assert robot.payloads == [
        fixture_bytes("sharkiq_cmd_room_clean_matrix.b64"),
        fixture_bytes("sharkiq_cmd_room_clean.b64"),
    ]


async def test_matrix_survives_a_restart(hass, robot):
    mock_restore_cache(hass, [State(VACUUM, "docked", {"fan_speed": "matrix"})])
    await setup(hass)
    assert hass.states.get(VACUUM).attributes["fan_speed"] == "matrix"


async def test_last_job_rooms_says_how_far_the_job_got(hass, robot):
    import dataclasses

    entry = await setup(hass)
    vacuum_map = decode_frame("sharkiq_persisted_map_frame.b64")
    rooms = [dataclasses.replace(room, selected=False, coverage=None) for room in vacuum_map.named_rooms]
    rooms[1] = dataclasses.replace(rooms[1], selected=True, coverage=0.374)
    rooms[3] = dataclasses.replace(rooms[3], selected=True, coverage=None)
    await push(hass, entry, docked_status(map=dataclasses.replace(vacuum_map, rooms=rooms)))
    assert hass.states.get(VACUUM).attributes["last_job_rooms"] == {"Room": 37, "Hallway": None}

    # A whole-home job selects no room: every room counts.
    rooms = [dataclasses.replace(room, selected=False, coverage=0.9) for room in vacuum_map.named_rooms]
    await push(hass, entry, docked_status(map=dataclasses.replace(vacuum_map, rooms=rooms, job_started=vacuum_map.job_started)))
    assert hass.states.get(VACUUM).attributes["last_job_rooms"] == {"Bathroom.": 90, "Room": 90, "Laundry Room": 90, "Hallway": 90}
