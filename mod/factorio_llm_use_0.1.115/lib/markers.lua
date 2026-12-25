-- Markers on the map. Only the ones placed here are ever changed, never the player's own.
local M = {operations = {}}

local MAX_PER_CALL, MAX_TEXT = 100, 200

local function force_of(s, p)
  local name = p.force or (s.agent and s.agent.valid and s.agent.force.name) or "player"
  return assert(game.forces[name], "Unknown force")
end

local function surface_of(s, name)
  local surface = name and game.surfaces[name]
    or not name and (s.agent and s.agent.valid and s.agent.surface or game.surfaces.nauvis)
  return assert(surface, "Unknown surface: " .. tostring(name))
end

-- An icon is named like in the game: signal-1, biter-spawner, tank, water.
local function icon_of(name)
  if not name then return nil end
  for _, kind in ipairs{"virtual_signal", "item", "entity", "fluid"} do
    if prototypes[kind][name] then
      return {type = kind == "virtual_signal" and "virtual" or kind, name = name}
    end
  end
  error("Unknown icon: " .. tostring(name), 0)
end

local function show(name, marker)
  local tag = marker.tag
  return {name = name, text = tag.text, position = {x = tag.position.x, y = tag.position.y},
          surface = tag.surface.name, icon = tag.icon and tag.icon.name or nil}
end

local function place(s, p, spec)
  assert(type(spec.name) == "string" and spec.name ~= "", "Each marker needs a name")
  local at = spec.position
  assert(type(at) == "table" and tonumber(at.x) and tonumber(at.y), "A position with x and y is required")
  assert(spec.text or spec.icon, "A marker needs a text or an icon")
  assert(#(spec.text or "") <= MAX_TEXT, "The text is longer than " .. MAX_TEXT .. " characters")
  local icon, force = icon_of(spec.icon), force_of(s, p)
  local surface = surface_of(s, spec.surface or p.surface)
  -- The game itself knows best where a marker can stand.
  local tag = force.add_chart_tag(surface, {position = {x = at.x, y = at.y}, text = spec.text or "", icon = icon})
  if not tag then
    local seen = force.is_chunk_charted(surface, {x = math.floor(at.x / 32), y = math.floor(at.y / 32)})
    error(seen and "The game refused a marker here" or "This part of the map is not explored yet", 0)
  end
  local old = s.markers[spec.name]
  if old and old.tag.valid then old.tag.destroy() end
  s.markers[spec.name] = {tag = tag}
end

M.operations.map_markers = function(s, p)
  s.markers = s.markers or {}
  local result = {placed = 0, removed = {}, failed = {}, markers = {}}
  -- The player may delete a marker in the game.
  for name, marker in pairs(s.markers) do if not marker.tag.valid then s.markers[name] = nil end end

  local gone = p.remove_all and {} or p.remove or {}
  if p.remove_all then for name in pairs(s.markers) do gone[#gone + 1] = name end end
  for _, name in ipairs(gone) do
    if s.markers[name] then
      s.markers[name].tag.destroy()
      s.markers[name] = nil
      result.removed[#result.removed + 1] = name
    else
      result.failed[#result.failed + 1] = {name = name, error = "No marker of ours has this name"}
    end
  end
  table.sort(result.removed)

  assert(#(p.place or {}) <= MAX_PER_CALL, "At most " .. MAX_PER_CALL .. " markers in one call")
  for _, spec in ipairs(p.place or {}) do
    local ok, problem = pcall(place, s, p, spec)
    if ok then result.placed = result.placed + 1
    else result.failed[#result.failed + 1] = {name = spec.name, error = (tostring(problem):gsub("^%S+%.lua:%d+: ", ""))} end
  end

  local names = {}
  for name in pairs(s.markers) do names[#names + 1] = name end
  table.sort(names)
  for i, name in ipairs(names) do result.markers[i] = show(name, s.markers[name]) end
  return result
end

return M
