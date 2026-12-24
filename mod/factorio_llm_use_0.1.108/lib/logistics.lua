-- Logistic robots bring items to the AI character, with the game's own personal requests.
local M = {operations = {}}

local MAX_ITEMS = 40
local MAX_TICKS = 11 * 60 * 60

local function character(s)
  assert(s.agent and s.agent.valid and s.agent.health > 0, "AI character is absent or dead")
  return s.agent
end

local function quality(entry) return entry.quality or "normal" end

-- The AI character has no player who could own requests, so every manual section is ours.
local function clear(s)
  s.requests = nil
  if not (s.agent and s.agent.valid) then return end
  local point = s.agent.get_requester_point()
  if not point then return end
  for i = point.sections_count, 1, -1 do
    if point.get_section(i).is_manual then point.remove_section(i) end
  end
end

-- Robots reach a square around each roboport that is much smaller than their building range.
local function nearest_roboport(a)
  local best, port, radius
  for _, e in pairs(a.surface.find_entities_filtered{type = "roboport", force = a.force}) do
    local cell = e.logistic_cell
    if cell and cell.logistic_radius > 0 then
      local d = math.max(math.abs(e.position.x - a.position.x), math.abs(e.position.y - a.position.y))
      if not best or d < best then best, port, radius = d, e, cell.logistic_radius end
    end
  end
  return port and {position = port.position, reach = radius, away = math.floor(best + 0.5)}
end

local function status(s)
  local a = character(s)
  local network = a.surface.find_logistic_network_by_position(a.position, a.force)
  local result = {active = s.requests ~= nil, position = a.position, in_range = network ~= nil, items = {}}
  local coming, point = {}, a.get_requester_point()
  for _, item in pairs(point and point.targeted_items_deliver or {}) do
    local id = item.name .. "|" .. (item.quality or "normal")
    coming[id] = (coming[id] or 0) + item.count
  end
  if network then
    result.logistic_robots, result.idle_robots = network.all_logistic_robots, network.available_logistic_robots
  end
  local inventory = a.get_main_inventory()
  result.free_slots = inventory and inventory.count_empty_stacks() or 0
  for _, entry in ipairs(s.requests and s.requests.items or {}) do
    local id = {name = entry.name, quality = quality(entry)}
    result.items[#result.items + 1] = {name = entry.name, quality = entry.quality, wanted = entry.count,
      have = a.get_item_count(id), coming = coming[entry.name .. "|" .. quality(entry)] or 0,
      in_network = network and network.get_item_count(id) or 0}
  end
  return result
end

M.operations.request_items = function(s, p)
  local a = character(s)
  assert(type(p.items) == "table" and #p.items > 0, "items are required")
  assert(#p.items <= MAX_ITEMS, "At most " .. MAX_ITEMS .. " different items")
  assert(a.force.character_logistic_requests, "Personal requests need the technology logistic-robotics")
  local seen = {}
  for _, entry in ipairs(p.items) do
    assert(prototypes.item[entry.name or ""], "Unknown item: " .. tostring(entry.name))
    assert(prototypes.quality[quality(entry)], "Unknown quality: " .. quality(entry))
    local count = tonumber(entry.count)
    assert(count and count >= 1 and count == math.floor(count), "count must be a whole number of at least 1")
    local id = entry.name .. "|" .. quality(entry)
    assert(not seen[id], "Listed twice: " .. entry.name)
    seen[id] = true
  end
  local network = a.surface.find_logistic_network_by_position(a.position, a.force)
  if not network then
    local port = nearest_roboport(a)
    error(port and string.format("Out of delivery range. Stand within %d tiles of the roboport at %.1f, %.1f (now %d away)",
      port.reach, port.position.x, port.position.y, port.away) or "No roboport delivers on this surface", 0)
  end
  assert(network.all_logistic_robots > 0, "This robot network has no logistic robots")
  clear(s)
  local point = assert(a.get_requester_point(), "The character cannot take deliveries here")
  local section = assert(point.add_section(), "Could not add a request")
  for i, entry in ipairs(p.items) do
    section.set_slot(i, {value = {type = "item", name = entry.name, quality = quality(entry), comparator = "="},
                         min = entry.count})
  end
  point.enabled = true
  s.requests = {items = p.items, until_tick = game.tick + math.min((p.seconds or 120) * 60 + 600, MAX_TICKS)}
  return status(s)
end

M.operations.request_status = status

M.operations.cancel_requests = function(s)
  local result = status(s)
  clear(s)
  result.active = false
  return result
end

-- Nothing may keep asking for items once the controller is gone.
function M.tick(s)
  if s.requests and game.tick > s.requests.until_tick then clear(s) end
end

return M
