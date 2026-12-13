"""Central health verification for the existing Home Lighting Manager package."""

import logging

import voluptuous as vol
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_CHANGED,
)
from homeassistant.core import Context, callback
from homeassistant.helpers import discovery
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .const import (
    ALL_SURFACES,
    CONTROL,
    DOMAIN,
    EVALUATORS,
    HLM_DIAGNOSTIC,
    SIGNAL,
    SURFACES,
    TRANSIENTS,
    TREE_CONTROL,
    TREE_GROUP,
    TREE_LIGHT,
    TREE_SCENE,
    TREE_SURFACE,
)
from .engine import ALL_GROUPS as GROUPS
from .engine import LIQUOR, commands_in, verify
from .hue import HueEvidence
from .rendering import (
    mark_command_consequence,
    mark_scene_targets,
    project_owners,
    projection,
    render,
)
from .runtime import Reconciler

_LOGGER = logging.getLogger(__name__)

BACKYARD_EVE_49ERS_ENTITY = "light.festavia_permanent_1"
BACKYARD_BRIGHT_WHITE_TOGGLE = "input_boolean.backyard_bright_white"
BACKYARD_BRIGHT_WHITE_ENTITIES = frozenset(
    {
        "light.backyard_backyard_flood_light",
        "light.backyard_outdoor_kitchen_light",
        "light.festavia_permanent_1",
    }
)

CONFIG_SCHEMA = vol.Schema({vol.Optional(DOMAIN): vol.Schema({})}, extra=vol.ALLOW_EXTRA)


class Adapter:
    def __init__(self, hass):
        self.hass = hass
        self.hue = HueEvidence(hass)
        self.runner = Reconciler(self)
        self.started = False
        self.known_members = {*GROUPS.values(), LIQUOR}
        self.last_logged = None
        self.last_evidence = ({}, {})

    def surfaces(self):
        """Enable the seasonal scope only while its exact Hue room is present."""
        group = self.hass.states.get(TREE_GROUP)
        if group and set(group.attributes.get("entity_id", ())) == {TREE_LIGHT}:
            return ALL_SURFACES
        return SURFACES

    def render_note(self, surface, reason, entities):
        self.runner.diag["last_render"] = {
            "surface": surface,
            "reason": reason,
            "entities": list(entities)[:32],
            "timestamp": self.now(),
        }
        async_dispatcher_send(self.hass, SIGNAL)

    def register_renderer(self):
        async def execute(call):
            try:
                await render(
                    self,
                    call.data["surface"],
                    call.data["command"],
                    call.data["entity_id"],
                    call.data.get("parameters", {}),
                    call.context,
                    call.data.get("expected_owner"),
                )
            except ValueError as err:
                self.render_note(call.data["surface"], str(err), [])

        self.hass.services.async_register(
            DOMAIN,
            "render",
            execute,
            schema=vol.Schema(
                {
                    vol.Required("surface"): vol.In(ALL_SURFACES),
                    vol.Required("command"): vol.In(
                        ("light.turn_on", "light.turn_off", "scene.turn_on")
                    ),
                    vol.Required("entity_id"): vol.Any(str, [str]),
                    vol.Optional("parameters", default={}): dict,
                    vol.Optional("expected_owner"): str,
                }
            ),
        )

    def active_scripts(self):
        """Read the actually loaded baselines, including after a script reload.

        Missing/changed HA script internals fail closed rather than falling back
        to a cached copy of configuration with obsolete desired values.
        """
        component = self.hass.data.get("script")
        result = {}
        for name in [
            *("home_lighting_apply_" + s + "_baseline" for s in self.surfaces()),
            "home_lighting_liquor_white",
        ]:
            entity = component.get_entity("script." + name) if component else None
            if entity is None or not hasattr(entity, "script"):
                raise ValueError("Authoritative baseline not loaded")
            result[name] = {"sequence": entity.script.sequence}
        return result

    def now(self):
        return dt_util.now().isoformat()

    def publish(self, diag):
        async_dispatcher_send(self.hass, SIGNAL)
        if not diag["pending_reconciliation"] and diag["health"] == "degraded":
            signature = repr((diag.get("last_error"), diag["unresolved"]))
            if signature != self.last_logged:
                _LOGGER.warning(
                    "Home Lighting reconciliation degraded: %s; %s",
                    diag.get("last_error"),
                    diag["unresolved"],
                )
                self.last_logged = signature
        elif diag["health"] in ("healthy", "repaired"):
            self.last_logged = None

    def suppression(self):
        blocked = {}
        active = set(self.surfaces())
        if TREE_SURFACE in active:
            try:
                view = projection(self.hass)
                ready = set(view.get("groups", {}).get(TREE_GROUP, ())) == {TREE_LIGHT}
            except ValueError:
                ready = False
            if not ready:
                blocked[TREE_SURFACE] = "missing ownership evidence: Christmas tree projection"
        for entity, surfaces in {**TRANSIENTS, **EVALUATORS}.items():
            state = self.hass.states.get(entity)
            if state is None or "current" not in state.attributes:
                for surface in set(surfaces) & active:
                    blocked[surface] = "missing lifecycle evidence: " + entity
            elif state.attributes["current"] > 0:
                for surface in set(surfaces) & active:
                    blocked[surface] = "transient/restoration: " + entity
        # Missing ownership inputs must never be interpreted as OFF by Jinja.
        for entity in CONTROL:
            state = self.hass.states.get(entity)
            if state is None or state.state in ("unknown", "unavailable"):
                # Keep unrelated surfaces operational when a local input fails.
                surfaces = [s for s in SURFACES if s in entity]
                if "living_room" in entity or "liquor_" in entity:
                    surfaces = ["main_area"]
                elif "spa_gauge" in entity:
                    surfaces = ["backyard"]
                elif "49ers" in entity:
                    surfaces = ["main_area", "front_eve"]
                for surface in (set(surfaces) or active) & active:
                    blocked[surface] = "missing ownership evidence: " + entity
        return blocked

    async def owners(self):
        result = await self.hass.services.async_call(
            "script", "home_lighting_resolve_owners", {}, blocking=True, return_response=True
        )
        if not result or not all(s in result for s in self.surfaces()):
            raise ValueError("Owner resolution failed")
        return result

    def with_hlm_protection(self, owners, members):
        return project_owners(self.hass, owners, members)

    def with_legacy_overlay_exclusions(self, owners):
        """Exclude leaves intentionally owned by legacy overlay families."""
        result = {key: dict(value) if isinstance(value, dict) else value for key, value in owners.items()}
        game = self.hass.states.get("sensor.nfl_san_francisco_49ers")
        sync = self.hass.states.get("binary_sensor.hue_bridge_backyard")
        manual = self.hass.states.get("input_boolean.home_lighting_manual_backyard")
        spa = self.hass.states.get("input_boolean.spa_gauge_active")
        active = (
            game is not None
            and game.state == "IN"
            and sync is not None
            and sync.state == "off"
            and manual is not None
            and manual.state == "off"
            and spa is not None
            and spa.state == "off"
        )
        if "backyard" in result:
            excluded = set(result["backyard"].get("excluded_entities", ()))
            if active:
                excluded.add(BACKYARD_EVE_49ERS_ENTITY)
            bright_white = self.hass.states.get(BACKYARD_BRIGHT_WHITE_TOGGLE)
            if bright_white is not None and bright_white.state == "on":
                excluded.update(BACKYARD_BRIGHT_WHITE_ENTITIES)
            if excluded:
                result["backyard"]["excluded_entities"] = sorted(excluded)
        return result

    def with_scene_monitor_corroboration(self, owners, metadata):
        """Accept exact active scene-monitor evidence when raw Hue latest lags."""
        result = {
            entity: dict(info)
            for entity, info in metadata.items()
        }
        for surface in self.surfaces():
            owner = owners.get(surface, {})
            if owner.get("manual_entities"):
                continue
            monitor = self.hass.states.get(f"sensor.{surface}_last_recall")
            if monitor is None or monitor.state in ("unknown", "unavailable"):
                continue
            if monitor.attributes.get("active") in (None, "inactive"):
                continue
            monitored_scene_id = monitor.attributes.get("scene_id")
            if not isinstance(monitored_scene_id, str) or not monitored_scene_id:
                continue
            for _entity, info in result.items():
                if (
                    info.get("hue_scene_id") == monitored_scene_id
                    and info.get("latest") is False
                ):
                    info["latest"] = True
                    info["latest_corroborated_by"] = f"sensor.{surface}_last_recall"
        return result

    async def inspect(self):
        owners = await self.owners()
        scripts = self.active_scripts()
        blocked = self.suppression()
        active = [
            s
            for s in self.surfaces()
            if s not in blocked and owners[s]["owner"] not in ("sync", "manual", "spa")
        ]
        scenes = []
        for s in active:
            owner = owners[s]["owner"]
            if owner in ("holiday", "49ers"):
                scenes.append(owners[s]["scene"])
            elif owner == "daily":
                scenes.extend(
                    e
                    for service, e, _ in commands_in(
                        scripts["home_lighting_apply_" + s + "_baseline"]["sequence"]
                    )
                    if service == "scene.turn_on"
                )
        members, metadata = await self.hue.read(scenes, active) if active else ({}, {})
        self.last_evidence = members, metadata
        self.known_members.update(entity for group in members.values() for entity in group)
        owners = self.with_hlm_protection(owners, members)
        owners = self.with_legacy_overlay_exclusions(owners)
        metadata = self.with_scene_monitor_corroboration(owners, metadata)
        # Network waits can span a new ownership event. Resolve again and never use
        # old metadata for new owners; the generation loop also invalidates this pass.
        current = self.with_hlm_protection(await self.owners(), members)
        current = self.with_legacy_overlay_exclusions(current)
        metadata = self.with_scene_monitor_corroboration(current, metadata)
        if current != owners:
            blocked = {s: "ownership changed during inspection" for s in self.surfaces()}
        else:
            blocked = self.suppression()
        states = {
            s.entity_id: {"state": s.state, "attributes": dict(s.attributes)}
            for s in self.hass.states.async_all("light")
        }
        check = verify(current, states, scripts, members, metadata, blocked)
        snapshot = self.hass.states.get("input_boolean.home_lighting_liquor_snapshot_valid")
        if (
            "main_area" not in blocked
            and current["main_area"]["owner"] == "manual"
            and current["liquor_cabinet"]["owner"] != "door"
            and snapshot is not None
            and snapshot.state == "on"
        ):
            check.issues.append(
                {
                    "surface": "main_area",
                    "entity": LIQUOR,
                    "error": "Manual snapshot still pending release; retained without guessing",
                }
            )
        for surface, reason in blocked.items():
            if reason.startswith("missing"):
                check.issues.append({"surface": surface, "error": reason})
        return check, current

    async def repair(self, command, owners, valid):
        # Guard rearming is itself awaited; it is NOT a licence to use a stale plan.
        context = Context()
        scripts = self.active_scripts()
        check, current = await self.inspect()
        if not valid() or current != owners or command not in check.commands:
            return False
        members, metadata = self.last_evidence
        await self.hass.services.async_call(
            "script",
            "home_lighting_rearm_ha_guard",
            {"guard_entity": "input_boolean.home_lighting_ha_guard_" + command.surface},
            blocking=True,
            context=context,
        )
        # Final live checks after guard activation. No network IO here.
        current = self.with_hlm_protection(await self.owners(), members)
        current = self.with_legacy_overlay_exclusions(current)
        if (
            not valid()
            or current != owners
            or command.surface in self.suppression()
            or self.active_scripts() != scripts
        ):
            return False
        states = {
            state.entity_id: {"state": state.state, "attributes": dict(state.attributes)}
            for state in self.hass.states.async_all("light")
        }
        # A device may have recovered while the guard service was awaited.
        # Recheck the discrepancy synchronously immediately before dispatch.
        final = verify(current, states, scripts, members, metadata, self.suppression())
        if command not in final.commands:
            return False
        if command.service == "hue.apply_scene_actions":
            scene_info = metadata.get(command.entity)
            if not scene_info:
                return False

            try:
                async def still_current():
                    latest = self.with_hlm_protection(await self.owners(), members)
                    latest = self.with_legacy_overlay_exclusions(latest)
                    return valid() and latest == owners and not self.suppression().get(command.surface)

                targets = (set(scene_info["actions"]) - set(command.data.get("protected", ())))
                targets &= set(current[command.surface].get("effective_entities", {}))
                await mark_scene_targets(
                    self.hass, scene_info["actions"], targets,
                    "input_boolean.home_lighting_ha_guard_" + command.surface,
                )
                if not await still_current():
                    return False
                await self.hue.apply_actions(
                    scene_info,
                    protected=command.data.get("protected", ()),
                    valid=still_current,
                )
            except ValueError:
                return False

            return True

        domain, service = command.service.split(".")
        guard_entity = "input_boolean.home_lighting_ha_guard_" + command.surface
        if domain == "scene":
            info = metadata.get(command.entity)
            if not info:
                return False
            targets = set(info["actions"]) & set(current[command.surface].get("effective_entities", {}))
            await mark_scene_targets(self.hass, info["actions"], targets, guard_entity)
        elif domain == "light":
            await mark_command_consequence(
                self.hass, [command.entity], guard_entity,
                "off" if service == "turn_off" else "appearance",
            )
        after_mark = self.with_legacy_overlay_exclusions(
            self.with_hlm_protection(await self.owners(), members)
        )
        if (not valid() or after_mark != current or self.active_scripts() != scripts
            or command.surface in self.suppression()):
            return False
        if command.surface == TREE_SURFACE and domain == "scene":
            if command.entity != TREE_SCENE or set(metadata[command.entity]["actions"]) != {TREE_LIGHT}:
                return False
            await self.hass.services.async_call(
                "hue", "activate_scene", {"entity_id": TREE_SCENE, "dynamic": True},
                blocking=True, context=context,
            )
        else:
            await self.hass.services.async_call(
                domain, service, {"entity_id": command.entity, **command.data},
                blocking=True, context=context,
            )
        return True

    @callback
    def changed(self, event):
        if not self.started:
            return
        entity = event.data["entity_id"]
        old, new = event.data.get("old_state"), event.data.get("new_state")
        immediate = False
        if entity in TRANSIENTS or entity in EVALUATORS:
            if old and new and old.attributes.get("current") == new.attributes.get("current"):
                return
        elif entity == BACKYARD_BRIGHT_WHITE_TOGGLE:
            if old and new and old.state == new.state:
                return
            immediate = True
        elif entity in CONTROL or (entity in TREE_CONTROL and TREE_SURFACE in self.surfaces()):
            if entity == HLM_DIAGNOSTIC:
                if (
                    old
                    and new
                    and old.attributes.get("effective_ownership") == new.attributes.get("effective_ownership")
                    and old.attributes.get("pending_intent_entities")
                    == new.attributes.get("pending_intent_entities")
                    and old.attributes.get("manual_precedence_entities")
                    == new.attributes.get("manual_precedence_entities")
                    and old.attributes.get("reconciliation_protected_entities")
                    == new.attributes.get("reconciliation_protected_entities")
                ):
                    return
                if old and new:
                    old_protected = set(
                        old.attributes.get("reconciliation_protected_entities") or ()
                    )
                    new_protected = set(
                        new.attributes.get("reconciliation_protected_entities") or ()
                    )
                    # First-OFF releases Manual and exposes the automatic layer.
                    # That handoff is homeowner-visible and must not wait behind
                    # the ordinary 30-second drift debounce. The repair path still
                    # re-resolves ownership and verifies the discrepancy before
                    # every guarded command.
                    latest = new.attributes.get("latest_homeowner_operation") or {}
                    previous = old.attributes.get("latest_homeowner_operation") or {}
                    released_group = (
                        latest.get("reason") == "released_to_hlm"
                        and latest.get("operation_id") != previous.get("operation_id")
                    )
                    immediate = bool(old_protected - new_protected) or released_group
            elif entity.endswith("_last_recall"):
                surface = entity.removeprefix("sensor.").removesuffix("_last_recall")
                guard = self.hass.states.get("input_boolean.home_lighting_ha_guard_" + surface)
                if guard and guard.state == "on":
                    return  # Our scene repair must not reset its own retry budget.
            if old and new and old.state == new.state and entity != HLM_DIAGNOSTIC:
                # Only score changes carry relevant attribute-based intent here.
                if entity == "sensor.nfl_san_francisco_49ers":
                    if old.attributes.get("team_score") == new.attributes.get("team_score"):
                        return
                else:
                    return
        elif entity in GROUPS.values():
            surface = next(s for s, e in GROUPS.items() if e == entity)
            guard = self.hass.states.get("input_boolean.home_lighting_ha_guard_" + surface)
            if (
                old is None
                or new is None
                or old.state == new.state
                or (guard and guard.state == "on")
            ):
                return
            # The OFF event invalidates BEFORE the existing two-second release.
        elif (
            entity in self.known_members
            and new
            and old
            and old.state in ("unknown", "unavailable")
            and new.state not in ("unknown", "unavailable")
        ):
            # A recovery triggers a bounded fresh pass, never a persistent reassert loop.
            pass
        else:
            return
        self.runner.schedule(entity, delay=0 if immediate else None)


async def async_setup(hass, config):
    adapter = Adapter(hass)
    hass.data[DOMAIN] = adapter
    adapter.register_renderer()
    await discovery.async_load_platform(hass, "sensor", DOMAIN, {}, config)
    unsub = hass.bus.async_listen(EVENT_STATE_CHANGED, adapter.changed)

    @callback
    def start(_event=None):
        adapter.started = True
        adapter.runner.schedule("homeassistant_start")

    @callback
    def stop(_event):
        adapter.started = False
        adapter.runner.close()
        unsub()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop)
    if hass.is_running:
        start()
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, start)
    return True
