-- Copper wires between electric poles. A pole placed by hand connects itself, but one that robots
-- build from a blueprint only gets the wires that the blueprint holds.
local world = require("lib.world")
local M = {operations = {}}

local MAX_POLES = 4000
-- No wire is longer than one cell, so partners are always in a neighbouring cell.
local CELL = 70

local function find_poles(surface, force, area)
  local list = surface.find_entities_filtered{type = "electric-pole", force = force, area = area}
  for _, ghost in pairs(surface.find_entities_filtered{ghost_type = "electric-pole", force = force, area = area}) do
    list[#list + 1] = ghost
  end
  return list
end

-- Everything on one real wire network shares a key. Ghosts have no network yet.
local function key(connector)
  if not connector.is_ghost and connector.network_id > 0 then return "n" .. connector.network_id end
  return "c" .. connector.owner.unit_number .. "|" .. connector.wire_connector_id
end

local function has_power(pole)
  local sub = pole.type ~= "entity-ghost" and pole.electric_network
  return sub and sub.parent_network.flow_last_tick.maximum_production > 0 or false
end

local function groups()
  local parent, powered = {}, {}
  local self = {}
  function self.find(k)
    parent[k] = parent[k] or k
    while parent[k] ~= k do
      parent[k] = parent[parent[k]]
      k = parent[k]
    end
    return k
  end
  function self.union(a, b)
    a, b = self.find(a), self.find(b)
    if a ~= b then parent[a], powered[b] = b, powered[a] or powered[b] end
  end
  function self.set_powered(k) powered[self.find(k)] = true end
  function self.has_power(k) return powered[self.find(k)] == true end
  return self
end

local function add_links(group, connector)
  for _, wire in pairs(connector.connections) do group.union(key(connector), key(wire.target)) end
end

-- Networks on the two sides of a power switch are apart on purpose.
local function switches(surface, force, area, group)
  local ids, list = defines.wire_connector_id, {}
  local found = surface.find_entities_filtered{type = "power-switch", force = force, area = area}
  for _, ghost in pairs(surface.find_entities_filtered{ghost_type = "power-switch", force = force, area = area}) do
    found[#found + 1] = ghost
  end
  for _, switch in pairs(found) do
    local left = switch.get_wire_connector(ids.power_switch_left_copper, true)
    local right = switch.get_wire_connector(ids.power_switch_right_copper, true)
    add_links(group, left)
    add_links(group, right)
    list[#list + 1] = {key(left), key(right)}
  end
  return list
end

local function prototype_of(pole) return pole.type == "entity-ghost" and pole.ghost_prototype or pole.prototype end

-- Connect the given poles to each other and to the poles around them, shortest wires first, with
-- only as many wires as it takes to make one network.
function M.join(surface, force, poles, dry_run)
  local result = {poles = #poles, wires_added = 0, joined = {}, networks = 0, separate = {}}
  if #poles == 0 then return result end
  local copper = defines.wire_connector_id.pole_copper
  local box
  for _, pole in ipairs(poles) do
    local p = pole.position
    box = box or {left_top = {x = p.x, y = p.y}, right_bottom = {x = p.x, y = p.y}}
    box.left_top.x, box.left_top.y = math.min(box.left_top.x, p.x), math.min(box.left_top.y, p.y)
    box.right_bottom.x, box.right_bottom.y = math.max(box.right_bottom.x, p.x), math.max(box.right_bottom.y, p.y)
  end
  local around = {left_top = {x = box.left_top.x - CELL, y = box.left_top.y - CELL},
                  right_bottom = {x = box.right_bottom.x + CELL, y = box.right_bottom.y + CELL}}
  local group, cells, nodes, checked = groups(), {}, {}, {}
  for _, pole in pairs(find_poles(surface, force, around)) do
    local connector = pole.get_wire_connector(copper, true)
    local node = {x = pole.position.x, y = pole.position.y, connector = connector, key = key(connector),
                  reach = prototype_of(pole).get_max_wire_distance(pole.quality), name = pole.unit_number}
    nodes[pole.unit_number] = node
    if connector.is_ghost then add_links(group, connector)
    elseif not checked[node.key] then
      checked[node.key] = true
      if has_power(pole) then group.set_powered(node.key) end
    end
    local id = math.floor(node.x / CELL) .. "|" .. math.floor(node.y / CELL)
    cells[id] = cells[id] or {}
    table.insert(cells[id], node)
  end
  local apart = switches(surface, force, around, group)
  local function kept_apart(a, b)
    a, b = group.find(a), group.find(b)
    for _, sides in ipairs(apart) do
      local left, right = group.find(sides[1]), group.find(sides[2])
      if a == left and b == right or a == right and b == left then return true end
    end
    return false
  end

  local pairs_, asked = {}, {}
  for _, pole in ipairs(poles) do asked[pole.unit_number] = true end
  for _, pole in ipairs(poles) do
    local a = nodes[pole.unit_number]
    local cx, cy = math.floor(a.x / CELL), math.floor(a.y / CELL)
    for dx = -1, 1 do for dy = -1, 1 do
      for _, b in ipairs(cells[(cx + dx) .. "|" .. (cy + dy)] or {}) do
        -- Two asked poles meet twice; look at them once.
        if b ~= a and not (asked[b.name] and b.name < a.name) then
          local d = (a.x - b.x) ^ 2 + (a.y - b.y) ^ 2
          local reach = math.min(a.reach, b.reach)
          if d <= reach * reach + 0.001 and group.find(a.key) ~= group.find(b.key) then
            pairs_[#pairs_ + 1] = {a = a, b = b, d = d}
          end
        end
      end
    end end
  end
  table.sort(pairs_, function(p, q)
    if p.d ~= q.d then return p.d < q.d end
    if p.a.name ~= q.a.name then return p.a.name < q.a.name end
    return p.b.name < q.b.name
  end)
  for _, pair in ipairs(pairs_) do
    local a, b = pair.a, pair.b
    if group.find(a.key) ~= group.find(b.key) and not kept_apart(a.key, b.key)
      and (dry_run and a.connector.can_wire_reach(b.connector) or not dry_run and a.connector.connect_to(b.connector)) then
      group.union(a.key, b.key)
      result.wires_added = result.wires_added + 1
      if #result.joined < 20 then
        result.joined[#result.joined + 1] = {from = {x = a.x, y = a.y}, to = {x = b.x, y = b.y}}
      end
    end
  end

  local by_group, order = {}, {}
  for _, pole in ipairs(poles) do
    local node = nodes[pole.unit_number]
    local id = group.find(node.key)
    if not by_group[id] then
      by_group[id] = {example_pole = {x = node.x, y = node.y}, poles = 0, powered = group.has_power(id)}
      order[#order + 1] = by_group[id]
    end
    by_group[id].poles = by_group[id].poles + 1
  end
  table.sort(order, function(p, q) return p.poles > q.poles end)
  result.networks = #order
  if #order > 1 then for i = 1, math.min(#order, 10) do result.separate[i] = order[i] end end
  result.all_powered = true
  for _, entry in ipairs(order) do result.all_powered = result.all_powered and entry.powered end
  return result
end

M.operations.wire_poles = function(s, p)
  local surface = world.surface(s, p)
  local force = assert(game.forces[p.force or (s.agent and s.agent.valid and s.agent.force.name) or "player"], "Unknown force")
  assert(p.area, "area is required")
  local poles = find_poles(surface, force, p.area)
  assert(#poles <= MAX_POLES, #poles .. " poles; give a smaller area")
  local result = M.join(surface, force, poles, p.dry_run)
  result.dry_run = p.dry_run or nil
  return result
end

return M
