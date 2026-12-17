"""Unit tests for Wave 3 Dual-Target Visual Blocks v1 engines, contract, and Quiz wiring."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from rag.eval.quiz_eval_harness import run_offline_eval
from rag.generation.tasks.quiz.checks import find_external_reference_issues
from rag.generation.tasks.quiz.tables import valid_blocks
from rag.visual import (
    CHEM_DICTIONARY,
    build_chem_structure_block,
    build_function_plot_block,
    build_variation_table_block,
    chem_facts,
    describe_chem_facts,
    normalize_formula,
    public_visual_block,
    validate_visual_block,
    verify_math_visual_claim,
)


@pytest.mark.unit
def test_visual_contract_byte_parity_between_rag_and_learning():
    root = Path(__file__).resolve().parents[3]
    rag_contract = root / "rag" / "visual" / "contract.py"
    learning_contract = root / "learning" / "app" / "modules" / "exam_export" / "visual_contract.py"
    assert learning_contract.exists(), "missing Learning mirror visual_contract.py"
    assert hashlib.sha256(rag_contract.read_bytes()).hexdigest() == hashlib.sha256(
        learning_contract.read_bytes()
    ).hexdigest()


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_spec",
    [
        {"function": {"class": "poly3", "expr": "__import__('os').system('id')"}},
        {"function": {"class": "poly3", "expr": "sin(x)"}},
        {"function": {"class": "poly3", "expr": "x^2 + 1"}},
        {"function": {"class": "poly4_even", "expr": "x^4 + x^3 + 1"}},
        {"function": {"class": "rat_11", "expr": "(x^2 - 1)/(x - 1)"}},
        {"function": {"class": "rat_11", "expr": "(2*x - 2)/(x - 1)"}},
        {"function": {"class": "poly3", "expr": "25*x^3 + 1"}},
        {"function": {"class": "poly3", "expr": "x^5 - x"}},
    ],
)
def test_math_engine_rejects_unsafe_or_class_mismatched_specs(bad_spec):
    with pytest.raises(ValueError):
        build_variation_table_block(bad_spec)


@pytest.mark.unit
def test_math_engine_builds_valid_variation_tables_and_pole_split_plots():
    vt3 = build_variation_table_block({"function": {"class": "poly3", "expr": "x^3 - 3*x + 2"}})
    assert [x["exact"] for x in vt3["computed"]["xs"]] == ["-inf", "-1", "1", "+inf"]
    assert vt3["computed"]["d_marks"] == ["", "0", "0", ""]
    assert vt3["computed"]["signs"] == ["+", "-", "+"]
    assert vt3["computed"]["arrows"] == ["up", "down", "up"]
    assert verify_math_visual_claim(vt3["computed"], expected_extrema_count=2)

    fp_rat11 = build_function_plot_block({"function": {"class": "rat_11", "expr": "(2*x + 1)/(x - 1)"}})
    assert any(a["type"] == "v" and a["x"] == 1.0 for a in fp_rat11["computed"]["asymptotes"])
    assert any(a["type"] == "h" and a["y"] == 2.0 for a in fp_rat11["computed"]["asymptotes"])
    # Segments MUST be split cleanly around vertical pole x = 1.0.
    for seg in fp_rat11["computed"]["segments"]:
        xs = [pt[0] for pt in seg]
        assert not (min(xs) < 1.0 < max(xs))
    assert sum(len(s) for s in fp_rat11["computed"]["segments"]) <= 400
    assert len(fp_rat11["computed"]["segments"]) <= 8
    assert "(2*x + 1)/(x - 1)" not in fp_rat11["alt"]

    vt_rat21 = build_variation_table_block({"function": {"class": "rat_21", "expr": "(x^2 + 1)/(x - 1)"}})
    assert "d" in vt_rat21["computed"]["d_marks"]
    jump_cell = vt_rat21["computed"]["ys"][vt_rat21["computed"]["d_marks"].index("d")]
    assert jump_cell["kind"] == "jump"
    assert jump_cell["left"]["v"] and jump_cell["right"]["v"]

    fp_rat21 = build_function_plot_block({"function": {"class": "rat_21", "expr": "(x^2 + 1)/(x - 1)"}})
    assert any(a["type"] == "oblique" and a["slope"] == 1.0 and a["intercept"] == 1.0 for a in fp_rat21["computed"]["asymptotes"])


@pytest.mark.unit
def test_chem_engine_curated_dict_smiles_dos_and_anti_leak_alt():
    assert len(CHEM_DICTIONARY) >= 25
    lactic = build_chem_structure_block({"dict_id": "chem:lactic_acid", "expected_formula": "C3H6O3"})
    assert lactic["computed"]["formula"] == "C3H6O3"
    assert len(lactic["computed"]["atoms"]) == 6
    assert "lactic" not in lactic["alt"].lower()

    propanal = build_chem_structure_block({"smiles": "CCC=O", "expected_formula": "C3H6O"})
    assert propanal["computed"]["formula"] == "C3H6O"
    assert len(propanal["computed"]["bonds"]) == 3

    with pytest.raises(ValueError, match="chem_formula_mismatch"):
        build_chem_structure_block({"smiles": "CCO", "expected_formula": "C3H8O"})
    with pytest.raises(ValueError, match="chem_spec_percent_ring_forbidden"):
        validate_visual_block({**lactic, "spec": {"smiles": "C%10CC%10"}})
    with pytest.raises(ValueError):
        build_chem_structure_block({"smiles": "C" * 130})


@pytest.mark.unit
def test_student_strip_and_quiz_gate_compatibility():
    fp = build_function_plot_block({"function": {"class": "poly3", "expr": "x^3 - 3*x"}})
    vt = build_variation_table_block({"function": {"class": "poly3", "expr": "x^3 - 3*x"}})
    chem = build_chem_structure_block({"dict_id": "chem:benzene"})

    assert valid_blocks([vt, fp, chem]) is True
    forgeries = {**fp, "spec_hash": "sha256:" + "0" * 64}
    assert valid_blocks([forgeries]) is False

    student_view = public_visual_block(fp, audience="student")
    assert student_view is not None
    assert "spec" not in student_view
    assert "engine" not in student_view

    sol_only = build_variation_table_block(
        {"function": {"class": "poly3", "expr": "x^3 - 3*x"}}, placement="solution"
    )
    assert public_visual_block(sol_only, audience="student") is None
    assert "spec" in (public_visual_block(sol_only, audience="teacher") or {})

    assert (
        find_external_reference_issues(
            {"type": "single_choice", "stem": "Dựa vào bảng sau, hàm số nghịch biến trên khoảng nào?", "correct_answer": "(-1; 1)", "distractors": [], "blocks": [vt]}
        )
        == []
    )
    assert (
        find_external_reference_issues(
            {"type": "single_choice", "stem": "Quan sát hình sau để xác định cực đại của hàm số.", "correct_answer": "(-1; 2)", "distractors": [], "blocks": [fp]}
        )
        == []
    )
    eval_report = run_offline_eval()
    assert eval_report["wave3_visual_gates"]["pass_rate"] == 1.0
    assert eval_report["wave3_visual_gates"]["total"] >= 10


@pytest.mark.unit
def test_wave3_audit_hardening_math_dos_unhashable_chem_rings_ions_and_lazy_sympy():
    import subprocess
    import sys

    # 1. Nested exponent CPU/RAM DoS must be blocked in AST degree tracking before SymPy expand.
    with pytest.raises(ValueError, match="math_expr_degree_exceeded"):
        build_variation_table_block({"function": {"class": "poly3", "expr": "(((x+1)^4)^4)^4"}})

    # 2. Student public_visual_block must strip chem name, formula, spec, engine & keep valid schema.
    acetic = build_chem_structure_block({"dict_id": "chem:acetic_acid"})
    assert "axetic" not in acetic["alt"].lower()
    assert acetic["computed"]["formula"] not in acetic["alt"]
    student_chem = public_visual_block(acetic, audience="student")
    assert student_chem is not None
    assert "spec" not in student_chem and "engine" not in student_chem
    assert student_chem["computed"]["name"] == ""
    assert student_chem["computed"]["formula"] == ""
    assert validate_visual_block(student_chem, require_spec=False)["kind"] == "chem_structure"

    # 3. Unhashable contract fields raise VisualContractError (ValueError), never TypeError; public drops fail-closed.
    vt = build_variation_table_block({"function": {"class": "poly3", "expr": "x^3 - 3*x"}})
    for field_patch in (
        {"kind": []},
        {"origin": {}},
        {"placement": []},
        {"computed": {**vt["computed"], "d_marks": [[]]}},
    ):
        bad_blk = {**vt, **field_patch}
        with pytest.raises(ValueError):
            validate_visual_block(bad_blk, require_spec=False)
        assert public_visual_block(bad_blk) is None

    # 4. Defense-in-depth rejects TeX ^^ hex escapes inside labels.
    bad_vt = {
        **vt,
        "computed": {
            **vt["computed"],
            "xs": [{"tex": "^^5c", "exact": "-inf"}, *vt["computed"]["xs"][1:]],
        },
    }
    with pytest.raises(ValueError, match="malformed_math_label"):
        validate_visual_block(bad_vt, require_spec=False)

    # 5. Off-dictionary chlorobenzene aromatic ring H counts & exocyclic Cl layout.
    chlorobenzene = build_chem_structure_block({"smiles": "Clc1ccccc1", "expected_formula": "C6H5Cl"})
    assert chlorobenzene["computed"]["formula"] == "C6H5Cl"
    assert len(chlorobenzene["computed"]["atoms"]) == 7
    arom_bonds = [b for b in chlorobenzene["computed"]["bonds"] if b["aromatic"]]
    assert len(arom_bonds) == 6

    # 6. Quaternary neopentane layout has zero overlapping coordinates.
    neopentane = build_chem_structure_block({"smiles": "CC(C)(C)C", "expected_formula": "C5H12"})
    assert neopentane["computed"]["formula"] == "C5H12"
    coords = [(a["x"], a["y"]) for a in neopentane["computed"]["atoms"]]
    min_dist = min(
        ((coords[i][0] - coords[j][0]) ** 2 + (coords[i][1] - coords[j][1]) ** 2) ** 0.5
        for i in range(len(coords))
        for j in range(i + 1, len(coords))
    )
    assert min_dist >= 0.85

    # 7. Valence overflow rejected, ions exact without extra H, and parenthesized formula normalization.
    with pytest.raises(ValueError, match="chem_valence_exceeded"):
        build_chem_structure_block({"smiles": "CC(C)(C)(C)C"})
    na_ion = build_chem_structure_block({"smiles": "[Na+]", "expected_formula": "Na"})
    assert na_ion["computed"]["atoms"][0]["h"] == 0
    cu_ion = build_chem_structure_block({"smiles": "[Cu+2]", "expected_formula": "Cu"})
    assert cu_ion["computed"]["atoms"][0]["h"] == 0
    nh4_ion = build_chem_structure_block({"smiles": "[NH4+]", "expected_formula": "H4N"})
    assert nh4_ion["computed"]["atoms"][0]["h"] == 4
    assert normalize_formula("Ca(OH)2") == "H2CaO2"
    assert normalize_formula("Al2(SO4)3") == "Al2O12S3"

    # 8. Pure contract callers (like quiz.tables, quiz.checks) must NOT eagerly import sympy.
    services_root = Path(__file__).resolve().parents[3]
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "import rag.visual; "
                "import rag.generation.tasks.quiz.tables; "
                "import rag.generation.tasks.quiz.checks; "
                "assert 'sympy' not in sys.modules, 'sympy imported eagerly'"
            ),
        ],
        cwd=services_root,
        check=False,
        capture_output=True,
        text=True,
    )
    assert probe.returncode == 0, probe.stderr or probe.stdout


@pytest.mark.unit
def test_chem_expanded_mode_and_facts_parity_across_dictionary():
    for dict_id, entry in CHEM_DICTIONARY.items():
        blk = build_chem_structure_block({"dict_id": dict_id, "style": "expanded"})
        comp = blk["computed"]
        assert comp["formula"] == entry["formula"]
        assert comp["style"] == "expanded"
        assert all(a["h"] == 0 for a in comp["atoms"])
        assert all(a["el"] == "H" for a in comp["atoms"][len(entry["atoms"]) :])
        coords = [(a["x"], a["y"]) for a in comp["atoms"]]
        if len(coords) >= 2:
            min_dist = min(
                ((coords[i][0] - coords[j][0]) ** 2 + (coords[i][1] - coords[j][1]) ** 2) ** 0.5
                for i in range(len(coords))
                for j in range(i + 1, len(coords))
            )
            assert min_dist >= 0.40, f"overlap in expanded {dict_id}: {min_dist}"
        facts_by_style = [
            chem_facts(build_chem_structure_block({"dict_id": dict_id, "style": st}))
            for st in ("condensed_2d", "skeletal", "expanded")
        ]
        assert facts_by_style[0] == facts_by_style[1] == facts_by_style[2]

    # Too many atoms after hydrogen expansion fails cleanly with too_many_chem_atoms.
    with pytest.raises(ValueError, match="too_many_chem_atoms"):
        build_chem_structure_block({"smiles": "C" * 14, "style": "expanded"})

    lactic_facts = chem_facts(build_chem_structure_block({"dict_id": "chem:lactic_acid", "style": "expanded"}))
    assert lactic_facts["formula"] == "C3H6O3"
    assert lactic_facts["molar_mass"] == 90.0
    assert lactic_facts["pi_bonds"] == 1
    assert lactic_facts["ring_count"] == 0
    assert lactic_facts["functional_groups"] == {"alcohol_oh": 1, "carboxyl": 1}

    methyl_formate_facts = chem_facts(build_chem_structure_block({"dict_id": "chem:methyl_formate"}))
    assert methyl_formate_facts["functional_groups"] == {"ester": 1}

    styrene_facts = chem_facts(build_chem_structure_block({"dict_id": "chem:styrene"}))
    assert styrene_facts["pi_bonds"] == 4 and styrene_facts["ring_count"] == 1
    assert styrene_facts["degree_of_unsaturation"] == 5
    assert styrene_facts["functional_groups"] == {"benzene_ring": 1, "double_cc": 1}

    chloro_facts = chem_facts(build_chem_structure_block({"smiles": "Clc1ccccc1", "style": "expanded"}))
    assert chloro_facts["formula"] == "C6H5Cl" and chloro_facts["molar_mass"] == 112.5
    assert chloro_facts["pi_bonds"] == 3 and chloro_facts["ring_count"] == 1
    assert chloro_facts["functional_groups"] == {"benzene_ring": 1}

    desc = describe_chem_facts(chloro_facts)
    assert any("112.5" in line for line in desc)
    assert any("C6H5Cl" in line for line in desc)
    assert not any("Clobenzen" in line for line in desc)
