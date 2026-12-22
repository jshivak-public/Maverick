import test from "node:test";
import assert from "node:assert/strict";
import { buildPcbReadinessReport, pcbReadinessIssuePrompt } from "./pcbReadiness.js";

function completePart(overrides = {}) {
  return {
    id: "arch_mcu",
    ref: "U1",
    label: "STM32 controller",
    type: "blank_ic",
    pins: [
      { number: "1", label: "VBUS" },
      { number: "2", label: "GND" },
    ],
    sourceComponentIds: ["mcu"],
    generatedFromArchitecture: true,
    mpn: "STM32G0B1CBT6",
    schematicSymbol: { name: "MCU_ST_STM32G0:STM32G0B1CBTx" },
    symbolVerificationStatus: "datasheet_verified",
    footprint: { name: "Package_QFP:LQFP-48_7x7mm_P0.5mm" },
    footprintVerificationStatus: "library_verified",
    package: "LQFP-48",
    pinPadMap: { "1": "1", "2": "2" },
    pinPadMappingStatus: "verified",
    keyRatings: { supply_min_v: 1.7, supply_max_v: 3.6 },
    evidence: [{ type: "datasheet", id: "DS13560" }],
    evidenceStatus: "document_supported",
    placementConstraints: { keepout_mm: 2, decoupling_max_mm: 3 },
    mechanicalDimensions: { width_mm: 7, length_mm: 7, height_mm: 1.6 },
    lifecycleStatus: "active",
    pcbBound: true,
    ...overrides,
  };
}

test("PCB readiness combines component qualification and board-level release gates", () => {
  const state = {
    schematicParts: [
      completePart(),
      {
        ...completePart({
          id: "arch_usb",
          ref: "J1",
          label: "USB-C connector",
          type: "connector",
          sourceComponentIds: ["usb"],
          mpn: "USB4105-GF-A",
          footprint: {},
          footprintVerificationStatus: "unverified",
          pinPadMap: {},
          pinPadMappingStatus: "unverified",
          placementConstraints: {},
          mechanicalDimensions: {},
        }),
      },
    ],
    traces: [
      { netId: "5V", netClass: "REGULATED_POWER", label: "5V" },
      { netId: "USB_DP", netClass: "DIGITAL", label: "USB D+" },
      { netId: "USB_DM", netClass: "DIGITAL", label: "USB D-" },
    ],
    pcbReadiness: {
      boardOutline: { dimensions: { width_mm: 60, height_mm: 40 }, approved: false },
    },
  };
  const architecture = {
    components: [{ id: "mcu" }, { id: "usb" }],
    power_rails: [],
    interfaces: [{ id: "usb_device", protocol: "USB 2.0" }],
  };
  const report = buildPcbReadinessReport(state, architecture);
  assert.equal(report.pcbBoundComponentCount, 2);
  assert.equal(report.ready, false);
  assert.ok(report.percent > 0 && report.percent < 100);
  assert.ok(report.issues.some((issue) => /verified footprints/.test(issue.message)));
  assert.ok(report.issues.some((issue) => /connector orientation/.test(issue.message)));
  assert.ok(report.issues.some((issue) => /power net/.test(issue.message)));
  assert.ok(report.issues.some((issue) => /Board outline has not been approved/.test(issue.message)));
  assert.ok(report.issues.some((issue) => /USB differential pair constraints are incomplete/.test(issue.message)));
});

test("fully evidenced components and constraints reach 100 percent", () => {
  const state = {
    schematicParts: [completePart()],
    traces: [{ netId: "3V3", netClass: "REGULATED_POWER", label: "3V3" }],
    pcbReadiness: {
      boardOutline: { dimensions: { width_mm: 50, height_mm: 30 }, approved: true },
      powerNets: [{ id: "3V3", currentRequirementA: 0.8 }],
    },
  };
  const report = buildPcbReadinessReport(state, { components: [{ id: "mcu" }] });
  assert.equal(report.percent, 100);
  assert.equal(report.ready, true);
  assert.equal(report.issues.length, 0);
});

test("unverified or obsolete lifecycle metadata remains a blocker", () => {
  const state = {
    schematicParts: [completePart({ lifecycleStatus: "active_or_unverified", availabilityStatus: "" })],
    pcbReadiness: { boardOutline: { dimensions: { width_mm: 50, height_mm: 30 }, approved: true } },
  };
  const report = buildPcbReadinessReport(state, { components: [{ id: "mcu" }] });
  assert.equal(report.componentReports[0].checks.lifecycle, false);
  assert.ok(report.issues.some((issue) => /lifecycle or availability status/.test(issue.message)));
});

test("PCB readiness issue prompt explicitly prohibits routing", () => {
  const prompt = pcbReadinessIssuePrompt({ message: "1 component lacks a verified footprint", partIds: ["arch_mcu"] }, {
    componentReports: [{ partId: "arch_mcu", label: "U1 · STM32 controller" }],
  });
  assert.match(prompt, /Do not route the board/);
  assert.match(prompt, /U1 · STM32 controller/);
});
