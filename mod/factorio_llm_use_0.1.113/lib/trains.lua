-- Trains and schedules, and a report that finds what is wrong with a railway.
local world = require("lib.world")
local M = {operations = {}}

local RAILS = {"straight-rail", "half-diagonal-rail", "curved-rail-a", "curved-rail-b", "rail-ramp",
  "elevated-straight-rail", "elevated-half-diagonal-rail", "elevated-curved-rail-a", "elevated-curved-rail-b",
  "legacy-straight-rail", "legacy-curved-rail"}
local SIGNALS = {"rail-signal", "rail-chain-signal"}
local MAX_RAILS, MAX_LISTED, MAX_GAP = 12000, 25, 10
local STUCK_SECONDS = 120

local STATES = {}
for name, value in pairs(defines.train_state) do STATES[value] = name end

-- The game doesn't say how long a train has been in its state, so note each change.
function M.changed(s, train)
  s.train_states = s.train_states or {}
  s.train_states[train.id] = {state = train.state, tick = game.tick}
end

local function seconds_in_state(s, train)
  local seen = s.train_states and s.train_states[train.id]
  if seen and seen.state == train.state then return math.floor((game.tick - seen.tick) / 60) end
end

local function fuel(train)
  local total, dry = 0, 0
  for _, list in pairs(train.locomotives) do
    for _, engine in pairs(list) do
      local inventory = engine.get_fuel_inventory()
      local count = inventory and inventory.get_item_count() or 0
      total = total + count
      if count == 0 and not (engine.burner and engine.burner.currently_burning) then dry = dry + 1 end
    end
  end
  return total, dry
end

local function find_trains(surface, id)
  return game.train_manager.get_trains{force = "player", surface = surface, train_id = id}
end

local function describe(s, train)
  local schedule, items, dry = train.get_schedule(), fuel(train)
  local counts = {}
  for _, carriage in pairs(train.carriages) do counts[carriage.name] = (counts[carriage.name] or 0) + 1 end
  local cargo = {}
  for _, item in pairs(train.get_contents()) do cargo[item.name] = (cargo[item.name] or 0) + item.count end
  local front = train.front_stock
  return {id = train.id, state = STATES[train.state], seconds_in_state = seconds_in_state(s, train),
    manual_mode = train.manual_mode, speed = train.speed, surface = front and front.surface.name,
    position = front and front.position, carriages = counts, cargo = cargo, fluids = train.get_fluid_contents(),
    fuel_items = items, out_of_fuel = dry > 0 or nil,
    station = train.station and train.station.backer_name or nil,
    heading_for = train.path_end_stop and train.path_end_stop.backer_name or nil,
    group = train.group ~= "" and train.group or nil, schedule = train.schedule,
    interrupts = schedule.interrupt_count > 0 and schedule.get_interrupts() or nil}
end

M.operations.trains = function(s, p)
  local change = p.manual_mode ~= nil or p.schedule or p.go_to_station or p.group or p.interrupts
  assert(not change or p.train_id, "An explicit train_id is required when modifying a train")
  local out = {}
  for _, train in pairs(find_trains(p.surface, p.train_id)) do
    -- A group brings its own schedule, so join it before anything else is set.
    if p.group then train.group = p.group end
    if p.schedule then
      -- Writing train.schedule would take the train out of its group, so change the records instead.
      local schedule, manual = train.get_schedule(), train.manual_mode
      assert(p.schedule.records, "schedule needs records")
      schedule.set_records(p.schedule.records)
      if p.schedule.current and p.schedule.current > 1 then
        schedule.go_to_station(p.schedule.current)
        train.manual_mode = manual
      end
    end
    if p.interrupts then train.get_schedule().set_interrupts(p.interrupts) end
    if p.manual_mode ~= nil then train.manual_mode = p.manual_mode end
    if p.go_to_station then train.go_to_station(p.go_to_station) end
    out[#out + 1] = describe(s, train)
  end
  assert(not p.train_id or #out > 0, "No train has that ID. IDs change when a train is rebuilt or recoupled")
  return {trains = out}
end

local function groups()
  local parent, self = {}, {}
  function self.find(k)
    parent[k] = parent[k] or k
    while parent[k] ~= k do parent[k] = parent[parent[k]] k = parent[k] end
    return k
  end
  function self.union(a, b) parent[self.find(a)] = self.find(b) end
  return self
end

local function neighbours(rail, direction)
  local list = {}
  for _, turn in pairs(defines.rail_connection_direction) do
    if turn ~= defines.rail_connection_direction.none then
      local other = rail.get_connected_rail{rail_direction = direction, rail_connection_direction = turn}
      if other then list[#list + 1] = other end
    end
  end
  return list
end

-- Track ends that point at each other with a few tiles between them.
local function find_gaps(ends)
  local gaps, used = {}, {}
  for i, a in ipairs(ends) do
    local best, best_distance
    for j, b in ipairs(ends) do
      local dx, dy = b.position.x - a.position.x, b.position.y - a.position.y
      local distance = math.sqrt(dx * dx + dy * dy)
      local turned = math.abs((a.direction - b.direction) % 16 - 8)
      local angle = a.direction * math.pi / 8
      local ahead = dx * math.sin(angle) - dy * math.cos(angle)
      if i ~= j and not used[i] and not used[j] and distance <= MAX_GAP and turned <= 2
        and ahead >= distance * 0.8 and (not best or distance < best_distance) then
        best, best_distance = j, distance
      end
    end
    if best then
      used[i], used[best] = true, true
      gaps[#gaps + 1] = {from = a.position, to = ends[best].position, tiles = math.floor(best_distance * 10 + 0.5) / 10}
    end
  end
  local rest = {}
  for i, a in ipairs(ends) do if not used[i] then rest[#rest + 1] = a end end
  return gaps, rest
end

local function cut(list)
  local out = {}
  for i = 1, math.min(#list, MAX_LISTED) do out[i] = list[i] end
  return out
end

-- Why a train does not move, or nil when nothing is wrong with it.
local function trouble(s, train, stops_by_name)
  local state, seconds = STATES[train.state], seconds_in_state(s, train)
  local _, dry = fuel(train)
  local found = {train = train.id, state = state, seconds = seconds, position = train.front_stock and train.front_stock.position}
  if dry > 0 then
    found.why = "A locomotive has no fuel"
    return found
  end
  if train.manual_mode then
    found.why = "The train is in manual mode"
    return found
  end
  if state == "no_schedule" then
    found.why = "The train has no schedule"
    return found
  end
  if state == "no_path" or state == "destination_full" then
    found.stations = {}
    for _, record in pairs(train.schedule and train.schedule.records or {}) do
      local stops = record.station and stops_by_name[record.station]
      if record.station and not stops then found.stations[record.station] = "no station has this name"
      elseif stops then
        local goals, room = {}, false
        for _, stop in pairs(stops) do
          goals[#goals + 1] = {train_stop = stop}
          local limit = world.train_limit(stop)
          if not limit or stop.trains_count < limit then room = true end
        end
        local answer = game.train_manager.request_train_path{type = "all-goals-accessible", train = train, goals = goals}
        found.stations[record.station] = answer.amount_accessible == 0 and "no track leads there"
          or not room and "full: at its train limit" or "reachable"
      end
    end
    found.why = state == "no_path" and "No way to its next station" or "Its next station is full"
    if state == "destination_full" and (seconds or 0) < STUCK_SECONDS then return nil end
    return found
  end
  if state == "wait_signal" and (seconds or 0) >= STUCK_SECONDS then
    found.why, found.signal = "Waiting at a red signal", train.signal and train.signal.position
    return found
  end
end

M.operations.rail_report = function(s, p)
  local surface = world.surface(s, p)
  local force = game.forces.player
  local rails = surface.find_entities_filtered{type = RAILS, force = force, area = p.area}
  assert(#rails <= MAX_RAILS, #rails .. " rails are too many at once. Give an area")
  local net, ends = groups(), {}
  for _, rail in pairs(rails) do
    for _, direction in pairs(defines.rail_direction) do
      local list = neighbours(rail, direction)
      for _, other in pairs(list) do net.union(rail.unit_number, other.unit_number) end
      if #list == 0 then
        local location = rail.get_rail_end(direction).location
        ends[#ends + 1] = {position = location.position, direction = location.direction}
      end
    end
  end
  local gaps, open = find_gaps(ends)
  local networks, sizes = {}, {}
  for _, rail in pairs(rails) do
    local root = net.find(rail.unit_number)
    if not sizes[root] then
      sizes[root] = {rails = 0, example = rail.position, stations = {}}
      networks[#networks + 1] = sizes[root]
    end
    sizes[root].rails = sizes[root].rails + 1
  end

  local problems = {}
  local function problem(kind, data) data.problem = kind problems[#problems + 1] = data end
  for _, gap in ipairs(gaps) do problem("Track ends face each other with a gap", gap) end

  local signals = surface.find_entities_filtered{type = SIGNALS, force = force, area = p.area}
  for _, signal in pairs(signals) do
    if #signal.get_connected_rails() == 0 then
      problem("Signal without track", {name = signal.name, position = signal.position})
    end
  end

  local stops = surface.find_entities_filtered{type = "train-stop", force = force, area = p.area}
  local all_stops, on_track = {}, {}
  for _, stop in pairs(game.train_manager.get_train_stops{surface = surface, force = force}) do
    all_stops[stop.backer_name] = all_stops[stop.backer_name] or {}
    table.insert(all_stops[stop.backer_name], stop)
  end
  local stations = {}
  for _, stop in pairs(stops) do
    world.remember(s, stop)
    local rail, status = stop.connected_rail, world.status(stop)
    stations[#stations + 1] = {name = stop.backer_name, unit_number = stop.unit_number, position = stop.position,
      direction = stop.direction, trains = stop.trains_count, train_limit = world.train_limit(stop),
      priority = stop.train_stop_priority, status = status ~= "normal" and status or nil}
    if rail then
      local root = net.find(rail.unit_number)
      on_track[#on_track + 1] = {stop = stop, rail = rail, net = root}
      local group = sizes[root]
      if group then table.insert(group.stations, stop.backer_name) end
    else problem("Station without track", {station = stop.backer_name, position = stop.position}) end
  end
  for i, a in ipairs(on_track) do
    local goals, others = {}, {}
    for j, b in ipairs(on_track) do
      if i < j and a.rail.is_rail_in_same_rail_block_as(b.rail) then
        problem("Two stations share one block, so only one train fits",
          {stations = {a.stop.backer_name, b.stop.backer_name}, positions = {a.stop.position, b.stop.position}})
      end
      if i ~= j and a.net == b.net then goals[#goals + 1] = {train_stop = b.stop} others[#others + 1] = b.stop end
    end
    if #goals > 0 and i <= 60 then
      local answer = game.train_manager.request_train_path{type = "all-goals-accessible", goals = goals,
        starts = {{rail = a.rail, direction = a.stop.connected_rail_direction}}}
      local missing = {}
      for j, reachable in ipairs(answer.accessible) do
        if not reachable and #missing < 5 then missing[#missing + 1] = {name = others[j].backer_name, position = others[j].position} end
      end
      if #missing > 0 then
        problem("Other stations can't be reached going forward from here",
          {station = a.stop.backer_name, position = a.stop.position, unreachable = missing})
      end
    end
  end

  local states, present = {}, {}
  local list = find_trains(surface)
  for _, train in pairs(list) do
    present[train.id] = true
    local name = STATES[train.state]
    states[name] = (states[name] or 0) + 1
    local found = trouble(s, train, all_stops)
    if found then problem("Train is not running", found) end
  end
  if not p.area and #networks > 1 then
    problem("The track is in separate networks. See networks", {count = #networks})
  end
  table.sort(networks, function(a, b) return a.rails > b.rails end)

  local ghosts = 0
  for _, kind in ipairs(RAILS) do
    ghosts = ghosts + surface.count_entities_filtered{ghost_type = kind, force = force, area = p.area}
  end
  return {rails = #rails, rail_ghosts = ghosts, signals = #signals, networks = cut(networks),
    problem_count = #problems, problems = cut(problems), stations = stations, trains = #list, train_states = states,
    open_ends = cut(open), open_end_count = #open}
end

return M
