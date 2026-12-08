import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from creo_auditor.config import default_config  # noqa: E402
from creo_auditor.parser import parse_file  # noqa: E402
from creo_auditor.report import export_report  # noqa: E402
from creo_auditor.rules import audit_model  # noqa: E402
from creo_auditor.scanner import audit_files, find_creo_files  # noqa: E402

SAMPLES = ROOT / "tests" / "samples"


def rules_hit(result):
    return {rid for rid, st in result.rule_status.items() if st == "FAIL"}


class TestRealSample(unittest.TestCase):
    """sample_part.inf.1 - a real Creo feature-info export."""

    @classmethod
    def setUpClass(cls):
        cls.model = parse_file(SAMPLES / "sample_part.inf.1")
        cls.result = audit_model(cls.model, default_config())

    def test_header(self):
        m = self.model
        self.assertEqual(m.model_type, "PART")
        self.assertEqual(m.model_name, "SAMPLE_PART")
        self.assertEqual(m.units_system, "mmKs")
        self.assertEqual(m.material, "PTC_SYSTEM_MTRL_PROPS")

    def test_features(self):
        m = self.model
        self.assertEqual(len(m.features), 8)
        cats = [f.category for f in m.features]
        self.assertEqual(cats, ["DATUM PLANE"] * 3 + ["COORDINATE SYSTEM", "EXTRUDE", "REVOLVE", "EXTRUDE", "REVOLVE"])
        self.assertEqual([f.kind for f in m.features[4:]], ["PROTRUSION", "PROTRUSION", "CUT", "CUT"])
        self.assertEqual(m.feature(1).name, "SIDE")
        self.assertEqual(m.feature(4).name, "CSYS_PART_DEF")
        self.assertEqual(m.feature(5).name, "EXTRUDE_1")            # inferred from Surf:F5(EXTRUDE_1)
        self.assertEqual(m.feature(5).name_source, "reference")
        self.assertIsNone(m.feature(6).name)
        self.assertEqual(len(m.feature(5).dimensions), 5)
        self.assertEqual(m.feature(8).parents, [4, 5, 6])
        self.assertEqual(m.feature(1).layers, ["1__DEF_PLANES"])
        depth = {e.name: e.info for e in m.feature(7).elements}
        self.assertEqual(depth["Side One Depth"], "Through All")

    def test_rules(self):
        r = self.result
        self.assertEqual(rules_hit(r), {"R01", "R11", "R12"})
        self.assertEqual(sum(f.rule_id == "R01" for f in r.findings), 4)
        self.assertEqual(sum(f.rule_id == "R12" for f in r.findings), 3)
        self.assertEqual(r.score, 72)
        self.assertTrue(r.passed)


class TestBadSample(unittest.TestCase):
    def test_all_problem_rules_fire(self):
        r = audit_model(parse_file(SAMPLES / "bad_part.inf"), default_config())
        self.assertEqual(rules_hit(r), {"R01", "R02", "R03", "R04", "R05", "R06", "R07", "R09",
                                        "R10", "R12", "R13", "R14", "R15"})
        self.assertFalse(r.passed)
        m = r.model
        self.assertEqual(m.feature(7).type_header, "CUT: Extrude")
        self.assertTrue(m.feature(7).suppressed)
        self.assertEqual(m.feature(8).status_flags, ["FAILED"])
        self.assertEqual(m.feature(8).category, "SWEEP")

    def test_disable_rule(self):
        cfg = default_config()
        cfg["rules"] = {"R06": {"enabled": False}}
        r = audit_model(parse_file(SAMPLES / "bad_part.inf"), cfg)
        self.assertEqual(r.rule_status["R06"], "OFF")


class TestFolderAndReport(unittest.TestCase):
    def test_scan_versions_prt_and_export(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            shutil.copy(SAMPLES / "sample_part.inf.1", d / "sample_part.inf.1")
            shutil.copy(SAMPLES / "sample_part.inf.1", d / "sample_part.inf.3")
            (d / "sample_part.prt.2").write_bytes(b"\x00\x01junk")           # shadowed by .inf
            (d / "widget.prt.4").write_bytes(b"\x00\x00\x9fEXTRUDE_3\x00SWEEP_1\x00(mmKs)\x00")
            (d / "notes.txt").write_text("ignore me")
            files = find_creo_files(d)
            self.assertEqual(sorted(p.name for p in files), ["sample_part.inf.3", "widget.prt.4"])

            results = audit_files(files, default_config())
            prt = next(r for r in results if r.model.source_kind == "prt")
            self.assertEqual({f.name for f in prt.model.features}, {"EXTRUDE_3", "SWEEP_1"})
            self.assertEqual(prt.rule_status["R03"], "N/A")
            self.assertEqual(rules_hit(prt), {"R01", "R06"})

            out = export_report(results, d / "report.xlsx", default_config(), str(d))
            from openpyxl import load_workbook
            wb = load_workbook(out)
            self.assertEqual(wb.sheetnames, ["Summary", "Findings", "Rule Matrix", "Features", "Rules"])
            self.assertGreater(wb["Findings"].max_row, 5)


if __name__ == "__main__":
    unittest.main()
