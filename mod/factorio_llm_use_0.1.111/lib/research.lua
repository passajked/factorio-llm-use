-- The research queue: read it, add to either end, and take technologies out.
local M = {operations = {}}

-- The game's own limit.
local QUEUE_SIZE = 7

local function force_of(s, p)
  local name = p.force or (s.agent and s.agent.valid and s.agent.force.name) or "player"
  return assert(game.forces[name], "Unknown force")
end

local function round(value) return math.floor(value * 1000 + 0.5) / 1000 end

local function queue_names(force)
  local names = {}
  for _, tech in ipairs(force.research_queue or {}) do names[#names + 1] = tech.name end
  return names
end

local function index_of(list, name)
  for i, value in ipairs(list) do if value == name then return i end end
end

local function packs(tech)
  local list = {}
  for _, ingredient in pairs(tech.research_unit_ingredients) do list[ingredient.name] = ingredient.amount end
  return list
end

local function missing_prerequisites(tech, queued)
  local list = {}
  for name, prerequisite in pairs(tech.prerequisites) do
    if not prerequisite.researched and not (queued and index_of(queued, name)) then list[#list + 1] = name end
  end
  table.sort(list)
  return list
end

-- Some technologies are not researched in labs: doing something in the game unlocks them.
local function trigger(tech)
  local value = tech.prototype.research_trigger
  if not value then return nil end
  local result = {type = value.type}
  for _, key in ipairs{"item", "entity", "fluid", "count", "amount"} do
    local part = value[key]
    if type(part) == "table" then part = part.name end
    if part and type(part) ~= "userdata" then result[key] = part end
  end
  return result
end

-- How many labs hold each pack right now.
local function lab_packs(force)
  local held, labs = {}, 0
  for _, surface in pairs(game.surfaces) do
    for _, lab in pairs(surface.find_entities_filtered{type = "lab", force = force}) do
      labs = labs + 1
      local seen, inventory = {}, lab.get_inventory(defines.inventory.lab_input)
      for _, item in pairs(inventory and inventory.get_contents() or {}) do
        if not seen[item.name] then
          seen[item.name] = true
          held[item.name] = (held[item.name] or 0) + 1
        end
      end
    end
  end
  return held, labs
end

local function not_in_labs(needed, held)
  local list = {}
  for name in pairs(needed) do if not held[name] then list[#list + 1] = name end end
  table.sort(list)
  return #list > 0 and list or nil
end

local function details(force, tech, held)
  local needed, progress = packs(tech), tech.saved_progress
  if force.current_research and force.current_research.name == tech.name then progress = force.research_progress end
  return {name = tech.name, packs = needed, units = tech.research_unit_count, progress = round(progress),
          units_left = math.ceil(tech.research_unit_count * (1 - progress)),
          seconds_per_unit = tech.research_unit_energy / 60, packs_not_in_labs = not_in_labs(needed, held)}
end

local function technology(force, name)
  return assert(force.technologies[name], "Unknown technology: " .. tostring(name))
end

-- Say why the game would refuse a technology, instead of only that it does.
local function check(tech, queued)
  assert(tech.enabled, tech.name .. " is not available in this game")
  assert(not tech.researched, tech.name .. " is already researched")
  local needs = missing_prerequisites(tech, queued)
  assert(#needs == 0, tech.name .. " needs these first: " .. table.concat(needs, ", "))
  local how = trigger(tech)
  assert(not how, tech.name .. " is not researched in labs. It unlocks by: "
    .. (how and helpers.table_to_json(how) or ""))
end

-- The game silently drops what it does not accept, so compare and put the old queue back.
local function write(force, wanted, before)
  force.research_queue = wanted
  local now = queue_names(force)
  if #now ~= #wanted then
    force.research_queue = before
    error("The game refused that queue: " .. table.concat(wanted, ", "), 0)
  end
end

local function start(force, name, first)
  local tech, before = technology(force, name), queue_names(force)
  local at = index_of(before, name)
  if at and not first then error(name .. " is already in the queue, at place " .. at, 0) end
  if at == 1 then return end
  if not at then
    check(tech, before)
    assert(#before < QUEUE_SIZE, "The queue is full (" .. QUEUE_SIZE .. "). Remove one first: " .. table.concat(before, ", "))
  end
  if not first then
    assert(force.add_research(name), "The game refused " .. name)
    return
  end
  -- Its queued prerequisites have to move to the front with it.
  local front, moved = {}, {}
  local function bring(entry)
    if moved[entry.name] then return end
    moved[entry.name] = true
    for other, prerequisite in pairs(entry.prerequisites) do
      if not prerequisite.researched and index_of(before, other) then bring(prerequisite) end
    end
    front[#front + 1] = entry.name
  end
  bring(tech)
  for _, other in ipairs(before) do if not moved[other] then front[#front + 1] = other end end
  write(force, front, before)
end

local function remove(force, name)
  local before, after = queue_names(force), {}
  assert(index_of(before, name), name .. " is not in the queue")
  local gone = {[name] = true}
  for _, other in ipairs(before) do
    for prerequisite in pairs(technology(force, other).prerequisites) do
      if gone[prerequisite] then gone[other] = true end
    end
    if not gone[other] then after[#after + 1] = other end
  end
  write(force, after, before)
  local list = {}
  for _, other in ipairs(before) do if gone[other] then list[#list + 1] = other end end
  return list
end

M.operations.research = function(s, p)
  local force = force_of(s, p)
  local result = {}
  if p.remove then result.removed = remove(force, p.remove) end
  if p.start then start(force, p.start, p.first) end
  local held, labs = lab_packs(force)
  local queue = {}
  for i, name in ipairs(queue_names(force)) do queue[i] = details(force, technology(force, name), held) end
  result.current = force.current_research and force.current_research.name or nil
  result.progress = force.research_progress
  result.queue, result.queue_free = queue, QUEUE_SIZE - #queue
  result.labs, result.labs_holding = labs, held
  if p.technology then
    local tech = technology(force, p.technology)
    result.technology = details(force, tech, held)
    result.technology.researched, result.technology.trigger = tech.researched, trigger(tech)
    result.technology.missing_prerequisites = missing_prerequisites(tech)
    return result
  end
  if p.start or p.remove then return result end

  local by_packs, order, by_trigger = {}, {}, {}
  for name, tech in pairs(force.technologies) do
    if tech.enabled and not tech.researched and #missing_prerequisites(tech) == 0 then
      local how = trigger(tech)
      if how then by_trigger[#by_trigger + 1] = {name = name, trigger = how}
      elseif not index_of(queue_names(force), name) then
        local needed, list = packs(tech), {}
        for pack in pairs(needed) do list[#list + 1] = pack end
        table.sort(list)
        local key = table.concat(list, ",")
        if not by_packs[key] then
          by_packs[key] = {packs = list, packs_not_in_labs = not_in_labs(needed, held), technologies = {}}
          order[#order + 1] = by_packs[key]
        end
        by_packs[key].technologies[name] = tech.research_unit_count
      end
    end
  end
  table.sort(order, function(a, b)
    if (a.packs_not_in_labs == nil) ~= (b.packs_not_in_labs == nil) then return a.packs_not_in_labs == nil end
    if #a.packs ~= #b.packs then return #a.packs < #b.packs end
    return table.concat(a.packs) < table.concat(b.packs)
  end)
  table.sort(by_trigger, function(a, b) return a.name < b.name end)
  result.available, result.unlocked_by_doing = order, by_trigger
  return result
end

return M
