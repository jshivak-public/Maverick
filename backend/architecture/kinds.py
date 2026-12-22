"""Generic hardware kind and support/tool classification helpers."""

TEMPORARY_SUPPORT_TERMS = (
    "smoke stopper",
    "smokestopper",
    "charger",
    "balance charger",
    "multimeter",
    "oscilloscope",
    "programmer",
    "debug probe",
    "soldering iron",
    "soldering kit",
    "flux",
    "solder",
    "prop balancer",
    "test fixture",
    "bench test",
    "temporary inline protector",
    "temporary",
    "first-power-up",
    "first power-up",
    "bench supply",
    "lab supply",
    "heatshrink",
    "heat shrink",
    "screw",
    "screws",
    "standoff",
    "standoffs",
    "zip tie",
    "zip ties",
    "locknut",
    "locknuts",
    "washer",
    "washers",
    "loose connector",
    "loose connectors",
    "loose wire",
    "loose wires",
)

PERMANENT_PROTECTION_TERMS = (
    "fuse",
    "polyfuse",
    "ptc",
    "breaker",
    "bms",
    "battery management system",
    "protection board",
    "tvs",
    "transient suppressor",
    "transient clamp",
    "surge suppressor",
    "protection diode",
    "flyback diode",
    "current limiter",
    "current-limited",
    "relay",
    "power switch",
    "inline switch",
    "rocker switch",
    "toggle switch",
    "on/off switch",
    "on off switch",
    "ubec",
    "bec",
    "regulator",
    "buck",
    "boost",
    "power distribution module",
    "power distribution board",
    "pdb",
)


def text_has_any(text, terms):
    lowered = str(text or "").lower()
    return any(term in lowered for term in terms)


def is_temporary_support_text(text):
    return text_has_any(text, TEMPORARY_SUPPORT_TERMS)


def is_permanent_protection_text(text):
    return text_has_any(text, PERMANENT_PROTECTION_TERMS)
