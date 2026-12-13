import os
import shutil
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from creo_auditor.config import default_config  # noqa: E402
from creo_auditor.creo_batch import CreoBatchConverter, find_creo, parse_trail_log  # noqa: E402
from creo_auditor.parser import parse_file  # noqa: E402
from creo_auditor.report import export_report, source_label  # noqa: E402
from creo_auditor.rules import audit_model  # noqa: E402
from creo_auditor.scanner import audit_files, collect_targets, find_creo_files  # noqa: E402

SAMPLES = ROOT / "tests" / "samples"


def no_sweep_config():
    """Defaults without SWEEP, so the samples' sweep counts as an unlearned feature."""
    cfg = default_config()
    cfg["learned_features"].remove("SWEEP")
    return cfg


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
        self.assertEqual(r.score, 91)               # each broken rule counts once
        self.assertTrue(r.passed)


class TestBadSample(unittest.TestCase):
    def test_all_problem_rules_fire(self):
        r = audit_model(parse_file(SAMPLES / "bad_part.inf"), no_sweep_config())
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

            results = audit_files(files, no_sweep_config())
            prt = next(r for r in results if r.model.source_kind == "prt")
            self.assertEqual({f.name for f in prt.model.features}, {"EXTRUDE_3", "SWEEP_1"})
            self.assertEqual(prt.rule_status["R03"], "N/A")
            self.assertEqual(rules_hit(prt), {"R01", "R06"})

            out = export_report(results, d / "report.xlsx", default_config(), str(d))
            from openpyxl import load_workbook
            wb = load_workbook(out)
            self.assertEqual(wb.sheetnames, ["סיכום", "איך לתקן", "Summary", "Findings", "Rule Matrix", "Features", "Rules"])
            self.assertGreater(wb["Findings"].max_row, 5)


class TestRealWorldFormats(unittest.TestCase):
    """formats_part.inf.2 reproduces layouts seen in real Creo 12 model-info output."""

    @classmethod
    def setUpClass(cls):
        cls.m = parse_file(SAMPLES / "formats_part.inf.2")
        cfg = default_config()
        cfg["learned_features"].remove("BLEND")
        cls.r = audit_model(cls.m, cfg)

    def f(self, n):
        return self.m.feature(n)

    def test_model_header(self):
        self.assertEqual(self.m.model_name, "FORMATS_PART")      # "GENERIC PART ..." header
        self.assertEqual(self.m.model_type, "PART")
        self.assertEqual(self.m.units_system, "IPS")              # '(Pro/E Default)' units text
        self.assertEqual(self.m.relations, ["length = 5 * body_dia"])
        self.assertEqual(len(self.m.features), 12)

    def test_headers_and_categories(self):
        expect = {1: ("PROTRUSION", "REVOLVE"), 2: ("OTHER", "ROUND"), 3: ("OTHER", "CHAMFER"),
                  4: ("OTHER", "HOLE"), 5: ("OTHER", "HOLE"), 6: ("OTHER", "PATTERN"),
                  7: ("OTHER", "CROSS SECTION"), 8: ("OTHER", "GROUP"), 9: ("PROTRUSION", "BLEND"),
                  10: ("OTHER", "MIRROR"), 11: ("OTHER", "ROUND"), 12: ("PROTRUSION", "EXTRUDE")}
        for n, (kind, cat) in expect.items():
            self.assertEqual((self.f(n).kind, self.f(n).category), (kind, cat), f"feature {n}")

    def test_wrapped_children_and_status_lines(self):
        self.assertEqual(self.f(1).children, list(range(2, 13)))
        self.assertEqual(self.f(4).type_header, "Mirrored HOLE")    # not "BACKED UP REFERENCES..."
        self.assertTrue(self.f(4).mirrored)
        self.assertEqual(self.f(4).status_flags, [])

    def test_dimensions(self):
        self.assertEqual([d.symbol for d in self.f(1).dimensions], ["body_dia", "length"])
        self.assertEqual(self.f(3).dimensions[0].displayed, ".1470 X 45 Deg")
        self.assertEqual(len(self.f(6).dimensions), 0)              # pattern dims kept apart
        self.assertEqual(len(self.f(6).pattern_dimensions), 7)
        self.assertEqual([e.info for e in self.f(3).elements], ["45 x d                                             Defined",
                                                                 "Undefined"])

    def test_relations_are_isolated(self):
        f = self.f(11)
        self.assertEqual(len(f.relations), 3)
        self.assertIsNone(f.name)                    # "/* NAME = ..." inside relations ignored
        self.assertFalse(f.suppressed)               # "SUPPRESSED" inside relations ignored
        self.assertEqual(f.status_flags, [])
        self.assertEqual([d.symbol for d in f.dimensions], ["d40"])

    def test_rules_on_real_formats(self):
        hits = {}
        for fd in self.r.findings:
            hits.setdefault(fd.rule_id, set()).add(fd.feature_no)
        self.assertEqual(hits["R03"], {5})            # blind custom hole; tapped hole's thread depth ignored
        self.assertEqual(hits["R06"], {9})            # Blend not learned; cross section / group ignored
        self.assertEqual(hits["R01"], {2, 3, 4, 11})  # unnamed round/chamfer/hole; not pattern/xsec
        self.assertNotIn("R05", hits)                 # 7 pattern dims do not count
        self.assertNotIn("R04", hits)
        self.assertNotIn("R13", hits)


class TestMatchingAndSingleFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _touch(self, name, data=b"\x00binary", age=0):
        p = self.d / name
        if isinstance(data, Path):
            shutil.copy(data, p)
        else:
            p.write_bytes(data)
        if age:
            t = time.time() - age
            os.utime(p, (t, t))
        return p

    def test_inf_matches_prt_with_different_version_and_case(self):
        self._touch("ben_hw06_ex2.inf.1", SAMPLES / "sample_part.inf.1")
        self._touch("BEN_HW06_EX2.prt.3", b"\x00\x01", age=100)
        self._touch("ben_hw06_ex2.prt.2", b"\x00\x01", age=200)
        files = find_creo_files(self.d)
        self.assertEqual([p.name for p in files], ["ben_hw06_ex2.inf.1"])

    def test_newer_prt_wins_only_when_creo_can_convert(self):
        self._touch("part_a.inf.1", SAMPLES / "sample_part.inf.1", age=500)
        self._touch("part_a.prt.2")
        self.assertEqual([p.name for p in find_creo_files(self.d)], ["part_a.inf.1"])
        self.assertEqual([p.name for p in find_creo_files(self.d, prt_convertible=True)], ["part_a.prt.2"])

    def test_single_file_target(self):
        p = self._touch("only_this.prt.4")
        self._touch("other.prt.1")
        self.assertEqual(collect_targets(p), [p])
        self.assertEqual(collect_targets(self._touch("notes.txt", b"x")), [])

    def test_single_prt_uses_sibling_inf_without_creo(self):
        prt = self._touch("ben_hw06_ex2.prt.3", age=100)
        self._touch("ben_hw06_ex2.inf.1", SAMPLES / "sample_part.inf.1")
        [r] = audit_files(collect_targets(prt), default_config(), creo=None)
        self.assertEqual(source_label(r.model), "PRT (sibling .inf)")
        self.assertEqual(len(r.model.features), 8)
        self.assertEqual(r.rule_status["R03"], "PASS")          # full audit, not N/A
        self.assertIn("ben_hw06_ex2.inf.1", r.model.parse_warnings[0])


class TestModelKinds(unittest.TestCase):
    def test_skeleton_header_and_limited_result(self):
        text = (SAMPLES / "sample_part.inf.1").read_text(encoding="utf-8-sig")
        text = text.replace("PART SAMPLE_PART", "SKELETON MODEL  ASY_SKEL", 1)
        from creo_auditor.parser import parse_inf_text
        m = parse_inf_text(text, Path("asy_skel.inf.1"))
        self.assertEqual((m.model_type, m.model_name), ("SKELETON", "ASY_SKEL"))
        self.assertEqual(len(m.features), 8)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.prt.1"
            p.write_bytes(b"\x00binary EXTRUDE_1 \x00")
            [r] = audit_files([p], default_config(), creo=None)
            self.assertEqual(r.result, "LIMITED")       # never counted as PASS


class TestCreoTrailLog(unittest.TestCase):
    LOG = textwrap.dedent("""\
        ~ Activate `file_open` `Ph_list.Filelist` 1 `good_one.prt`
        ! 9-Dec-26 02:30:07  Start C:\\Temp\\s1\\good_one.prt.1
        !%CI02:30:08 Information written to file good_one.inf.1.
        ~ Activate `file_open` `Ph_list.Filelist` 1 `broken.prt`
        ! 9-Dec-26 02:30:08  Start C:\\Temp\\s1\\broken.prt.1
        !%CI02:30:08 Information written to file good_one.inf.2.
        ~ Activate `file_open` `Ph_list.Filelist` 1 `missing.prt`
        !%CI02:30:08 Information written to file good_one.inf.3.
        ~ Activate `file_open` `Ph_list.Filelist` 1 `generic_x.prt`
        ! 9-Dec-26 02:30:09  Start C:\\Temp\\s1\\generic_x.prt.1
        !%CP02:30:09 Choose 'Generic' to retrieve GENERIC_X.PRT or specify its instance.
        !%CI02:30:09 Information written to file generic_x.inf.1.
        """)

    def test_stale_writes_are_never_credited_to_other_parts(self):
        written, attempted = parse_trail_log(self.LOG)
        self.assertEqual(written, {"good_one": "good_one.inf.1", "generic_x": "generic_x.inf.1"})
        self.assertEqual(attempted, ["good_one", "broken", "missing", "generic_x"])

    def test_stale_temp_folders_are_purged(self):
        old = Path(tempfile.mkdtemp(prefix="CreoAuditor_"))
        new = Path(tempfile.mkdtemp(prefix="CreoAuditor_"))
        (old / "trail.txt.1").write_text("x")
        t = time.time() - 7200
        os.utime(old, (t, t))
        try:
            CreoBatchConverter.purge_stale()
            self.assertFalse(old.exists())
            self.assertTrue(new.exists())                 # a folder another run may be using now
        finally:
            shutil.rmtree(old, ignore_errors=True)
            shutil.rmtree(new, ignore_errors=True)

    def test_aliases_are_creo_safe_and_unique(self):
        items = CreoBatchConverter._assign_aliases(
            [Path("a/Part_1.prt.2"), Path("b/part_1.prt.1"), Path("c/חלק.prt.1"), Path("d/x" * 20 + ".prt")])
        aliases = [a for a, _ in items]
        self.assertEqual(aliases[0], "part_1")
        self.assertEqual(len(set(aliases)), 4)
        for a in aliases:
            self.assertRegex(a, r"^[a-z0-9_\-]{1,31}$")


@unittest.skipUnless(os.environ.get("CREO_AUDITOR_TEST_PRT_DIR"), "set CREO_AUDITOR_TEST_PRT_DIR to run with real Creo")
class TestRealCreoConversion(unittest.TestCase):
    def test_convert_real_parts(self):
        creo = find_creo()
        self.assertIsNotNone(creo, "Creo not installed")
        prts = sorted(Path(os.environ["CREO_AUDITOR_TEST_PRT_DIR"]).glob("*.prt*"))[:5]
        results = audit_files(prts, default_config(), creo=creo)
        for r in results:
            self.assertTrue(r.model.converted_by_creo, r.model.parse_warnings)
            self.assertEqual(r.rule_status["R03"] in ("PASS", "FAIL"), True)


if __name__ == "__main__":
    unittest.main()
