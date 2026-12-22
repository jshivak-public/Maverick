from schematic_generation import normalize_schematic_plan


def test_schematic_plan_preserves_pcb_readiness_metadata_from_canonical_component():
    architecture = {
        "title": "USB controller",
        "components": [{
            "id": "controller",
            "label": "USB MCU",
            "type": "controller",
            "layer": "control",
            "part_id": "controller",
            "manufacturer": "STMicroelectronics",
            "mpn": "STM32G0B1CBT6",
            "package": "LQFP-48",
            "pins": [
                {"number": "1", "label": "VBUS"},
                {"number": "2", "label": "GND"},
            ],
            "schematic_symbol": {"name": "STM32G0B1CBTx"},
            "symbol_verification_status": "datasheet_verified",
            "footprint": {"name": "LQFP-48_7x7mm_P0.5mm"},
            "footprint_verification_status": "library_verified",
            "pin_pad_map": {"1": "1", "2": "2"},
            "pin_pad_mapping_status": "verified",
            "key_ratings": {"supply_max_v": 3.6},
            "evidence": [{"type": "datasheet", "id": "DS13560"}],
            "evidence_status": "document_supported",
            "placement_constraints": {"decoupling_max_mm": 3},
            "mechanical_dimensions": {"width_mm": 7, "length_mm": 7},
            "lifecycle_status": "active",
            "availability_status": "available",
            "pcb_bound": True,
        }],
        "materials": [{"id": "controller", "name": "STM32 MCU"}],
        "connections": [],
    }
    plan = normalize_schematic_plan({
        "parts": [{"id": "controller", "source_component_ids": ["controller"], "symbol_type": "blank_ic"}],
        "nets": [],
    }, architecture)
    part = plan["parts"][0]
    assert part["mpn"] == "STM32G0B1CBT6"
    assert part["package"] == "LQFP-48"
    assert part["footprint_verification_status"] == "library_verified"
    assert part["pin_pad_mapping_status"] == "verified"
    assert part["mechanical_dimensions"]["width_mm"] == 7
    assert part["pcb_bound"] is True
