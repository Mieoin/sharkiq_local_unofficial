"""The floor plan: reference points, the transform, drawing, the camera and its options."""
from __future__ import annotations

import dataclasses
import io
import math
from http import HTTPStatus

import pytest
from PIL import Image

from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from sharklocal.models import MapGrid, MapPoint, MapPose, MapRoom, VacuumMap, VacuumMode

from custom_components.sharkiq_local_unofficial.const import DOMAIN
from custom_components.sharkiq_local_unofficial.coordinator import JobTarget
from custom_components.sharkiq_local_unofficial.floor_plan import (
    CLEANED,
    Affine,
    FloorPlan,
    parse_points,
)

from .conftest import ENTRY_DATA, docked_status, push

# A 100 x 100 px picture, 80 px per metre, map origin at pixel (10, 90), map +y up the picture.
POINTS = "0,0=10,90\n1,0=90,90\n0,1=10,10"
GREY = (200, 200, 200, 255)
CAMERA = "camera.basement_shark_floor_plan"


def plan_image() -> Image.Image:
    return Image.new("RGBA", (100, 100), GREY)


def a_map(**changes) -> VacuumMap:
    """A 1 m square of floor, 10 cm cells, with 0.4 m square cleaned around (0.4, 0.4)."""
    cells = bytearray([0x0F] * 100)
    for row in range(2, 6):
        for col in range(2, 6):
            cells[row * 10 + col] = MapGrid.CLEANED
    grid = MapGrid(resolution=0.1, width=10, height=10, origin=MapPoint(0.0, 0.0), cells=bytes(cells))
    values = dict(
        grid=grid,
        path=[MapPoint(0.1, 0.1), MapPoint(0.9, 0.1)],
        poses=[MapPose(0.8, 0.5, 0.0)],
        dock=MapPose(0.1, 0.9, 0.0),
    )
    values.update(changes)
    return VacuumMap(**values)


def pixels(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGBA")


# -- points and the transform ---------------------------------------------------------------------


def test_points_parse_on_lines_or_semicolons():
    pairs = parse_points(" 0,0 = 10,90 ; 1,0=90,90\n\n0,1=10,10 ")
    assert pairs == [((0, 0), (10, 90)), ((1, 0), (90, 90)), ((0, 1), (10, 10))]


@pytest.mark.parametrize(
    "text",
    ["", "0,0=1,1", "0,0=1,1;1,0=2,1;0,1=1,2;2,2=3,3", "0,0=1,1;1,0=2,1;x,1=1,2",
     "0,0=10,90;1,1=90,10;2,2=170,-70",      # map points on a line
     "0,0=10,10;1,0=20,20;0,1=30,30"],       # picture points on a line
)
def test_bad_points_are_refused(text):
    with pytest.raises(ValueError):
        parse_points(text)


def test_the_transform_takes_each_point_to_its_pixel_and_back():
    pairs = parse_points("1.5,-2=40,300\n-3,4=410,20\n2,2.5=90,60")
    t = Affine.from_points(pairs)
    for (x, y), (u, v) in pairs:
        assert t(x, y) == pytest.approx((u, v))
        assert t.inverse()(u, v) == pytest.approx((x, y))


def test_scale_and_heading_follow_the_picture():
    t = Affine.from_points(parse_points(POINTS))
    assert t.scale == pytest.approx(80)
    assert t.direction(0) == pytest.approx((1, 0))
    assert t.direction(math.pi / 2) == pytest.approx((0, -1))   # map +y is up the picture


# -- drawing --------------------------------------------------------------------------------------


def test_cleaned_area_path_and_robot_land_where_they_are():
    plan = FloorPlan(plan_image(), parse_points(POINTS))
    out = pixels(plan.render(a_map(), robot=MapPose(0.8, 0.5, 0.0)))
    assert out.size == (100, 100)
    cleaned = out.getpixel((42, 58))                 # map (0.4, 0.4)
    assert cleaned[2] > cleaned[0] + 20              # tinted towards the cleaned colour
    assert out.getpixel((82, 18)) == GREY            # map (0.9, 0.9): untouched
    assert sum(out.getpixel((50, 82))[:3]) > 3 * 225  # the path along map y = 0.1, white
    assert sum(out.getpixel((74, 50))[:3]) < 3 * 120  # the robot's dark centre at map (0.8, 0.5)


def test_a_rotated_mirrored_picture_still_lines_up():
    # map x runs down the picture, map y to the right (as on a plan drawn north-up)
    plan = FloorPlan(plan_image(), parse_points("0,0=10,10\n1,0=10,90\n0,1=90,10"))
    out = pixels(plan.render(a_map()))
    cleaned = out.getpixel((42, 42))
    assert cleaned[2] > cleaned[0] + 20
    assert out.getpixel((82, 82)) == GREY


def test_not_lined_up_draws_only_the_dock():
    plan = FloorPlan(plan_image(), parse_points(POINTS))
    vacuum_map = a_map()
    out = pixels(plan.render(vacuum_map, robot=vacuum_map.robot, dock=vacuum_map.dock, lined_up=False))
    assert out.getpixel((42, 58)) == GREY            # no cleaned area
    assert out.getpixel((74, 50)) == GREY            # no robot away from its dock
    assert out.getpixel((10, 18)) != GREY            # the dock behind map (0.1, 0.9)


def test_a_room_job_shows_its_rooms():
    room = MapRoom(name="Kitchen", polygon=[MapPoint(0.6, 0.6), MapPoint(0.95, 0.6), MapPoint(0.95, 0.95), MapPoint(0.6, 0.95)])
    plan = FloorPlan(plan_image(), parse_points(POINTS))
    out = pixels(plan.render(a_map(rooms=[room]), target=JobTarget(rooms=("Kitchen",))))
    picked = out.getpixel((70, 20))                  # map (0.75, 0.875)
    assert picked != GREY and picked[2] > picked[1]


def test_covers_tells_a_map_on_the_plan_from_one_off_it():
    plan = FloorPlan(plan_image(), parse_points(POINTS))
    assert plan.covers(a_map())
    away = dataclasses.replace(a_map().grid, origin=MapPoint(-3.0, -5.0))
    assert not plan.covers(a_map(grid=away))


def test_calibration_points_are_the_reference_points():
    plan = FloorPlan(plan_image(), parse_points(POINTS))
    assert plan.calibration_points()[1] == {"vacuum": {"x": 1.0, "y": 0.0}, "map": {"x": 90.0, "y": 90.0}}


# -- in Home Assistant ----------------------------------------------------------------------------


@pytest.fixture
def plan_file(hass, tmp_path):
    path = tmp_path / "floor_plan.png"
    plan_image().save(path)
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    return str(path)


async def setup_with(hass, **options) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, options=options, title="Basement Shark")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def picture(hass, hass_client) -> Image.Image:
    client = await hass_client()
    token = hass.states.get(CAMERA).attributes["access_token"]
    resp = await client.get(f"/api/camera_proxy/{CAMERA}?token={token}")
    assert resp.status == HTTPStatus.OK
    return Image.open(io.BytesIO(await resp.read())).convert("RGBA")


async def test_no_floor_plan_no_camera(hass, robot):
    await setup_with(hass)
    assert hass.states.get(CAMERA) is None
    assert hass.states.get("camera.basement_shark_map") is not None


async def test_the_floor_plan_camera_draws_the_job(hass, robot, plan_file, hass_client):
    entry = await setup_with(hass, floor_plan_image=plan_file, floor_plan_points=POINTS)
    state = hass.states.get(CAMERA)
    assert state.state == "idle"
    assert len(state.attributes["calibration_points"]) == 3
    assert (await picture(hass, hass_client)).getpixel((42, 58)) == GREY   # nothing cleaned yet

    status = docked_status(mode=VacuumMode.CLEANING, map=a_map(), relocation=3)
    await push(hass, entry, status)
    cleaned = (await picture(hass, hass_client)).getpixel((42, 58))
    assert cleaned[2] > cleaned[0] + 20
    assert hass.states.get(CAMERA).state == "idle"           # frames don't churn the state


async def test_no_position_fix_no_path(hass, robot, plan_file, hass_client):
    entry = await setup_with(hass, floor_plan_image=plan_file, floor_plan_points=POINTS)
    await push(hass, entry, docked_status(mode=VacuumMode.CLEANING, map=a_map(), relocation=1))   # RS_RELOC
    assert (await picture(hass, hass_client)).getpixel((42, 58)) == GREY
    await push(hass, entry, docked_status(mode=VacuumMode.CLEANING, map=a_map(), relocation=3))   # RS_SUCCESS
    assert (await picture(hass, hass_client)).getpixel((42, 58)) != GREY


async def test_a_missing_picture_leaves_the_camera_out(hass, robot, tmp_path, caplog):
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    await setup_with(hass, floor_plan_image=str(tmp_path / "gone.png"), floor_plan_points=POINTS)
    assert hass.states.get(CAMERA) is None
    assert "not used" in caplog.text


async def options_step(hass, entry, **user_input):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    base = {"robot_type": "lidar", "self_empty_dock": True, "clean_edge": False, "scan_interval": 30}
    return await hass.config_entries.options.async_configure(result["flow_id"], base | user_input)


async def test_options_check_the_floor_plan(hass, robot, plan_file, tmp_path):
    entry = await setup_with(hass)
    result = await options_step(hass, entry, floor_plan_image=plan_file, floor_plan_points="0,0=1,1")
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"floor_plan_points": "floor_plan_points"}

    result = await options_step(hass, entry, floor_plan_image="/etc/passwd", floor_plan_points=POINTS)
    assert result["errors"] == {"floor_plan_image": "floor_plan_not_allowed"}

    (tmp_path / "not_a_picture.png").write_text("hello")
    result = await options_step(hass, entry, floor_plan_image=str(tmp_path / "not_a_picture.png"), floor_plan_points=POINTS)
    assert result["errors"] == {"floor_plan_image": "floor_plan_unreadable"}

    result = await options_step(hass, entry, floor_plan_image=plan_file, floor_plan_points=POINTS)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()                       # the entry reloads with the new camera
    assert hass.states.get(CAMERA) is not None


async def test_clearing_the_picture_removes_the_floor_plan(hass, robot, plan_file):
    entry = await setup_with(hass, floor_plan_image=plan_file, floor_plan_points=POINTS)
    result = await options_step(hass, entry, floor_plan_image="", floor_plan_points=POINTS)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "floor_plan_image" not in entry.options and "floor_plan_points" not in entry.options
    await hass.async_block_till_done()
    assert hass.states.get(CAMERA) is None or hass.states.get(CAMERA).state == "unavailable"
