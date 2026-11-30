"""The parameters the agents look for: what each one is, its unit, plausible bounds, how far it may
move between two accepted values before a person must look, and the question Linkup is asked.

`model_value` returns the value the model uses today, so a drift report can compare the two."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Parameter:
    key: str
    subject: str                       # what it is about: "region:hokkaido", "dc:zed", ...
    unit: str
    bounds: tuple[float, float]        # outside this range an answer is rejected
    max_jump: float                    # relative change against the last accepted value that is flagged
    max_age_days: int                  # an as-of date older than this is rejected as stale
    question: str                      # what Linkup is asked
    model_value: Callable[[], float]   # the value the model uses today
    model_basis: str                   # where that value lives in the code
    unit_aliases: tuple[str, ...] = field(default=())


def _kerosene() -> float:
    from dcopt.heat.network import KEROSENE_SURVEY
    return KEROSENE_SURVEY


def _power() -> float:
    from dcopt.heat.network import Params
    return Params().power_yen_kwh


def _it_high(key: str) -> Callable[[], float]:
    def get() -> float:
        from dcopt.heat import v1
        from dcopt.heat.network import ishikari_sources
        dummy = v1.Site("sakura", "s", "s", "dc", 141.3, 43.18, 0.0, "feeds")
        return {s.key: s.it_mw["high"] for s in ishikari_sources(dummy)}[key]
    return get


YEN_L = ("yen/l", "円/l", "jpy/l", "yen per litre", "yen per liter", "円/リットル")
YEN_KWH = ("yen/kwh", "円/kwh", "jpy/kwh", "yen per kwh")
MW = ("mw", "megawatt", "megawatts")

PARAMETERS: dict[str, Parameter] = {p.key: p for p in [
    Parameter(
        "kerosene_hokkaido_yen_l", "region:hokkaido", "yen/L", (80.0, 300.0), 0.15, 60,
        "What is the latest Hokkaido kerosene (灯油) retail price at the station in yen per litre (18 L purchase) "
        "in the weekly petroleum product price survey of Japan's Agency for Natural Resources and Energy "
        "(資源エネルギー庁 石油製品価格調査)? Give the survey date.",
        _kerosene, "dcopt.heat.network.KEROSENE_SURVEY", YEN_L),
    Parameter(
        "electricity_hokkaido_high_voltage_yen_kwh", "region:hokkaido", "yen/kWh", (10.0, 60.0), 0.25, 400,
        "What is the current average electricity unit price in yen per kWh, including fuel cost adjustment, "
        "that Hokkaido Electric Power (北海道電力) charges business customers on high-voltage (高圧) contracts?",
        _power, "dcopt.heat.network.Params.power_yen_kwh (an assumption today)", YEN_KWH),
    Parameter(
        "it_load_mw_high:isrd1", "dc:isrd1", "MW", (0.0, 200.0), 0.5, 1500,
        "What IT load or power capacity in megawatts has been published for 石狩再エネデータセンター第1号 "
        "(Ishikari Renewable Energy Data Center No. 1, Ishikari Bay New Port)?",
        _it_high("isrd1"), "dcopt.heat.network.ishikari_sources, isrd1 it_mw['high']", MW),
    Parameter(
        "it_load_mw_high:sakura", "dc:sakura", "MW", (0.0, 200.0), 0.5, 1500,
        "What IT load or power capacity in megawatts has been published for Sakura Internet's Ishikari data center "
        "(さくらインターネット 石狩データセンター)?",
        _it_high("sakura"), "dcopt.heat.network.ishikari_sources, sakura it_mw['high']", MW),
    Parameter(
        "it_load_mw_high:zed", "dc:zed", "MW", (0.0, 50.0), 0.5, 1500,
        "What IT load or power capacity in megawatts has been published for KCCS ZED Ishikari data center "
        "(京セラコミュニケーションシステム ZED石狩)?",
        _it_high("zed"), "dcopt.heat.network.ishikari_sources, zed it_mw['high']", MW),
    Parameter(
        "it_load_mw_high:nttme", "dc:nttme", "MW", (0.0, 50.0), 0.5, 1500,
        "How much IT load in megawatts is NTT-ME's planned container data center in Ishikari (NTT-ME "
        "コンテナ型データセンター 石狩) expected to have in its first phase, and when does it start?",
        _it_high("nttme"), "dcopt.heat.network.ishikari_sources, nttme it_mw['high']", MW),
]}


def normalise_unit(unit: str, param: Parameter) -> str | None:
    """The catalog unit if `unit` means the same thing, else None."""
    u = unit.strip().lower().replace(" ", "").replace("ℓ", "l")
    if u == param.unit.lower().replace(" ", ""):
        return param.unit
    return param.unit if u in {a.replace(" ", "") for a in param.unit_aliases} else None
