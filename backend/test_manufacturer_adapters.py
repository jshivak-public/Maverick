from manufacturer_adapters import (
    GenericManufacturerAdapter,
    get_manufacturer_adapter,
    get_manufacturer_adapter_for_url,
    source_candidates_for,
)


def _urls(manufacturer: str, mpn: str):
    return [item.url for item in source_candidates_for({"mpn": mpn}, manufacturer)]


def test_st_adapter_is_family_generic_across_multiple_stm32_orderables():
    assert _urls("STMicroelectronics", "STM32G0B1CBT6") == [
        "https://www.st.com/en/microcontrollers-microprocessors/stm32g0b1cb.html",
        "https://www.st.com/resource/en/datasheet/stm32g0b1cb.pdf",
    ]
    assert _urls("ST", "STM32G474RET6") == [
        "https://www.st.com/en/microcontrollers-microprocessors/stm32g474re.html",
        "https://www.st.com/resource/en/datasheet/stm32g474re.pdf",
    ]


def test_microchip_adapter_derives_family_without_exact_sku_catalog():
    assert _urls("Microchip", "MCP130T-315I/TT") == [
        "https://www.microchip.com/en-us/product/MCP130"
    ]
    assert _urls("Microchip Technology", "MCP2518FD-H/QBB") == [
        "https://www.microchip.com/en-us/product/MCP2518FD"
    ]
    assert _urls("Microchip", "MIC1832MY") == [
        "https://www.microchip.com/en-us/product/MIC1832"
    ]


def test_ti_adapter_exposes_family_and_orderable_routes_for_arbitrary_orderable_suffixes():
    urls = _urls("Texas Instruments", "TPS3431SDRBR")
    assert urls == [
        "https://www.ti.com/product/TPS3431",
        "https://www.ti.com/product/TPS3431/part-details/TPS3431SDRBR",
    ]
    assert _urls("TI", "TPS3431SDRBT")[-1].endswith("/part-details/TPS3431SDRBT")


def test_analog_adapter_strips_packaging_but_preserves_family_identity():
    adapter = get_manufacturer_adapter("Analog Devices")
    normalized = adapter.normalize_orderable_identity({"mpn": "MAX809TEXR+T"})
    assert normalized["packaging_base_candidates"] == ["MAX809TEXR"]
    assert _urls("Maxim Integrated", "MAX809TEXR+T") == [
        "https://www.analog.com/en/products/max809.html"
    ]


def test_nxp_adapter_uses_family_datasheet_route_not_one_orderable_url():
    assert _urls("NXP", "PCA9615DPZ") == [
        "https://www.nxp.com/docs/en/data-sheet/PCA9615.pdf"
    ]
    assert _urls("NXP Semiconductors", "PCA9615DPJ") == [
        "https://www.nxp.com/docs/en/data-sheet/PCA9615.pdf"
    ]


def test_infineon_adapter_removes_generic_opn_packaging_suffix():
    assert _urls("Infineon", "BTS7008-2EPAXUMA1") == [
        "https://www.infineon.com/part/BTS7008-2EPA"
    ]
    assert _urls("Infineon Technologies", "BTS7008-2EPAXUSA1") == [
        "https://www.infineon.com/part/BTS7008-2EPA"
    ]


def test_onsemi_adapter_uses_family_datasheet_for_multiple_orderables():
    assert _urls("onsemi", "NCP1117ST33T3G") == [
        "https://www.onsemi.com/pdf/datasheet/ncp1117-d.pdf"
    ]
    assert _urls("ON Semiconductor", "NCP1117DT50RKG") == [
        "https://www.onsemi.com/pdf/datasheet/ncp1117-d.pdf"
    ]


def test_generic_adapter_does_not_synthesize_unknown_product_urls():
    adapter = get_manufacturer_adapter("Example Devices", domains=("example.com",))
    assert isinstance(adapter, GenericManufacturerAdapter)
    assert adapter.discover_product_sources({"mpn": "ED1234"}) == ()
    assert adapter.discover_datasheet_sources({"mpn": "ED1234"}) == ()
    assert adapter.discovery_queries({"mpn": "ED1234"}, "example.com")[:2] == (
        '"ED1234" site:example.com',
        '"ED1234" datasheet site:example.com',
    )


def test_tmotor_browser_preference_is_site_capability_not_product_exception():
    assert get_manufacturer_adapter_for_url(
        "https://www.t-hobby.com/products/arbitrary-motor-family"
    ).preferred_fetch_strategy("https://www.t-hobby.com/products/arbitrary-motor-family") == "browser_first"
    assert get_manufacturer_adapter_for_url(
        "https://store.tmotor.com/product/arbitrary-controller.html"
    ).preferred_fetch_strategy("https://store.tmotor.com/product/arbitrary-controller.html") == "browser_first"
    assert get_manufacturer_adapter_for_url(
        "https://store.tmotor.com/support/manual.pdf"
    ).preferred_fetch_strategy("https://store.tmotor.com/support/manual.pdf") == "http_first"


def test_diodes_orderable_normalization_is_packaging_generic():
    adapter = get_manufacturer_adapter("Diodes Incorporated")
    assert adapter.normalize_orderable_identity({"mpn": "B340A-13-F"})["packaging_base_candidates"] == ["B340A"]
    assert adapter.normalize_orderable_identity({"mpn": "B360A-7-F"})["packaging_base_candidates"] == ["B360A"]


def test_tmotor_variant_parser_accepts_family_plus_kv_without_exact_model_catalog():
    adapter = get_manufacturer_adapter("T-MOTOR")
    first = adapter.parse_product_variant({"mpn": "V2207V2-1750KV"})
    second = adapter.parse_product_variant({"mpn": "F60PROV-2020KV"})
    assert first["variant_attributes"]["kv"] == 1750
    assert first["product_family"] == "V2207V2"
    assert second["variant_attributes"]["kv"] == 2020
    assert second["product_family"] == "F60PROV"


def test_tmotor_discovery_queries_use_family_variant_not_only_synthetic_mpn():
    adapter = get_manufacturer_adapter("T-MOTOR")
    queries = adapter.discovery_queries({"mpn": "V2207V2-2550KV"}, "tmotor.com")
    assert any("2550KV" in query and "tmotor.com" in query for query in queries)
    assert any("V2207V2" in query or "V 2207 V 2" in query for query in queries)


def test_microchip_discovery_queries_keep_exact_orderable_and_family_ordering_lane():
    adapter = get_manufacturer_adapter("Microchip")
    queries = adapter.discovery_queries({"mpn": "MCP130T-315I/TT"}, "microchip.com")
    assert any("MCP130T-315I/TT" in query for query in queries)
    assert any("MCP130" in query and "ordering information" in query for query in queries)
