-- Track, junctions, stations and trains as native blueprints, for right-hand traffic.
-- Shapes follow the engine's own rail extensions: a quarter turn is 13 tiles forward and 13 aside.
-- A track pair has its two tracks 3 tiles either side of a centre line. Blocks repeat every 96 tiles.
local blueprints = require("lib.blueprints")
local M = {operations = {}}

local CELL, HALF, OFFSET = 96, 18, 3
local CARRIAGE = 7
local MAX_ENTITIES = 6000
local SIDES = {north = 0, east = 4, south = 8, west = 12}
local NAMES = {[0] = "north", [4] = "east", [8] = "south", [12] = "west"}
local TURNS = { -- name, forward, right, direction, for a train heading north
  R = {{"curved-rail-a", 2, 0, 2}, {"curved-rail-b", 7, 2, 2}, {"curved-rail-b", 11, 6, 12}, {"curved-rail-a", 13, 11, 12}},
  L = {{"curved-rail-a", 2, 0, 0}, {"curved-rail-b", 7, -2, 0}, {"curved-rail-b", 11, -6, 6}, {"curved-rail-a", 13, -11, 6}},
}

-- forward and right of a heading, as map offsets
local function offset(heading, forward, right)
  local x, y = right, -forward
  for _ = 1, heading / 4 do x, y = -y, x end
  return x, y
end

local function sheet()
  local self = {list = {}, stops = {}}
  local seen = {}
  function self.add(name, x, y, direction, extra)
    local id = name .. "|" .. x .. "|" .. y .. "|" .. (direction or 0)
    if seen[id] then return seen[id] end
    local entity = {entity_number = #self.list + 1, name = name, position = {x = x, y = y}, direction = direction or 0}
    for k, v in pairs(extra or {}) do entity[k] = v end
    self.list[#self.list + 1], seen[id] = entity, entity
    assert(#self.list <= MAX_ENTITIES, "Too many parts for one blueprint. Ask for a smaller piece")
    return entity
  end
  return self
end

-- A pen that lays rails. x, y is the open end of the last rail.
local function pen(out, x, y, heading)
  local self = {x = x, y = y, heading = heading % 16}
  function self.at(forward, right)
    local dx, dy = offset(self.heading, forward, right)
    return self.x + dx, self.y + dy
  end
  function self.straight(length)
    assert(length >= 0 and length % 2 == 0, "Track lengths must be even")
    for _ = 1, length / 2 do
      local cx, cy = self.at(1, 0)
      out.add("straight-rail", cx, cy, self.heading % 8)
      self.x, self.y = self.at(2, 0)
    end
    return self
  end
  function self.turn(hand)
    for _, piece in ipairs(TURNS[hand]) do
      local px, py = self.at(piece[2], piece[3])
      out.add(piece[1], px, py, (piece[4] + self.heading) % 16)
    end
    self.x, self.y = self.at(13, hand == "R" and 13 or -13)
    self.heading = (self.heading + (hand == "R" and 4 or 12)) % 16
    return self
  end
  -- Signals stand on the right and face the train.
  function self.signal(name)
    local sx, sy = self.at(-0.5, 1.5)
    out.add(name, sx, sy, (self.heading + 8) % 16)
    return self
  end
  function self.stop(p, lane)
    local sx, sy = self.at(-1, 2)
    local name = p.station_names and p.station_names[lane] or p.station_name
    out.add("train-stop", sx, sy, self.heading, {station = name, manual_trains_limit = p.train_limit or 1})
    local fx, fy = self.at(-1, 0)
    out.stops[#out.stops + 1] = {name = name, position = {x = sx, y = sy}, train_at = {x = fx, y = fy},
                                 direction = NAMES[self.heading]}
    return self
  end
  return self
end

local function junction(out, cx, cy, arms)
  for _, side in pairs(arms) do
    local heading = (side + 8) % 16
    local function enter()
      local dx, dy = offset(heading, -HALF, OFFSET)
      return pen(out, cx + dx, cy + dy, heading).straight(2)
    end
    local open = {}
    for _, other in pairs(arms) do open[other] = true end
    enter().signal("rail-chain-signal")
    if open[heading] then enter().straight(34).signal("rail-signal") end
    if open[(heading + 4) % 16] then enter().turn("R").straight(2).signal("rail-signal") end
    if open[(heading + 12) % 16] then enter().straight(6).turn("L").straight(8).signal("rail-signal") end
    local dx, dy = offset(side, HALF, 0)
    out.add("big-electric-pole", cx + dx, cy + dy)
  end
end

local function line(out, x, y, side, length, signal_every, poles)
  for _, heading in pairs{side, (side + 8) % 16} do
    local dx, dy = offset(side, heading == side and 0 or length, heading == side and OFFSET or -OFFSET)
    local track, left = pen(out, x + dx, y + dy, heading), length
    while signal_every and left >= 2 * signal_every do
      track.straight(signal_every).signal("rail-signal")
      left = left - signal_every
    end
    track.straight(left)
  end
  if poles then
    for d = 30, length - 2, 30 do
      local dx, dy = offset(side, d, 0)
      out.add("big-electric-pole", x + dx, y + dy)
    end
  end
end

-- Inserters and chests beside the wagons, and one pair that fuels the locomotive.
local LOCOMOTIVE = 3 -- from the middle of the stop back to the middle of the locomotive
local function equip(out, track, p)
  if not p.equip then return end
  assert(p.equip == "load" or p.equip == "unload", "equip must be load or unload")
  local inserter, chest = p.inserter or "fast-inserter", p.chest or "steel-chest"
  local function pair(back, side, load)
    local ix, iy = track.at(-1 - back, 1.5 * side)
    local bx, by = track.at(-1 - back, 2.5 * side)
    -- An inserter's direction points to where it picks up.
    local toward_chest = (track.heading + (side > 0 and 4 or 12)) % 16
    out.add(inserter, ix, iy, load and toward_chest or (toward_chest + 8) % 16)
    out.add(chest, bx, by)
  end
  local sides = p.equip_side == "left" and {-1} or p.equip_side == "right" and {1} or {-1, 1}
  for _, side in pairs(sides) do
    for wagon = 1, p.wagons or 4 do
      local centre = LOCOMOTIVE + CARRIAGE * wagon
      for i = -2.5, 2.5 do pair(centre + i, side, p.equip == "load") end
      local px, py = track.at(-1 - centre - 3.5, 1.5 * side)
      out.add("medium-electric-pole", px, py)
    end
    local px, py = track.at(-1 - LOCOMOTIVE - 3.5, 1.5 * side)
    out.add("medium-electric-pole", px, py)
  end
  -- Left side: the station itself stands on the right.
  pair(LOCOMOTIVE + 2.5, -1, true)
  if p.equip_side == "right" then
    local px, py = track.at(-1 - LOCOMOTIVE - 3.5, -1.5)
    out.add("medium-electric-pole", px, py)
  end
end

local function train_length(p) return CARRIAGE * ((p.wagons or 4) + 1) end

-- A lane from its first tile to the signal at its end.
local function lane(out, track, length, p, number)
  assert(length >= train_length(p) + 6, "This lane is too short for a train of that length")
  track.straight(2).signal("rail-signal").straight(length - 4).stop(p, number)
  equip(out, track, p)
  return track.straight(2).signal("rail-chain-signal")
end

-- Stations inside a block. West lanes run south, east lanes run north.
local function block_station(out, x, y, p)
  local east = p.side == "east"
  local lanes = p.lanes or 1
  assert(lanes >= 1 and lanes <= 2, "A block side has room for 1 or 2 station lanes")
  local flip = east and 8 or 0
  local function at(px, py)
    if east then px, py = CELL - px, CELL - py end
    return x + px, y + py
  end
  local last
  for i = 1, lanes do
    local column = 33 + 8 * (i - 1)
    last = column
    local ax, ay = at(column - 13, OFFSET)
    lane(out, pen(out, ax, ay, 4 + flip).turn("R"), 64, p, i).turn("R")
  end
  local ax, ay = at(last - 1, OFFSET)
  pen(out, ax, ay, 4 + flip).signal("rail-signal")
  ax, ay = at(last + 1, CELL - OFFSET)
  pen(out, ax, ay, 12 + flip).signal("rail-chain-signal")
end

-- The end of a line: trains arrive on one track, stop in a lane and leave on the other track.
local function terminal(out, x, y, side, p)
  local lanes, spacing = p.lanes or 1, p.lane_spacing or 8
  assert(lanes >= 1 and lanes <= 6, "lanes must be 1 to 6")
  assert(spacing >= 8 and spacing % 2 == 0, "lane_spacing must be even and at least 8")
  local length = p.length or 2 * math.ceil((train_length(p) + 8) / 2)
  local function enter()
    local dx, dy = offset(side, 0, OFFSET)
    return pen(out, x + dx, y + dy, side).straight(2)
  end
  enter().signal("rail-chain-signal")
  for i = 1, lanes do
    local extra = spacing * (i - 1)
    local track = lane(out, enter().turn("R").straight(extra).turn("L"), length, p, i)
    track.turn("L").straight(extra + 6).turn("L").straight(2).signal("rail-signal").straight(length + 26)
  end
  for d = 0, length + 28, 30 do
    local dx, dy = offset(side, d, 0)
    out.add("big-electric-pole", x + dx, y + dy)
  end
end

local function grid(out, x, y, p)
  local columns, rows = p.columns or 1, p.rows or 1
  assert(columns >= 1 and rows >= 1 and columns * rows <= 9, "Ask for at most 9 blocks at a time")
  local exits = {}
  for _, exit in pairs(p.exits or {}) do
    exits[exit.column .. "|" .. exit.row .. "|" .. assert(SIDES[exit.side], "Unknown exit side")] = true
  end
  for i = 0, columns do
    for j = 0, rows do
      local arms = {}
      local function arm(side, inside)
        if inside or exits[i .. "|" .. j .. "|" .. side] then arms[#arms + 1] = side end
      end
      arm(0, j > 0) arm(4, i < columns) arm(8, j < rows) arm(12, i > 0)
      local cx, cy = x + CELL * i, y + CELL * j
      junction(out, cx, cy, arms)
      if i < columns then line(out, cx + HALF, cy, 4, CELL - 2 * HALF, nil, true) end
      if j < rows then line(out, cx, cy + HALF, 8, CELL - 2 * HALF, nil, true) end
      if p.roboports ~= false and i < columns and j < rows then
        for _, dx in pairs{24, 72} do for _, dy in pairs{24, 72} do
          out.add("roboport", cx + dx, cy + dy)
          out.add("big-electric-pole", cx + (dx == 24 and 27 or 69), cy + dy)
        end end
      end
    end
  end
end

local function train(out, x, y, heading, p)
  local stocks = {"locomotive"}
  for _ = 1, p.wagons or 4 do stocks[#stocks + 1] = p.wagon or "cargo-wagon" end
  for i, name in ipairs(stocks) do
    local dx, dy = offset(heading, -LOCOMOTIVE - CARRIAGE * (i - 1), 0)
    local entity = out.add(name, x + dx, y + dy)
    entity.direction, entity.orientation = nil, heading / 16
    if name == "locomotive" then
      entity.items = {{id = {name = p.fuel or "coal"},
        items = {in_inventory = {{inventory = defines.inventory.fuel, stack = 0, count = p.fuel_count or 20}}}}}
    end
  end
end

local function number(value, name)
  assert(type(value) == "number" and value % 2 == 0, name .. " must be an even whole number")
  return value
end

M.operations.rail_kit = function(s, p)
  local origin = assert(p.origin, "origin is required")
  local x, y = origin.x, origin.y
  if p.kind ~= "train" then number(x, "origin.x") number(y, "origin.y") end
  local out = sheet()
  local side = SIDES[p.direction or "north"]
  assert(side, "direction must be north, east, south or west")
  if p.kind == "line" then
    local every = p.signal_every or 2 * math.ceil((train_length(p) + 3) / 2)
    line(out, x, y, side, number(assert(p.length, "length is required"), "length"), number(every, "signal_every"), true)
  elseif p.kind == "junction" then
    local arms = {}
    for i, name in ipairs(p.arms or {"north", "east", "south", "west"}) do arms[i] = assert(SIDES[name], "Unknown arm " .. name) end
    assert(#arms >= 2, "A junction needs at least 2 arms")
    junction(out, x, y, arms)
  elseif p.kind == "grid" then grid(out, x, y, p)
  elseif p.kind == "block_station" then block_station(out, x, y, p)
  elseif p.kind == "terminal" then terminal(out, x, y, side, p)
  elseif p.kind == "train" then train(out, x, y, side, p)
  else error("kind must be line, junction, grid, block_station, terminal or train", 0) end

  local counts = {}
  for _, entity in pairs(out.list) do counts[entity.name] = (counts[entity.name] or 0) + 1 end
  local label = p.label or ("Rail kit: " .. p.kind)
  local stored = blueprints.store(s, out.list, label)
  return {component = {ref = stored.ref, position = stored.position, direction = 0, label = label},
          bounds = stored.bounds, counts = counts, stops = out.stops,
          note = "Give component to create_plan as it is. Position and direction are already worked out."}
end

return M
