r"""Parsers for Creo text output (.inf model info) and native .prt files.

The .inf format is what Creo writes for Tools > Model Information (ProCmdInfoModel):

     PART SAMPLE_PART
     MATERIAL FILENAME: PTC_SYSTEM_MTRL_PROPS
    Units info for the major system 'millimeter Kilogram Sec (mmKs)'
     FEATURES:

     FEATURE NUMBER       5
     INTERNAL FEATURE ID  147
     PARENTS = 34(#1) 36(#2) 38(#3)
     CHILDREN = 191(#6) 281(#7) 377(#8) 400(#9)      <- long lists wrap onto
                1738(#12)                               continuation lines
      BACKED UP REFERENCES ARE ACTIVE\                <- optional status lines

     PROTRUSION: Extrude          (also "TYPE = ROUND - EDGE ...", "FIRST FEATURE: Revolve",
                                   "Mirrored HOLE", "Cross Section", or no line at all
                                   for a pattern leader)
      NO.     ELEMENT NAME       INFO          [STATUS]
      ---     -------------      -------------
       1      Feature Name       Defined
       8.2.1  Side Two Depth     Variable
     NAME = SIDE                      (only present for renamed features)
     FEATURE'S DIMENSIONS:
     d16 = (Displayed:) 120 General_Dims
     MAIN PATTERN DIMENSIONS:         (pattern leaders)
     ********************

Native .prt files are binary/compressed; without Creo only a best-effort string scan is
possible (see creo_batch.py for the Creo-based conversion).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# --------------------------------------------------------------------------- data


@dataclass
class Dimension:
    symbol: str
    displayed: str


@dataclass
class Element:
    number: str
    name: str
    info: str


@dataclass
class Feature:
    number: int
    internal_id: int | None = None
    type_header: str = ""            # e.g. "PROTRUSION: Extrude"
    kind: str = ""                   # PROTRUSION / CUT / SURFACE / DATUM / OTHER
    category: str = ""               # normalized: EXTRUDE, REVOLVE, DATUM PLANE, ...
    name: str | None = None          # explicit or inferred name
    name_source: str = "none"        # "NAME line" | "reference" | "none" | "prt scan"
    parents: list[int] = field(default_factory=list)     # feature numbers
    children: list[int] = field(default_factory=list)    # feature numbers
    elements: list[Element] = field(default_factory=list)
    dimensions: list[Dimension] = field(default_factory=list)          # the feature's own
    pattern_dimensions: list[Dimension] = field(default_factory=list)  # pattern spacing etc.
    relations: list[str] = field(default_factory=list)
    layers: list[str] = field(default_factory=list)
    suppressed: bool = False
    mirrored: bool = False
    status_flags: list[str] = field(default_factory=list)  # FAILED, FROZEN, ...
    raw: str = ""

    @property
    def display_name(self) -> str:
        return self.name or f"<unnamed {self.category or 'feature'}>"

    def element(self, *names: str) -> list[Element]:
        wanted = {n.lower() for n in names}
        return [e for e in self.elements if e.name.lower() in wanted]


@dataclass
class CreoModel:
    path: Path
    source_kind: str                 # "inf" | "prt"
    model_type: str = ""             # PART / ASSEMBLY
    model_name: str = ""
    material: str | None = None
    units_system: str | None = None  # e.g. "mmKs"
    units_text: str | None = None
    features: list[Feature] = field(default_factory=list)
    relations: list[str] = field(default_factory=list)   # model-level relations, if present
    parse_warnings: list[str] = field(default_factory=list)
    limited: bool = False            # True when only a partial (binary) scan was possible
    converted_by_creo: bool = False  # .prt converted to .inf with Creo batch mode
    inf_path: Path | None = None     # the .inf actually parsed (if different from path)

    def feature(self, number: int) -> Feature | None:
        for f in self.features:
            if f.number == number:
                return f
        return None


# ------------------------------------------------------------------ normalization

DATUM_HEADERS = {
    "DATUM PLANE": "DATUM PLANE",
    "DATUM AXIS": "DATUM AXIS",
    "DATUM POINT": "DATUM POINT",
    "COORDINATE SYSTEM": "COORDINATE SYSTEM",
    "CSYS": "COORDINATE SYSTEM",
    "DATUM CURVE": "DATUM CURVE",
}

# Categories that are not solid modeling operations (excluded from naming / learned checks)
NON_MODELING_CATEGORIES = {"CROSS SECTION", "GROUP", "ANNOTATION FEATURE", "ANALYSIS", "EVALUATE"}

# Words that may appear as the operation part of a header ("PROTRUSION: Extrude")
CATEGORY_ALIASES = {
    "EXTRUDE": "EXTRUDE",
    "EXTRUSION": "EXTRUDE",
    "REVOLVE": "REVOLVE",
    "REVOLVED": "REVOLVE",
    "SWEEP": "SWEEP",
    "HELICAL SWEEP": "HELICAL SWEEP",
    "VARIABLE SECTION SWEEP": "SWEEP",
    "SWEPT BLEND": "SWEPT BLEND",
    "BLEND": "BLEND",
    "ROTATIONAL BLEND": "BLEND",
    "GENERAL BLEND": "BLEND",
    "PARALLEL BLEND": "BLEND",
    "BOUNDARY BLEND": "BOUNDARY BLEND",
    "SKETCH": "SKETCH",
    "SKETCHED CURVE": "SKETCH",
    "ROUND": "ROUND",
    "AUTO ROUND": "ROUND",
    "CHAMFER": "CHAMFER",
    "HOLE": "HOLE",
    "SHELL": "SHELL",
    "RIB": "RIB",
    "PROFILE RIB": "RIB",
    "TRAJECTORY RIB": "RIB",
    "DRAFT": "DRAFT",
    "PATTERN": "PATTERN",
    "TABLE PATTERN": "PATTERN",
    "MIRROR": "MIRROR",
    "COPY": "COPY",
    "THICKEN": "THICKEN",
    "MERGE": "MERGE",
    "TRIM": "TRIM",
    "COSMETIC": "COSMETIC",
    "GROUP HEAD": "GROUP",
    "GROUP": "GROUP",
    "LOCAL GROUP": "GROUP",
    "CROSS SECTION": "CROSS SECTION",
    "BOOLEAN OPERATIONS": "BOOLEAN",
    "SPLIT/TRIM BODY": "SPLIT BODY",
    "MOVE": "MOVE",
    "USE QUILT": "USE QUILT",
    "STYLE": "STYLE",
    "WARP": "WARP",
    "TORUS": "TORUS",
    "SPINAL BEND": "SPINAL BEND",
    "TOROIDAL BEND": "TOROIDAL BEND",
}
SOLID_KIND_PREFIXES = {"PROTRUSION": "PROTRUSION", "FIRST FEATURE": "PROTRUSION",
                       "CUT": "CUT", "SLOT": "CUT", "SURFACE": "SURFACE"}


def _alias(text: str) -> str | None:
    t = text.strip().upper()
    if t in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[t]
    for key in sorted(CATEGORY_ALIASES, key=len, reverse=True):
        if t.startswith(key + " ") or t.startswith(key + "-") or t == key:
            return CATEGORY_ALIASES[key]
    return None


def normalize_header(header: str) -> tuple[str, str]:
    """Return (kind, category) for a feature type header line."""
    h = re.sub(r"\s+", " ", header.strip().rstrip("\\").strip()).upper()
    if not h:
        return "OTHER", "UNKNOWN"
    if h.startswith("MIRRORED "):
        h = h[len("MIRRORED "):]
    for key, cat in DATUM_HEADERS.items():
        if h.startswith(key):
            return "DATUM", cat
    if h.startswith("SKETCH"):              # "Sketch", "SKETCHED CURVE" - but not "...Sketched Sec"
        return "DATUM", "SKETCH"
    if ":" in h:
        prefix, _, op = h.partition(":")
        prefix = prefix.strip()
        op = op.split(",")[0].strip()          # "Blend, Parallel, Regular Sec" -> "BLEND"
        if prefix.startswith("THIN "):
            prefix = prefix.split()[-1]
        if prefix in SOLID_KIND_PREFIXES:
            return SOLID_KIND_PREFIXES[prefix], _alias(op) or op
        alias = _alias(prefix)                 # "ROUND: General", "HOLE: Straight"
        if alias:
            return "OTHER", alias
        return "OTHER", _alias(op) or prefix
    alias = _alias(h.split(" - ")[0])          # "ROUND - EDGE - CONSTANT RADIUS"
    if alias:
        return "OTHER", alias
    return "OTHER", h


# ---------------------------------------------------------------- .inf parsing

RE_SEPARATOR = re.compile(r"^\s*\*{5,}\s*$", re.M)
RE_FEAT_NO = re.compile(r"^\s*FEATURE NUMBER\s+(\d+)", re.M)
RE_FEAT_ID = re.compile(r"^\s*INTERNAL FEATURE ID\s+(\d+)", re.M)
RE_REL = re.compile(r"\d+\(#(\d+)\)")
RE_REL_ONLY = re.compile(r"^(?:\d+\(#\d+\)\s*)+$")
RE_NAME = re.compile(r"^\s*NAME\s*=\s*(\S.*?)\s*$")
RE_ELEMENT = re.compile(r"^\s{1,}(\d+(?:\.\d+)*)\s{2,}(\S.*?)(?:\s{2,}(\S.*?))?\s*$")
RE_DIM = re.compile(r"^\s*([A-Za-z_][\w:]*)\s*=\s*\(Displayed:\)\s*(.*?)\s*$")
RE_LAYER = re.compile(r"^\s+(\S+)\s+-\s+OPERATION\s*=")
# model header: "PART X", "GENERIC PART X", "INSTANCE PART X", "SKELETON MODEL  X", "ASSEMBLY X"
RE_MODEL = re.compile(r"^\s*(GENERIC\s+|INSTANCE\s+|SKELETON\s+)?(PART|ASSEMBLY|ASSEM|MODEL)\s+(\S+)\s*$", re.M)
# unit systems written without a "(code)" suffix, e.g. 'Inch lbm Second (Pro/E Default)'
UNIT_SYSTEM_NAMES = [
    ("millimeter kilogram sec", "mmKs"), ("millimeter newton second", "mmNs"),
    ("millimeter gram second", "mmGs"), ("meter kilogram second", "MKS"),
    ("centimeter gram second", "CGS"), ("inch lbm second", "IPS"), ("inch pound second", "IPS"),
    ("foot pound second", "FPS"), ("foot lbm second", "FPS"),
]
KNOWN_UNIT_CODES = {"mmks", "mmns", "mmgs", "mks", "cgs", "ips", "fps", "inlbs"}
RE_MATERIAL = re.compile(r"^\s*MATERIAL FILENAME\s*:\s*(.*?)\s*$", re.M | re.I)
RE_UNITS = re.compile(r"Units info for the major system\s+'([^']*)'", re.I)
RE_UNITS_CODE = re.compile(r"\(([A-Za-z]+)\)\s*$")
RE_SUPPRESSED = re.compile(r"\bSUPPRESSED\b", re.I)
RE_STATUS = re.compile(r"\b(FAILED|INCOMPLETE|FROZEN|UNREGENERATED|MISSING\s+REF\w*|UNATTACHED)\b", re.I)
RE_RELATIONS_HDR = re.compile(r"^\s*(?:MODEL\s+|FEATURE'?S?\s+|PART\s+)?RELATIONS?\b[^=]*:?\s*$", re.I)
RE_SECTION_HDR = re.compile(r"^\s*(FEATURE'S DIMENSIONS|MAIN PATTERN DIMENSIONS|[A-Z ]*PATTERN DIMENSIONS|"
                            r"FEATURE IS IN LAYER|FEATURE'S ENTITIES|NAME\s*=|SECTION NAME|MEMBER OF A GROUP)", re.I)
# references like  "Surf:F5(EXTRUDE_1)"  or  "TOP:F2(DATUM PLANE)"
RE_REF = re.compile(r"([A-Za-z0-9_\-]+):F(\d+)\(([^)]+)\)")
# references like  "Surface FRONT of feat #3 (DATUM PLANE)"
RE_REF_OLD = re.compile(r"\b([A-Za-z0-9_\-]+) of feat #(\d+) \(([^)]+)\)")
GEOM_PREFIXES = {"SURF", "SURFACE", "EDGE", "AXIS", "VERTEX", "CURVE", "PNT", "POINT", "QUILT",
                 "BODY", "CHAIN", "SIDE"}
STATUS_LINE_PREFIXES = ("FEATURE ", "INTERNAL FEATURE ID", "PARENTS", "CHILDREN",
                        "BACKED UP", "THIS FEATURE", "MEMBER OF A GROUP")


def _parse_feature_block(block: str) -> Feature | None:
    m = RE_FEAT_NO.search(block)
    if not m:
        return None
    block = block[m.start():]          # drop the model header that precedes feature #1
    f = Feature(number=int(m.group(1)), raw=block)
    if (mi := RE_FEAT_ID.search(block)):
        f.internal_id = int(mi.group(1))

    header: str | None = None
    rel_target: list[int] | None = None
    in_table = table_done = False
    dim_target: list[Dimension] | None = None
    in_relations = False
    free_text: list[str] = []          # lines outside the element table and relations

    for line in block.splitlines():
        s = line.strip()

        # --- parents / children, including wrapped continuation lines
        if s.startswith("PARENTS") and "=" in s:
            rel_target = f.parents
            rel_target.extend(int(x) for x in RE_REL.findall(s))
            continue
        if s.startswith("CHILDREN") and "=" in s:
            rel_target = f.children
            rel_target.extend(int(x) for x in RE_REL.findall(s))
            continue
        if rel_target is not None and s and RE_REL_ONLY.match(s):
            rel_target.extend(int(x) for x in RE_REL.findall(s))
            continue
        if s:
            rel_target = None

        # --- relations sections never feed names, status or dimensions
        if RE_RELATIONS_HDR.match(line) and not RE_DIM.match(line):
            in_relations = True
            continue
        if in_relations:
            if RE_SECTION_HDR.match(line) or RE_SEPARATOR.match(line):
                in_relations = False
            else:
                if s:
                    f.relations.append(s)
                continue

        # --- type header: first meaningful line before the element table
        if header is None and s and not in_table:
            if s.startswith(STATUS_LINE_PREFIXES):
                free_text.append(line)
                continue
            if s.startswith("NO.") or s.startswith("---"):
                header = ""                    # no header line (pattern leader)
            elif s.upper().startswith("TYPE ="):
                header = s.split("=", 1)[1].strip()
                continue
            else:
                header = s
                continue

        # --- element table
        if s.startswith("---") and not table_done:
            in_table = True
            continue
        if in_table:
            if not s:
                if f.elements:
                    in_table, table_done = False, True
                continue
            em = RE_ELEMENT.match(line)
            if em:
                f.elements.append(Element(em.group(1), em.group(2).strip(), (em.group(3) or "").strip()))
                continue
            in_table, table_done = False, True

        # --- dimensions
        su = s.upper()
        if su.startswith("FEATURE'S DIMENSIONS"):
            dim_target = f.dimensions
            continue
        if "PATTERN DIMENSIONS" in su:
            dim_target = f.pattern_dimensions
            continue
        dm = RE_DIM.match(line)
        if dm:
            (dim_target if dim_target is not None else f.dimensions).append(
                Dimension(dm.group(1), dm.group(2)))
            continue

        if (lm := RE_LAYER.match(line)):
            f.layers.append(lm.group(1))
        if f.name is None and (nm := RE_NAME.match(line)):
            f.name, f.name_source = nm.group(1), "NAME line"
        free_text.append(line)

    text = "\n".join(free_text)
    header = header or ""
    if not header and re.search(r"\bPATTERN\b", text, re.I):
        header = "PATTERN (leader)"
    f.type_header = header
    f.kind, f.category = normalize_header(header)
    if header.upper().startswith("PATTERN"):
        f.kind, f.category = "OTHER", "PATTERN"
    f.mirrored = header.upper().startswith("MIRRORED ") or "CREATED BY MIRRORING" in text.upper()
    f.suppressed = bool(RE_SUPPRESSED.search(text))
    f.status_flags = sorted({re.sub(r"\s+", " ", s.upper()) for s in RE_STATUS.findall(text)})
    return f


def _names_from_references(text: str) -> dict[int, str]:
    """Infer feature names from references such as Surf:F5(EXTRUDE_1)."""
    names: dict[int, str] = {}
    datum_words = set(DATUM_HEADERS) | {"DATUM PLANE", "DATUM AXIS", "COORDINATE SYSTEM", "DATUM POINT"}
    for prefix, num, inner in RE_REF.findall(text) + RE_REF_OLD.findall(text):
        n = int(num)
        inner_u = inner.strip().upper()
        if inner_u in datum_words:
            # TOP:F2(DATUM PLANE) -> the prefix is the name
            if prefix.upper() not in GEOM_PREFIXES:
                names.setdefault(n, prefix)
        elif inner.strip():
            names.setdefault(n, inner.strip())
    return names


def unit_code(units_text: str) -> str:
    """'millimeter Kilogram Sec (mmKs)' -> 'mmKs'; 'Inch lbm Second (Pro/E Default)' -> 'IPS'."""
    c = RE_UNITS_CODE.search(units_text)
    if c and c.group(1).lower() in KNOWN_UNIT_CODES:
        return c.group(1)
    low = re.sub(r"\s+", " ", units_text.lower())
    for words, code in UNIT_SYSTEM_NAMES:
        if low.startswith(words):
            return code
    return c.group(1) if c else units_text.strip()


def custom_unit_code(head: str) -> str | None:
    """Creo calls a system 'Custom' even when its length/mass/time units are exactly mmKs."""
    found = dict(re.findall(r"^\s*(Length|Mass|Time)\s+(\S+)\s*$", head, re.M))
    if (found.get("Length"), found.get("Mass"), found.get("Time")) == ("mm", "kg", "sec"):
        return "mmKs"
    return None


def _model_relations(text: str) -> list[str]:
    """Relations listed outside any feature block (e.g. at the end of the file)."""
    out: list[str] = []
    for block in RE_SEPARATOR.split(text):
        if RE_FEAT_NO.search(block):
            continue
        active = False
        for line in block.splitlines():
            if RE_RELATIONS_HDR.match(line):
                active = True
                continue
            if active and line.strip():
                out.append(line.strip())
    return out


def parse_inf_text(text: str, path: Path) -> CreoModel:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    model = CreoModel(path=path, source_kind="inf")
    head, _, _ = text.partition(" FEATURES:")
    if (m := RE_MODEL.search(head or text)):
        prefix = (m.group(1) or "").strip().upper()
        model.model_type = ("SKELETON" if prefix == "SKELETON" else
                            "ASSEMBLY" if m.group(2).startswith("ASSEM") else "PART")
        model.model_name = m.group(3)
        if prefix in ("GENERIC", "INSTANCE"):
            model.parse_warnings.append(
                f"Family-table {prefix.lower()} - audited the {prefix.lower()} model.")
        elif prefix == "SKELETON":
            model.parse_warnings.append("Skeleton model (assembly layout part) - some part rules may not apply.")
    if (m := RE_MATERIAL.search(text)):
        model.material = m.group(1) or None
    if (m := RE_UNITS.search(text)):
        model.units_text = m.group(1)
        model.units_system = unit_code(m.group(1))
        if model.units_system.lower() == "custom":
            model.units_system = custom_unit_code(head or text) or model.units_system

    for b in RE_SEPARATOR.split(text):
        f = _parse_feature_block(b)
        if f:
            model.features.append(f)
    model.relations = _model_relations(text)

    if not model.features:
        model.features = _parse_feature_list_table(text)
        if model.features:
            model.parse_warnings.append("No detailed feature blocks found; parsed the feature list table only.")
            model.limited = True
        else:
            model.parse_warnings.append("No features found - is this a Creo model-info (.inf) file?")

    ref_names = _names_from_references(text)
    for f in model.features:
        if not f.name and f.number in ref_names:
            f.name = ref_names[f.number]
            f.name_source = "reference"
    if not model.model_name:
        model.model_name = path.name.split(".")[0].upper()
    return model


# Fallback: "Model Info" style feature list table, e.g.
#   1    34   RIGHT        Datum Plane      Regenerated
#   5   147   EXTRUDE_1    Protrusion       Suppressed
RE_LIST_ROW = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+([A-Za-z][A-Za-z _\-/]*?)\s{2,}(\w+)\s*$", re.M
)


def _parse_feature_list_table(text: str) -> list[Feature]:
    feats = []
    for m in RE_LIST_ROW.finditer(text):
        no, fid, name, ftype, status = m.groups()
        f = Feature(number=int(no), internal_id=int(fid), type_header=ftype.strip(), raw=m.group(0))
        f.kind, f.category = normalize_header(ftype)
        f.name, f.name_source = name, "NAME line"
        st = status.upper()
        f.suppressed = st.startswith("SUPPRESS")
        if st in ("FAILED", "INCOMPLETE", "FROZEN", "UNREGENERATED"):
            f.status_flags = [st]
        feats.append(f)
    return feats


# ---------------------------------------------------------------- .prt scanning

RE_PRT_NAME = re.compile(
    rb"(?<![A-Z0-9_])((?:EXTRUDE|REVOLVE|SWEEP|BLEND|SWEPT_BLEND|HELICAL_SWEEP|SKETCH|ROUND|CHAMFER|HOLE|"
    rb"SHELL|RIB|DRAFT|PATTERN|MIRROR|DTM|ADTM|PNT|CSYS|ACS|A|THICKEN|BOUNDARY_BLEND|STYLE|WARP|TORUS)_?\d{1,3})"
    rb"(?![A-Z0-9_])"
)
PRT_PREFIX_CATEGORY = {
    "EXTRUDE": "EXTRUDE", "REVOLVE": "REVOLVE", "SWEEP": "SWEEP", "BLEND": "BLEND",
    "SWEPT_BLEND": "SWEPT BLEND", "HELICAL_SWEEP": "HELICAL SWEEP", "SKETCH": "SKETCH",
    "ROUND": "ROUND", "CHAMFER": "CHAMFER", "HOLE": "HOLE", "SHELL": "SHELL", "RIB": "RIB",
    "DRAFT": "DRAFT", "PATTERN": "PATTERN", "MIRROR": "MIRROR", "DTM": "DATUM PLANE",
    "ADTM": "DATUM PLANE", "PNT": "DATUM POINT", "CSYS": "COORDINATE SYSTEM", "ACS": "COORDINATE SYSTEM",
    "A": "DATUM AXIS", "THICKEN": "THICKEN", "BOUNDARY_BLEND": "BOUNDARY BLEND", "STYLE": "STYLE",
    "WARP": "WARP", "TORUS": "TORUS",
}


def parse_prt_bytes(data: bytes, path: Path) -> CreoModel:
    """Best-effort scan of a native Creo part. Creo .prt files are mostly compressed, so
    only names stored as plain text can be found. Full checks need a .inf export."""
    model = CreoModel(path=path, source_kind="prt", limited=True)
    model.model_type = "PART"
    model.model_name = path.name.split(".")[0].upper()
    seen: dict[str, Feature] = {}
    for m in RE_PRT_NAME.finditer(data):
        name = m.group(1).decode("ascii", "ignore")
        if name in seen:
            continue
        prefix = re.sub(r"_?\d+$", "", name)
        cat = PRT_PREFIX_CATEGORY.get(prefix, prefix)
        kind = "DATUM" if cat in ("DATUM PLANE", "DATUM POINT", "COORDINATE SYSTEM", "DATUM AXIS", "SKETCH") else "OTHER"
        f = Feature(number=len(seen) + 1, type_header=cat, kind=kind, category=cat,
                    name=name, name_source="prt scan")
        seen[name] = f
    if (m := re.search(rb"\((mmKs|mmNs|IPS|inlbs|MKS|CGS|FPS|mmGs)\)", data)):
        model.units_system = m.group(1).decode()
    model.features = list(seen.values())
    model.parse_warnings.append(
        "Native .prt scanned without Creo: only plain-text feature names could be read "
        "(4 of 15 rules). Install Creo or export Tools > Model Information (.inf) for a full audit."
    )
    return model


# ---------------------------------------------------------------- entry point


def read_text(path: Path) -> str:
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", "replace")


def looks_like_text_info(data: bytes) -> bool:
    return b"FEATURE NUMBER" in data[:200_000]


def parse_file(path: Path) -> CreoModel:
    path = Path(path)
    kind = file_kind(path)
    data = path.read_bytes()
    if kind == "inf" or looks_like_text_info(data):
        return parse_inf_text(read_text(path), path)
    return parse_prt_bytes(data, path)


RE_CREO_FILE = re.compile(r"^(?P<base>.+?)\.(?P<ext>inf|prt)(?:\.(?P<ver>\d+))?$", re.I)


def file_kind(path: Path) -> str | None:
    m = RE_CREO_FILE.match(Path(path).name)
    return m.group("ext").lower() if m else None


def file_base_and_version(path: Path) -> tuple[str, str, int]:
    """'BEN_HW06_EX2.prt.3' -> ('ben_hw06_ex2', 'prt', 3); unversioned files get version 0."""
    m = RE_CREO_FILE.match(Path(path).name)
    if not m:
        return Path(path).stem.lower(), "", 0
    return m.group("base").lower(), m.group("ext").lower(), int(m.group("ver") or 0)
