"""The 15 CAD modeling rules and the audit engine."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from .parser import NON_MODELING_CATEGORIES, CreoModel, Feature

# --------------------------------------------------------------------------- types


@dataclass
class Finding:
    rule_id: str
    rule_title: str
    severity: str
    message: str
    recommendation: str
    feature_no: int | None = None
    feature_name: str = ""
    feature_type: str = ""


@dataclass
class Rule:
    id: str
    title: str
    severity: str
    description: str
    recommendation: str
    check: Callable[[CreoModel, dict], list[tuple[Feature | None, str]]]
    needs_full_info: bool = True     # N/A for binary .prt scans


@dataclass
class FileResult:
    model: CreoModel
    findings: list[Finding] = field(default_factory=list)
    rule_status: dict[str, str] = field(default_factory=dict)   # rule_id -> PASS / FAIL / N/A / OFF
    score: int = 100
    passed: bool = True
    error: str | None = None
    limited: bool = False      # only some rules could run (binary .prt without Creo)

    @property
    def result(self) -> str:
        """PASS / FAIL / LIMITED / ERROR. LIMITED never counts as a pass: most rules could not run."""
        if self.error:
            return "ERROR"
        if self.limited and self.passed:
            return "LIMITED"
        return "PASS" if self.passed else "FAIL"

    def count(self, severity: str) -> int:
        return sum(1 for f in self.findings if f.severity == severity)


# ----------------------------------------------------------------------- helpers

DEFAULT_NAME_RE = re.compile(
    r"^(EXTRUDE|REVOLVE|SWEEP|BLEND|SWEPT_BLEND|HELICAL_SWEEP|VAR_SECT_SWEEP|SKETCH|ROUND|AUTO_ROUND|"
    r"CHAMFER|HOLE|SHELL|RIB|PROFILE_RIB|DRAFT|PATTERN|MIRROR|COPY|CUT|PROTRUSION|THICKEN|MERGE|TRIM|"
    r"EXTEND|OFFSET|FILL|BOUNDARY_BLEND|STYLE|WARP|TORUS|GROUP|LOCAL_GROUP|SOLIDIFY|INTERSECT|"
    r"COSMETIC|DATUM_CURVE|CURVE|TOROIDAL_BEND|SPINAL_BEND)_?\d+$",
    re.I,
)
DEFAULT_DATUM_RE = re.compile(r"^(DTM|ADTM|A_|AA_|PNT|APNT|CSYS|ACS|CRV)\d+$|^A_\d+$", re.I)

DATUM_CATEGORIES = {"DATUM PLANE", "DATUM AXIS", "DATUM POINT", "COORDINATE SYSTEM", "DATUM CURVE"}


def is_datum(f: Feature) -> bool:
    return f.category in DATUM_CATEGORIES


def removes_material(f: Feature) -> bool:
    if f.kind == "CUT" or f.category == "HOLE":
        return True
    return any(e.info.lower() == "remove" for e in f.element("Material"))


# ------------------------------------------------------------------------- checks
# Each check returns a list of (feature_or_None, message).


def r01_default_feature_names(m: CreoModel, cfg: dict):
    out = []
    for f in m.features:
        if is_datum(f) or f.category == "SKETCH":
            continue   # datums -> R07, sketches -> R02
        if f.category in NON_MODELING_CATEGORIES or f.category == "PATTERN":
            continue   # cross sections, groups and pattern leaders are not renamed by convention
        if not f.name:
            out.append((f, f"{f.type_header or f.category} has no custom name (Creo default name kept)."))
        elif DEFAULT_NAME_RE.match(f.name):
            out.append((f, f"Feature uses default name '{f.name}'."))
    return out


def r02_standalone_sketch(m: CreoModel, cfg: dict):
    return [(f, f"Standalone sketch feature '{f.display_name}' - sketch should be internal to its feature.")
            for f in m.features if f.category == "SKETCH"]


DEPTH_ELEMENTS = re.compile(r"^(side (one|two) depth|depth|depth type|side \d depth)$", re.I)
HOLE_DEPTH_ELEMENTS = re.compile(r"^(depth element|depth|side one depth|depth one)$", re.I)
BLIND_VALUES = ("variable", "blind")


def depth_elements(f: Feature):
    """The depth options that define how far the feature goes.

    Holes list their own depth first; a later 'Depth Element' (just before 'Thread Depth')
    is the thread depth of a tapped hole and must not be judged."""
    if f.category == "HOLE":
        first = next((e for e in f.elements if HOLE_DEPTH_ELEMENTS.match(e.name)), None)
        return [first] if first else []
    return [e for e in f.elements if DEPTH_ELEMENTS.match(e.name)]


def r03_blind_instead_of_through_all(m: CreoModel, cfg: dict):
    cats = {c.upper() for c in cfg.get("blind_check_categories", [])}
    out = []
    for f in m.features:
        if f.category not in cats:
            continue
        if not (removes_material(f) or cfg.get("blind_check_protrusions")):
            continue
        blind = [e for e in depth_elements(f) if e.info.lower() in BLIND_VALUES]
        if blind:
            sides = ", ".join(f"{e.name} = {e.info}" for e in blind)
            out.append((f, f"Blind depth used ({sides}) - use Through All / Up To for cuts."))
    return out


def r04_suppressed(m: CreoModel, cfg: dict):
    return [(f, "Feature is suppressed - delete it or resume it before submitting.")
            for f in m.features if f.suppressed]


def r05_excess_dimensions(m: CreoModel, cfg: dict):
    limit = int(cfg["thresholds"]["max_dims_per_feature"])
    return [(f, f"{len(f.dimensions)} dimensions (limit {limit}): "
                f"{', '.join(d.symbol + '=' + d.displayed for d in f.dimensions)}")
            for f in m.features if len(f.dimensions) > limit]


def r06_unlearned_features(m: CreoModel, cfg: dict):
    learned = {x.upper() for x in cfg.get("learned_features", [])}
    return [(f, f"Feature type '{f.category}' is not in the learned feature list.")
            for f in m.features
            if f.category and f.category not in NON_MODELING_CATEGORIES
            and f.category.upper() not in learned]


def r07_default_datum_names(m: CreoModel, cfg: dict):
    allowed = {x.upper() for x in cfg.get("allowed_datum_names", [])}
    out = []
    for f in m.features:
        if not is_datum(f):
            continue
        if not f.name:
            out.append((f, f"{f.category} has no custom name."))
        elif f.name.upper() not in allowed and DEFAULT_DATUM_RE.match(f.name):
            out.append((f, f"Datum uses default name '{f.name}'."))
    return out


def r08_default_datum_planes_first(m: CreoModel, cfg: dict):
    first = sorted(m.features, key=lambda f: f.number)[:3]
    if len(first) < 3 or any(f.category != "DATUM PLANE" for f in first):
        got = ", ".join(f.category for f in first) or "nothing"
        return [(None, f"Model must start with 3 default datum planes; found: {got}.")]
    return []


def r09_coordinate_system(m: CreoModel, cfg: dict):
    if not any(f.category == "COORDINATE SYSTEM" for f in m.features):
        return [(None, "No coordinate system feature found.")]
    return []


def r10_units(m: CreoModel, cfg: dict):
    req = str(cfg["thresholds"].get("required_units", "")).strip()
    if not req:
        return []
    if not m.units_system:
        return [(None, f"Unit system not found in file (expected {req}).")]
    if m.units_system.lower() != req.lower():
        return [(None, f"Unit system is {m.units_system} ({m.units_text or ''}); expected {req}.")]
    return []


def r11_material(m: CreoModel, cfg: dict):
    defaults = {x.upper() for x in cfg.get("default_material_names", [])}
    mat = (m.material or "").strip()
    if mat.upper() in defaults:
        return [(None, f"No material assigned (material = '{mat or 'none'}').")]
    return []


def r12_sketch_on_surface(m: CreoModel, cfg: dict):
    out = []
    for f in m.features:
        for e in f.element("Sketching Plane"):
            if not re.search(r"\(DATUM PLANE\)", e.info, re.I):
                out.append((f, f"Sketching plane is model geometry ({e.info}) - prefer a datum plane."))
    return out


def r13_failed(m: CreoModel, cfg: dict):
    return [(f, f"Feature status: {', '.join(f.status_flags)}.") for f in m.features if f.status_flags]


def r14_parents(m: CreoModel, cfg: dict):
    limit = int(cfg["thresholds"]["max_parents_per_feature"])
    return [(f, f"{len(f.parents)} parent references (limit {limit}) - simplify references.")
            for f in m.features if len(f.parents) > limit]


def r15_datum_layers(m: CreoModel, cfg: dict):
    return [(f, f"{f.category} is not placed on any layer.")
            for f in m.features if is_datum(f) and not f.layers]


RULES: list[Rule] = [
    Rule("R01", "Default feature name", "Medium",
         "Solid features (extrude, revolve, cut, round...) must be renamed - no EXTRUDE_1, REVOLVE_2 etc.",
         "Rename the feature in the model tree to describe its design intent (e.g. BASE_PLATE, BORE_HOLE).",
         r01_default_feature_names, needs_full_info=False),
    Rule("R02", "Standalone SKETCH feature", "Medium",
         "Sketches must be defined internally inside the feature, not as separate SKETCH features.",
         "Use an internal sketch (Placement > Define) or unlink the external sketch.",
         r02_standalone_sketch, needs_full_info=False),
    Rule("R03", "BLIND depth instead of THROUGH ALL", "High",
         "Cuts/holes meant to pass through the part must use Through All / Up To, not a Blind depth.",
         "Edit the depth option to Through All (or Up To surface) so the cut survives size changes.",
         r03_blind_instead_of_through_all),
    Rule("R04", "Suppressed feature", "High",
         "No suppressed features may remain in a submitted model.",
         "Resume the feature if needed, otherwise delete it.",
         r04_suppressed),
    Rule("R05", "Excess dimensions in a feature", "Medium",
         "A single feature may not carry more dimensions than the configured limit.",
         "Use constraints (symmetry, equal, tangent) and split complex sketches into features.",
         r05_excess_dimensions),
    Rule("R06", "Unlearned feature type", "High",
         "Only feature types taught in the course (configurable list) may be used.",
         "Rebuild the geometry using the learned features (extrude, revolve, round, hole...).",
         r06_unlearned_features, needs_full_info=False),
    Rule("R07", "Default datum name", "Low",
         "Added datum planes/axes/points/CSYS must be renamed (no DTM1, A_1, PNT0, CSYS0).",
         "Rename datums to describe their purpose (e.g. MID_PLANE, MAIN_AXIS).",
         r07_default_datum_names, needs_full_info=False),
    Rule("R08", "Default datum planes first", "High",
         "The model must start from the three default datum planes (template).",
         "Start the part from the company template so RIGHT/TOP/FRONT are features 1-3.",
         r08_default_datum_planes_first),
    Rule("R09", "Coordinate system present", "Medium",
         "The part must contain a default coordinate system.",
         "Use the start part template or add a CSYS on the three default planes.",
         r09_coordinate_system),
    Rule("R10", "Unit system", "High",
         "The model must use the required unit system (default mmKs).",
         "File > Prepare > Model Properties > Units: set the required system (Convert dimensions).",
         r10_units),
    Rule("R11", "Material assigned", "Low",
         "A real material must be assigned (not the system default).",
         "File > Prepare > Model Properties > Material: assign the specified material.",
         r11_material),
    Rule("R12", "Sketch on model surface", "Low",
         "Sketches should be placed on datum planes, not on part surfaces, to avoid fragile references.",
         "Redefine the sketch placement onto a datum plane.",
         r12_sketch_on_surface),
    Rule("R13", "Failed / frozen feature", "High",
         "No failed, incomplete, frozen or unregenerated features.",
         "Resolve the failure (redefine references) and regenerate.",
         r13_failed),
    Rule("R14", "Too many parent references", "Low",
         "A feature should not depend on more parents than the configured limit.",
         "Reference stable datums instead of many model edges/surfaces.",
         r14_parents),
    Rule("R15", "Datum not on layer", "Low",
         "Datum features must be placed on layers so they can be managed/hidden.",
         "Add the datum to the appropriate default layer (DEF_PLANES, DEF_CSYS, ALL_AXES...).",
         r15_datum_layers),
]

RULES_BY_ID = {r.id: r for r in RULES}


def rule_setting(cfg: dict, rule: Rule) -> tuple[bool, str]:
    s = cfg.get("rules", {}).get(rule.id, {})
    return bool(s.get("enabled", True)), s.get("severity", rule.severity)


# ------------------------------------------------------------------------- engine


def audit_model(model: CreoModel, cfg: dict) -> FileResult:
    res = FileResult(model=model)
    for rule in RULES:
        enabled, severity = rule_setting(cfg, rule)
        if not enabled:
            res.rule_status[rule.id] = "OFF"
            continue
        if model.source_kind == "prt" and rule.needs_full_info:
            res.rule_status[rule.id] = "N/A"
            continue
        try:
            hits = rule.check(model, cfg)
        except Exception as e:   # a broken rule must never kill the whole audit
            res.rule_status[rule.id] = "ERROR"
            model.parse_warnings.append(f"{rule.id} check error: {e}")
            continue
        res.rule_status[rule.id] = "FAIL" if hits else "PASS"
        for feat, msg in hits:
            res.findings.append(Finding(
                rule_id=rule.id, rule_title=rule.title, severity=severity, message=msg,
                recommendation=rule.recommendation,
                feature_no=feat.number if feat else None,
                feature_name=feat.display_name if feat else "(model)",
                feature_type=(feat.type_header or feat.category) if feat else "",
            ))
    weights = cfg.get("severity_weights", {})
    # each broken rule costs points once, however many features break it
    broken = {f.rule_id: f.severity for f in res.findings}
    penalty = sum(int(weights.get(sev, 0)) for sev in broken.values())
    res.score = max(0, 100 - penalty)
    res.passed = res.score >= int(cfg.get("pass_score", 70))
    if cfg.get("fail_on_high", True) and res.count("High"):
        res.passed = False
    res.limited = model.source_kind == "prt" or model.limited
    return res
