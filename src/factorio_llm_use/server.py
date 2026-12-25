"""MCP entry point. Game mechanics and persistent state live in the companion mod."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal, get_type_hints

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, ValidationError, create_model

from .bridge import Bridge, BridgeError

MAX_WAIT_SECONDS = 600
MAX_BATCH_STEPS = 200


def arguments_model(tool: Callable[..., Any]) -> type[BaseModel]:
    """A tool's own signature as a strict model: a misspelled argument is an error."""
    hints = get_type_hints(tool)
    fields: dict[str, Any] = {
        name: (hints[name], ... if value.default is inspect.Parameter.empty else value.default)
        for name, value in inspect.signature(tool).parameters.items()
    }
    return create_model(tool.__name__, __config__=ConfigDict(extra="forbid"), **fields)


def expand_steps(
    steps: list[dict[str, Any]], models: dict[str, type[BaseModel]]
) -> list[dict[str, Any]]:
    """Check every step before any runs, and turn "each" into one step per entry."""
    expanded, problems = [], []
    for number, step in enumerate(steps, 1):
        unknown = set(step) - {"tool", "args", "each"}
        model = models.get(str(step.get("tool")))
        if unknown or model is None:
            problems.append(
                f"step {number}: unknown key {sorted(unknown)}"
                if unknown
                else f"step {number}: tool must be one of {', '.join(models)}"
            )
            continue
        each = step.get("each", [{}])
        if not isinstance(each, list) or not each:
            problems.append(f"step {number}: each must be a list with at least one entry")
            continue
        for index, extra in enumerate(each, 1):
            where = f"step {number}" + (f", each {index}" if "each" in step else "")
            try:
                values = model.model_validate({**(step.get("args") or {}), **extra})
            except (ValidationError, TypeError) as exc:
                detail = (
                    "; ".join(
                        f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:3]
                    )
                    if isinstance(exc, ValidationError)
                    else "args and each entries must be objects"
                )
                problems.append(f"{where}: {detail}")
                continue
            expanded.append({"operation": step["tool"], "params": values.model_dump()})
    if problems:
        raise ToolError("Nothing was run. " + " | ".join(problems[:10]))
    if not 0 < len(expanded) <= MAX_BATCH_STEPS:
        raise ToolError(f"Nothing was run. A batch holds 1 to {MAX_BATCH_STEPS} steps")
    return expanded


async def poll(
    read: Callable[[], Awaitable[dict[str, Any]]],
    finished: Callable[[dict[str, Any]], bool],
    progress: Callable[[dict[str, Any]], Any],
    timeout: float,
    stall: float | None,
    interval: float,
) -> tuple[str, dict[str, Any], float]:
    """Read until finished. Returns (done|stalled|timeout, last value, seconds waited)."""
    start = time.monotonic()
    timeout = min(max(timeout, 0), MAX_WAIT_SECONDS)
    last_change, previous = start, None
    while True:
        value = await read()
        now = time.monotonic()
        if finished(value):
            return "done", value, now - start
        current = progress(value)
        if current != previous:
            previous, last_change = current, now
        if stall is not None and now - last_change >= stall:
            return "stalled", value, now - start
        remaining = timeout - (now - start)
        if remaining <= 0:
            return "timeout", value, now - start
        await asyncio.sleep(min(interval, remaining))


def create_server(bridge: Bridge) -> MCPServer:
    server = MCPServer("Factorio LLM Use")

    async def read(operation: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = await asyncio.to_thread(bridge.call, operation, params)
        except (BridgeError, OSError) as exc:
            raise ToolError(str(exc)) from exc
        return response["result"]

    async def wait_action(action_id: str | None, timeout: float) -> dict[str, Any]:
        reason, value, waited = await poll(
            lambda: read("action_status", {"action_id": action_id}),
            lambda v: v.get("status") != "running",
            lambda v: v.get("status"),
            timeout,
            None,
            0.5,
        )
        return {"reason": reason, "waited_seconds": round(waited, 1), "status": value}

    async def act(operation: str, params: dict[str, Any], wait_seconds: float) -> str:
        """Start a character action and optionally stay with it until it ends."""
        if wait_seconds <= 0:
            return await invoke(operation, params)
        started = await read(operation, params)
        waited = await wait_action(started["action_id"], wait_seconds)
        return json.dumps({"ok": True, "result": {**started, **waited}}, ensure_ascii=False)

    async def invoke(operation: str, params: dict[str, Any] | None = None) -> str:
        try:
            result = await asyncio.to_thread(bridge.call, operation, params)
        except (BridgeError, OSError) as exc:
            raise ToolError(str(exc)) from exc
        return json.dumps(result, ensure_ascii=False)

    @server.tool()
    async def factorio_ping() -> str:
        """Check the connection, game version and supported operations."""
        return await invoke("ping")

    @server.tool()
    async def get_world() -> str:
        """List surfaces, sandbox surfaces, players, forces and simulation state."""
        return await invoke("world")

    @server.tool()
    async def get_agent_status() -> str:
        """Read the independent AI character's actual inventory, position and action.

        After a death it returns by itself after ten seconds, near spawn on Nauvis, with an empty
        inventory. last_death then says where, how, and what the body still holds. Walk there and
        use mine_entity with name "character-corpse" and its position to get everything back.
        """
        return await invoke("agent_status")

    @server.tool()
    async def observe(
        surface: str = "nauvis",
        area: dict[str, Any] | None = None,
        position: dict[str, float] | None = None,
        radius: float = 32,
        names: list[str] | None = None,
        types: list[str] | None = None,
        detailed: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> str:
        """Read any entity prototypes in an area. Pagination is independent of entity type.

        area: {left_top:{x,y},right_bottom:{x,y}}. Detailed results include fluid,
        inventory, recipe, power and rail-connection data when supported by the entity.
        """
        return await invoke("observe", locals_to_params(locals()))

    @server.tool()
    async def area_summary(
        surface: str = "nauvis",
        area: dict[str, Any] | None = None,
        names: list[str] | None = None,
        types: list[str] | None = None,
    ) -> str:
        """Count machines by kind, recipe and status, with problems first. Start here, not observe.

        One short answer for a whole area or, without an area, the whole surface. Problems such
        as no_power, no_fuel or item_ingredient_shortage come with up to three example positions.
        full_output means backed up, which is normal when nothing needs more. It is one moment:
        for how much a line makes, use production_stats.
        """
        return await invoke("area_summary", locals_to_params(locals()))

    @server.tool()
    async def production_stats(
        surface: str = "nauvis",
        items: list[str] | None = None,
        minutes: Literal[1, 10, 60, 600] = 10,
        limit: int = 40,
    ) -> str:
        """Real items and fluids made and used per minute, averaged over the last minutes.

        These are the game's production statistics for the whole surface and normal quality.
        used counts what machines and labs consumed, not items placed as buildings. A negative
        net means stock is being drained. Give items (or fluids) to see only those.
        """
        return await invoke("production_stats", locals_to_params(locals()))

    @server.tool()
    async def power_stats(surface: str = "nauvis") -> str:
        """Real power per electric network: available, demanded and delivered megawatts.

        Values are from the last tick; producers and consumers are one-minute averages.
        satisfaction_percent below 100 means a shortage. Solar changes with the time of day.
        """
        return await invoke("power_stats", locals_to_params(locals()))

    @server.tool()
    async def read_belt(position: dict[str, float], surface: str = "nauvis") -> str:
        """Show what is on a belt, lane by lane, and trace both lanes to where they really go.

        Works for belts, underground belts, splitters and loaders. left and right are seen in the
        direction of travel; side gives the compass side. goes_to lists the corners, splitters,
        ends, joining side_belts and the machines that take items. comes_from lists what puts
        items on. To follow a side belt back, read it at its position.
        problems lists items that no machine further along takes, though machines there wait for
        something else, and what put them on: such items end up blocking the lane. An empty list
        says nothing about machines that are only full or unpowered.
        """
        return await invoke("read_belt", locals_to_params(locals()))

    @server.tool()
    async def mine_report(
        surface: str = "nauvis",
        resource: str | None = None,
        area: dict[str, Any] | None = None,
    ) -> str:
        """Show how much ore and oil each mine has left and when it runs out.

        One row per mine, soonest first. ore_left counts only ore that its drills reach.
        hours_at_full_speed is if every drill always runs; hours_at_recent_rate uses real output
        of the last 10 minutes, shared out by the drills working right now, so it is an estimate.
        first_dry lists the next drills to run dry. Oil never runs out: a well falls to a fifth of
        its first yield (floor_percent), so read yield_points_lost_per_hour and floor_per_minute.
        dry_drills have no ore left.
        """
        return await invoke("mine_report", locals_to_params(locals()))

    @server.tool()
    async def find_patches(
        resource: str,
        surface: str = "nauvis",
        near: dict[str, float] | None = None,
        area: dict[str, Any] | None = None,
        min_amount: int = 0,
        limit: int = 15,
    ) -> str:
        """Find ore patches or oil fields on the charted map, nearest to near (default 0, 0) first.

        resource is a name such as iron-ore, copper-ore, coal, stone, uranium-ore or crude-oil.
        own_drills is 0 for an untouched patch. nests_within_100 counts enemy nests close by.
        """
        return await invoke("find_patches", locals_to_params(locals()))

    @server.tool()
    async def item_stock(
        surface: str = "nauvis",
        items: list[str] | None = None,
        area: dict[str, Any] | None = None,
        limit: int = 60,
    ) -> str:
        """Total items in all chests and roboports, and how many robots each network has.

        for_robots is the part robots can take. With items it also returns the three fullest
        places for each. Items on belts, in machines or carried are not counted.
        """
        return await invoke("item_stock", locals_to_params(locals()))

    @server.tool()
    async def inspect_entity(
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str = "nauvis",
    ) -> str:
        """Inspect an entity, including inventory indices and connected rails. No reach required."""
        return await invoke("inspect_entity", locals_to_params(locals()))

    @server.tool()
    async def move_to(
        x: float,
        y: float,
        surface: str | None = None,
        within: float = 0.5,
        timeout: float = 120,
        wait_seconds: float = 0,
    ) -> str:
        """Walk with the engine pathfinder. Returns an action ID; never teleports.

        From between buildings it first squeezes out to open ground within 6 tiles. "No path" means
        it is really closed in or the goal is; "Stuck at" names where walking got nowhere.

        Set wait_seconds to get the outcome in this same call instead of polling.
        """
        params = locals_to_params(locals())
        return await act("move_to", params, params.pop("wait_seconds"))

    @server.tool()
    async def mine_entity(
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        count: int = 1,
        timeout: float = 120,
        wait_seconds: float = 0,
    ) -> str:
        """Mine resources or recover structures using real mining time and interaction reach.

        This is the character working by hand. Prefer robot_deconstruct inside robot range.
        Set wait_seconds to get the outcome in this same call instead of polling.
        """
        params = locals_to_params(locals())
        return await act("mine_entity", params, params.pop("wait_seconds"))

    @server.tool()
    async def request_items(items: list[dict[str, Any]], timeout_seconds: float = 120) -> str:
        """Have logistic robots bring items to the AI character, and wait for them.

        items: [{name, count, quality?}]. count is how many the character should hold afterwards,
        so items it already carries count. Stand still, clear of belts, inside delivery range:
        that is about 25 tiles from a roboport, less than its building range. Robots only take
        from provider, storage and buffer chests. The request always ends with this call.
        Returns reason: done, short (the network has no more of what is missing), stalled
        (nothing arrived for 45 seconds) or timeout, with missing listing what did not come.
        """
        seconds = min(max(timeout_seconds, 0), MAX_WAIT_SECONDS)

        def missing(v: dict[str, Any]) -> list[dict[str, Any]]:
            return [i for i in v["items"] or [] if i["have"] < i["wanted"]]

        def exhausted(v: dict[str, Any]) -> bool:
            return all(i["in_network"] == 0 and i["coming"] == 0 for i in missing(v))

        await read("request_items", {"items": items, "seconds": seconds})
        try:
            reason, value, waited = await poll(
                lambda: read("request_status"),
                lambda v: not missing(v) or exhausted(v),
                lambda v: [(i["have"], i["in_network"]) for i in v["items"]],
                seconds,
                45,
                1,
            )
        finally:
            last = await read("cancel_requests")
        left = missing(value)
        result = {
            "reason": "short" if reason == "done" and left else reason,
            "waited_seconds": round(waited, 1),
            "delivered": [{"name": i["name"], "have": i["have"]} for i in value["items"]],
            "missing": left,
        }
        if left:
            result["free_slots"] = last["free_slots"]
            result["in_range"] = last["in_range"]
            result["idle_robots"] = last.get("idle_robots")
        return json.dumps({"ok": True, "result": result}, ensure_ascii=False)

    @server.tool()
    async def craft(
        recipe: str, count: int = 1, quality: str | None = None, wait_seconds: float = 0
    ) -> str:
        """Queue hand crafting using real ingredients and game time. Returns an action ID.

        Set wait_seconds to get the outcome in this same call instead of polling.
        """
        params = locals_to_params(locals())
        return await act("craft", params, params.pop("wait_seconds"))

    @server.tool()
    async def get_action_status(action_id: str | None = None) -> str:
        """Read completion, cancellation or failure of the current or most recent action."""
        return await invoke("action_status", {"action_id": action_id})

    @server.tool()
    async def cancel_action() -> str:
        """Stop the AI character and cancel its current action, returning crafting ingredients."""
        return await invoke("cancel_action")

    @server.tool()
    async def place_entity(
        item: str,
        position: dict[str, float],
        direction: int = 0,
        quality: str = "normal",
        underground_type: Literal["input", "output"] | None = None,
        allow_demolisher_territory: bool = False,
    ) -> str:
        """Build any item.place_result prototype from the AI inventory within normal reach.

        There is no entity whitelist. The engine checks collisions and placement rules.
        Land guarded by a demolisher is refused, unless the player decided to build there.
        For complete layouts, tiles, wires and settings, use native blueprint plans.
        """
        return await invoke("place_entity", locals_to_params(locals()))

    @server.tool()
    async def transfer_items(
        item: str,
        count: int,
        direction: Literal["to_entity", "from_entity"],
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        inventory: str | int | None = None,
        quality: str = "normal",
    ) -> str:
        """Transfer real items to/from a nearby entity.

        For rocket cargo use inventory="rocket_silo_rocket" on the silo.
        Discover inventory indices with inspect_entity. inventory accepts a numeric index
        or a defines.inventory name. No per-entity role whitelist.
        """
        return await invoke("transfer_items", locals_to_params(locals()))

    @server.tool()
    async def configure_entity(
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        recipe: str | None = None,
        rotate: bool = False,
        direction: int | None = None,
        station_name: str | None = None,
        control_parameters: dict[str, Any] | None = None,
        quality: str | None = None,
        slot_limit: int | None = None,
        filters: list[str | dict[str, Any]] | None = None,
        filter_mode: Literal["whitelist", "blacklist"] | None = None,
        splitter_filter: str | None = None,
        splitter_input_priority: Literal["left", "right", "none"] | None = None,
        splitter_output_priority: Literal["left", "right", "none"] | None = None,
        train_limit: int | None = None,
        station_priority: int | None = None,
    ) -> str:
        """Change settings of any own entity on the charted map. No walking or reach needed.

        slot_limit: chest slots that inserters may fill; 0 = none, -1 = no limit.
        filters: item names, or {name,quality,comparator}, for an inserter, loader or storage
        chest. The list replaces all filters; [] clears them and turns inserter filtering off.
        train_limit and station_priority are for train stations: how many trains may head there
        (-1 = no limit), and 0 to 255, where trains prefer the higher number.
        splitter_filter: an item name, or "" to clear. Returns the settings read back.
        Items pushed out by a recipe change return to the character if it is in reach, or drop
        beside the machine, marked for robots to collect.
        """
        return await invoke("configure_entity", locals_to_params(locals()))

    @server.tool()
    async def list_prototypes(
        kind: Literal["entity", "item", "recipe", "technology", "tile"] = "entity",
        query: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> str:
        """Discover installed base, expansion and mod prototypes by name."""
        return await invoke("prototypes", locals_to_params(locals()))

    @server.tool()
    async def list_recipes(
        query: str | None = None, include_locked: bool = False, offset: int = 0, limit: int = 50
    ) -> str:
        """Read real recipe ingredients, products, category, energy and research availability."""
        return await invoke("recipes", locals_to_params(locals()))

    @server.tool()
    async def research(
        start: str | None = None,
        first: bool = False,
        remove: str | None = None,
        technology: str | None = None,
        force: str = "player",
    ) -> str:
        """Read and change the research queue, which holds at most 7 technologies.

        Without arguments: the queue in order, with packs, units left and progress, and all
        technologies that can be queued now, grouped by the packs they need, with their cost in
        units. packs_not_in_labs names packs that no lab holds: such research would stand still.
        unlocked_by_doing lists technologies that need an action in the game instead of labs.
        start queues one at the end, or in front with first=true; that also moves one that is
        already queued. The research it pushes back keeps its progress. remove takes one out,
        with everything queued that depends on it. technology shows one in detail.
        """
        return await invoke("research", locals_to_params(locals()))

    @server.tool()
    async def map_markers(
        place: list[dict[str, Any]] | None = None,
        remove: list[str] | None = None,
        remove_all: bool = False,
        surface: str | None = None,
        force: str = "player",
    ) -> str:
        """Put markers on the map for the player, list them, or take them away.

        Without arguments: all markers placed with this tool. Markers of the player are neither
        shown nor changed. place: up to 100 of {"name":"nest-1","position":{"x":809,"y":682},
        "text":"Nest 1: 13 spawners","icon":"signal-1"}. name is yours, to replace or remove the
        marker later: a second one with the same name replaces the first. icon is the name of an
        item, entity, fluid or signal, such as biter-spawner, tank or signal-1; text or icon is
        required. Only explored land can hold a marker: failed lists the others with the reason.
        remove takes names, remove_all takes away all of ours.
        """
        return await invoke("map_markers", locals_to_params(locals()))

    @server.tool()
    async def demolisher_report(
        surface: str | None = None,
        position: dict[str, float] | None = None,
        area: dict[str, Any] | None = None,
        force: str = "player",
    ) -> str:
        """Show demolishers, the land they guard, and how far around a point it is safe to build.

        Demolishers live on Vulcanus and destroy buildings in their territory. Only explored land
        is known. territories lists each guarded one, nearest first, with its explored bounds and
        its distance from position (default 0, 0). safe_radius is the distance to the nearest
        guarded or unexplored land. area adds a verdict for a building site: guarded, free, or
        partly_unexplored. Once its demolishers are dead, a territory is no longer listed.
        """
        return await invoke("demolisher_report", locals_to_params(locals()))

    @server.tool()
    async def trains(
        train_id: int | None = None,
        surface: str | None = None,
        group: str | None = None,
        schedule: dict[str, Any] | None = None,
        interrupts: list[dict[str, Any]] | None = None,
        manual_mode: bool | None = None,
        go_to_station: int | None = None,
    ) -> str:
        """Read all trains, or change the one with this train_id.

        Shows each train's state, how long it has been in it, cargo, fuel, group and schedule.
        group: trains in one group share schedule and interrupts, so a change to one changes all.
        A train that joins an existing group takes over its schedule; "" leaves the group.
        schedule: {"current":1,"records":[{"station":"Copper mine","wait_conditions":
        [{"type":"full"},{"type":"inactivity","ticks":1800,"compare_type":"or"}]}]}.
        Other wait types: empty, time, item_count.
        interrupts: [{"name":"Refuel","conditions":[{"type":"fuel_item_count_any","condition":
        {"first_signal":{"type":"item","name":"coal"},"comparator":"<","constant":5}}],"targets":
        [{"station":"Refuel","wait_conditions":[{"type":"fuel_full"}]}]}]. [] removes them.
        manual_mode=false starts the train. Give each round trip more station places (the sum of the
        train limits) than trains, or they can all end up waiting for each other.
        """
        return await invoke("trains", locals_to_params(locals()))

    @server.tool()
    async def rail_report(surface: str = "nauvis", area: dict[str, Any] | None = None) -> str:
        """Check a railway: gaps, open ends, signals, stations and stuck trains. Changes nothing.

        problems lists what to fix, worst first: likely gaps between track ends, separate networks,
        signals and stations without track, stations that share a block, stations from which another
        cannot be reached going forward, and trains that are stuck, with the reason.
        open_ends that belong to no gap are fine at the edge of a network.
        """
        return await invoke("rail_report", locals_to_params(locals()))

    @server.tool()
    async def rail_kit(
        kind: Literal["line", "junction", "grid", "block_station", "terminal", "train"],
        origin: dict[str, float],
        direction: Literal["north", "east", "south", "west"] = "north",
        length: int | None = None,
        arms: list[Literal["north", "east", "south", "west"]] | None = None,
        columns: int = 1,
        rows: int = 1,
        exits: list[dict[str, Any]] | None = None,
        roboports: bool = True,
        side: Literal["west", "east"] = "west",
        lanes: int = 1,
        lane_spacing: int = 8,
        station_name: str | None = None,
        station_names: list[str] | None = None,
        train_limit: int = 1,
        equip: Literal["load", "unload"] | None = None,
        equip_side: Literal["left", "right", "both"] = "both",
        inserter: str = "fast-inserter",
        chest: str = "steel-chest",
        wagons: int = 4,
        wagon: str = "cargo-wagon",
        fuel: str = "coal",
        fuel_count: int = 20,
        signal_every: int | None = None,
    ) -> str:
        """Make a tested rail blueprint and the component that places it. Builds nothing.

        Use it instead of drawing rails by hand. Pass the returned component to create_plan, then
        apply_plan. Traffic keeps right. A track pair runs 3 tiles either side of a centre line, and
        origin is a point on that line, in even numbers. Pieces join when their origins line up:
        - line: a pair of `length` tiles from origin towards direction, with signals and big poles.
        - junction: joins 2 to 4 arms at origin and reaches 18 tiles out; a line starts there.
        - grid: columns x rows city blocks of 96 tiles; origin is the centre of the north-west
          junction. exits [{"column":0,"row":0,"side":"north"}] opens a junction (counted from 0)
          for a line. roboports adds 4 for each block.
        - block_station: 1 or 2 lanes in a grid block; origin is that block's north-west junction.
          Both sides can be used. Trains enter and leave without crossing the other track.
        - terminal: the end of a line, where trains stop and turn back. origin is the line's end
          and direction the way arriving trains head. It lies ahead and to the right.
        - train: one locomotive with wagons and fuel. origin is a track position, not the centre
          line, where the front goes: use train_at from a station piece.
        equip adds chests and inserters for every wagon, and one pair that fuels the locomotive from
        a chest. Bring items and power to it yourself. wagons must match the real trains.
        """
        return await invoke("rail_kit", locals_to_params(locals()))

    @server.tool()
    async def blueprint_catalog(
        ref: str | None = None,
        query: str | None = None,
        recursive: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> str:
        """Browse player/game libraries, nested books, inventory and captured blueprints.

        Returned references identify exact records. Search RAILS or a project label with query.
        Original library records are never modified.
        """
        return await invoke("blueprint_catalog", locals_to_params(locals()))

    @server.tool()
    async def capture_blueprint(
        surface: str,
        area: dict[str, Any],
        label: str = "Captured layout",
        include_tiles: bool = False,
        include_trains: bool = False,
    ) -> str:
        """Capture a layout, including sandbox surfaces, with native blueprint settings."""
        return await invoke("blueprint_capture", locals_to_params(locals()))

    @server.tool()
    async def import_blueprint(data: str) -> str:
        """Import an exported blueprint or nested book into bridge-owned storage."""
        return await invoke("blueprint_import", {"data": data})

    @server.tool()
    async def export_blueprint(ref: str) -> str:
        """Export an exact blueprint or book record as a standard Factorio string."""
        return await invoke("blueprint_export", {"ref": ref})

    @server.tool()
    async def inspect_blueprint(ref: str, include_entities: bool = False) -> str:
        """Read footprint, quantities, stations, grid snapping and optional full native entities."""
        return await invoke("blueprint_inspect", locals_to_params(locals()))

    @server.tool()
    async def find_sites(
        ref: str,
        surface: str,
        area: dict[str, Any],
        direction: int = 0,
        step: int = 32,
        allow_resources: bool = False,
        offset: int = 0,
        limit: int = 200,
    ) -> str:
        """Find candidate footprints without existing structures, water or cliffs.

        This is terrain screening. Plan rail approaches, grid alignment, utilities and future
        expansion separately from the returned footprints, using the user's blueprint standards.
        """
        return await invoke("find_sites", locals_to_params(locals()))

    @server.tool()
    async def create_plan(
        surface: str, components: list[dict[str, Any]], label: str = "Construction plan"
    ) -> str:
        """Freeze an ordered plan of native blueprints without building anything.

        Each component is {ref,position:{x,y},direction:0|4|8|12,label?}.
        position is where the centre of the blueprint goes. Returned bounds show the real footprint
        (within one tile when a side has an odd length, or for grid-aligned blueprints).
        Include factory blocks, stations, signals and rail book segments in one plan.
        """
        return await invoke("plan_create", locals_to_params(locals()))

    @server.tool()
    async def inspect_plan(plan_id: str) -> str:
        """Read a persistent construction plan and its application state."""
        return await invoke("plan_inspect", {"plan_id": plan_id})

    @server.tool()
    async def preview_plan(plan_id: str, seconds: int = 60) -> str:
        """Draw temporary footprint overlays. Does not create ghosts or start robot construction."""
        return await invoke("plan_preview", locals_to_params(locals()))

    @server.tool()
    async def apply_plan(
        plan_id: str,
        mode: Literal["ghosts"],
        clear_nature: bool = False,
        allow_demolisher_territory: bool = False,
    ) -> str:
        """Place a plan as native ghosts. Supplied construction robots can build them immediately.

        Use only when the assigned task authorizes placing ghosts. Real construction uses the
        existing factory's normal materials.
        clear_nature=false: a component with any blocked piece is not placed.
        clear_nature=true: trees and rocks in the way are marked for robots to remove, and
        everything that can be placed is placed. Buildings are never removed. Always read
        not_placed_count and not_placed: they list pieces that got no ghost, and why.
        New electric poles are wired to each other and to poles in reach. power tells the wires
        added; a warning there means that some of them reach no powered pole.
        Land guarded by a demolisher is refused; see demolisher_report. Set
        allow_demolisher_territory only if the player decided to build there.
        """
        return await invoke("plan_apply", locals_to_params(locals()))

    @server.tool()
    async def wire_poles(
        area: dict[str, Any], surface: str | None = None, dry_run: bool = False
    ) -> str:
        """Connect the electric poles in an area to each other and to poles in reach around it.

        Repairs poles that robots built without wires. It adds only the wires needed to make one
        network, shortest first, at any distance from the character, and also works on ghosts.
        Networks on two sides of a power switch stay apart. all_powered=false means that some poles
        still have no power right now, mostly because a gap is too wide: separate lists them.
        dry_run=true changes nothing.
        """
        return await invoke("wire_poles", locals_to_params(locals()))

    @server.tool()
    async def robot_deconstruct(
        area: dict[str, Any] | None = None,
        names: list[str] | None = None,
        types: list[str] | None = None,
        nature: bool = False,
        unit_numbers: list[int] | None = None,
        positions: list[dict[str, float]] | None = None,
        surface: str | None = None,
        cancel: bool = False,
        dry_run: bool = False,
    ) -> str:
        """Mark entities for construction robots to remove. No walking needed.

        Pick targets by unit_numbers, by positions (optionally limited to names), or by an area
        with names, types or nature=true (trees and rocks). Robots carry everything, including
        chest contents, to storage. Use dry_run first for an area: it only counts.
        cancel=true removes the marks. outside_robot_range counts targets no robot can reach.
        """
        return await invoke("robot_deconstruct", locals_to_params(locals()))

    @server.tool()
    async def robot_upgrade(
        upgrade_to: str | None = None,
        area: dict[str, Any] | None = None,
        names: list[str] | None = None,
        unit_numbers: list[int] | None = None,
        surface: str | None = None,
        cancel: bool = False,
        dry_run: bool = False,
    ) -> str:
        """Mark entities for robots to swap in place, such as stone-furnace to steel-furnace.

        Pick targets by unit_numbers, or by an area with names. Direction, recipe and contents
        are kept by the game. Compare item_in_network with marked before waiting.
        """
        return await invoke("robot_upgrade", locals_to_params(locals()))

    @server.tool()
    async def robot_modules(
        modules: list[str | dict[str, Any]] | None = None,
        area: dict[str, Any] | None = None,
        names: list[str] | None = None,
        types: list[str] | None = None,
        unit_numbers: list[int] | None = None,
        positions: list[dict[str, float]] | None = None,
        surface: str | None = None,
        replace: bool = True,
        cancel: bool = False,
        dry_run: bool = False,
    ) -> str:
        """Have robots put modules into labs, machines, drills, silos or beacons. No walking needed.

        modules is the layout every target should end up with: ["productivity-module"] fills all
        slots, [{"name": "speed-module", "count": 1}, "productivity-module"] mixes them, and []
        takes all modules out. Slots that are already right are left alone. replace=false only
        fills empty slots. Old modules fly to storage, arriving shortly after the wait is done.
        Pick targets by unit_numbers, positions, or an area with names or types, such as
        types=["lab"]. cancel=true drops pending module requests. Compare to_insert with
        in_network before waiting, then use wait_for with condition="construction". refused
        lists machines whose recipe or type forbids the module.
        """
        return await invoke("robot_modules", locals_to_params(locals()))

    batchable = {
        tool.__name__: arguments_model(tool)
        for tool in (
            configure_entity,
            transfer_items,
            place_entity,
            robot_deconstruct,
            robot_upgrade,
            robot_modules,
        )
    }

    @server.tool()
    async def batch(
        steps: list[dict[str, Any]], stop_on_error: bool = False, verbose: bool = False
    ) -> str:
        """Run many quick changes in one call. Use this whenever there are two or more.

        Each step is {"tool": ..., "args": {...}}, with the same args as that tool. Tools:
        configure_entity, transfer_items, place_entity, robot_deconstruct, robot_upgrade,
        robot_modules.
        Add "each": [{...}, ...] to repeat a step with a few args changed, for example
        {"tool": "configure_entity", "args": {"slot_limit": 2},
         "each": [{"unit_number": 11}, {"unit_number": 12}]}.
        All arguments are checked first; if any is wrong, nothing runs. Steps then run in order,
        at most 200 counting every "each" entry. A step the game refuses is listed in failed and
        the rest still run, unless stop_on_error. Finished steps are not undone. Step numbers in
        the answer count "each" entries one by one. verbose also returns the settings read back.
        transfer_items and place_entity still need the character within reach, so walk first.
        """
        params = {"steps": expand_steps(steps, batchable), "stop_on_error": stop_on_error}
        return await invoke("batch", {**params, "verbose": verbose})

    @server.tool()
    async def construction_status(
        area: dict[str, Any] | None = None, surface: str | None = None
    ) -> str:
        """Count unfinished robot work and explain what holds it up.

        Lists ghosts, removals, upgrades and item deliveries left, missing items per robot
        network, robot counts, and targets outside robot range. Without an area it covers the
        whole surface.
        """
        return await invoke("construction_status", locals_to_params(locals()))

    @server.tool()
    async def wait_for(
        condition: Literal[
            "action", "construction", "items", "rocket_ready", "platform_at", "agent_arrived"
        ],
        timeout_seconds: float = 120,
        stall_seconds: float = 60,
        action_id: str | None = None,
        area: dict[str, Any] | None = None,
        surface: str | None = None,
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        item: str | None = None,
        count: int = 1,
        platform: str | int | None = None,
        location: str | None = None,
    ) -> str:
        """Wait inside this one call instead of polling. Game time keeps running.

        action: the character's current walk, craft or mining job (or action_id) has ended.
        construction: robots finished all ghosts, removals and upgrades in area. Give an area.
        items: an entity holds at least count of item. Pick it by unit_number or position.
        rocket_ready: a silo, picked by unit_number or position, has a rocket ready.
        platform_at: the platform stands at location, such as "vulcanus".
        agent_arrived: the travelling character has left its pod, on a platform or a planet.
        Returns reason: done, stalled (no progress for stall_seconds) or timeout, with the last
        status. Construction that did not finish also returns why. timeout_seconds is at most 600.
        """
        if condition == "action":
            result = await wait_action(action_id, timeout_seconds)
        elif condition == "construction":
            if not area:
                raise ToolError("Give the area to wait for")
            where = {"area": area, "surface": surface}
            reason, value, waited = await poll(
                lambda: read("construction_status", {**where, "brief": True}),
                lambda v: v["remaining"] == 0,
                lambda v: v["remaining"],
                timeout_seconds,
                stall_seconds,
                2,
            )
            if reason != "done":
                value = await read("construction_status", where)
            result = {"reason": reason, "waited_seconds": round(waited, 1), "status": value}
        elif condition == "rocket_ready":
            silo = {
                "unit_number": unit_number,
                "name": name,
                "position": position,
                "surface": surface,
            }
            reason, value, waited = await poll(
                lambda: read("silo_status", silo),
                lambda v: v["ready"],
                lambda v: (v["status"], v["parts"]),
                timeout_seconds,
                stall_seconds,
                2,
            )
            result = {"reason": reason, "waited_seconds": round(waited, 1), "status": value}
        elif condition == "platform_at":
            if platform is None or not location:
                raise ToolError("Give the platform and the location to wait for")
            reason, value, waited = await poll(
                lambda: read("space_status", {"platform": platform, "brief": True}),
                lambda v: v["platforms"][0].get("at") == location,
                lambda v: (v["platforms"][0]["state"], str(v["platforms"][0].get("travelling"))),
                timeout_seconds,
                stall_seconds,
                2,
            )
            value = value["platforms"][0]
            result = {"reason": reason, "waited_seconds": round(waited, 1), "status": value}
        elif condition == "agent_arrived":
            reason, value, waited = await poll(
                lambda: read("space_status", {"brief": True}),
                lambda v: v["agent"]["alive"] and v["agent"].get("inside") != "cargo_pod",
                lambda v: (v["agent"].get("surface"), v["agent"].get("inside")),
                timeout_seconds,
                None,
                1,
            )
            value = value["agent"]
            result = {"reason": reason, "waited_seconds": round(waited, 1), "status": value}
        else:
            if not item:
                raise ToolError("Give the item to wait for")
            target = {
                "unit_number": unit_number,
                "name": name,
                "position": position,
                "surface": surface,
                "item": item,
            }
            reason, value, waited = await poll(
                lambda: read("item_count", target),
                lambda v: v["count"] >= count,
                lambda v: v["count"],
                timeout_seconds,
                stall_seconds,
                2,
            )
            result = {"reason": reason, "waited_seconds": round(waited, 1), "status": value}
        return json.dumps({"ok": True, "result": result}, ensure_ascii=False)

    @server.tool()
    async def space_status(platform: str | int | None = None, brief: bool = False) -> str:
        """Show space platforms, silos, landing pads and where the AI character is travelling.

        Platforms show location or progress, route, cargo, requests, thruster fuel and damage.
        brief=true returns only the character and where each platform is.
        """
        return await invoke("space_status", locals_to_params(locals()))

    @server.tool()
    async def create_platform(
        name: str, planet: str = "nauvis", starter_pack: str = "space-platform-starter-pack"
    ) -> str:
        """Create a space platform in orbit. It stays empty until a rocket brings its starter pack.

        Use only when the assigned task asks for a new platform and for launching its starter
        pack: while a platform waits, the game launches the pack by itself once it is loaded
        into a ready rocket.
        """
        return await invoke("create_platform", locals_to_params(locals()))

    @server.tool()
    async def launch_rocket(
        platform: str | int,
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        board: bool = False,
        allow_empty: bool = False,
    ) -> str:
        """Launch a finished rocket from a silo to a platform in orbit of the same planet.

        This uses up a rocket and cannot be undone. Use only when the assigned task explicitly
        says to launch. Load cargo first with transfer_items, inventory="rocket_silo_rocket".
        Overloaded rockets are refused. The first rocket to a new platform must carry its
        starter pack. board=true also sends the AI character: it must stand next to the silo
        with an empty inventory, and cannot work on Nauvis until it returns. Check first that it
        has a way back.
        """
        return await invoke("launch_rocket", locals_to_params(locals()))

    @server.tool()
    async def drop_from_platform(
        platform: str | int,
        items: list[dict[str, Any]] | None = None,
        agent: bool = False,
        position: dict[str, float] | None = None,
        exact: bool = False,
        allow_demolisher_territory: bool = False,
    ) -> str:
        """Send one cargo pod from a platform down to the planet below it.

        items: [{name, count, quality?}] from the hub; one pod takes what fits, and left tells
        what stayed. agent=true sends the AI character down as well. Without a position the pod
        goes to a landing pad if there is one. Use only when the assigned task calls for it.
        Regular deliveries are better set up with set_cargo_requests on a landing pad.
        A position on explored land that a demolisher guards is refused; see demolisher_report.
        """
        return await invoke("drop_from_platform", locals_to_params(locals()))

    @server.tool()
    async def set_platform_route(
        platform: str | int,
        stops: list[dict[str, Any]] | None = None,
        go_to_stop: int | None = None,
        paused: bool | None = None,
    ) -> str:
        """Set a platform's repeating route, jump to a stop, or pause and resume it.

        stops replaces the whole route: [{location, wait: [conditions], allows_unloading?}], and
        [] clears it. Conditions: {type: "time" or "inactivity", seconds}, {type: "item_count" or
        "fluid_count", name, comparator, count}, {type: "request_satisfied" or
        "request_not_satisfied", name}, {type: "any_planet_import_zero", planet?}, and
        "all_requests_satisfied", "any_request_not_satisfied", "any_request_zero", "full",
        "empty", "not_empty", "passenger_present", "passenger_not_present". Add compare: "or" to
        a condition; the default is "and". Stops count from 1. Set the route with paused=true,
        check fuel, ammunition and power, then resume.
        """
        return await invoke("set_platform_route", locals_to_params(locals()))

    @server.tool()
    async def set_cargo_requests(
        platform: str | int | None = None,
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        requests: list[dict[str, Any]] | None = None,
        automatic_requests: bool | None = None,
        request_construction_materials: bool | None = None,
        provide_to_platforms: bool | None = None,
        trash_unrequested: bool | None = None,
    ) -> str:
        """Set what a platform hub, cargo landing pad or requester chest asks for.

        requests replaces the entity's own list: [{item, min, max?, quality?, import_from?,
        minimum_delivery?}]; [] clears it. import_from names the planet a platform loads from.
        A landing pad's requests are delivered by platforms in orbit that hold the items.
        automatic_requests (silo): logistic robots load what platforms in orbit ask for.
        request_construction_materials and provide_to_platforms belong to a platform hub.
        """
        return await invoke("set_cargo_requests", locals_to_params(locals()))

    @server.tool()
    async def shoot_at(position: dict[str, float], seconds: float = 2) -> str:
        """Aim/shoot for a bounded duration with real weapons/ammo; executed per tick by the mod.

        This primitive does not establish reliable autonomous combat or tactical threat response.
        """
        return await invoke("shoot_at", locals_to_params(locals()))

    @server.tool()
    async def execute_lua(code: str) -> str:
        """Run explicit administrative Lua for advanced game/mod capabilities not covered above.

        Use rcon.print(helpers.table_to_json(...)) to return data. Obtain the independent character
        through remote.call('factorio_llm_use','get_agent'). This has full game scripting power:
        use the specific tools for ordinary gameplay and respect the user's task scope.
        """
        return await asyncio.to_thread(bridge.lua, code)

    return server


def locals_to_params(values: dict[str, Any]) -> dict[str, Any]:
    # locals() also holds the enclosing helpers a tool uses, such as invoke or act.
    return {name: value for name, value in values.items() if not callable(value)}


def main() -> None:
    password = os.environ.get("FACTORIO_RCON_PASSWORD", "")
    password_file = os.environ.get("FACTORIO_RCON_PASSWORD_FILE")
    if not password and password_file:
        password = Path(password_file).read_text(encoding="utf-8-sig").strip()
    bridge = Bridge(
        password,
        os.environ.get("FACTORIO_RCON_HOST", "127.0.0.1"),
        int(os.environ.get("FACTORIO_RCON_PORT", "27075")),
    )
    stop = threading.Event()

    def heartbeat() -> None:
        while not stop.wait(2):
            try:
                bridge.call("ping")
            except (OSError, RuntimeError):
                pass

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        create_server(bridge).run()
    finally:
        stop.set()


if __name__ == "__main__":
    main()
