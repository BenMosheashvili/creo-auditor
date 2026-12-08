"""Parsers for Creo text output (.inf feature info) and native .prt files.

The .inf format (Creo "Info > Feature" / "Model Info" saved to a file) looks like:

     PART SAMPLE_PART
     MATERIAL FILENAME: PTC_SYSTEM_MTRL_PROPS
    Units info for the major system 'millimeter Kilogram Sec (mmKs)'
     FEATURES:

     FEATURE NUMBER       5
     INTERNAL FEATURE ID  147
     PARENTS = 34(#1) 36(#2) 38(#3)
     CHILDREN = 191(#6) 281(#7) 377(#8)

     PROTRUSION: Extrude

      NO.     ELEMENT NAME       INFO
      ---     -------------      -------------
       1      Feature Name       Defined
       8.2.1  Side Two Depth     Variable
     ...
     NAME = SIDE                      (only present for named features)
     FEATURE'S DIMENSIONS:
     d16 = (Displayed:) 120 General_Dims
     ********************

Native .prt files are binary/compressed; only a best-effort string scan is possible.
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
    extra: str = ""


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
    kind: str = ""                   # PROTRUSION / CUT / DATUM / OTHER
    category: str = ""               # normalized: EXTRUDE, REVOLVE, DATUM PLANE, ...
    name: str | None = None          # explicit or inferred name
    name_source: str = "none"        # "NAME line" | "reference" | "none" | "prt scan"
    parents: list[int] = field(default_factory=list)     # feature numbers
    children: list[int] = field(default_factory=list)    # feature numbers
    elements: list[Element] = field(default_factory=list)
    dimensions: list[Dimension] = field(default_factory=list)
    layers: list[str] = field(default_factory=list)
    suppressed: bool = False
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
    parse_warnings: list[str] = field(default_factory=list)
    limited: bool = False            # True when only a partial (binary) scan was possible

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
    "MIRROR": "MIRROR",
    "COPY": "COPY",
    "THICKEN": "THICKEN",
    "MERGE": "MERGE",
    "TRIM": "TRIM",
    "COSMETIC": "COSMETIC",
    "GROUP": "GROUP",
    "STYLE": "STYLE",
    "WARP": "WARP",
    "TORUS": "TORUS",
    "SPINAL BEND": "SPINAL BEND",
    "TOROIDAL BEND": "TOROIDAL BEND",
}


def normalize_header(header: str) -> tuple[str, str]:
    """Return (kind, category) for a feature type header line."""
    h = re.sub(r"\s+", " ", header.strip()).upper()
    if not h:
        return "OTHER", "UNKNOWN"
    for key, cat in DATUM_HEADERS.items():
        if h.startswith(key):
            return "DATUM", cat
    if h.startswith("SKETCH") or "SKETCHED" in h:
        return "DATUM", "SKETCH"
    if ":" in h:
        prefix, _, op = h.partition(":")
        prefix, op = prefix.strip(), op.strip()
        if prefix.startswith("THIN "):
            prefix = prefix.split()[-1]
        if prefix in ("PROTRUSION", "CUT", "SURFACE", "SLOT"):
            return prefix, CATEGORY_ALIASES.get(op, op)
        if prefix in CATEGORY_ALIASES:          # e.g. "ROUND: Simple", "HOLE: Straight"
            return "OTHER", CATEGORY_ALIASES[prefix]
        return "OTHER", CATEGORY_ALIASES.get(op, prefix)
    # bare headers like "ROUND", "HOLE", "PATTERN" or "ROUND: Simple" handled above
    for key in sorted(CATEGORY_ALIASES, key=len, reverse=True):
        if h.startswith(key):
            return "OTHER", CATEGORY_ALIASES[key]
    return "OTHER", h


# ---------------------------------------------------------------- .inf parsing

RE_SEPARATOR = re.compile(r"^\s*\*{5,}\s*$", re.M)
RE_FEAT_NO = re.compile(r"^\s*FEATURE NUMBER\s+(\d+)", re.M)
RE_FEAT_ID = re.compile(r"^\s*INTERNAL FEATURE ID\s+(\d+)", re.M)
RE_PARENTS = re.compile(r"^\s*PARENTS\s*=\s*(.*)$", re.M)
RE_CHILDREN = re.compile(r"^\s*CHILDREN\s*=\s*(.*)$", re.M)
RE_REL = re.compile(r"\d+\(#(\d+)\)")
RE_NAME = re.compile(r"^\s*NAME\s*=\s*(.+?)\s*$", re.M)
RE_ELEMENT = re.compile(r"^\s{1,}(\d+(?:\.\d+)*)\s{2,}(\S.*?)(?:\s{2,}(\S.*?))?\s*$")
RE_DIM = re.compile(r"^\s*([a-z]*d\d+)\s*=\s*\(Displayed:\)\s*(\S+)\s*(.*)$", re.M | re.I)
RE_LAYER = re.compile(r"^\s+(\S+)\s+-\s+OPERATION\s*=", re.M)
RE_MODEL = re.compile(r"^\s*(PART|ASSEMBLY|ASSEM)\s+(\S+)\s*$", re.M)
RE_MATERIAL = re.compile(r"^\s*MATERIAL FILENAME\s*:\s*(.*?)\s*$", re.M | re.I)
RE_UNITS = re.compile(r"Units info for the major system\s+'([^']*)'", re.I)
RE_UNITS_CODE = re.compile(r"\(([A-Za-z]+)\)\s*$")
RE_SUPPRESSED = re.compile(r"\bSUPPRESSED\b", re.I)
RE_STATUS = re.compile(r"\b(FAILED|INCOMPLETE|FROZEN|UNREGENERATED|MISSING\s+REF\w*|UNATTACHED)\b", re.I)
# references like  "Surf:F5(EXTRUDE_1)"  or  "TOP:F2(DATUM PLANE)"
RE_REF = re.compile(r"([A-Za-z0-9_\-]+):F(\d+)\(([^)]+)\)")
GEOM_PREFIXES = {"SURF", "EDGE", "AXIS", "VERTEX", "CURVE", "PNT", "POINT", "QUILT", "BODY", "CHAIN", "SIDE"}


def _header_line(block: str) -> str:
    """The feature type line: first non-empty line after the relation lines, before the table."""
    for line in block.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith(("FEATURE ", "INTERNAL FEATURE ID", "PARENTS", "CHILDREN")):
            continue   # FEATURE NUMBER / FEATURE IS SUPPRESSED / FEATURE HAS FAILED ...
        if s.startswith("NO.") or s.startswith("---"):
            return ""
        return s
    return ""


def _parse_elements(block: str) -> list[Element]:
    out: list[Element] = []
    in_table = False
    for line in block.splitlines():
        s = line.strip()
        if s.startswith("---"):
            in_table = True
            continue
        if not in_table:
            continue
        if not s:
            if out:
                break
            continue
        m = RE_ELEMENT.match(line)
        if m:
            out.append(Element(m.group(1), m.group(2).strip(), (m.group(3) or "").strip()))
        elif out:
            break
    return out


def _parse_feature_block(block: str) -> Feature | None:
    m = RE_FEAT_NO.search(block)
    if not m:
        return None
    block = block[m.start():]          # drop the model header that precedes feature #1
    f = Feature(number=int(m.group(1)), raw=block)
    if (mi := RE_FEAT_ID.search(block)):
        f.internal_id = int(mi.group(1))
    if (mp := RE_PARENTS.search(block)):
        f.parents = [int(x) for x in RE_REL.findall(mp.group(1))]
    if (mc := RE_CHILDREN.search(block)):
        f.children = [int(x) for x in RE_REL.findall(mc.group(1))]
    f.type_header = _header_line(block)
    f.kind, f.category = normalize_header(f.type_header)
    f.elements = _parse_elements(block)
    if (mn := RE_NAME.search(block)):
        f.name = mn.group(1).strip()
        f.name_source = "NAME line"
    f.dimensions = [Dimension(d.group(1), d.group(2), d.group(3).strip()) for d in RE_DIM.finditer(block)]
    f.layers = RE_LAYER.findall(block)
    # Suppressed / status flags - ignore the element table so element names never trigger it
    text_wo_table = "\n".join(l for l in block.splitlines() if not RE_ELEMENT.match(l))
    f.suppressed = bool(RE_SUPPRESSED.search(text_wo_table))
    f.status_flags = sorted({re.sub(r"\s+", " ", s.upper()) for s in RE_STATUS.findall(text_wo_table)})
    return f


def _names_from_references(text: str) -> dict[int, str]:
    """Infer feature names from references such as Surf:F5(EXTRUDE_1)."""
    names: dict[int, str] = {}
    for prefix, num, inner in RE_REF.findall(text):
        n = int(num)
        inner_u = inner.strip().upper()
        if inner_u in DATUM_HEADERS or inner_u in ("DATUM PLANE", "DATUM AXIS", "COORDINATE SYSTEM", "DATUM POINT"):
            # TOP:F2(DATUM PLANE) -> the prefix is the name
            if prefix.upper() not in GEOM_PREFIXES:
                names.setdefault(n, prefix)
        else:
            names.setdefault(n, inner.strip())
    return names


def parse_inf_text(text: str, path: Path) -> CreoModel:
    model = CreoModel(path=path, source_kind="inf")
    head, _, _ = text.partition(" FEATURES:")
    if (m := RE_MODEL.search(head or text)):
        model.model_type = "ASSEMBLY" if m.group(1).startswith("ASSEM") else m.group(1)
        model.model_name = m.group(2)
    if (m := RE_MATERIAL.search(text)):
        model.material = m.group(1) or None
    if (m := RE_UNITS.search(text)):
        model.units_text = m.group(1)
        if (c := RE_UNITS_CODE.search(m.group(1))):
            model.units_system = c.group(1)

    blocks = RE_SEPARATOR.split(text)
    for b in blocks:
        f = _parse_feature_block(b)
        if f:
            model.features.append(f)

    if not model.features:
        model.features = _parse_feature_list_table(text)
        if model.features:
            model.parse_warnings.append("No detailed feature blocks found; parsed the feature list table only.")
            model.limited = True
        else:
            model.parse_warnings.append("No features found - is this a Creo feature-info (.inf) file?")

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
        "Native .prt is binary/compressed: only plain-text feature names could be scanned. "
        "For a full audit, save Info > Feature/Model info as .inf from Creo."
    )
    return model


# ---------------------------------------------------------------- entry point


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8", "cp1252", "latin-1"):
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
    m = RE_CREO_FILE.match(Path(path).name)
    if not m:
        return Path(path).stem, "", 0
    return m.group("base").lower(), m.group("ext").lower(), int(m.group("ver") or 0)
