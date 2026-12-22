from architecture.cad_model import normalize_cad_model


def test_ai_only_cad_normalization_has_metadata_defaults_without_geometry_fallback():
    prototype = {
        "parts": [{"id": "camera", "name": "Camera", "dimensions": {"x": 25, "y": 24, "z": 9}}]
    }
    model = normalize_cad_model(
        {
            "version": 1,
            "units": "mm",
            "bodies": [{"id": "body_camera", "part_id": "camera", "feature_ids": ["feature_camera"]}],
            "features": [{
                "id": "feature_camera",
                "name": "Camera body",
                "type": "primitive_box",
                "body_id": "body_camera",
                "part_id": "camera",
                "parameters": {"width_mm": 25, "depth_mm": 24, "height_mm": 9},
            }],
        },
        prototype,
        include_derived_defaults=False,
    )

    assert [body["id"] for body in model["bodies"]] == ["body_camera"]
    assert [feature["id"] for feature in model["features"]] == ["feature_camera"]
    assert model["exports"]["maverick_cad_json"] is True
    assert model["capabilities"]["native_kernel"] is False
    assert model["history"] == []
