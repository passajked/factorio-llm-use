-- Rockets, space platforms and cargo, with the same rules a player has: real rockets and cargo
-- pods, real items, weight limits, and platforms that must be in orbit where cargo moves.
local world = require("lib.world")
local territory = require("lib.territory")
local M = {operations = {}}

local SILO_STATUS, PLATFORM_STATE = {}, {}
for name, value in pairs(defines.rocket_silo_status) do SILO_STATUS[value] = name end
for name, value in pairs(defines.space_platform_state) do PLATFORM_STATE[value] = name end

local function own_force(s, p)
  local name = p.force or (s.agent and s.agent.valid and s.agent.force.name) or "player"
  return assert(game.forces[name], "Unknown force")
end

local function safe(fn)
  local ok, value = pcall(fn)
  if ok then return value end
end

local function find_platform(force, id)
  assert(id ~= nil, "platform is required: its index or name")
  local found
  for _, platform in pairs(force.platforms) do
    if platform.valid and (platform.index == id or platform.name == id) then
      assert(not found, "More than one platform is called " .. tostring(id) .. "; use its index")
      found = platform
    end
  end
  return assert(found, "Unknown platform: " .. tostring(id))
end

local function location_name(platform)
  return platform.space_location and platform.space_location.name or nil
end

local function check_location(force, name)
  assert(prototypes.space_location[name or ""], "Unknown planet or space location: " .. tostring(name))
  assert(force.is_space_location_unlocked(name), name .. " is not unlocked yet")
end

local function contents(inventory)
  local list = inventory and inventory.get_contents() or {}
  table.sort(list, function(a, b) return a.count > b.count end)
  return list
end

local function rocket_cargo(silo)
  return silo.get_inventory(defines.inventory.rocket_silo_rocket)
end

local function sections(entity)
  local all = entity.get_logistic_sections()
  return assert(all, entity.name .. " takes no cargo requests")
end

local function requests(entity)
  local all, list = safe(function() return entity.get_logistic_sections() end), {}
  if not all then return nil end
  for _, section in pairs(all.sections) do
    for _, filter in pairs(section.filters) do
      local value = filter.value
      if value then
        list[#list + 1] = {
          item = type(value) == "string" and value or value.name,
          min = filter.min, max = filter.max, import_from = filter.import_from and filter.import_from.name or nil,
          section = section.index, active = section.active, by_game = not section.is_manual or nil}
      end
    end
  end
  return list
end

-- The AI character is a plain character without a player. While it travels, the game may hand it
-- to a pod or a hub, so this looks in all of them. Nothing is created or moved here.
local function riding(s)
  local a = s.agent
  if not (a and a.valid) then return nil end
  local pod = safe(function() return a.cargo_pod end)
  if pod and pod.valid then return "cargo_pod", pod end
  local hub = safe(function() return a.hub end)
  if hub and hub.valid then return "platform_hub", hub end
end

local function same_character(s, entity)
  return entity and entity.valid and entity.type == "character" and not entity.player
    and (entity.unit_number == s.trip.unit_number or entity.name_tag == "LLM engineer")
end

-- Called for every pod that departs or lands: keep hold of the character riding in it.
function M.pod_event(s, event)
  if not s.trip then return end
  local pod = event.cargo_pod
  if not (pod and pod.valid) then return end
  local passenger = safe(function() return pod.get_passenger() end)
  if passenger and passenger.object_name == "LuaEntity" and same_character(s, passenger) then
    s.agent = passenger
    s.trip.unit_number, s.trip.pod, s.trip.last_surface = passenger.unit_number, pod, pod.surface.name
  end
end

function M.refind(s)
  if not s.trip or (s.agent and s.agent.valid) then return end
  local pod = s.trip.pod
  if pod and pod.valid then
    local passenger = safe(function() return pod.get_passenger() end)
    if passenger and passenger.object_name == "LuaEntity" and same_character(s, passenger) then
      s.agent = passenger
      return
    end
  end
  for _, surface in pairs(game.surfaces) do
    for _, entity in pairs(surface.find_entities_filtered{type = "character"}) do
      if same_character(s, entity) then
        s.agent, s.trip.unit_number = entity, entity.unit_number
        return
      end
    end
  end
end

function M.whereabouts(s)
  M.refind(s)
  local a = s.agent
  if not (a and a.valid) then
    return {alive = false, trip = s.trip and {to = s.trip.to, last_surface = s.trip.last_surface} or nil,
            note = s.trip and "The character cannot be found while travelling" or "AI character is absent or dead"}
  end
  local kind, holder = riding(s)
  if not kind and s.trip and game.tick - s.trip.tick > 600 then s.trip = nil end
  return {alive = true, surface = a.surface.name, position = a.position, inside = kind,
          platform = kind == "platform_hub" and holder.surface.platform and holder.surface.platform.name or nil,
          travelling_to = s.trip and s.trip.to or nil}
end

local function describe_platform(platform, brief)
  local hub = platform.hub
  local row = {index = platform.index, name = platform.name, state = PLATFORM_STATE[platform.state],
               at = location_name(platform), paused = platform.paused, built = hub ~= nil and hub.valid,
               surface = platform.surface and platform.surface.name or nil}
  local connection = platform.space_connection
  if connection then
    row.travelling = {from = connection.from.name, to = connection.to.name,
                      progress = platform.distance, speed = platform.speed}
  end
  if brief or not row.built then return row end
  row.hub = {unit_number = hub.unit_number, position = hub.position, health = hub.health}
  row.weight_tons = math.floor(platform.weight / 1000 + 0.5) / 1000  -- weights are in grams
  row.damaged_tiles = #platform.damaged_tiles
  row.cargo = contents(hub.get_inventory(defines.inventory.hub_main))
  row.requests = requests(hub)
  local schedule = platform.schedule
  if schedule then
    row.schedule = {current = schedule.current, stops = {}}
    for i, record in pairs(schedule.records) do
      row.schedule.stops[i] = {location = record.station, wait = record.wait_conditions}
    end
  end
  local thrusters = platform.surface.find_entities_filtered{type = "thruster"}
  if #thrusters > 0 then
    row.thrusters = {count = #thrusters, statuses = {}, fluids = {}}
    for _, thruster in pairs(thrusters) do
      local status = world.status(thruster) or "unknown"
      row.thrusters.statuses[status] = (row.thrusters.statuses[status] or 0) + 1
      for name, amount in pairs(safe(function() return thruster.get_fluid_contents() end) or {}) do
        row.thrusters.fluids[name] = (row.thrusters.fluids[name] or 0) + amount
      end
    end
  end
  return row
end

local function describe_silo(s, silo)
  world.remember(s, silo)
  local cargo = rocket_cargo(silo)
  return {unit_number = silo.unit_number, surface = silo.surface.name, position = silo.position,
          status = SILO_STATUS[silo.rocket_silo_status], parts = silo.rocket_parts,
          parts_needed = silo.prototype.rocket_parts_required,
          ready = silo.rocket_silo_status == defines.rocket_silo_status.rocket_ready,
          cargo = contents(cargo), cargo_weight = cargo and cargo.weight or nil,
          max_weight = cargo and safe(function() return cargo.max_weight end) or nil,
          automatic_requests = silo.use_transitional_requests}
end

M.operations.space_status = function(s, p)
  local force = own_force(s, p)
  local result = {agent = M.whereabouts(s), platforms = {}, silos = {}, landing_pads = {}, unlocked = {},
                  platforms_unlocked = force.is_space_platforms_unlocked()}
  for name in pairs(prototypes.space_location) do
    if force.is_space_location_unlocked(name) then
      result.unlocked[#result.unlocked + 1] = name
    end
  end
  table.sort(result.unlocked)
  if p.platform ~= nil then
    result.platforms[1] = describe_platform(find_platform(force, p.platform), p.brief)
  else
    for _, platform in pairs(force.platforms) do
      if platform.valid then result.platforms[#result.platforms + 1] = describe_platform(platform, p.brief) end
    end
  end
  if p.brief then return result end
  for _, platform in pairs(force.platforms) do
    if platform.valid and platform.hub then world.remember(s, platform.hub) end
  end
  for _, surface in pairs(game.surfaces) do
    if not surface.platform then
      for _, silo in pairs(surface.find_entities_filtered{type = "rocket-silo", force = force}) do
        result.silos[#result.silos + 1] = describe_silo(s, silo)
      end
      for _, pad in pairs(surface.find_entities_filtered{type = "cargo-landing-pad", force = force}) do
        world.remember(s, pad)
        result.landing_pads[#result.landing_pads + 1] = {unit_number = pad.unit_number, surface = surface.name,
          position = pad.position, requests = requests(pad),
          cargo = contents(pad.get_inventory(defines.inventory.cargo_landing_pad_main))}
      end
    end
  end
  return result
end

M.operations.silo_status = function(s, p)
  local silo = world.locate(s, p)
  assert(silo.type == "rocket-silo", "Target is not a rocket silo")
  return describe_silo(s, silo)
end

-- Same as "Create new space platform" in the game: it waits in orbit for its starter pack.
M.operations.create_platform = function(s, p)
  local force = own_force(s, p)
  assert(force.is_space_platforms_unlocked(), "Space platforms are not unlocked yet")
  assert(type(p.name) == "string" and p.name ~= "", "A platform name is required")
  for _, platform in pairs(force.platforms) do
    assert(platform.name ~= p.name, "A platform with this name exists already")
  end
  check_location(force, p.planet)
  assert(prototypes.item[p.starter_pack or ""], "Unknown starter pack item")
  local platform = assert(force.create_space_platform{name = p.name, planet = p.planet,
    starter_pack = {name = p.starter_pack, quality = "normal"}}, "The game refused to create this platform")
  return describe_platform(platform, true)
end

local function not_travelling(s)
  local kind = riding(s)
  assert(not kind, "The AI character is inside a " .. tostring(kind))
end

local function ready_to_board(s, silo)
  local a = world.character(s)
  not_travelling(s)
  assert(not s.action, "Another action is running; inspect or cancel it first")
  assert(a.surface == silo.surface and a.can_reach_entity(silo), "Walk next to the silo first")
  assert(a.get_main_inventory().is_empty(),
    "A traveller's inventory must be empty: put everything in a chest or in the rocket first")
  assert(not a.crafting_queue or #a.crafting_queue == 0, "Hand crafting is still running")
  return a
end

M.operations.launch_rocket = function(s, p)
  local force = own_force(s, p)
  local silo = world.locate(s, p)
  assert(silo.type == "rocket-silo" and silo.force == force, "Target is not an own rocket silo")
  local platform = find_platform(force, p.platform)
  if not platform.hub and platform.state == defines.space_platform_state.starter_pack_on_the_way then
    return {launched = true, automatic = true, platform = platform.name,
            note = "The game launched the starter pack by itself as soon as it was loaded"}
  end
  assert(silo.rocket_silo_status == defines.rocket_silo_status.rocket_ready,
    "No rocket is ready: " .. tostring(SILO_STATUS[silo.rocket_silo_status]))
  local planet = silo.surface.planet and silo.surface.planet.name
  assert(planet and location_name(platform) == planet,
    "The platform is not in orbit here; it is at " .. tostring(location_name(platform) or "no planet"))
  local cargo = assert(rocket_cargo(silo), "The rocket has no cargo space")
  local limit = safe(function() return cargo.max_weight end)
  assert(not limit or cargo.weight <= limit, "The rocket is overloaded: " .. cargo.weight .. " of " .. tostring(limit))

  local destination
  if platform.hub then
    destination = {type = defines.cargo_destination.station, station = platform.hub}
  else
    local pack = platform.starter_pack
    local name = pack and (type(pack.name) == "string" and pack.name or pack.name.name)
    assert(name and cargo.get_item_count(name) > 0,
      "This platform still waits for its starter pack; put " .. tostring(name) .. " in the rocket")
    assert(not p.board, "The platform has no hub yet, so nobody can travel there")
    destination = {type = defines.cargo_destination.space_platform, space_platform = platform}
  end
  if not p.board then assert(p.allow_empty or not cargo.is_empty(), "The rocket is empty") end

  local passenger = p.board and ready_to_board(s, silo) or nil
  local sent = contents(cargo)
  if passenger then
    s.trip = {to = platform.name, unit_number = passenger.unit_number, tick = game.tick,
              last_surface = silo.surface.name}
  end
  local launched = silo.launch_rocket(destination, passenger)
  if not launched then
    if passenger then s.trip = nil end
    error("The game refused this launch", 0)
  end
  return {launched = true, platform = platform.name, cargo = sent, passenger = passenger ~= nil}
end

local function in_pod(pod, character)
  if safe(function() return pod.get_passenger() end) then return true end
  local own = safe(function() return character.cargo_pod end)
  return own ~= nil and own == pod
end

-- The game does not move a character from the hub straight into a pod, so it leaves the hub first.
local function enter_pod(pod, character)
  pod.set_passenger(character)
  if in_pod(pod, character) then return "from the hub" end
  safe(function() return character.set_driving(false, true) end)
  if safe(function() return character.hub end) then safe(function() character.driving = false end) end
  assert(character.valid, "The character was lost while leaving the hub")
  pod.set_passenger(character)
  if in_pod(pod, character) then return "after leaving the hub" end
  error("The game did not let the character enter the pod; it is "
    .. (safe(function() return character.hub end) and "still in the hub" or "standing on the platform"), 0)
end

-- Drops cargo, and the character if asked, from a platform to the planet below it. Uses the
-- hub's own hatches; one pod takes only what fits in it.
M.operations.drop_from_platform = function(s, p)
  local force = own_force(s, p)
  local platform = find_platform(force, p.platform)
  local hub = assert(platform.hub, "The platform has no hub")
  local at = assert(location_name(platform), "The platform is between planets")
  local planet = assert(game.planets[at], at .. " has no surface to land on")
  check_location(force, at)
  local passenger
  if p.agent then
    local kind, holder = riding(s)
    assert(kind == "platform_hub" and holder == hub
      or (s.agent and s.agent.valid and s.agent.surface == platform.surface),
      "The AI character is not on this platform")
    assert(not s.action, "Another action is running; inspect or cancel it first")
    passenger = s.agent
  end
  assert(passenger or (p.items and #p.items > 0), "Give items to drop, or agent=true")
  local store = hub.get_inventory(defines.inventory.hub_main)
  for _, item in ipairs(p.items or {}) do
    assert(prototypes.item[item.name or ""], "Unknown item: " .. tostring(item.name))
    assert(type(item.count) == "number" and item.count > 0 and item.count % 1 == 0, "Invalid count")
    local have = store.get_item_count{name = item.name, quality = item.quality or "normal"}
    assert(have >= item.count, "The hub holds only " .. have .. " " .. item.name)
  end
  local hatch
  for _, candidate in pairs(hub.cargo_hatches) do
    if candidate.is_output_compatible and not candidate.busy and not candidate.reserved then
      hatch = candidate break
    end
  end
  assert(hatch, "All cargo hatches are busy; try again in a few seconds")
  local surface = planet.surface or planet.create_surface()
  if p.position then territory.refuse_at(force, surface, p.position, p.allow_demolisher_territory) end

  local pod = hatch.create_cargo_pod()
  local dropped, boarded = {}, nil
  local ok, reason = pcall(function()
    local hold = assert(pod.get_inventory(defines.inventory.cargo_unit), "The pod has no cargo space")
    for _, item in ipairs(p.items or {}) do
      local quality = item.quality or "normal"
      local placed = hold.insert{name = item.name, quality = quality, count = item.count}
      if placed > 0 then
        store.remove{name = item.name, quality = quality, count = placed}
        dropped[#dropped + 1] = {name = item.name, quality = quality, count = placed,
                                 left = item.count > placed and item.count - placed or nil}
      end
    end
    assert(passenger or #dropped > 0, "Nothing fits in a cargo pod")
    if passenger then
      s.trip = {to = at, unit_number = passenger.unit_number, tick = game.tick,
                last_surface = platform.surface.name, pod = pod}
      boarded = enter_pod(pod, passenger)
    end
    pod.cargo_pod_destination = {type = defines.cargo_destination.surface, surface = surface,
      position = p.position, land_at_exact_position = p.position and p.exact or nil}
  end)
  if not ok then
    if pod.valid then
      if passenger then pcall(function() pod.set_passenger(nil) end) end
      for _, item in ipairs(dropped) do
        store.insert{name = item.name, quality = item.quality, count = item.count}
      end
      pod.destroy()
    end
    if passenger then s.trip = nil end
    error(tostring(reason), 0)
  end
  return {planet = at, surface = surface.name, dropped = dropped, passenger = passenger ~= nil,
          boarded = boarded,
          note = "Without a position, cargo goes to a landing pad if there is one. Otherwise look for the pod's container."}
end

local COMPARATORS = {["<"] = true, [">"] = true, ["="] = true, ["≥"] = true, ["≤"] = true, ["≠"] = true}
local COMPARATOR_ALIAS = {[">="] = "≥", ["<="] = "≤", ["!="] = "≠"}
local SIMPLE_WAITS = {full = true, empty = true, not_empty = true, all_requests_satisfied = true,
  any_request_not_satisfied = true, any_request_zero = true, passenger_present = true, passenger_not_present = true}

local function wait_condition(force, wait)
  local result = {type = wait.type, compare_type = wait.compare or "and"}
  assert(result.compare_type == "and" or result.compare_type == "or", "compare must be and / or")
  if wait.type == "time" or wait.type == "inactivity" then
    assert(type(wait.seconds) == "number" and wait.seconds > 0, wait.type .. " needs seconds")
    result.ticks = math.floor(wait.seconds * 60)
  elseif wait.type == "item_count" or wait.type == "fluid_count" then
    local kind = wait.type == "item_count" and "item" or "fluid"
    assert(prototypes[kind][wait.name or ""], "Unknown " .. kind .. ": " .. tostring(wait.name))
    local comparator = COMPARATOR_ALIAS[wait.comparator] or wait.comparator or "≥"
    assert(COMPARATORS[comparator], "Unknown comparator")
    assert(type(wait.count) == "number", wait.type .. " needs count")
    result.condition = {first_signal = {type = kind, name = wait.name}, comparator = comparator, constant = wait.count}
  elseif wait.type == "request_satisfied" or wait.type == "request_not_satisfied" then
    assert(prototypes.item[wait.name or ""], "Unknown item: " .. tostring(wait.name))
    result.condition = {name = wait.name, quality = wait.quality or "normal"}
  elseif wait.type == "any_planet_import_zero" then
    if wait.planet then check_location(force, wait.planet) end
    result.planet = wait.planet
  else assert(SIMPLE_WAITS[wait.type], "Unknown wait type: " .. tostring(wait.type)) end
  return result
end

M.operations.set_platform_route = function(s, p)
  local force = own_force(s, p)
  local platform = find_platform(force, p.platform)
  assert(p.stops or p.paused ~= nil or p.go_to_stop, "Give stops, go_to_stop or paused")
  local records
  if p.stops then
    records = {}
    for i, stop in ipairs(p.stops) do
      check_location(force, stop.location)
      local waits = {}
      for j, wait in ipairs(stop.wait or {}) do waits[j] = wait_condition(force, wait) end
      records[i] = {station = stop.location, wait_conditions = waits,
                    allows_unloading = stop.allows_unloading ~= false}
    end
  end
  local old = platform.schedule
  local count = records and #records or (old and #old.records or 0)
  local current = p.go_to_stop or (records and 1) or nil
  if current then assert(count == 0 or (current >= 1 and current <= count), "go_to_stop is not one of the stops") end
  if records then
    if #records == 0 then platform.schedule = nil
    else platform.schedule = {current = current, records = records} end
  elseif current then platform.schedule = {current = current, records = assert(old, "No route yet").records} end
  if p.paused ~= nil then platform.paused = p.paused end
  return describe_platform(platform, false)
end

-- Requests on platform hubs, landing pads, requester chests and other entities that take them.
M.operations.set_cargo_requests = function(s, p)
  local force = own_force(s, p)
  local entity
  if p.platform ~= nil then entity = assert(find_platform(force, p.platform).hub, "The platform has no hub")
  else entity = world.locate(s, p) end
  world.remember(s, entity)
  assert(entity.force == force, "Cannot configure another force's entity")
  local hub, silo = entity.type == "space-platform-hub", entity.type == "rocket-silo"
  if p.automatic_requests ~= nil then assert(silo, "automatic_requests is a rocket silo setting") end
  if p.request_construction_materials ~= nil or p.provide_to_platforms ~= nil then
    assert(hub, "This setting belongs to a platform hub")
  end
  local point = p.trash_unrequested ~= nil and assert(entity.get_requester_point(), "This entity has no trash setting")

  local filters
  if p.requests then
    filters = {}
    local seen = {}
    for i, request in ipairs(p.requests) do
      assert(prototypes.item[request.item or ""], "Unknown item: " .. tostring(request.item))
      local quality = request.quality or "normal"
      local id = request.item .. "|" .. quality
      assert(not seen[id], request.item .. " is listed twice")
      seen[id] = true
      assert(type(request.min) == "number" and request.min >= 0 and request.min % 1 == 0, "Each request needs a whole min")
      assert(not request.max or request.max >= request.min, "max is below min for " .. request.item)
      if request.import_from then
        assert(hub, "import_from only applies to platform hubs")
        check_location(force, request.import_from)
      end
      filters[i] = {value = {type = "item", name = request.item, quality = quality, comparator = "="},
        min = request.min, max = request.max, import_from = request.import_from,
        minimum_delivery_count = request.minimum_delivery}
    end
    local all, section = sections(entity), nil
    for _, candidate in pairs(all.sections) do
      if candidate.is_manual and candidate.group == "" then section = candidate break end
    end
    section = section or assert(all.add_section(), "No request section can be added here")
    section.filters = filters
    section.active = true
  end
  if p.automatic_requests ~= nil then entity.use_transitional_requests = p.automatic_requests end
  if p.request_construction_materials ~= nil then
    entity.request_missing_construction_materials = p.request_construction_materials
  end
  if p.provide_to_platforms ~= nil then entity.providing_to_other_platforms = p.provide_to_platforms end
  if point then point.trash_not_requested = p.trash_unrequested end
  return {name = entity.name, unit_number = entity.unit_number, surface = entity.surface.name,
          position = entity.position, requests = requests(entity),
          automatic_requests = silo and entity.use_transitional_requests or nil,
          request_construction_materials = hub and entity.request_missing_construction_materials or nil,
          trash_unrequested = safe(function() return entity.get_requester_point().trash_not_requested end)}
end

return M
