"""Isolated Festavia scope: use shared ownership and the native dynamic scene."""
import pytest
from homeassistant.core import State

from custom_components.home_lighting_manager.ha_observer import (
    TREE_GROUP,
    TREE_LIGHT,
    _member_entity_ids,
)
from custom_components.home_lighting_reconciliation.engine import verify

SCENE = "scene.christmas_tree_christmas_tree_under_the_tree"
SURFACE = "christmas_tree"
WINDOW = "input_boolean.home_lighting_main_area_window"


def test_festavia_is_one_physical_ownership_leaf():
    state = State(TREE_LIGHT, "on", {"group_entities": [TREE_LIGHT + "_segment_1"]})
    assert _member_entity_ids(state) == ()
    assert _member_entity_ids(State(TREE_GROUP, "on", {"entity_id": [TREE_LIGHT]})) == (TREE_LIGHT,)


@pytest.mark.asyncio
async def test_tree_uses_daily_window_not_holiday_game_or_sync(rig):
    rig.set(TREE_GROUP, "off", {"entity_id": [TREE_LIGHT]})
    rig.set(TREE_LIGHT, "off")
    rig.set("input_boolean.home_lighting_holiday_active", "on")
    rig.set("input_text.home_lighting_holiday_key", "christmas")
    rig.set("sensor.nfl_san_francisco_49ers", "IN")
    rig.set("binary_sensor.hue_bridge_living_room", "on")
    owners = (await rig.run("home_lighting_resolve_owners")).service_response
    assert owners[SURFACE]["enabled"]
    assert owners[SURFACE]["owner"] == "off"
    rig.set(WINDOW, "on")
    owners = (await rig.run("home_lighting_resolve_owners")).service_response
    assert owners[SURFACE]["owner"] == "daily"
    assert owners[SURFACE]["scene"] == SCENE
    rig.set(TREE_GROUP, "on", {"entity_id": [TREE_LIGHT, "light.unrelated"]})
    owners = (await rig.run("home_lighting_resolve_owners")).service_response
    assert not owners[SURFACE]["enabled"]


@pytest.mark.asyncio
@pytest.mark.parametrize("members", [[TREE_LIGHT], (TREE_LIGHT,)])
async def test_tree_accepts_live_immutable_hue_membership(rig, members):
    rig.set(TREE_GROUP, "on", {"entity_id": members})
    rig.set(TREE_LIGHT, "on")
    for window in ("off", "on"):
        rig.set(WINDOW, window)
        owners = (await rig.run("home_lighting_resolve_owners")).service_response
        assert owners[SURFACE]["enabled"]
        assert owners[SURFACE]["owner"] == ("daily" if window == "on" else "off")
    rig.set(WINDOW, "unavailable")
    owners = (await rig.run("home_lighting_resolve_owners")).service_response
    assert not owners[SURFACE]["enabled"]
    rig.set(WINDOW, "off")
    rig.set(TREE_GROUP, "unavailable")
    owners = (await rig.run("home_lighting_resolve_owners")).service_response
    assert not owners[SURFACE]["enabled"]


@pytest.mark.asyncio
async def test_tree_native_dynamic_dispatch_and_manual_protection(rig):
    rig.set(TREE_GROUP, "off", {"entity_id": [TREE_LIGHT]})
    rig.set(TREE_LIGHT, "off")
    rig.members[SURFACE] = [TREE_LIGHT]
    rig.set(WINDOW, "on")
    def project(protected=False):
        rig.set("sensor.home_lighting_manager_shadow_health", "observing", {
            "command_authority": False,
            "manual_precedence_entities": [TREE_LIGHT],
            "reconciliation_protected_entities": [TREE_LIGHT] if protected else [],
            "effective_ownership": {
                "version": 1, "authority_id": "test", "generation": 1, "revision": 1,
                "automatic_authority": "legacy_resolver",
                "entities": {TREE_LIGHT: {"protected": protected, "kind": "manual" if protected else None}},
                "groups": {TREE_GROUP: [TREE_LIGHT]},
            },
        })
    async def activate(call):
        rig.calls.append(("hue.activate_scene", dict(call.data)))
        rig.set(TREE_LIGHT, "on", {"dynamics": "dynamic_palette"})
    rig.hass.services.async_register("hue", "activate_scene", activate)
    project(True)
    await rig.run("home_lighting_evaluate_christmas_tree")
    assert not any(service == "hue.activate_scene" for service, _ in rig.calls)
    project()
    await rig.run("home_lighting_evaluate_christmas_tree")
    assert ("hue.activate_scene", {"entity_id": SCENE, "dynamic": True}) in rig.calls
    rig.set(WINDOW, "off")
    await rig.run("home_lighting_evaluate_christmas_tree")
    assert rig.get(TREE_LIGHT).state == "off"
    assert all(data.get("entity_id") in (TREE_LIGHT, None)
               for service, data in rig.calls if service.startswith("light."))


def test_tree_release_reacquires_scene_and_unavailable_is_not_manual():
    owners = {surface: {"owner": "off"} for surface in
              ("main_area", "front_eve", "path", "backyard", "liquor_cabinet")}
    owners[SURFACE] = {"owner": "daily", "enabled": True}
    members = {SURFACE: [TREE_LIGHT]}
    scripts = {"home_lighting_apply_christmas_tree_baseline": {"sequence": [
        {"action": "scene.turn_on", "target": {"entity_id": SCENE}},
    ]}}
    info = {SCENE: {"latest": False, "actions": {
        TREE_LIGHT: {"action": {"on": {"on": True}}},
    }}}
    blocked = {surface: "test scope" for surface in ("main_area", "front_eve", "path", "backyard")}
    check = verify(owners, {TREE_LIGHT: {"state": "off"}}, scripts, members, info, blocked)
    assert [(c.surface, c.service, c.entity) for c in check.commands] == [(SURFACE, "scene.turn_on", SCENE)]
    owners[SURFACE]["manual_entities"] = [TREE_LIGHT]
    check = verify(owners, {TREE_LIGHT: {"state": "off"}}, scripts, members, info, blocked)
    assert not check.commands
    owners[SURFACE]["manual_entities"] = []
    check = verify(owners, {TREE_LIGHT: {"state": "unavailable"}}, scripts, members, info, blocked)
    assert not check.commands
