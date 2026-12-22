import test from "node:test";
import assert from "node:assert/strict";
import { aiSchematicPlanToState } from "./architectureToSchematic.js";

const pin = (number, label, extra = {}) => ({
  number,
  label,
  name: label,
  function: label,
  catalog_pin: Boolean(extra.catalog_pin),
  aliases: extra.aliases || [],
  preferred_aliases: extra.preferred_aliases || [],
  ...extra,
});

test("partial pin catalogs preserve compiler-selected duplicate-label terminals without duplicating ordinary pins", () => {
  const architecture = {
    title: "Partial catalog endpoint identity",
    materials: [],
    components: [
      { id: "main_fuse", label: "Main fuse", type: "Passive", pins: ["BAT_IN", "BAT_OUT"] },
      { id: "disconnect", label: "Disconnect", type: "Power Distribution", pins: ["IN", "OUT"] },
      { id: "regulator", label: "5 V regulator", type: "Regulator", pins: ["5V_OUT"] },
      { id: "controller", label: "Controller", type: "Controller", pins: ["E5V"] },
      { id: "vision", label: "Vision computer", type: "Computer", pins: ["5V"] },
    ],
    connections: [],
  };
  const plan = {
    title: architecture.title,
    parts: [
      {
        id: "main_fuse",
        source_component_ids: ["main_fuse"],
        pin_catalog_complete: false,
        pins: [pin("1", "BAT_IN"), pin("2", "BAT_OUT")],
      },
      {
        id: "disconnect",
        source_component_ids: ["disconnect"],
        pin_catalog_complete: false,
        pins: [pin("1", "IN"), pin("2", "OUT")],
      },
      {
        id: "regulator",
        source_component_ids: ["regulator"],
        pin_catalog_complete: false,
        pins: [pin("5V_OUT", "5V_OUT")],
      },
      {
        id: "controller",
        source_component_ids: ["controller"],
        pin_catalog_complete: false,
        pins: [pin("1", "E5V")],
      },
      {
        id: "vision",
        source_component_ids: ["vision"],
        pin_catalog_complete: false,
        pins: [
          pin("H1-2", "5V", {
            catalog_pin: true,
            aliases: ["5V", "5V_LOGIC"],
            preferred_aliases: ["5V", "5V_LOGIC"],
          }),
          pin("H1-4", "5V", { catalog_pin: true, aliases: ["5V"] }),
        ],
      },
    ],
    nets: [
      {
        id: "arch_c02",
        label: "VBAT_FUSED",
        net_class: "POWER",
        endpoints: [
          { part_id: "main_fuse", pin: "BAT_OUT", pin_number: "2" },
          { part_id: "disconnect", pin: "IN", pin_number: "1" },
        ],
        connection_segments: [{
          source_connection_id: "c02",
          from_part_id: "main_fuse",
          from_pin: "BAT_OUT",
          from_pin_number: "2",
          to_part_id: "disconnect",
          to_pin: "IN",
          to_pin_number: "1",
        }],
      },
      {
        id: "arch_c08",
        label: "5V_LOGIC",
        net_class: "POWER",
        preferred_hub_part_id: "regulator",
        endpoints: [
          { part_id: "regulator", pin: "5V_OUT", pin_number: "5V_OUT" },
          { part_id: "controller", pin: "E5V", pin_number: "1" },
          { part_id: "vision", pin: "5V", pin_number: "H1-2" },
        ],
        connection_segments: [
          {
            source_connection_id: "c08",
            from_part_id: "regulator",
            from_pin: "5V_OUT",
            from_pin_number: "5V_OUT",
            to_part_id: "controller",
            to_pin: "E5V",
            to_pin_number: "1",
          },
          {
            source_connection_id: "c10",
            from_part_id: "regulator",
            from_pin: "5V_OUT",
            from_pin_number: "5V_OUT",
            to_part_id: "vision",
            to_pin: "5V",
            to_pin_number: "H1-2",
          },
        ],
      },
    ],
  };

  const state = aiSchematicPlanToState(plan, architecture);
  assert.deepEqual(state.renderedSemanticIssues, []);

  const fuse = state.schematicParts.find((part) => part.architectureInstanceId === "main_fuse");
  const disconnect = state.schematicParts.find((part) => part.architectureInstanceId === "disconnect");
  assert.deepEqual(fuse.pins.map((item) => item.number), ["1", "2"]);
  assert.deepEqual(disconnect.pins.map((item) => item.number), ["1", "2"]);

  const fiveVoltPins = new Set(
    state.traces
      .filter((trace) => trace.netId === "arch_c08" && !trace.visualOnly)
      .flatMap((trace) => trace.points.map((point) => point.pinId)),
  );
  assert.ok(fiveVoltPins.has("arch_vision-pin-H1-2"));
  assert.ok(!fiveVoltPins.has("arch_vision-pin-H1-4"));
});
