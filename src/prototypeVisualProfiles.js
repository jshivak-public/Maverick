function textOf(part = {}) {
  const metadata = part?.metadata || {};
  return [
    part.id,
    part.name,
    part.category,
    part.primitive,
    metadata.visual_profile,
    metadata.model_key,
    metadata.exact_part,
    metadata.material_name,
    metadata.material_category,
    metadata.role,
    metadata.product_model,
    metadata.product_family,
    ...(Array.isArray(metadata.visual_features) ? metadata.visual_features : []),
  ].filter(Boolean).join(" ").toLowerCase();
}

const explicitRules = [
  [/raspberry_pi_camera_module_3/, "raspberry_pi_camera_module_3"],
  [/raspberry_pi_4_model_b/, "raspberry_pi_4_model_b"],
  [/nucleo_f405rg/, "nucleo_f405rg"],
  [/bno085_breakout/, "bno085_breakout"],
  [/vl53l1x_carrier/, "vl53l1x_carrier"],
  [/cytron_mdds30/, "cytron_mdds30"],
  [/sparkfun_bob_12009/, "sparkfun_bob_12009"],
  [/pololu_d24v90f5/, "pololu_d24v90f5"],
  [/albright_sw80/, "albright_sw80"],
  [/littelfuse_mega_fuse/, "littelfuse_mega_fuse"],
  [/blue_sea_busbar/, "blue_sea_busbar"],
  [/litime_lifepo4_battery/, "litime_lifepo4_battery"],
  [/camera_module/, "camera_module"],
  [/single_board_computer/, "single_board_computer"],
  [/development_board/, "development_board"],
  [/imu_breakout/, "imu_breakout"],
  [/tof_module/, "tof_module"],
  [/dual_motor_driver/, "dual_motor_driver"],
  [/dc_contactor/, "dc_contactor"],
  [/bolt_down_fuse/, "bolt_down_fuse"],
  [/busbar/, "busbar"],
  [/dc_dc_regulator/, "dc_dc_regulator"],
  [/logic_level_translator/, "logic_level_translator"],
  [/payload_box/, "payload_box"],
  [/sensor_module/, "sensor_module"],
  [/computer_module/, "computer_module"],
  [/enclosure_body/, "enclosure_body"],
  [/structural_frame/, "structural_frame"],
  [/relay_module/, "relay_module"],
  [/connector_module/, "connector_module"],
  [/rover_chassis|vehicle_chassis/, "chassis"],
  [/cargo_tray|payload_tray|delivery_tray/, "cargo_tray"],
  [/traction_battery|battery_pack/, "battery"],
  [/drive_wheel|traction_wheel|road_wheel/, "wheel"],
  [/wheel_hub|shaft_coupler|drive_hub/, "wheel_hub"],
  [/geared_drive_motor|traction_motor|gear_motor/, "geared_motor"],
  [/forward_sensor|range_sensor|tof_sensor|fiducial_sensor/, "sensor"],
  [/controller_board|compute_board|interface_board/, "development_board"],
  [/motor_driver/, "dual_motor_driver"],
  [/power_distribution/, "busbar"],
  [/logic_regulator/, "dc_dc_regulator"],
  [/power_module/, "power_module"],
  [/service_deck|electronics_deck|mounting_plane/, "service_deck"],
  [/motor_bracket|motor_mount|gearbox_bracket/, "motor_bracket"],
  [/sensor_rail|sensor_datum|sensor_mount/, "sensor_rail"],
  [/emergency_stop|e_stop|mushroom_switch/, "emergency_stop"],
  [/structural_mount|support_bracket/, "structural_mount"],
  [/battery_strap|lipo_strap|hook_and_loop_retention/, "battery_strap"],
  [/source_one_rear_tpu_sma_mount|tpu.*sma.*mount|antenna_mount/, "antenna_mount"],
  [/2_4ghz_t_antenna|elrs.*antenna/, "elrs_antenna"],
  [/aos_5_v5_frame|fpv_drone_frame/, "drone_frame"],
  [/fpv_tri_blade_propeller/, "tri_blade_propeller"],
  [/fpv_brushless_motor/, "brushless_motor"],
  [/speedybee_f405_v4|flight_controller/, "flight_controller"],
  [/fpv_4in1_esc/, "four_in_one_esc"],
  [/fpv_lipo_battery/, "lipo_battery"],
  [/fpv_camera/, "fpv_camera"],
  [/analog_vtx/, "analog_vtx"],
  [/elrs_receiver/, "elrs_receiver"],
  [/recovery_beeper/, "recovery_beeper"],
  [/electrolytic_capacitor/, "electrolytic_capacitor"],
  [/rf_pigtail/, "rf_pigtail"],
  [/fpv_lollipop_antenna|ground_monitor_antenna/, "lollipop_antenna"],
  [/radio_transmitter/, "radio_transmitter"],
  [/fpv_ground_monitor/, "ground_monitor"],
];

export function resolvePrototypeVisualModel(part = {}) {
  const metadata = part?.metadata || {};
  const explicit = String(metadata.visual_profile || metadata.model_key || "").toLowerCase();
  const primitive = String(part?.primitive || "").toLowerCase();
  const text = textOf(part);

  if (explicit) {
    const match = explicitRules.find(([pattern]) => pattern.test(explicit));
    if (match) return match[1];
  }

  // Exact products and distinctive families are resolved before broad words such
  // as "board" or "sensor". This prevents a CSI camera from becoming a random PCB.
  if (/raspberry pi camera module 3|camera module 3(?: wide)?/.test(text)) return "raspberry_pi_camera_module_3";
  if (/raspberry pi 4 model b|raspberry pi 4\b/.test(text)) return "raspberry_pi_4_model_b";
  if (/nucleo[- ]?f405rg|stm32f405rg nucleo|nucleo.*f405/.test(text)) return "nucleo_f405rg";
  if (/bno0?85|9[- ]?dof orientation imu/.test(text)) return "bno085_breakout";
  if (/vl53l1x|pololu item 3415/.test(text)) return "vl53l1x_carrier";
  if (/cytron mdds30|\bmdds30\b/.test(text)) return "cytron_mdds30";
  if (/sparkfun.*bob[- ]?12009|logic level converter 4[- ]?channel/.test(text)) return "sparkfun_bob_12009";
  if (/d24v90f5|pololu 5v[, ]+9a step[- ]?down/.test(text)) return "pololu_d24v90f5";
  if (/albright sw80|sw80[- ]?24p/.test(text)) return "albright_sw80";
  if (/littelfuse mega|0298040|mega.*bolt[- ]?down fuse/.test(text)) return "littelfuse_mega_fuse";
  if (/blue sea systems 2301|common busbar/.test(text)) return "blue_sea_busbar";
  if (/litime 24v 50ah|24 v 50 ah lifepo4|25\.6 v[, ]+50 ah/.test(text)) return "litime_lifepo4_battery";

  if (primitive === "drone_frame") return "drone_frame";
  if (/battery.*strap|lipo.*strap|retention strap|hook[- ]?and[- ]?loop/.test(text)) return "battery_strap";
  if (/source one.*tpu.*sma.*mount|tpu.*antenna.*mount|rear.*antenna mount/.test(text)) return "antenna_mount";
  if (/elrs.*antenna|2\.?4\s*ghz.*(?:t[- ]?)?antenna|diversity antenna/.test(text)) return "elrs_antenna";
  if (primitive === "ring" && /prop|rotor/.test(text)) return "tri_blade_propeller";
  if (/propeller|tri[- ]?blade|rotor/.test(text)) return "tri_blade_propeller";
  if (/brushless.*motor|motor.*brushless|2306|2207/.test(text)) return "brushless_motor";
  if (/4[- ]?in[- ]?1.*esc|four[- ]?in[- ]?one.*esc|blheli.*esc/.test(text)) return "four_in_one_esc";
  if (/flight controller|\bf405\b.*flight|\bf7\b.*controller/.test(text)) return "flight_controller";
  if (/\b(?:6s|4s|lipo)\b.*battery|battery.*\b(?:6s|4s|lipo)\b/.test(text)) return "lipo_battery";
  if (/fpv camera|runcam|foxeer.*camera/.test(text)) return "fpv_camera";
  if (/video transmitter|analog vtx|\bvtx\b/.test(text)) return "analog_vtx";
  if (/elrs receiver|expresslrs receiver|radiomaster rp\d/.test(text)) return "elrs_receiver";
  if (/finder 2|recovery beeper|self-powered beeper|buzzer/.test(text)) return "recovery_beeper";
  if (/1000\s*u?f|electrolytic capacitor|input capacitor/.test(text)) return "electrolytic_capacitor";
  if (/mmcx.*sma|rf pigtail|coaxial pigtail/.test(text)) return "rf_pigtail";
  if (/lollipop|rhcp antenna|aircraft antenna/.test(text)) return "lollipop_antenna";
  if (/radiomaster pocket|radio transmitter|pilot.*transmitter/.test(text)) return "radio_transmitter";
  if (/fpv monitor|ground monitor|diversity.*monitor|lcd5802/.test(text)) return "ground_monitor";

  if (/\b(?:csi|mipi)\b.*(?:camera|imager)|(?:camera|imager).*\b(?:csi|mipi)\b|camera module|fiducial camera|vision camera/.test(text)) return "camera_module";
  if (/time[- ]?of[- ]?flight|\btof\b|laser ranging|distance sensor/.test(text)) return "tof_module";
  if (/\bimu\b|inertial|accelerometer|gyroscope|orientation sensor|magnetometer/.test(text)) return "imu_breakout";
  if (/raspberry pi|single[- ]?board computer|companion computer|edge computer|compute module/.test(text)) return "single_board_computer";
  if (/nucleo|arduino|esp32|development board|microcontroller board|controller board/.test(text)) return "development_board";
  if (/dual[- ]?channel.*motor driver|motor driver|h[- ]?bridge/.test(text)) return "dual_motor_driver";
  if (/dc contactor|main contactor|traction contactor|motor safety contactor|battery contactor/.test(text)) return "dc_contactor";
  if (/(?:mega|midi|bolt[- ]?down).*fuse|main dc fuse|main fuse/.test(text)) return "bolt_down_fuse";
  if (/busbar|bus bar|power distribution|distribution block|fused distribution/.test(text)) return "busbar";
  if (/buck|step[- ]?down|dc[/ -]?dc|voltage regulator|logic regulator/.test(text)) return "dc_dc_regulator";
  if (/level shifter|level translator|logic translator|encoder translator/.test(text)) return "logic_level_translator";
  if (/payload|cargo|delivery package|carried load/.test(text) && !/tray/.test(text)) return "payload_box";
  if (/camera|imager|vision sensor/.test(text)) return "camera_module";
  if (/enclosure|housing|case|cabinet|electronics bay/.test(text)) return "enclosure_body";
  if (/structural frame|base frame|machine frame|support frame|baseplate|base plate/.test(text)) return "structural_frame";
  if (/watchdog|safety relay|control relay|relay module/.test(text)) return "relay_module";
  if (/plug|socket|connector|terminal block|junction/.test(text)) return "connector_module";

  if (/electronics deck|service deck|mounting plane|equipment plate/.test(text)) return "service_deck";
  if (/motor.*(?:bracket|mount)|(?:bracket|mount).*motor/.test(text)) return "motor_bracket";
  if (/(?:sensor|camera).*(?:rail|datum|mount)|(?:rail|datum).*(?:sensor|camera)/.test(text)) return "sensor_rail";
  if (/emergency[- ]?stop|\be[- ]?stop\b|mushroom switch/.test(text)) return "emergency_stop";
  if (/structural mount|support bracket/.test(text)) return "structural_mount";
  if (/rover_chassis|\bchassis\b|\bframe\b/.test(text) && !/tray/.test(text)) return "chassis";
  if (/cargo_tray|payload tray|delivery tray|\btray\b/.test(text)) return "cargo_tray";
  if (/battery/.test(text)) return "battery";
  if (/wheel|tire/.test(text)) return "wheel";
  if (/motor/.test(text) && !/driver/.test(text)) return "geared_motor";
  if (/sensor|lidar|receiver|detector/.test(text)) return "sensor_module";
  if (/board|controller|computer/.test(text)) return "computer_module";
  if (/driver|regulator|converter|fuse|contactor|distribution|connector|switch/.test(text)) return "power_module";
  return "generic";
}

const VISUAL_CATEGORY_MAP = Object.freeze({
  wheel: "wheel",
  wheel_hub: "connector",
  geared_motor: "motor",
  brushless_motor: "motor",
  battery: "battery",
  litime_lifepo4_battery: "battery",
  lipo_battery: "battery",
  chassis: "structure",
  structural_frame: "structure",
  drone_frame: "structure",
  cargo_tray: "structure",
  payload_box: "mechanical_load",
  enclosure_body: "enclosure",
  service_deck: "structure",
  motor_bracket: "structure",
  sensor_rail: "structure",
  structural_mount: "structure",
  battery_strap: "structure",
  antenna_mount: "structure",
  elrs_antenna: "communication",
  camera_module: "sensor",
  raspberry_pi_camera_module_3: "sensor",
  tof_module: "sensor",
  vl53l1x_carrier: "sensor",
  imu_breakout: "sensor",
  bno085_breakout: "sensor",
  sensor_module: "sensor",
  sensor: "sensor",
  single_board_computer: "board",
  raspberry_pi_4_model_b: "board",
  development_board: "board",
  nucleo_f405rg: "board",
  computer_module: "board",
  dual_motor_driver: "board",
  cytron_mdds30: "board",
  four_in_one_esc: "board",
  flight_controller: "board",
  analog_vtx: "board",
  elrs_receiver: "board",
  recovery_beeper: "board",
  dc_dc_regulator: "board",
  pololu_d24v90f5: "board",
  logic_level_translator: "board",
  sparkfun_bob_12009: "board",
  power_module: "connector",
  dc_contactor: "connector",
  albright_sw80: "connector",
  bolt_down_fuse: "connector",
  littelfuse_mega_fuse: "connector",
  busbar: "connector",
  blue_sea_busbar: "connector",
  relay_module: "connector",
  connector_module: "connector",
  emergency_stop: "connector",
  electrolytic_capacitor: "connector",
  rf_pigtail: "connector",
  tri_blade_propeller: "actuator",
  fpv_camera: "sensor",
  lollipop_antenna: "communication",
  radio_transmitter: "communication",
  ground_monitor: "communication",
});

const CANONICAL_CATEGORIES = new Set([
  "structure", "enclosure", "battery", "motor", "wheel", "board", "sensor",
  "connector", "actuator", "communication", "mechanical_load", "placeholder",
]);

/**
 * Canonicalize loose model-authored labels (for example `traction_load` or
 * `power_source`) into the small category vocabulary consumed by the virtual
 * prototype normalizer and renderer.
 */
export function resolvePrototypeCategory(part = {}) {
  const raw = String(part?.category || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  const categoryAliases = {
    payload_support: "structure",
    mounting: "structure",
    retention: "structure",
    sensor_mount: "structure",
    service_interface: "structure",
    traction_load: "wheel",
    power_source: "battery",
  };
  if (categoryAliases[raw]) return categoryAliases[raw];
  const visualModel = resolvePrototypeVisualModel(part);
  const visualCategory = VISUAL_CATEGORY_MAP[visualModel];
  if (visualCategory) return visualCategory;
  if (CANONICAL_CATEGORIES.has(raw)) return raw;

  const text = textOf(part);
  if (/\b(?:wheel|tire|roller)\b/.test(text)) return "wheel";
  if (/\b(?:gear ?motor|gearmotor|traction motor|drive motor|actuator motor)\b/.test(text) && !/driver/.test(text)) return "motor";
  if (/\b(?:battery|power pack)\b/.test(text)) return "battery";
  if (/\b(?:chassis|frame|deck|tray|bracket|mount)\b/.test(text)) return "structure";
  if (/\b(?:camera|sensor|imu|lidar|tof|detector)\b/.test(text)) return "sensor";
  if (/\b(?:controller|computer|pcb|board|driver|regulator|converter)\b/.test(text)) return "board";
  if (/\b(?:connector|contactor|fuse|bus ?bar|switch|terminal|relay)\b/.test(text)) return "connector";
  return raw || "placeholder";
}
