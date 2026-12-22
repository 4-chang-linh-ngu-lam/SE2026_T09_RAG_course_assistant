"""Exam Architect: designs classification strategy & cross-topic KG bridges.

Instead of filling a flat matrix with isolated textbook templates, the Architect
assigns each slot a pedagogical role (``anchor``, ``bridge``, ``discriminator``),
pairs complementary KG concepts for higher-order items, and selects an isomorphic
real-world domain without repeating the same core insight within one exam.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from .extract_patterns import load_pattern_bank


SLOT_ROLES = ("anchor", "bridge", "discriminator")

_REAL_WORLD_DOMAINS: tuple[tuple[str, str], ...] = (
    ("physics_motion", "Chuyển động / vận tốc biến thiên / quãng đường / hãm phanh"),
    ("finance_compound", "Tài chính / lãi kép / đầu tư định kỳ / chi phí–lợi nhuận biên"),
    ("optics_radar", "Không gian Oxyz / radar quét / tia laser / trạm phát sóng"),
    ("solid_volume", "Hình khối tròn xoay / đúc vật thể / thiết diện parabol–hypebol"),
    ("medical_decay", "Y sinh / nồng độ thuốc / tăng trưởng–suy giảm hàm mũ"),
    ("ai_probability", "Camera AI / kiểm định lỗi / xác suất có điều kiện Bayes"),
    ("geometry_optimization", "Tối ưu vật liệu / cắt xẻ hình học / diện tích lớn nhất"),
    ("combinatorial_state", "Tổ hợp / trò chơi xác suất / cảm biến trên khối hình"),
)

_CROSS_TOPIC_BRIDGES: tuple[tuple[str, str, str], ...] = (
    ("Tích phân & nguyên hàm", "Tính đối xứng / chẵn–lẻ / bình phương đủ", "integral_symmetry"),
    ("Oxyz (mặt phẳng, khoảng cách)", "Triệt tiêu tham số / bất đẳng thức vector", "oxyz_cancellation"),
    ("Đạo hàm & cực trị", "Tối ưu mô hình thực tế có ràng buộc miền nguyên", "calculus_optimization"),
    ("Xác suất có điều kiện (Bayes)", "Tổ hợp đếm trực tiếp theo trường hợp", "bayes_combinatorics"),
    ("Ứng dụng tích phân diện tích", "Bất đẳng thức giá trị tuyệt đối / giao 2 đường", "area_inequality"),
    ("Hàm ẩn & đạo hàm", "Hoàn thành bình phương / đánh giá dấu tích phân", "implicit_func_square"),
)


@dataclass(frozen=True)
class ExamSlotPlan:
    slot_id: str
    section_key: str
    item_type: str  # single_choice | true_false_4 | short_answer
    role: str  # anchor | bridge | discriminator
    level: str  # biet | hieu | van_dung | van_dung_cao
    primary_topic: str
    secondary_topic: str = ""
    insight_family: str = ""
    domain_tag: str = ""
    domain_hint: str = ""
    real_world: bool = False
    answer_format: str | None = None
    pattern_id: str = ""
    core_mechanism: str = ""
    modeling_traps: tuple[str, ...] = ()
    difficulty_driver: str = ""


@dataclass(frozen=True)
class ExamPlan:
    preset_id: str
    slots: tuple[ExamSlotPlan, ...] = field(default_factory=tuple)
    seed: int = 0

    @property
    def creative_slots(self) -> list[ExamSlotPlan]:
        return [s for s in self.slots if s.role in ("bridge", "discriminator")]


def _pick_unique(rng: random.Random, pool: tuple[Any, ...], count: int) -> list[Any]:
    items = list(pool)
    rng.shuffle(items)
    if count <= len(items):
        return items[:count]
    out = list(items)
    while len(out) < count:
        out.append(rng.choice(items))
    return out


def plan_exam_architecture(
    *,
    preset_id: str = "thpt_2025_toan",
    topics: list[str] | None = None,
    seed: int = 42,
    mini_mode: bool = False,
) -> ExamPlan:
    """Build a classification-aware ``ExamPlan`` with non-repeating insights.

    When ``mini_mode=True``, emits a compact 3-item showcase plan
    (1 progressive ``true_false_4`` + 2 ``short_answer`` discriminators) for fast evaluation.
    """
    rng = random.Random(seed)
    bridges = _pick_unique(rng, _CROSS_TOPIC_BRIDGES, 8)
    domains = _pick_unique(rng, _REAL_WORLD_DOMAINS, 8)
    topic_list = [t.strip() for t in (topics or []) if t and t.strip()]

    bank = load_pattern_bank()
    tf_patterns = [p for p in bank if p.get("item_type") == "true_false_4"]
    sa_disc = [p for p in bank if p.get("item_type") == "short_answer" and p.get("role") == "discriminator"]
    sa_all = [p for p in bank if p.get("item_type") == "short_answer"]
    sa_patterns = sa_disc if len(sa_disc) >= 2 else sa_all
    rng.shuffle(tf_patterns)
    rng.shuffle(sa_patterns)

    slots: list[ExamSlotPlan] = []
    if mini_mode:
        if tf_patterns and len(sa_patterns) >= 2:
            p_tf = tf_patterns[0]
            p_sa1 = next((p for p in sa_patterns if p.get("domain_tag") != "pure_math"), sa_patterns[0])
            p_sa2 = next((p for p in sa_patterns if p is not p_sa1), sa_patterns[1])
            slots.append(
                ExamSlotPlan(
                    slot_id="MINI_P2_C1",
                    section_key="PART_2",
                    item_type="true_false_4",
                    role=str(p_tf.get("role") or "bridge"),
                    level="van_dung",
                    primary_topic=str(p_tf.get("topic_cluster") or "Toán thực tế"),
                    insight_family=str(p_tf.get("pattern_id") or ""),
                    domain_tag=str(p_tf.get("topic_cluster") or ""),
                    domain_hint="; ".join(p_tf.get("natural_domains") or []),
                    real_world=True,
                    pattern_id=str(p_tf.get("pattern_id") or ""),
                    core_mechanism=str(p_tf.get("core_mechanism") or ""),
                    modeling_traps=tuple(str(t) for t in (p_tf.get("modeling_traps") or [])),
                    difficulty_driver=str(p_tf.get("difficulty_driver") or ""),
                )
            )
            for idx, pat in enumerate((p_sa1, p_sa2), 1):
                domains_p = pat.get("natural_domains") or []
                is_pure = any("toán thuần" in d.lower() for d in domains_p)
                slots.append(
                    ExamSlotPlan(
                        slot_id=f"MINI_P3_C{idx}",
                        section_key="PART_3",
                        item_type="short_answer",
                        role="discriminator",
                        level="van_dung_cao",
                        primary_topic=str(pat.get("topic_cluster") or "Toán thực tế"),
                        insight_family=str(pat.get("pattern_id") or ""),
                        domain_tag="pure_math" if is_pure else str(pat.get("topic_cluster") or ""),
                        domain_hint="; ".join(domains_p),
                        real_world=not is_pure,
                        answer_format="thpt_4char_numeric",
                        pattern_id=str(pat.get("pattern_id") or ""),
                        core_mechanism=str(pat.get("core_mechanism") or ""),
                        modeling_traps=tuple(str(t) for t in (pat.get("modeling_traps") or [])),
                        difficulty_driver=str(pat.get("difficulty_driver") or ""),
                    )
                )
            return ExamPlan(preset_id=preset_id, slots=tuple(slots), seed=seed)

        # Fallback when pattern bank is absent
        # 1 progressive true_false_4 (a: NB, b: TH, c: VD, d: VDC)
        b0 = bridges[0]
        d0 = domains[0]
        slots.append(
            ExamSlotPlan(
                slot_id="MINI_P2_C1",
                section_key="PART_2",
                item_type="true_false_4",
                role="bridge",
                level="van_dung",
                primary_topic=topic_list[0] if topic_list else b0[0],
                secondary_topic=b0[1],
                insight_family=b0[2],
                domain_tag=d0[0],
                domain_hint=d0[1],
                real_world=True,
            )
        )
        # 2 short_answer discriminators (1 real-world modeling, 1 pure beautiful VDC)
        b1, b2 = bridges[1], bridges[2]
        d1 = domains[1]
        slots.append(
            ExamSlotPlan(
                slot_id="MINI_P3_C1",
                section_key="PART_3",
                item_type="short_answer",
                role="discriminator",
                level="van_dung_cao",
                primary_topic=b1[0],
                secondary_topic=b1[1],
                insight_family=b1[2],
                domain_tag=d1[0],
                domain_hint=d1[1],
                real_world=True,
                answer_format="thpt_4char_numeric",
            )
        )
        slots.append(
            ExamSlotPlan(
                slot_id="MINI_P3_C2",
                section_key="PART_3",
                item_type="short_answer",
                role="discriminator",
                level="van_dung_cao",
                primary_topic=b2[0],
                secondary_topic=b2[1],
                insight_family=b2[2],
                domain_tag="pure_math",
                domain_hint="Toán thuần đẹp, số gọn nhẩm tay được, có Aha! insight ngắn gọn.",
                real_world=False,
                answer_format="thpt_4char_numeric",
            )
        )
        return ExamPlan(preset_id=preset_id, slots=tuple(slots), seed=seed)

    # Full THPT 2025 Toán layout: 12 anchor/bridge MCQs + 4 tiered T/F + 6 VD/VDC short-answer
    for i in range(1, 13):
        is_vd = i >= 11
        slots.append(
            ExamSlotPlan(
                slot_id=f"P1_C{i:02d}",
                section_key="PART_1",
                item_type="single_choice",
                role="bridge" if is_vd else "anchor",
                level="van_dung" if is_vd else ("biet" if i <= 8 else "hieu"),
                primary_topic=topic_list[(i - 1) % len(topic_list)] if topic_list else "Toán THPT",
            )
        )

    for i in range(4):
        if tf_patterns:
            pat = tf_patterns[i % len(tf_patterns)]
            slots.append(
                ExamSlotPlan(
                    slot_id=f"P2_C{i + 1:02d}",
                    section_key="PART_2",
                    item_type="true_false_4",
                    role=str(pat.get("role") or "bridge"),
                    level="van_dung",
                    primary_topic=str(pat.get("topic_cluster") or "Toán thực tế"),
                    insight_family=str(pat.get("pattern_id") or ""),
                    domain_tag=str(pat.get("topic_cluster") or ""),
                    domain_hint="; ".join(pat.get("natural_domains") or []),
                    real_world=True,
                    pattern_id=str(pat.get("pattern_id") or ""),
                    core_mechanism=str(pat.get("core_mechanism") or ""),
                    modeling_traps=tuple(str(t) for t in (pat.get("modeling_traps") or [])),
                    difficulty_driver=str(pat.get("difficulty_driver") or ""),
                )
            )
            continue
        b = bridges[i % len(bridges)]
        d = domains[i % len(domains)]
        slots.append(
            ExamSlotPlan(
                slot_id=f"P2_C{i + 1:02d}",
                section_key="PART_2",
                item_type="true_false_4",
                role="bridge",
                level="van_dung",
                primary_topic=b[0],
                secondary_topic=b[1],
                insight_family=b[2],
                domain_tag=d[0],
                domain_hint=d[1],
                real_world=True,
            )
        )

    for i in range(6):
        if sa_patterns:
            pat = sa_patterns[i % len(sa_patterns)]
            domains_p = pat.get("natural_domains") or []
            is_pure = any("toán thuần" in d.lower() for d in domains_p)
            slots.append(
                ExamSlotPlan(
                    slot_id=f"P3_C{i + 1:02d}",
                    section_key="PART_3",
                    item_type="short_answer",
                    role="discriminator",
                    level="van_dung_cao",
                    primary_topic=str(pat.get("topic_cluster") or "Toán thực tế"),
                    insight_family=str(pat.get("pattern_id") or ""),
                    domain_tag="pure_math" if is_pure else str(pat.get("topic_cluster") or ""),
                    domain_hint="; ".join(domains_p),
                    real_world=not is_pure,
                    answer_format="thpt_4char_numeric",
                    pattern_id=str(pat.get("pattern_id") or ""),
                    core_mechanism=str(pat.get("core_mechanism") or ""),
                    modeling_traps=tuple(str(t) for t in (pat.get("modeling_traps") or [])),
                    difficulty_driver=str(pat.get("difficulty_driver") or ""),
                )
            )
            continue
        b = bridges[(i + 2) % len(bridges)]
        d = domains[(i + 2) % len(domains)]
        use_real_world = i < 4
        slots.append(
            ExamSlotPlan(
                slot_id=f"P3_C{i + 1:02d}",
                section_key="PART_3",
                item_type="short_answer",
                role="discriminator",
                level="van_dung_cao",
                primary_topic=b[0],
                secondary_topic=b[1],
                insight_family=b[2],
                domain_tag=d[0] if use_real_world else "pure_math",
                domain_hint=d[1] if use_real_world else "Toán thuần đẹp, số gọn nhẩm tay được.",
                real_world=use_real_world,
                answer_format="thpt_4char_numeric",
            )
        )

    return ExamPlan(preset_id=preset_id, slots=tuple(slots), seed=seed)
