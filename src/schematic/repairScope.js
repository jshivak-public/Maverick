const list = (value) => (Array.isArray(value) ? value : []);
const text = (value) => String(value || "").trim();

const SCHEMATIC_ACTIONS = new Set(["connect_pins", "disconnect_pins", "move_part", "add_trace", "remove_trace", "replace_trace", "set_trace_properties", "mark_nonconductive", "modify_pin_metadata", "merge_equivalent_pins", "map_architecture_connection", "add_support_network"]);
const ARCHITECTURE_ACTIONS = new Set(["add_component", "replace_component", "add_architecture_connection", "add_architecture_pin", "split_architecture_pin", "change_supply_topology", "change_component_interface", "update_requirement_subsystem", "architecture_patch"]);

export function classifyRepairScope(patch, schematicState = {}) {
  const actions = [...list(patch?.resolution_actions), ...list(patch?.architecture_actions), ...list(patch?.system_operations)];
  const pinIds = new Set(list(schematicState?.schematicParts).flatMap((part) => list(part?.pins).map((pin, index) => `${text(part?.id)}-pin-${text(pin?.number) || index + 1}`)));
  const netIds = new Set(list(schematicState?.traces).map((trace) => text(trace?.netId)).filter(Boolean));
  let hasSchematic = list(patch?.pin_patches).length > 0 || list(patch?.support_requirements).length > 0;
  let hasArchitecture = false;
  const reasons = [];
  for (const action of actions) {
    const type = text(action?.type || action?.operation || action?.action).toLowerCase();
    if (ARCHITECTURE_ACTIONS.has(type)) { hasArchitecture = true; reasons.push(`${type} changes the architecture graph`); continue; }
    if (!SCHEMATIC_ACTIONS.has(type)) continue;
    if (type === "connect_pins") {
      const from = text(action?.fromPinId || action?.from_pin_id);
      const to = text(action?.toPinId || action?.to_pin_id);
      const net = text(action?.netId || action?.net_id);
      if (!pinIds.has(from) || !pinIds.has(to) || (net && !netIds.has(net))) { hasArchitecture = true; reasons.push("connect_pins references an endpoint or net absent from the schematic"); continue; }
    }
    hasSchematic = true;
  }
  if (hasArchitecture) return { scope: "architecture_patch", reasons };
  if (hasSchematic) return { scope: "schematic_patch", reasons };
  return { scope: "blocked", reasons: ["No applicable typed repair operation was supplied"] };
}
