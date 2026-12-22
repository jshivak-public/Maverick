export const GRID_SIZE = 16;
export const SENSOR_PIN_SPACING = 24;

export const SYMBOL_SCALE = GRID_SIZE / SENSOR_PIN_SPACING;
export const SENSOR_SCALE = SYMBOL_SCALE;
export const NANO_SCALE = SYMBOL_SCALE;

export const PART_HALF_WIDTH = 32;
export const PART_SNAP_RADIUS = GRID_SIZE * 2;

export const NANO_VIEW_W = 360;
export const NANO_VIEW_H = 496;
export const NANO_VERTICAL_NUDGE = 8;

export const PART_VERTICAL_NUDGE = NANO_VERTICAL_NUDGE;

export const DEFAULT_COMPONENT = {
  id: "sensor-1",
  ref: "U2",
  name: "Upload Datasheet",
  type: "Sensor",
  protocols: [],
  pins: [],
  x: 320,
  y: 0,
};

export const PART_PALETTE = [
  {
    title: "Core Parts",
    items: [
      { type: "resistor", label: "10k", name: "Resistor", icon: "R" },
      { type: "capacitor", label: "0.1uF", name: "Capacitor", icon: "C" },
      { type: "inductor", label: "L", name: "Inductor", icon: "L" },
      { type: "potentiometer", label: "10k", name: "Potentiometer", icon: "POT" },
      { type: "led", label: "LED", name: "LED", icon: "LED" },
      { type: "pushbutton", label: "SW", name: "Push Button", icon: "BTN" },
      { type: "switch", label: "SW", name: "Switch", icon: "SW" },
    ],
  },
  {
    title: "Connectors",
    items: [
      { type: "connector", label: "J?", name: "2 Pin Connector", icon: "J2", pinCount: 2 },
      { type: "connector", label: "J?", name: "3 Pin Connector", icon: "J3", pinCount: 3 },
      { type: "connector", label: "J?", name: "4 Pin Connector", icon: "J4", pinCount: 4 },
      { type: "blank_connector", label: "J?", name: "Blank Connector", icon: "J?", pinCount: 4 },
    ],
  },
  {
    title: "ICs",
    items: [
      { type: "blank_ic", label: "U?", name: "Blank IC", icon: "IC", pinCount: 8 },
    ],
  },
  {
    title: "Power",
    items: [
      { type: "vcc", label: "3V3", name: "3.3V Rail", icon: "3V3" },
      { type: "vcc", label: "5V", name: "5V Rail", icon: "5V" },
      { type: "vcc", label: "VIN", name: "VIN Rail", icon: "VIN" },
      { type: "gnd", label: "GND", name: "Ground", icon: "GND" },
    ],
  },
];

export function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

export function snapToGrid(value) {
  return Math.round(value / GRID_SIZE) * GRID_SIZE;
}