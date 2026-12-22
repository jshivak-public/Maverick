"""Manufacturer capability adapters for source discovery and identity conventions.

Adapters encode *manufacturer-level* conventions only.  They may know official
root domains, stable family URL schemes, orderable/package syntax, and whether a
manufacturer site normally requires a browser.  They must not carry exact live
blocker SKUs, injected ratings, or one-product source overrides.

Every URL returned here is a discovery hypothesis.  It becomes authoritative
only after the normal domain, fetch, parse, identity-binding, and evidence
promotion gates succeed.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping, Sequence
from urllib.parse import quote, urlparse


def _text(value: Any) -> str:
    return str(value or "").strip()


def _compact(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", _text(value)).upper()


def _name_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _text(value).casefold()).strip()


def _identity_mapping(identity: Any) -> Mapping[str, Any]:
    if isinstance(identity, Mapping):
        return identity
    result: dict[str, Any] = {}
    for key in (
        "manufacturer", "canonical_manufacturer", "mpn", "manufacturer_product_number",
        "product_family", "ordering_code", "catalog_sku", "display_name", "variant_attributes",
    ):
        value = getattr(identity, key, None)
        if value not in (None, "", (), [], {}):
            result[key] = value
    return result


def identity_code(identity: Any) -> str:
    data = _identity_mapping(identity)
    return _text(
        data.get("manufacturer_product_number")
        or data.get("mpn")
        or data.get("ordering_code")
        or data.get("catalog_sku")
        or data.get("product_family")
        or data.get("display_name")
    )


def identity_family(identity: Any) -> str:
    data = _identity_mapping(identity)
    return _text(data.get("product_family"))


@dataclass(frozen=True, slots=True)
class ManufacturerSourceCandidate:
    url: str
    source_type: str
    rationale: str


class ManufacturerAdapter:
    """Default capability adapter.

    Unknown manufacturers intentionally fall back to official-domain browsing;
    this base class does not try to synthesize product URLs.
    """

    canonical_name: str = ""
    aliases: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()

    def canonicalize_manufacturer(self, manufacturer: Any) -> str:
        value = _text(manufacturer)
        if not self.canonical_name:
            return value
        key = _name_key(value)
        accepted = {_name_key(self.canonical_name), *(_name_key(alias) for alias in self.aliases)}
        return self.canonical_name if key in accepted else value

    def discover_product_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        return ()

    def discover_datasheet_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        return ()

    def discover_ordering_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        return ()

    def normalize_orderable_identity(self, identity: Any) -> Mapping[str, Any]:
        code = identity_code(identity)
        return {"orderable_variant": code, "packaging_base_candidates": []} if code else {}

    def parse_product_variant(self, identity: Any) -> Mapping[str, Any]:
        return {}

    def preferred_fetch_strategy(self, url: str) -> str:
        return "http_first"

    def discovery_queries(self, identity: Any, domain: str = "") -> Sequence[str]:
        code = identity_code(identity)
        domain = _text(domain).casefold().strip(".") or (self.domains[0] if self.domains else "")
        if not code:
            return ()
        queries: list[str] = []
        if domain:
            queries.extend((f'"{code}" site:{domain}', f'"{code}" datasheet site:{domain}'))
        if self.canonical_name:
            queries.append(f'"{code}" datasheet "{self.canonical_name}"')
        return tuple(dict.fromkeys(queries))

    def bind_document_identity(self, selected_code: Any, raw_text: str) -> Mapping[str, Any] | None:
        return None

    def owns_url(self, url: str) -> bool:
        host = (urlparse(_text(url)).hostname or "").casefold().strip(".")
        return bool(host and any(host == domain or host.endswith("." + domain) for domain in self.domains))


class STMicroelectronicsAdapter(ManufacturerAdapter):
    canonical_name = "STMicroelectronics"
    aliases = ("ST", "ST Microelectronics")
    domains = ("st.com",)

    @staticmethod
    def _family(code: str) -> tuple[str, str]:
        compact = _compact(code)
        # STM32 orderables append package/temperature fields to the base device
        # name used by st.com product pages (for example ...CBT6 -> ...CB).
        if re.fullmatch(r"STM32[A-Z0-9]{7,}", compact) and len(compact) > 2:
            return compact[:-2], "microcontrollers-microprocessors"
        # STM8xx reset/supervisor families use a family page independent of the
        # threshold/package orderable suffix.
        match = re.match(r"^(STM8(?:09|10|11|12))", compact)
        if match:
            return match.group(1), "reset-and-supervisor-ics"
        return "", ""

    def parse_product_variant(self, identity: Any) -> Mapping[str, Any]:
        family, category = self._family(identity_code(identity))
        return {"product_family": family, "st_category": category} if family else {}

    def discover_product_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        family, category = self._family(identity_code(identity))
        if not family:
            return ()
        return (ManufacturerSourceCandidate(
            f"https://www.st.com/en/{category}/{family.lower()}.html",
            "manufacturer_product_page",
            "st_family_url_convention",
        ),)

    def discover_datasheet_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        family, _ = self._family(identity_code(identity))
        if not family:
            return ()
        # ST's public datasheet namespace is family-based across STM32 devices.
        # This is a manufacturer capability convention, not a part-specific URL.
        return (ManufacturerSourceCandidate(
            f"https://www.st.com/resource/en/datasheet/{family.lower()}.pdf",
            "manufacturer_datasheet",
            "st_family_datasheet_convention",
        ),)


class MicrochipAdapter(ManufacturerAdapter):
    canonical_name = "Microchip Technology"
    aliases = ("Microchip", "Micrel")
    domains = ("microchip.com",)

    @staticmethod
    def _family(code: str) -> str:
        raw = _text(code).upper().replace(" ", "")
        # Microchip orderables commonly place package/grade fields after a
        # hyphen.  The optional T immediately following an all-numeric MCP
        # device number is a tape-and-reel designator, not part of the family.
        head = raw.split("-", 1)[0]
        mcp = re.fullmatch(r"(MCP\d{3,5})(T)?", head)
        if mcp:
            return mcp.group(1)
        if re.fullmatch(r"MCP\d{3,5}[A-Z]{1,4}", head):
            return head
        mic = re.match(r"^(MIC\d{3,5})", head)
        return mic.group(1) if mic else ""

    def parse_product_variant(self, identity: Any) -> Mapping[str, Any]:
        family = identity_family(identity) or self._family(identity_code(identity))
        return {"product_family": family} if family else {}

    def discover_product_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        family = identity_family(identity) or self._family(identity_code(identity))
        if not family:
            return ()
        return (ManufacturerSourceCandidate(
            f"https://www.microchip.com/en-us/product/{quote(family)}",
            "manufacturer_product_page",
            "microchip_family_product_route",
        ),)

    def discovery_queries(self, identity: Any, domain: str = "") -> Sequence[str]:
        code = identity_code(identity)
        family = identity_family(identity) or self._family(code)
        domain = _text(domain).casefold().strip(".") or "microchip.com"
        queries = list(super().discovery_queries(identity, domain))
        if family:
            queries.extend((
                f'"{family}" datasheet site:{domain}',
                f'"{family}" "ordering information" site:{domain}',
            ))
        if code and family and _compact(code) != _compact(family):
            queries.insert(0, f'"{code}" "{family}" site:{domain}')
        return tuple(dict.fromkeys(queries))


class TexasInstrumentsAdapter(ManufacturerAdapter):
    canonical_name = "Texas Instruments"
    aliases = ("TI",)
    domains = ("ti.com",)

    @staticmethod
    def _family(code: str) -> str:
        raw = _text(code).upper()
        # Prefer an explicit family when present.  Otherwise use conservative
        # TI WPN prefixes that end at the numeric device identifier; package /
        # tape-reel suffixes follow this identifier in the common orderables.
        match = re.match(r"^((?:TPS|TLV|LM|DRV|INA|SN|TCAN|TMS)\d[A-Z0-9-]*?\d)(?=[A-Z]{2,}|$)", raw)
        return match.group(1) if match else ""

    def parse_product_variant(self, identity: Any) -> Mapping[str, Any]:
        family = identity_family(identity) or self._family(identity_code(identity))
        return {"product_family": family} if family else {}

    def discover_product_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        code = identity_code(identity)
        family = identity_family(identity) or self._family(code)
        candidates: list[ManufacturerSourceCandidate] = []
        if family:
            candidates.append(ManufacturerSourceCandidate(
                f"https://www.ti.com/product/{quote(family)}",
                "manufacturer_product_page",
                "ti_family_product_route",
            ))
        if family and code and _compact(code) != _compact(family):
            candidates.append(ManufacturerSourceCandidate(
                f"https://www.ti.com/product/{quote(family)}/part-details/{quote(code)}",
                "manufacturer_ordering_page",
                "ti_orderable_part_details_route",
            ))
        return tuple(candidates)

    def discover_ordering_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        return tuple(candidate for candidate in self.discover_product_sources(identity) if candidate.source_type == "manufacturer_ordering_page")


class AnalogDevicesAdapter(ManufacturerAdapter):
    canonical_name = "Analog Devices"
    aliases = ("ADI", "Maxim Integrated", "Maxim", "Linear Technology")
    domains = ("analog.com",)

    @staticmethod
    def _family(code: str) -> str:
        compact = _compact(code)
        match = re.match(r"^((?:MAX|ADM|ADP|ADXL|AD|LTC|LT)\d{3,5})", compact)
        return match.group(1) if match else ""

    def parse_product_variant(self, identity: Any) -> Mapping[str, Any]:
        family = identity_family(identity) or self._family(identity_code(identity))
        return {"product_family": family} if family else {}

    def normalize_orderable_identity(self, identity: Any) -> Mapping[str, Any]:
        code = identity_code(identity)
        bases: list[str] = []
        if re.search(r"\+T(?:\d+)?$", code, re.I):
            bases.append(re.sub(r"\+T(?:\d+)?$", "", code, flags=re.I))
        return {"orderable_variant": code, "packaging_base_candidates": bases}

    def discover_product_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        family = identity_family(identity) or self._family(identity_code(identity))
        if not family:
            return ()
        return (ManufacturerSourceCandidate(
            f"https://www.analog.com/en/products/{family.lower()}.html",
            "manufacturer_product_page",
            "analog_family_product_route",
        ),)


class NXPAdapter(ManufacturerAdapter):
    canonical_name = "NXP Semiconductors"
    aliases = ("NXP",)
    domains = ("nxp.com",)

    @staticmethod
    def _family(code: str) -> str:
        raw = _text(code).upper().replace(" ", "")
        # For simple NXP logic/interface orderables, the datasheet family is
        # the alphabetic prefix + numeric device identifier; package and
        # packing letters follow it.  More complex MCU/processor OPNs are left
        # to official-domain search unless product_family is already known.
        match = re.fullmatch(r"([A-Z]{2,6}\d{3,6})[A-Z]{0,4}", raw)
        return match.group(1) if match else ""

    def parse_product_variant(self, identity: Any) -> Mapping[str, Any]:
        family = identity_family(identity) or self._family(identity_code(identity))
        return {"product_family": family} if family else {}

    def discover_datasheet_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        family = identity_family(identity) or self._family(identity_code(identity))
        if not family:
            return ()
        return (ManufacturerSourceCandidate(
            f"https://www.nxp.com/docs/en/data-sheet/{quote(family)}.pdf",
            "manufacturer_datasheet",
            "nxp_datasheet_route",
        ),)


class InfineonAdapter(ManufacturerAdapter):
    canonical_name = "Infineon Technologies"
    aliases = ("Infineon",)
    domains = ("infineon.com",)

    @staticmethod
    def _family(code: str) -> str:
        raw = _text(code).upper()
        # Infineon OPN packaging suffixes such as XUMA1 follow the base part.
        raw = re.sub(r"(?:XUMA\d+|XUSA\d+|XTSA\d+)$", "", raw)
        return raw if re.search(r"\d", raw) else ""

    def parse_product_variant(self, identity: Any) -> Mapping[str, Any]:
        family = identity_family(identity) or self._family(identity_code(identity))
        return {"product_family": family} if family else {}

    def discover_product_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        family = identity_family(identity) or self._family(identity_code(identity))
        if not family:
            return ()
        return (ManufacturerSourceCandidate(
            f"https://www.infineon.com/part/{quote(family)}",
            "manufacturer_product_page",
            "infineon_part_route",
        ),)


class OnsemiAdapter(ManufacturerAdapter):
    canonical_name = "onsemi"
    aliases = ("ON Semiconductor",)
    domains = ("onsemi.com",)

    @staticmethod
    def _family(code: str) -> str:
        compact = _compact(code)
        match = re.match(r"^((?:NCP|NCV|MC|FAN|NCS|NLV|CAT)\d{3,6})", compact)
        return match.group(1) if match else ""

    def parse_product_variant(self, identity: Any) -> Mapping[str, Any]:
        family = identity_family(identity) or self._family(identity_code(identity))
        return {"product_family": family} if family else {}

    def discover_datasheet_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        family = identity_family(identity) or self._family(identity_code(identity))
        if not family:
            return ()
        return (ManufacturerSourceCandidate(
            f"https://www.onsemi.com/pdf/datasheet/{family.lower()}-d.pdf",
            "manufacturer_datasheet",
            "onsemi_family_datasheet_route",
        ),)


class DiodesIncorporatedAdapter(ManufacturerAdapter):
    canonical_name = "Diodes Incorporated"
    aliases = ("Diodes Inc", "Diodes")
    domains = ("diodes.com",)

    def normalize_orderable_identity(self, identity: Any) -> Mapping[str, Any]:
        code = identity_code(identity)
        bases: list[str] = []
        if re.search(r"-(?:7|13)-F$", code, re.I):
            bases.append(re.sub(r"-(?:7|13)-F$", "", code, flags=re.I))
        return {"orderable_variant": code, "packaging_base_candidates": bases}

    def discover_datasheet_sources(self, identity: Any) -> Sequence[ManufacturerSourceCandidate]:
        normalized = self.normalize_orderable_identity(identity)
        base = next(iter(normalized.get("packaging_base_candidates") or ()), "") or identity_family(identity)
        if not base:
            return ()
        return (ManufacturerSourceCandidate(
            f"https://www.diodes.com/datasheet/download/{quote(base)}.pdf",
            "manufacturer_datasheet",
            "diodes_family_datasheet_route",
        ),)

    def bind_document_identity(self, selected_code: Any, raw_text: str) -> Mapping[str, Any] | None:
        selected = _text(selected_code).upper()
        corpus = re.sub(r"\s*([._/+\-])\s*", r"\1", raw_text.upper())
        b3 = re.fullmatch(r"(?P<base>B3[2-6]0A)-(?P<pack>7|13)-F", selected)
        if b3:
            pack = b3.group("pack")
            pattern = f"B3XXA-{pack}-F"
            if re.search(rf"(?<![A-Z0-9]){re.escape(pattern)}(?![A-Z0-9])", corpus) and all(
                re.search(rf"(?<![A-Z0-9]){endpoint}(?![A-Z0-9])", corpus) for endpoint in ("B320A", "B360A")
            ):
                return _binding(selected_code, "B320A-B360A", "manufacturer_order_pattern", manufacturer_order_pattern=pattern)
        b1 = re.fullmatch(r"(?P<base>B1[2-6]0)(?P<smb>B?)-13-F", selected)
        if b1:
            base = b1.group("base")
            pattern = "B1XXB-13-F" if b1.group("smb") else "B1XX-13-F"
            family_span = all(re.search(rf"(?<![A-Z0-9]){endpoint}(?:/B)?(?![A-Z0-9])", corpus) for endpoint in ("B120", "B160"))
            exact = bool(re.search(rf"(?<![A-Z0-9]){re.escape(base)}(?:/B)?(?![A-Z0-9])", corpus))
            order = bool(re.search(rf"(?<![A-Z0-9]){re.escape(pattern)}(?![A-Z0-9])", corpus))
            if family_span and exact and order:
                return _binding(selected_code, "B120/B-B160/B", "manufacturer_order_pattern", manufacturer_order_pattern=pattern)
            if family_span and exact:
                return {"accepted": False, "binding": "", "reason": "manufacturer_order_pattern_not_proven", "product_family": "B120/B-B160/B", "orderable_variant": selected_code}
        return None


class LittelfuseAdapter(ManufacturerAdapter):
    canonical_name = "Littelfuse"
    aliases = ("Littelfuse, Inc.",)
    domains = ("littelfuse.com",)

    def normalize_orderable_identity(self, identity: Any) -> Mapping[str, Any]:
        code = identity_code(identity)
        bases: list[str] = []
        if re.search(r"\.DRT(?:L)?$", code, re.I):
            bases.append(re.sub(r"\.DRT(?:L)?$", "", code, flags=re.I))
        mxp = re.fullmatch(r"(?P<base>0\d{3}\.\d+)MXP", code, re.I)
        if mxp:
            bases.append(mxp.group("base"))
        return {"orderable_variant": code, "packaging_base_candidates": list(dict.fromkeys(bases))}

    def bind_document_identity(self, selected_code: Any, raw_text: str) -> Mapping[str, Any] | None:
        selected = _text(selected_code).upper()
        corpus = re.sub(r"\s*([._/+\-])\s*", r"\1", raw_text.upper())
        series218 = re.fullmatch(r"0218\.(?P<amp>\d{3,4})MXP", selected)
        if series218:
            amp = series218.group("amp")
            markers = (
                re.search(r"(?<!\d)218\s+SERIES(?!\d)", corpus),
                re.search(r"(?<!\d)0218(?!\d)", corpus),
                re.search(rf"(?<!\d)\.{re.escape(amp)}(?!\d)", corpus),
                re.search(r"(?<![A-Z0-9])M\s*X(?![A-Z0-9])|PACK(?:AGING|AGE)[^\n]{0,120}(?<![A-Z0-9])MX(?![A-Z0-9])", corpus),
            )
            if all(markers):
                return _binding(selected_code, "0218 Series", "manufacturer_part_number_composition", packaging_base_identity=f"0218.{amp}")

        # 154-series numbering is a manufacturer convention, not a single SKU:
        # compose the selected amp code with the D/R/T(/L) ordering fields.
        series154 = re.fullmatch(r"0154(?P<amp>\d{3})\.(?P<suffix>DRT(?:L)?)", selected)
        if series154:
            amp, suffix = series154.group("amp"), series154.group("suffix")
            series_marker = bool(re.search(r"(?<!\d)154(?:/154T|\s+SERIES\b)", corpus))
            template = bool(re.search(rf"(?<!\d)0154\s+{re.escape(amp)}\.?\s*D\s*R\s*T(?:\s*L)?(?![A-Z0-9])", corpus))
            time_lag = bool(re.search(r"SLO[- ]?BLO|TIME[- ]?LAG|(?<![A-Z0-9])T\s*=\s*(?:TIME[- ]?LAG|SLO[- ]?BLO)", corpus))
            amp_row = bool(re.search(rf"(?<!\d)154{re.escape(amp)}(?:\.\d+)?\s*T?(?![A-Z0-9])", corpus))
            if series_marker and template and time_lag and amp_row:
                return _binding(
                    selected_code, "154 Series", "manufacturer_part_number_composition",
                    packaging_base_identity=f"0154{amp}", manufacturer_order_pattern=f"0154 {amp}.{suffix}",
                )
        return None


class TMotorAdapter(ManufacturerAdapter):
    canonical_name = "T-MOTOR"
    aliases = ("T-Motor", "T Motor", "TMOTOR", "Tmotor", "T-HOBBY", "T-Hobby")
    domains = ("store.tmotor.com", "tmotor.com", "tmotorhobby.com", "t-hobby.com")

    def discovery_queries(self, identity: Any, domain: str = "") -> Sequence[str]:
        code = identity_code(identity)
        parsed = self.parse_product_variant(identity)
        family = _text(parsed.get("product_family"))
        attrs = parsed.get("variant_attributes") if isinstance(parsed.get("variant_attributes"), Mapping) else {}
        kv = attrs.get("kv")
        # Prefer the current first-party storefront before historical hobby
        # domains.  The ordering is manufacturer-level policy, never product-specific.
        domains = [d for d in ("store.tmotor.com", "tmotor.com", domain, "tmotorhobby.com", "t-hobby.com") if _text(d)]
        queries: list[str] = []
        for target in dict.fromkeys(domains):
            if family and kv:
                # Family+variant products are often published with spaces rather
                # than the resolver's normalized synthetic display token.
                spaced_family = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", family)
                queries.append(f'"{spaced_family}" "{kv}KV" site:{target}')
                queries.append(f'"{family}" "{kv}KV" site:{target}')
            elif code:
                queries.append(f'"{code}" site:{target}')
        queries.extend(super().discovery_queries(identity, domain))
        return tuple(dict.fromkeys(queries))

    def preferred_fetch_strategy(self, url: str) -> str:
        parsed = urlparse(_text(url))
        host = (parsed.hostname or "").casefold().strip(".")
        path = parsed.path.casefold()
        # First-party T-MOTOR hobby storefronts are client-rendered.  This is a
        # site capability, not a product exception.
        if (host == "t-hobby.com" or host.endswith(".t-hobby.com")) and path.startswith("/products/"):
            return "browser_first"
        if (host == "store.tmotor.com" or host.endswith(".store.tmotor.com")) and path.startswith("/product/"):
            return "browser_first"
        return "http_first"

    def parse_product_variant(self, identity: Any) -> Mapping[str, Any]:
        code = _text(identity_code(identity)).upper().replace(" ", "")
        match = re.fullmatch(r"(?P<family>[A-Z][A-Z0-9]*\d[A-Z0-9]*)-(?P<kv>\d{3,4})KV", code)
        if not match:
            return {}
        return {"product_family": match.group("family"), "variant_attributes": {"kv": int(match.group("kv"))}}

    def bind_document_identity(self, selected_code: Any, raw_text: str) -> Mapping[str, Any] | None:
        parsed = self.parse_product_variant({"mpn": selected_code})
        family = _text(parsed.get("product_family"))
        attrs = parsed.get("variant_attributes") if isinstance(parsed.get("variant_attributes"), Mapping) else {}
        kv = attrs.get("kv")
        if not family or not kv:
            return None
        corpus = raw_text.upper()
        # Ignore punctuation/spacing between model tokens while retaining the
        # exact family and exact KV option requirement.
        family_pattern = r"\s*[-_. ]?\s*".join(re.escape(part) for part in re.findall(r"[A-Z]+|\d+", family))
        if re.search(rf"(?<![A-Z0-9]){family_pattern}(?:\.0)?(?![A-Z0-9])", corpus) and re.search(rf"(?<!\d){kv}\s*KV(?![A-Z0-9])", corpus):
            return _binding(selected_code, family, "manufacturer_variant_option")
        return None


class GenericManufacturerAdapter(ManufacturerAdapter):
    def __init__(self, canonical_name: str = "", domains: Sequence[str] = ()):
        self.canonical_name = _text(canonical_name)
        self.aliases = ()
        self.domains = tuple(_text(domain).casefold().strip(".") for domain in domains if _text(domain))


def _binding(selected_code: Any, family: str, strength: str, **extra: Any) -> Mapping[str, Any]:
    return {
        "accepted": True,
        "binding": "product_family_variant",
        "match_strength": strength,
        "matched_identity": selected_code,
        "product_family": family,
        "orderable_variant": selected_code,
        "relationship_proven": True,
        **extra,
    }


_ADAPTERS: tuple[ManufacturerAdapter, ...] = (
    STMicroelectronicsAdapter(),
    MicrochipAdapter(),
    TexasInstrumentsAdapter(),
    AnalogDevicesAdapter(),
    NXPAdapter(),
    InfineonAdapter(),
    OnsemiAdapter(),
    DiodesIncorporatedAdapter(),
    LittelfuseAdapter(),
    TMotorAdapter(),
)


def get_manufacturer_adapter(manufacturer: Any, *, domains: Sequence[str] = ()) -> ManufacturerAdapter:
    key = _name_key(manufacturer)
    for adapter in _ADAPTERS:
        accepted = {_name_key(adapter.canonical_name), *(_name_key(alias) for alias in adapter.aliases)}
        if key and key in accepted:
            return adapter
    return GenericManufacturerAdapter(_text(manufacturer), domains)


def get_manufacturer_adapter_for_url(url: str) -> ManufacturerAdapter:
    for adapter in _ADAPTERS:
        if adapter.owns_url(url):
            return adapter
    return GenericManufacturerAdapter()


def source_candidates_for(identity: Any, manufacturer: Any) -> tuple[ManufacturerSourceCandidate, ...]:
    adapter = get_manufacturer_adapter(manufacturer)
    candidates = [
        *adapter.discover_product_sources(identity),
        *adapter.discover_datasheet_sources(identity),
        *adapter.discover_ordering_sources(identity),
    ]
    seen: set[str] = set()
    result: list[ManufacturerSourceCandidate] = []
    for candidate in candidates:
        if candidate.url in seen:
            continue
        seen.add(candidate.url)
        result.append(candidate)
    return tuple(result)


__all__ = [
    "ManufacturerAdapter",
    "ManufacturerSourceCandidate",
    "GenericManufacturerAdapter",
    "get_manufacturer_adapter",
    "get_manufacturer_adapter_for_url",
    "identity_code",
    "source_candidates_for",
]
