"""Normalized manufacturer identity and trusted official-domain registry.

Unknown model-authored domains are deliberately not trusted. New trust can be
established only by an approved reference, an authorized distributor identity,
verified official-domain discovery, or explicit configuration.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping
from urllib.parse import urlparse


DEFAULT_CACHE_PATH = Path(__file__).resolve().parent.parent / ".maverick_cache" / "manufacturer_registry.json"
_ALLOWED_TRUST_BASES = {
    "builtin_verified",
    "approved_reference",
    "authorized_distributor",
    "verified_official_domain",
    "explicitly_configured",
}

_BUILTINS = {
    "Texas Instruments": {"aliases": ["TI"], "domains": ["ti.com"]},
    "Analog Devices": {
        "aliases": ["ADI", "Maxim Integrated", "Maxim", "Maxim Integrated Products"],
        "domains": ["analog.com"],
    },
    "Microchip Technology": {"aliases": ["Microchip"], "domains": ["microchip.com"]},
    "STMicroelectronics": {"aliases": ["ST", "ST Microelectronics"], "domains": ["st.com"]},
    "NXP Semiconductors": {"aliases": ["NXP"], "domains": ["nxp.com"]},
    "u-blox": {"aliases": ["u-blox AG", "ublox"], "domains": ["u-blox.com"]},
    "Littelfuse": {"aliases": ["Littelfuse, Inc."], "domains": ["littelfuse.com"]},
    "Infineon Technologies": {"aliases": ["Infineon"], "domains": ["infineon.com"]},
    "Bosch Sensortec": {"aliases": [], "domains": ["bosch-sensortec.com"]},
    "Espressif Systems": {"aliases": ["Espressif"], "domains": ["espressif.com"]},
    "Nordic Semiconductor": {"aliases": ["Nordic"], "domains": ["nordicsemi.com"]},
    "Arduino": {"aliases": [], "domains": ["arduino.cc"]},
    "Adafruit Industries": {"aliases": ["Adafruit"], "domains": ["adafruit.com"]},
    "SparkFun Electronics": {"aliases": ["SparkFun"], "domains": ["sparkfun.com"]},
    # Verified manufacturer roots for common finished hardware.  These entries
    # establish only domain authority; product identity, ratings, terminals, and
    # implementation evidence still have to be proven for each selected part.
    "RunCam": {"aliases": ["Runcam"], "domains": ["runcam.com"]},
    "RushFPV": {"aliases": ["RUSHFPV", "Rush FPV", "Rush"], "domains": ["rushfpv.net"]},
    "VIFLY": {"aliases": ["ViFly"], "domains": ["viflydrone.com"]},
    "Hobbywing": {"aliases": ["HOBBYWING", "HobbyWing"], "domains": ["hobbywingdirect.com", "hobbywing.com"]},
    "Spektrum": {"aliases": ["Spektrum RC"], "domains": ["spektrumrc.com"]},
    "EMAX": {"aliases": ["Emax", "Emax USA"], "domains": ["emax-usa.com", "emaxmodel.com"]},
    # T-MOTOR publishes authoritative motor specifications on its own store
    # subdomain.  Treat the root as the authority boundary so store.tmotor.com
    # and future first-party subdomains are accepted without trusting resellers.
    "T-MOTOR": {
        "aliases": ["T-Motor", "T Motor", "TMOTOR", "Tmotor", "T-HOBBY", "T-Hobby"],
        # T-MOTOR's hobby storefront has moved between the legacy tmotor.com
        # store, tmotorhobby.com, and the current T-HOBBY storefront.  These
        # domains are first-party brand storefronts, not distributor mirrors.
        "domains": ["tmotor.com", "tmotorhobby.com", "t-hobby.com"],
    },
    "Diodes Incorporated": {"aliases": ["Diodes Inc", "Diodes"], "domains": ["diodes.com"]},
    "CNHL": {"aliases": ["ChinaHobbyLine", "China Hobby Line"], "domains": ["chinahobbyline.com"]},
    "Gens ace": {"aliases": ["Gens Ace", "GensAce"], "domains": ["gensace.com", "gensace.de"]},
    "JHEMCU": {"aliases": [], "domains": ["jhemcu.com"]},
    "Panasonic Industry": {"aliases": ["Panasonic"], "domains": ["industrial.panasonic.com", "panasonic.com"]},
    "onsemi": {"aliases": ["ON Semiconductor"], "domains": ["onsemi.com"]},
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _name_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _text(value).lower()).strip()


def _domain(value: Any) -> str:
    raw = _text(value)
    if not raw:
        return ""
    if "://" in raw:
        raw = urlparse(raw).hostname or ""
    return raw.lower().strip().strip(".")


_GENERIC_MANUFACTURER_NAMES = {
    "channel", "input", "output", "controller", "esc", "motor", "battery",
    "camera", "receiver", "transmitter", "module", "board", "device",
    "sensor", "regulator", "converter", "fuse", "diode", "tvs", "power",
    "supply", "electronics", "electronic", "unknown", "generic",
}
_DISCOVERY_ONLY_DOMAINS = {
    "duckduckgo.com", "google.com", "bing.com", "brave.com",
    "digikey.com", "mouser.com", "octopart.com", "nexar.com",
    "amazon.com", "ebay.com", "aliexpress.com", "reddit.com", "github.com",
}
_MANUFACTURER_NOISE_WORDS = {
    "inc", "llc", "ltd", "limited", "corp", "corporation", "company", "co",
    "semiconductor", "semiconductors", "electronics", "electronic",
    "technology", "technologies", "systems", "industries", "industry",
}


def manufacturer_identity_is_sane(manufacturer: Any) -> bool:
    """Reject generic role words that must never become manufacturers."""
    name = _text(manufacturer)
    key = _name_key(name)
    if not key or key in _GENERIC_MANUFACTURER_NAMES:
        return False
    words = [word for word in key.split() if word]
    if not words or all(word in _GENERIC_MANUFACTURER_NAMES for word in words):
        return False
    # Prevent electrical role prose such as ``4 channel`` from becoming an
    # authority identity while still allowing real short brands such as NXP.
    if re.fullmatch(r"(?:\d+\s*)?(?:channel|input|output|controller|device|module)s?", key):
        return False
    return True


def discovery_only_domain(value: Any) -> bool:
    host = _domain(value)
    if not host:
        return True
    return any(host == domain or host.endswith("." + domain) for domain in _DISCOVERY_ONLY_DOMAINS)


def manufacturer_domain_is_plausible(manufacturer: Any, value: Any, *, trust_basis: str = "verified_official_domain") -> bool:
    """Fail closed before a discovered domain can enter the trust registry."""
    name = _text(manufacturer)
    host = _domain(value)
    if not manufacturer_identity_is_sane(name) or not host or discovery_only_domain(host):
        return False
    if trust_basis in {"builtin_verified", "explicitly_configured", "approved_reference"}:
        return True
    host_compact = re.sub(r"[^a-z0-9]+", "", host)
    tokens = [
        word for word in re.findall(r"[a-z0-9]+", _name_key(name))
        if len(word) >= 3 and word not in _MANUFACTURER_NOISE_WORDS
    ]
    return bool(tokens and any(re.sub(r"[^a-z0-9]+", "", token) in host_compact for token in tokens))


def _configured_entries() -> list[dict[str, str]]:
    raw = _text(os.getenv("SCHEMATIC_TRUSTED_MANUFACTURER_DOMAINS"))
    if not raw:
        return []
    entries: list[dict[str, str]] = []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, Mapping):
        for manufacturer, domain in parsed.items():
            if _text(manufacturer) and _domain(domain):
                entries.append({"manufacturer": _text(manufacturer), "domain": _domain(domain)})
        return entries
    for segment in raw.split(","):
        if "=" not in segment:
            continue
        manufacturer, domain = segment.split("=", 1)
        if _text(manufacturer) and _domain(domain):
            entries.append({"manufacturer": _text(manufacturer), "domain": _domain(domain)})
    return entries


class ManufacturerRegistry:
    def __init__(self, cache_path: str | Path | None = None):
        self.cache_path = Path(cache_path) if cache_path is not None else DEFAULT_CACHE_PATH
        self._records: dict[str, dict[str, Any]] = {}
        for name, record in _BUILTINS.items():
            self._merge(name, record.get("domains", []), record.get("aliases", []), "builtin_verified", persist=False)
        self._load_cache()
        for entry in _configured_entries():
            self.register_verified(entry["manufacturer"], entry["domain"], trust_basis="explicitly_configured", persist=False)

    def _load_cache(self) -> None:
        if not self.cache_path.is_file():
            return
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        dropped_invalid = False
        for record in payload.get("manufacturers", []) if isinstance(payload, Mapping) else []:
            if not isinstance(record, Mapping):
                continue
            basis = _text(record.get("trust_basis"))
            manufacturer = _text(record.get("canonical_name"))
            domains = [
                _domain(value) for value in (record.get("domains") or [])
                if manufacturer_domain_is_plausible(manufacturer, value, trust_basis=basis)
            ]
            if basis not in _ALLOWED_TRUST_BASES or not manufacturer_identity_is_sane(manufacturer) or not domains:
                dropped_invalid = True
                continue
            if len(domains) != len([value for value in (record.get("domains") or []) if _domain(value)]):
                dropped_invalid = True
            self._merge(manufacturer, domains, record.get("aliases", []), basis, persist=False)
        if dropped_invalid:
            # One-time self-healing migration: poisoned historical entries are
            # removed from disk so later processes cannot relearn them.
            self._persist()

    def _persist(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        data = {"schema_version": 1, "manufacturers": sorted(self._records.values(), key=lambda item: item["canonical_name"].casefold())}
        temporary = self.cache_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.cache_path)

    def _merge(self, manufacturer: Any, domains: Any, aliases: Any, trust_basis: str, *, persist: bool) -> dict[str, Any] | None:
        name = _text(manufacturer)
        if not name or trust_basis not in _ALLOWED_TRUST_BASES:
            return None
        key = _name_key(name)
        existing_key = next((candidate for candidate, record in self._records.items() if key == candidate or key in {_name_key(alias) for alias in record.get("aliases", [])}), key)
        record = deepcopy(self._records.get(existing_key) or {"canonical_name": name, "aliases": [], "domains": [], "trust_basis": trust_basis})
        record["aliases"] = sorted(set([*record.get("aliases", []), *[_text(item) for item in (aliases or []) if _text(item)]]))
        record["domains"] = sorted(set([*record.get("domains", []), *[_domain(item) for item in (domains or []) if _domain(item)]]))
        # Preserve the strongest existing basis unless explicit configuration is supplied.
        if record.get("trust_basis") not in _ALLOWED_TRUST_BASES or trust_basis == "explicitly_configured":
            record["trust_basis"] = trust_basis
        self._records[_name_key(record["canonical_name"])] = record
        if existing_key != _name_key(record["canonical_name"]):
            self._records.pop(existing_key, None)
        if persist:
            self._persist()
        return deepcopy(record)

    def register_verified(self, manufacturer: Any, domain: Any, *, trust_basis: str, aliases: Any = (), persist: bool = True) -> dict[str, Any] | None:
        domain_value = _domain(domain)
        if (
            trust_basis not in _ALLOWED_TRUST_BASES
            or not domain_value
            or not manufacturer_domain_is_plausible(manufacturer, domain_value, trust_basis=trust_basis)
        ):
            return None
        return self._merge(manufacturer, [domain_value], aliases, trust_basis, persist=persist)

    def lookup(self, manufacturer: Any) -> dict[str, Any] | None:
        key = _name_key(manufacturer)
        if not key:
            return None
        direct = self._records.get(key)
        if direct:
            return deepcopy(direct)
        for record in self._records.values():
            if key in {_name_key(alias) for alias in record.get("aliases", [])}:
                return deepcopy(record)
        return None

    def match_name(self, text: Any) -> str:
        haystack = f" {_name_key(text)} "
        matches: list[tuple[int, str]] = []
        for record in self._records.values():
            for name in [record["canonical_name"], *record.get("aliases", [])]:
                token = _name_key(name)
                if token and f" {token} " in haystack:
                    matches.append((len(token), record["canonical_name"]))
        return sorted(matches, reverse=True)[0][1] if matches else ""

    def is_domain_trusted(self, manufacturer: Any, url_or_domain: Any) -> bool:
        host = _domain(url_or_domain)
        record = self.lookup(manufacturer)
        if not host or not record:
            return False
        return any(host == domain or host.endswith("." + domain) for domain in record.get("domains", []))

    def trust_basis(self, manufacturer: Any) -> str:
        record = self.lookup(manufacturer)
        return _text(record.get("trust_basis")) if record else ""

    def canonical_name(self, manufacturer: Any) -> str:
        record = self.lookup(manufacturer)
        return _text(record.get("canonical_name")) if record else _text(manufacturer)

    def primary_domain(self, manufacturer: Any) -> str:
        record = self.lookup(manufacturer)
        return _text((record or {}).get("domains", [""])[0]) if record and record.get("domains") else ""

    def establish_from_distributor(self, candidate: Mapping[str, Any], *, persist: bool = True) -> dict[str, Any] | None:
        provider = _name_key(candidate.get("source_provider") or candidate.get("provider"))
        # A model-authored candidate is not allowed to self-assert distributor
        # provenance. Only adapter records stamped by the live/fixture provider
        # boundary may establish manufacturer-domain trust this way.
        if provider not in {"digikey", "mouser"} or candidate.get("source_authority_verified") is not True:
            return None
        manufacturer = _text(candidate.get("manufacturer"))
        if not manufacturer:
            return None

        # Prefer an explicit manufacturer-product link from the authorized
        # distributor. Some distributor APIs omit it but return a direct
        # manufacturer-hosted datasheet instead. A datasheet host may establish
        # trust only when the hostname itself strongly matches the manufacturer
        # name; arbitrary PDF/CDN mirrors must never become manufacturer authority.
        urls = [
            _text(candidate.get("manufacturer_product_url")),
            _text(candidate.get("official_product_url")),
            _text(candidate.get("datasheet_url")),
        ]
        manufacturer_tokens = [
            token for token in re.findall(r"[a-z0-9]+", _name_key(manufacturer))
            if len(token) >= 3 and token not in {"inc", "llc", "ltd", "corp", "corporation", "company", "co", "semiconductor", "semiconductors", "electronics", "technology", "technologies", "systems", "instruments"}
        ]
        for index, url in enumerate(urls):
            host = _domain(url)
            if not host:
                continue
            if any(marker in host for marker in ("digikey", "mouser")):
                continue
            if index >= 2:
                host_compact = re.sub(r"[^a-z0-9]+", "", host)
                if not any(re.sub(r"[^a-z0-9]+", "", token) in host_compact for token in manufacturer_tokens):
                    continue
            return self.register_verified(manufacturer, host, trust_basis="authorized_distributor", persist=persist)
        return None

    def establish_from_approved_reference(self, candidate: Mapping[str, Any], *, persist: bool = True) -> dict[str, Any] | None:
        if candidate.get("reference_authority_verified") is not True:
            return None
        if candidate.get("approved") is not True and candidate.get("reference_approved") is not True:
            return None
        manufacturer = _text(candidate.get("manufacturer"))
        domain = _text(candidate.get("manufacturer_domain") or candidate.get("official_domain"))
        if not domain:
            domain = _domain(candidate.get("manufacturer_product_url") or candidate.get("official_product_url"))
        if not manufacturer or not domain:
            return None
        return self.register_verified(manufacturer, domain, trust_basis="approved_reference", persist=persist)

    def annotate_candidate(self, candidate: Mapping[str, Any]) -> dict[str, Any]:
        result = deepcopy(dict(candidate))
        manufacturer = _text(result.get("manufacturer"))
        if not manufacturer:
            return result
        if _name_key(result.get("source_kind")) == "reference design":
            self.establish_from_approved_reference(result)
        self.establish_from_distributor(result)
        record = self.lookup(manufacturer)
        if record:
            result["manufacturer"] = record["canonical_name"]
            result["manufacturer_domain"] = self.primary_domain(record["canonical_name"])
            result["manufacturer_trust_basis"] = record.get("trust_basis", "")
            urls = [result.get("manufacturer_product_url"), result.get("official_product_url"), result.get("datasheet_url")]
            result["manufacturer_domain_trusted"] = any(self.is_domain_trusted(record["canonical_name"], url) for url in urls if _text(url))
        else:
            # Model text alone never establishes manufacturer-domain trust.
            result["manufacturer_domain_trusted"] = False
            result.setdefault("manufacturer_trust_basis", "")
        return result

    def domain_map(self) -> dict[str, str]:
        return {record["canonical_name"].casefold(): record["domains"][0] for record in self._records.values() if record.get("domains")}


_DEFAULT_REGISTRY: ManufacturerRegistry | None = None


def get_manufacturer_registry() -> ManufacturerRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = ManufacturerRegistry()
    return _DEFAULT_REGISTRY


__all__ = [
    "ManufacturerRegistry",
    "discovery_only_domain",
    "get_manufacturer_registry",
    "manufacturer_domain_is_plausible",
    "manufacturer_identity_is_sane",
]
