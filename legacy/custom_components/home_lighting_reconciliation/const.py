"""Control boundaries; colours and priorities remain in the package."""

DOMAIN = "home_lighting_reconciliation"
SIGNAL = DOMAIN + "_updated"
HLM_DIAGNOSTIC = "sensor.home_lighting_manager_shadow_health"
SURFACES = ("main_area", "front_eve", "path", "backyard")
TREE_SURFACE = "christmas_tree"
TREE_LIGHT = "light.festavia_string_lights_1"
TREE_GROUP = "light.christmas_tree_christmas_tree"
TREE_SCENE = "scene.christmas_tree_christmas_tree_under_the_tree"
ALL_SURFACES = (*SURFACES, TREE_SURFACE)
TRANSIENTS = {
    "automation.49ers_live_game_lighting_and_score_celebration": ("main_area", "front_eve"),
    "automation.pool_and_hot_tub_ready_light_alert": ("main_area",),
    "automation.powerwall_flash_house_lights_on_grid_failure": ("main_area",),
    "automation.spa_gauge_session_manager": ("backyard",),
    "automation.liquor_cabinet_display_lighting": ("main_area",),
}
EVALUATORS = {
    "script.home_lighting_evaluate_and_apply": ("main_area", "front_eve"),
    "script.home_lighting_apply_path_state": ("path",),
    "script.home_lighting_evaluate_backyard": ("backyard",),
    "automation.home_lighting_daily_schedule": ALL_SURFACES,
    "script.home_lighting_evaluate_christmas_tree": (TREE_SURFACE,),
}
CONTROL = {
    *(f"input_boolean.home_lighting_{s}_window" for s in SURFACES),
    *(f"input_boolean.home_lighting_manual_{s}" for s in SURFACES),
    "input_boolean.home_lighting_manual_kitchen_left_cabinet",
    "input_boolean.home_lighting_manual_kitchen_right_cabinet",
    "input_boolean.home_lighting_manual_living_left_cabinets",
    "input_boolean.home_lighting_manual_living_right_cabinets",
    "input_boolean.home_lighting_manual_living_left_ceiling",
    "input_boolean.home_lighting_manual_living_right_ceiling",
    "input_boolean.home_lighting_manual_liquor_cabinet",
    "input_boolean.home_lighting_holiday_active",
    "input_text.home_lighting_holiday_key",
    "input_boolean.spa_gauge_active",
    "binary_sensor.hue_bridge_living_room",
    "binary_sensor.hue_bridge_backyard",
    "binary_sensor.liquor_cabinet_door_r",
    "binary_sensor.liquor_cabinet_l_door",
    "sensor.nfl_san_francisco_49ers",
    *(f"sensor.{s}_last_recall" for s in ("main_area", "front_eve", "path", "backyard")),
    HLM_DIAGNOSTIC,
}
TREE_CONTROL = {
    "input_boolean.home_lighting_ha_guard_christmas_tree",
    "sensor.christmas_tree_last_recall",
}

# Declarative renderer aliases; scope is always resolved from canonical Hue members.
GROUP_ALIASES = {
    "main_area": ("light.holiday_main_area",),
    "front_eve": ("light.front_eve_zone",),
    "path": ("light.holiday_path", "light.driveway_path_lights"),
    "backyard": ("light.holiday_backyard", "light.backyard"),
    TREE_SURFACE: (TREE_GROUP,),
}

SCENE_EVIDENCE_PENDING = "different or unknown latest recall; possible Manual intent"
