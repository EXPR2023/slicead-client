import re
import time
from datetime import date, datetime, timedelta
from typing import Any

from slicead.domain.models import (
    AnkiCardDraft,
    AnkiCardPlanResult,
    ExamAnalysisResult,
    ExamChapterPlan,
    ExamDifficultyProfile,
    ExamProfile,
    LearningPathDay,
    LearningPathPlan,
    LearningPathTask,
    MistakeRecord,
    PracticeEvaluation,
    PracticeGradeResult,
    PracticeItem,
    PracticePlanResult,
    PracticeSession,
    QuestionTypeSpec,
    WorkbookQuestionIndex,
)


class ExamModePlanner:
    """Deterministic MVP planner; an LLM-backed planner can replace this later."""

    def analyze_exam_materials(
        self,
        profile: ExamProfile,
        book_toc: list[dict],
        book_excerpt: str,
    ) -> ExamAnalysisResult:
        toc_rows = self._normalize_toc(book_toc)
        warnings: list[str] = []
        if not toc_rows:
            warnings.append("No table of contents was detected; a manual chapter needs confirmation.")
            toc_rows = [{"title": "全书", "page": 1, "level": 1}]

        question_types = self._infer_question_types(
            " ".join([
                profile.exam_summary,
                profile.syllabus_text,
                profile.score_distribution_text,
                profile.question_type_text,
                profile.past_paper_text,
                book_excerpt,
            ])
        )
        if not question_types:
            question_types = [QuestionTypeSpec(type="short_answer", label="简答题", score_percent=100.0, grading_mode="llm_rubric", objective=False)]
            warnings.append("No explicit question type was detected; short-answer practice is used as default.")

        chapter_plans: list[ExamChapterPlan] = []
        units = self._build_exam_units(toc_rows)
        weight_sequence = self._parse_weight_sequence(
            " ".join([
                profile.exam_summary,
                profile.syllabus_text,
                profile.score_distribution_text,
                profile.past_paper_text,
                book_excerpt,
            ]),
            len(units),
        )
        signal_weights: list[float] = []
        titles_text = " ".join([
            profile.syllabus_text,
            profile.score_distribution_text,
            profile.question_type_text,
            profile.past_paper_text,
            book_excerpt,
        ]).lower()
        for index, unit in enumerate(units):
            unit_titles = [
                str(node.get("title", "") or "").strip()
                for node in list(unit.get("nodes", []) or [])
                if str(node.get("title", "") or "").strip()
            ]
            title = self._exam_unit_title(unit_titles, index=index)
            page_start = self._coerce_optional_int(unit.get("page_start"))
            page_end = self._coerce_optional_int(unit.get("page_end"))
            source_toc_nodes = self._toc_nodes_for_plan(unit.get("nodes", []))
            syllabus_refs = self._extract_refs_for_unit(
                unit_titles,
                " ".join([profile.exam_summary, profile.syllabus_text, profile.score_distribution_text, profile.question_type_text]),
                source_type="syllabus",
            )
            past_paper_refs = self._extract_refs_for_unit(
                unit_titles,
                profile.past_paper_text,
                source_type="past_paper",
            )
            textbook_refs = self._extract_refs_for_unit(
                unit_titles,
                book_excerpt,
                source_type="textbook",
                default_page=page_start,
            )
            explicit_weight = weight_sequence[index] if index < len(weight_sequence) else None
            signal = self._exam_unit_signal(unit_titles, syllabus_refs, past_paper_refs, textbook_refs, titles_text)
            signal_weights.append(float(explicit_weight if explicit_weight is not None else signal))
            confidence = self._chapter_plan_confidence(
                syllabus_refs=syllabus_refs,
                past_paper_refs=past_paper_refs,
                textbook_refs=textbook_refs,
                explicit_weight=explicit_weight is not None,
                has_toc=bool(source_toc_nodes),
            )
            planning_mode = "llm_rag" if (syllabus_refs or past_paper_refs or textbook_refs) else "rule_fallback"
            low_confidence_reason = ""
            if confidence < 0.6 or planning_mode == "rule_fallback":
                low_confidence_reason = "未在考纲、真题或正文摘录中找到该单元的明确证据，暂按目录/页码兜底。"
            evidence = self._merge_plan_evidence(source_toc_nodes, syllabus_refs, past_paper_refs, textbook_refs)
            chapter_plans.append(
                ExamChapterPlan(
                    chapter_id=f"chapter_{index + 1:03d}",
                    exam_id=profile.exam_id,
                    book_id=profile.main_book_id,
                    title=title,
                    page_start=page_start,
                    page_end=page_end,
                    weight_percent=float(explicit_weight or 0.0),
                    question_types=[item.type for item in question_types],
                    confidence=confidence,
                    evidence=evidence,
                    source_toc_nodes=source_toc_nodes,
                    syllabus_refs=syllabus_refs,
                    past_paper_refs=past_paper_refs,
                    textbook_refs=textbook_refs,
                    planning_mode=planning_mode,
                    low_confidence_reason=low_confidence_reason,
                    user_confirmed=False,
                )
            )
        if not weight_sequence:
            self._assign_signal_weights(chapter_plans, signal_weights)
        self._normalize_weights(chapter_plans)
        confidence = min(0.82, max(0.35, sum(plan.confidence for plan in chapter_plans) / max(1, len(chapter_plans))))
        low_confidence_count = sum(1 for plan in chapter_plans if str(getattr(plan, "low_confidence_reason", "") or "").strip())
        if low_confidence_count:
            warnings.append(f"{low_confidence_count} 个考试章节缺少明确考纲/真题/正文证据，已按目录和页码兜底。")
        if not book_excerpt.strip():
            warnings.append("No readable book excerpt was available during analysis.")
        return ExamAnalysisResult(
            summary=f"Generated {len(chapter_plans)} exam review units for {profile.name or 'exam profile'}.",
            chapter_plans=chapter_plans,
            question_types=question_types,
            warnings=warnings,
            required_user_confirmation=True,
            confidence=confidence,
        )

    def plan_practice_items(
        self,
        profile: ExamProfile,
        chapter_plan: ExamChapterPlan,
        workbook_context: str | None,
        target_question_count: int,
        difficulty_profile: ExamDifficultyProfile | None = None,
    ) -> PracticePlanResult:
        count = self._resolve_question_count(target_question_count, chapter_plan, difficulty_profile, default=5)
        source_text = str(workbook_context or "").strip()
        source_mode = "workbook" if source_text else "generated"
        fragments = self._split_fragments(source_text) if source_text else []
        items: list[PracticeItem] = []
        ordered_types = self._ordered_question_types(chapter_plan, difficulty_profile)
        for index in range(count):
            fragment = fragments[index % len(fragments)] if fragments else chapter_plan.title
            qtype = ordered_types[index % len(ordered_types)] if ordered_types else (chapter_plan.question_types[0] if chapter_plan.question_types else "short_answer")
            question = fragment if fragment.endswith(("?", "？")) else f"请解释：{fragment}"
            reference = fragment
            rubric = self._build_rubric(reference, objective=qtype in {"choice", "judgement", "blank"})
            items.append(
                PracticeItem(
                    question_type=qtype,
                    question_text=question,
                    reference_answer=reference,
                    rubric=rubric,
                    source_book_id=profile.main_book_id,
                    source_page=chapter_plan.page_start,
                    source_excerpt=fragment,
                    score_total=sum(float(point.get("score", 0.0) or 0.0) for point in rubric) or 1.0,
                )
            )
        return PracticePlanResult(
            source_mode=source_mode,
            items=items,
            navigation_target={
                "book_id": profile.main_book_id,
                "page": chapter_plan.page_start,
                "excerpt": items[0].source_excerpt if items else "",
            },
            warnings=[] if source_text else ["No workbook context was available; generated questions from chapter metadata."],
        )

    def index_workbook_questions(
        self,
        profile: ExamProfile,
        chapter_plan: ExamChapterPlan,
        workbook_book_id: str,
        page_texts: list[dict[str, Any]],
    ) -> list[WorkbookQuestionIndex]:
        questions: list[WorkbookQuestionIndex] = []
        seen: set[str] = set()
        for page_row in list(page_texts or []):
            page = self._coerce_optional_int(page_row.get("page")) or chapter_plan.page_start
            text = str(page_row.get("text", "") or "")
            for fragment in self._split_question_fragments(text):
                question_text, reference = self._extract_reference_answer(fragment)
                question_type, objective = self._infer_single_question_type(question_text)
                clean_question = question_text.strip()
                if len(clean_question) < 4:
                    continue
                dedupe = re.sub(r"\s+", "", clean_question.lower())[:160]
                if dedupe in seen:
                    continue
                seen.add(dedupe)
                rubric = self._build_rubric(reference, objective=objective)
                confidence = self._workbook_question_confidence(
                    clean_question,
                    reference,
                    fragment,
                    objective=objective,
                )
                locator_text = self._source_locator_text(clean_question, fragment)
                locator_confidence = 0.86 if locator_text and locator_text in fragment else 0.52
                questions.append(
                    WorkbookQuestionIndex(
                        profile_id=profile.profile_id,
                        exam_id=profile.exam_id,
                        chapter_id=chapter_plan.chapter_id,
                        main_book_id=profile.main_book_id,
                        workbook_book_id=str(workbook_book_id or "").strip(),
                        question_type=question_type,
                        objective=objective,
                        question_text=clean_question,
                        reference_answer=reference,
                        rubric=rubric,
                        source_page=page,
                        source_excerpt=fragment.strip(),
                        locator_text=locator_text,
                        locator_confidence=locator_confidence,
                        confidence=confidence,
                        requires_confirmation=confidence < 0.6,
                        status="active",
                        created_at=time.time(),
                        updated_at=time.time(),
                    )
                )
        return questions

    def plan_practice_items_from_workbook_index(
        self,
        profile: ExamProfile,
        chapter_plan: ExamChapterPlan,
        questions: list[WorkbookQuestionIndex],
        target_question_count: int,
        difficulty_profile: ExamDifficultyProfile | None = None,
    ) -> PracticePlanResult:
        count = self._resolve_question_count(target_question_count, chapter_plan, difficulty_profile, default=5)
        usable = [item for item in list(questions or []) if str(getattr(item, "status", "") or "active") == "active"]
        if not usable:
            return PracticePlanResult(source_mode="generated", items=[], warnings=["No indexed workbook questions were available."])
        preferred_types = self._ordered_question_types(chapter_plan, difficulty_profile)
        if preferred_types:
            preferred = [item for item in usable if item.question_type in preferred_types]
            other = [item for item in usable if item.question_type not in preferred_types]
            usable = preferred + other
        selected = usable[:count]
        items: list[PracticeItem] = []
        for question in selected:
            rubric = list(getattr(question, "rubric", []) or [])
            if not rubric:
                rubric = self._build_rubric(question.reference_answer or question.source_excerpt, objective=bool(question.objective))
            score_total = sum(float(point.get("score", 0.0) or 0.0) for point in rubric if isinstance(point, dict))
            if score_total <= 0:
                score_total = 1.0
            items.append(
                PracticeItem(
                    question_type=question.question_type,
                    question_text=question.question_text,
                    reference_answer=question.reference_answer or question.source_excerpt,
                    rubric=rubric,
                    source_book_id=question.workbook_book_id,
                    source_page=question.source_page,
                    source_excerpt=question.locator_text or question.source_excerpt,
                    score_total=score_total,
                )
            )
        return PracticePlanResult(
            source_mode="workbook",
            items=items,
            navigation_target={
                "book_id": selected[0].workbook_book_id if selected else "",
                "page": selected[0].source_page if selected else None,
                "excerpt": (selected[0].locator_text or selected[0].source_excerpt) if selected else "",
            },
            warnings=[],
        )

    def grade_answer(self, item: PracticeItem, user_answer: str) -> PracticeGradeResult:
        answer = str(user_answer or "").strip()
        reference = str(item.reference_answer or item.source_excerpt or "").strip()
        score_total = float(item.score_total or 1.0)
        if not answer:
            return PracticeGradeResult(
                score_obtained=0.0,
                score_total=score_total,
                missing_points=[reference] if reference else [],
                feedback="No answer was submitted.",
                should_mark_mistake=True,
                error_reason="blank answer",
            )
        if item.question_type in {"choice", "judgement", "blank"} and reference:
            answer_norm = self._normalize_objective_answer(answer)
            ref_norm = self._normalize_objective_answer(reference)
            exact = answer_norm and (answer_norm == ref_norm or answer_norm in ref_norm.split("|"))
            score = score_total if exact else 0.0
            return PracticeGradeResult(
                score_obtained=score,
                score_total=score_total,
                covered_points=[answer] if exact else [],
                missing_points=[] if exact else [reference],
                feedback="Answer accepted." if exact else "Answer does not match the reference answer.",
                should_mark_mistake=not exact,
                error_reason="" if exact else f"expected {reference}",
            )
        rubric_points = self._rubric_points(item, reference)
        if rubric_points:
            total = sum(score for _point, score in rubric_points) or score_total
            covered: list[str] = []
            missing: list[str] = []
            score = 0.0
            for point, point_score in rubric_points:
                if self._answer_covers_point(answer, point):
                    covered.append(point)
                    score += point_score
                else:
                    missing.append(point)
            score = round(min(total, score), 2)
            should_mark = score < total * 0.6
            feedback_parts = [f"得分 {score:g}/{total:g}。"]
            if covered:
                feedback_parts.append("命中评分点：" + "；".join(covered[:4]))
            if missing:
                feedback_parts.append("缺失评分点：" + "；".join(missing[:4]))
            return PracticeGradeResult(
                score_obtained=score,
                score_total=total,
                covered_points=covered,
                missing_points=missing,
                feedback=" ".join(feedback_parts),
                should_mark_mistake=should_mark,
                error_reason="；".join(missing[:4]) if should_mark else "",
            )
        answer_terms = self._terms(answer)
        reference_terms = self._terms(reference)
        if not reference_terms:
            ratio = 1.0 if answer else 0.0
        else:
            ratio = len(answer_terms & reference_terms) / max(1, len(reference_terms))
        score = round(score_total * min(1.0, ratio), 2)
        should_mark = score < score_total * 0.6
        missing = sorted(reference_terms - answer_terms)[:6]
        covered = sorted(answer_terms & reference_terms)[:6]
        return PracticeGradeResult(
            score_obtained=score,
            score_total=score_total,
            covered_points=covered,
            missing_points=missing,
            feedback="Answer accepted." if not should_mark else "Answer is incomplete; review the missing points.",
            should_mark_mistake=should_mark,
            error_reason=", ".join(missing) if missing else ("low score" if should_mark else ""),
        )

    def summarize_session(self, session: PracticeSession, items: list[PracticeItem]) -> PracticeEvaluation:
        graded = [item for item in list(items or []) if item.score_obtained is not None]
        total = sum(float(item.score_total or 0.0) for item in graded)
        obtained = sum(float(item.score_obtained or 0.0) for item in graded)
        score_rate = obtained / total if total > 0 else 0.0
        status = "strong" if score_rate >= 0.85 else "normal" if score_rate >= 0.6 else "weak"
        ended_at = float(session.ended_at or time.time())
        started_at = float(session.started_at or ended_at)
        return PracticeEvaluation(
            session_id=session.session_id,
            chapter_id=session.chapter_id,
            score_rate=round(score_rate, 4),
            accuracy_rate=round(score_rate, 4),
            time_seconds=max(0, int(ended_at - started_at)),
            strengths=["stable recall"] if score_rate >= 0.6 else [],
            weaknesses=["needs review"] if score_rate < 0.6 else [],
            mastery_delta=round((score_rate - 0.5) * 0.25, 4),
            suggested_mastery_status=status,
            next_action="Review mistakes." if score_rate < 0.85 else "Proceed to the next chapter.",
            created_at=time.time(),
        )

    def plan_anki_cards(
        self,
        profile: ExamProfile,
        chapter_plan: ExamChapterPlan,
        chapter_context: str,
        *,
        card_count: int,
        card_types: list[str],
        mistakes: list[MistakeRecord] | None = None,
        difficulty_profile: ExamDifficultyProfile | None = None,
    ) -> AnkiCardPlanResult:
        count = self._resolve_question_count(card_count, chapter_plan, difficulty_profile, default=20, upper=100)
        clean_card_types = [str(item).strip().lower() for item in list(card_types or []) if str(item).strip()]
        if not clean_card_types:
            clean_card_types = ["basic"]
        fragments = self._split_fragments(chapter_context)
        for mistake in list(mistakes or []):
            if mistake.question_text:
                fragments.append(str(mistake.question_text))
        if not fragments:
            fragments = [chapter_plan.title or profile.name or "核心知识点"]
        deck_name = f"Slicead::{profile.name or '应试模式'}::{chapter_plan.title or chapter_plan.chapter_id}"
        cards: list[AnkiCardDraft] = []
        difficulty = self._chapter_difficulty(chapter_plan, difficulty_profile)
        for index in range(count):
            fragment = fragments[index % len(fragments)].strip()
            card_type = clean_card_types[index % len(clean_card_types)]
            if card_type == "cloze":
                front = self._make_cloze(fragment)
                back = fragment
            else:
                front = f"{chapter_plan.title}：{fragment[:80]}"
                back = fragment
                card_type = "basic"
            cards.append(
                AnkiCardDraft(
                    exam_id=profile.exam_id,
                    chapter_id=chapter_plan.chapter_id,
                    card_type=card_type,
                    front=front,
                    back=back,
                    tags=["slicead", profile.exam_id, chapter_plan.chapter_id, card_type],
                    deck_name=deck_name,
                    source_book_id=profile.main_book_id,
                    source_page=chapter_plan.page_start,
                    source_excerpt=fragment,
                    difficulty=difficulty,
                    user_confirmed=False,
                )
            )
        return AnkiCardPlanResult(
            deck_name=deck_name,
            cards=cards,
            generation_basis=["chapter_context", "mistakes" if mistakes else "chapter_plan"],
            warnings=[] if chapter_context.strip() else ["No chapter text was available; cards were generated from chapter metadata."],
            confidence=0.72 if chapter_context.strip() else 0.45,
        )

    def analyze_exam_difficulty(
        self,
        profile: ExamProfile,
        chapter_plans: list[ExamChapterPlan],
    ) -> ExamDifficultyProfile:
        text = " ".join([
            profile.exam_summary,
            profile.syllabus_text,
            profile.score_distribution_text,
            profile.question_type_text,
            profile.past_paper_text,
        ]).strip()
        now = time.time()
        if not text:
            return ExamDifficultyProfile(
                profile_id=profile.profile_id,
                exam_id=profile.exam_id,
                overall_difficulty="normal",
                confidence=0.25,
                source_summary="No exam sample was provided; using conservative defaults.",
                question_type_distribution={"short_answer": 100.0},
                chapter_frequency={plan.chapter_id: round(float(plan.weight_percent or 0.0), 2) for plan in chapter_plans},
                chapter_difficulty={plan.chapter_id: "normal" for plan in chapter_plans},
                strategy_notes=["缺少真题样本，默认按章节权重安排练习。"],
                recommended_question_count={plan.chapter_id: 5 for plan in chapter_plans},
                created_at=now,
                updated_at=now,
            )

        question_types = self._infer_question_types(text)
        if not question_types:
            question_types = [QuestionTypeSpec(type="short_answer", label="简答题", score_percent=100.0, grading_mode="llm_rubric", objective=False)]
        distribution = {item.type: round(float(item.score_percent or 0.0), 2) for item in question_types}
        if not distribution or sum(distribution.values()) <= 0:
            share = round(100.0 / max(1, len(question_types)), 2)
            distribution = {item.type: share for item in question_types}

        lower = text.lower()
        difficulty_score = 0
        hard_markers = ["综合", "论述", "分析", "证明", "计算", "推导", "案例", "开放", "难", "高阶", "essay", "case", "analysis"]
        easy_markers = ["判断", "选择", "填空", "基础", "识记", "概念", "简单", "choice", "blank", "basic"]
        for marker in hard_markers:
            difficulty_score += lower.count(marker.lower())
        for marker in easy_markers:
            difficulty_score -= max(0, lower.count(marker.lower()) // 2)
        if any(item in distribution for item in {"essay", "calculation"}) and distribution.get("choice", 0.0) < 50:
            difficulty_score += 2
        overall = "hard" if difficulty_score >= 3 else "easy" if difficulty_score <= -2 else "normal"

        chapter_frequency: dict[str, float] = {}
        chapter_difficulty: dict[str, str] = {}
        recommended_count: dict[str, int] = {}
        total_hits = 0
        for plan in list(chapter_plans or []):
            title = str(plan.title or "").strip()
            hit = 0
            if title:
                hit += text.count(title)
                for term in self._terms(title):
                    hit += text.lower().count(term.lower())
            total_hits += hit
            base_weight = float(plan.weight_percent or 0.0)
            chapter_frequency[plan.chapter_id] = max(0.0, float(hit) if hit > 0 else base_weight)
            local_score = difficulty_score + hit
            if any(marker in text for marker in ["综合", "论述", "计算", "案例"]) and hit > 0:
                local_score += 1
            chapter_difficulty[plan.chapter_id] = "hard" if local_score >= 4 else "easy" if local_score <= -2 else overall
        total = sum(chapter_frequency.values())
        if total <= 0 and chapter_plans:
            share = round(100.0 / len(chapter_plans), 2)
            chapter_frequency = {plan.chapter_id: share for plan in chapter_plans}
            total = sum(chapter_frequency.values())
        if total > 0:
            chapter_frequency = {key: round(value * 100.0 / total, 2) for key, value in chapter_frequency.items()}

        for plan in list(chapter_plans or []):
            freq = float(chapter_frequency.get(plan.chapter_id, 0.0) or 0.0)
            diff = chapter_difficulty.get(plan.chapter_id, overall)
            base = 4 + int(round(freq / 20.0))
            if diff == "hard":
                base += 2
            elif diff == "easy":
                base = max(3, base - 1)
            recommended_count[plan.chapter_id] = max(3, min(12, base))

        common_points = self._extract_common_points(text)
        strategy = [
            f"整体难度：{overall}",
            "优先练习章节频率高且掌握度低的章节。",
            "客观题可用习题分册或 Anki 快速巩固，主观题保留评分点和错因。",
        ]
        if overall == "hard":
            strategy.append("真题显示综合/主观要求较高，建议增加每轮题量并优先练习解释、计算或论述题。")
        elif overall == "easy":
            strategy.append("真题偏基础识记，建议用高频短题和 Anki 维持熟练度。")

        has_past_material = bool(profile.past_paper_text.strip() or list(getattr(profile, "past_paper_book_ids", []) or []))
        confidence = 0.72 if has_past_material else 0.55
        if total_hits > 0:
            confidence = min(0.88, confidence + 0.1)
        return ExamDifficultyProfile(
            profile_id=profile.profile_id,
            exam_id=profile.exam_id,
            overall_difficulty=overall,
            confidence=confidence,
            source_summary=f"Parsed {len(text)} characters of exam information; detected {len(distribution)} question type(s).",
            question_type_distribution=distribution,
            chapter_frequency=chapter_frequency,
            chapter_difficulty=chapter_difficulty,
            common_points=common_points,
            weak_points=common_points[:5],
            strategy_notes=strategy,
            recommended_question_count=recommended_count,
            created_at=now,
            updated_at=now,
        )

    def plan_learning_path(
        self,
        profile: ExamProfile,
        chapter_plans: list[ExamChapterPlan],
        mastery_records: list[Any],
        mistakes: list[MistakeRecord],
        practice_sessions: list[PracticeSession],
        difficulty_profile: ExamDifficultyProfile | None = None,
        *,
        horizon_days: int = 14,
        daily_task_limit: int = 3,
        has_workbook: bool = False,
        has_anki: bool = False,
    ) -> LearningPathPlan:
        now = time.time()
        today = datetime.fromtimestamp(now).date()
        exam_day = self._parse_exam_date(profile, today)
        days_until = (exam_day - today).days if exam_day else None
        horizon = max(1, min(int(horizon_days or 14), 60))
        if days_until is not None and days_until >= 0:
            horizon = max(1, min(horizon, days_until + 1))
        limit = max(1, min(int(daily_task_limit or 3), 5))

        warnings: list[str] = []
        if not chapter_plans:
            warnings.append("没有章节计划，暂时无法生成长期学习路径。")
        if exam_day is None:
            warnings.append("未识别考试日期，计划按 14 天滚动窗口生成。")
        elif days_until is not None and days_until < 0:
            warnings.append("识别到的考试日期已过去，请更新考试档案中的考试日期。")
        if difficulty_profile is None:
            warnings.append("缺少真题难度画像，章节优先级主要依据章节权重、掌握度和错题。")

        mastery_by_chapter = {str(getattr(item, "chapter_id", "") or ""): item for item in list(mastery_records or [])}
        active_mistakes = [
            item for item in list(mistakes or [])
            if str(getattr(item, "status", "") or "") not in {"resolved", "ignored"}
        ]
        mistake_count: dict[str, int] = {}
        for mistake in active_mistakes:
            mistake_count[mistake.chapter_id] = mistake_count.get(mistake.chapter_id, 0) + 1
        latest_session: dict[str, PracticeSession] = {}
        for session in sorted(list(practice_sessions or []), key=lambda item: float(getattr(item, "ended_at", None) or getattr(item, "started_at", 0.0) or 0.0), reverse=True):
            latest_session.setdefault(session.chapter_id, session)

        difficulty_frequency = dict(getattr(difficulty_profile, "chapter_frequency", {}) or {}) if difficulty_profile else {}
        chapter_difficulty = dict(getattr(difficulty_profile, "chapter_difficulty", {}) or {}) if difficulty_profile else {}
        ranked: list[tuple[float, ExamChapterPlan, str]] = []
        for plan in list(chapter_plans or []):
            record = mastery_by_chapter.get(plan.chapter_id)
            score = float(getattr(record, "score", 0.0) or 0.0) if record else 0.0
            confidence = float(getattr(record, "confidence", 0.0) or 0.0) if record else 0.0
            mistakes_for_chapter = int(mistake_count.get(plan.chapter_id, 0) or 0)
            session = latest_session.get(plan.chapter_id)
            last_ts = float(getattr(session, "ended_at", None) or getattr(session, "started_at", 0.0) or 0.0) if session else 0.0
            stale_days = int(max(0.0, (now - last_ts) / 86400.0)) if last_ts > 0 else 999
            weight = max(0.0, float(getattr(plan, "weight_percent", 0.0) or 0.0))
            frequency = max(0.0, float(difficulty_frequency.get(plan.chapter_id, weight) or 0.0))
            priority = (
                weight * 0.35
                + frequency * 0.35
                + (1.0 - max(0.0, min(score, 1.0))) * 45.0
                + max(0.0, 0.6 - confidence) * 12.0
                + mistakes_for_chapter * 10.0
                + (10.0 if last_ts <= 0 else min(8.0, stale_days / 2.0))
            )
            if chapter_difficulty.get(plan.chapter_id) == "hard":
                priority += 6.0
            reason_parts = [
                f"权重 {weight:.1f}%",
                f"掌握度 {score * 100:.0f}%",
            ]
            if frequency:
                reason_parts.append(f"真题频率 {frequency:.1f}%")
            if mistakes_for_chapter:
                reason_parts.append(f"未解决错题 {mistakes_for_chapter} 道")
            if last_ts <= 0:
                reason_parts.append("尚未练习")
            elif stale_days >= 7:
                reason_parts.append(f"{stale_days} 天未复习")
            ranked.append((round(priority, 2), plan, "；".join(reason_parts)))
        ranked.sort(key=lambda item: item[0], reverse=True)

        days: list[LearningPathDay] = []
        scheduled_counts: dict[str, int] = {}
        for day_index in range(horizon):
            current_day = today + timedelta(days=day_index)
            remaining = days_until - day_index if days_until is not None else None
            phase = self._learning_phase(remaining, day_index, horizon)
            focus = self._learning_phase_focus(phase)
            pool = sorted(
                ranked,
                key=lambda item: item[0] - scheduled_counts.get(item[1].chapter_id, 0) * 9.0,
                reverse=True,
            )
            tasks: list[LearningPathTask] = []
            for priority, plan, reason in pool[:limit]:
                scheduled_counts[plan.chapter_id] = scheduled_counts.get(plan.chapter_id, 0) + 1
                task_type = self._learning_task_type(
                    phase,
                    mistake_count.get(plan.chapter_id, 0),
                    mastery_by_chapter.get(plan.chapter_id),
                )
                question_types = self._learning_question_types(plan, difficulty_profile, task_type)
                source_mode = self._learning_source_mode(
                    task_type,
                    question_types,
                    has_workbook=has_workbook,
                    has_anki=has_anki,
                )
                source_detail = self._learning_source_detail(source_mode, task_type)
                count = self._resolve_question_count(0, plan, difficulty_profile, default=5)
                if task_type == "mistake_review":
                    count = max(3, min(8, count))
                elif phase == "final_review":
                    count = max(3, min(6, count))
                elif phase == "sprint":
                    count = max(5, min(12, count + 2))
                tasks.append(
                    LearningPathTask(
                        profile_id=profile.profile_id,
                        exam_id=profile.exam_id,
                        chapter_id=plan.chapter_id,
                        day_index=day_index,
                        scheduled_date=current_day.isoformat(),
                        phase=phase,
                        task_type=task_type,
                        priority=round(priority, 2),
                        target_question_count=count,
                        source_mode=source_mode,
                        question_types=question_types,
                        source_detail=source_detail,
                        reason=f"{focus}；{reason}；推荐题型 {self._format_question_type_list(question_types)}；{source_detail}",
                        created_at=now,
                        updated_at=now,
                    )
                )
            days.append(
                LearningPathDay(
                    date=current_day.isoformat(),
                    day_index=day_index,
                    phase=phase,
                    focus=focus,
                    tasks=tasks,
                    summary=f"{focus}：安排 {len(tasks)} 个章节任务。",
                )
            )

        stage_goals = [
            "基础过一遍：补齐未练章节，建立最低掌握度。",
            "错题回炉：优先处理 open/reviewing 错题，并复练低分章节。",
            "真题冲刺：按真题频率和章节权重提高题量。",
            "考前速记：减少新题，集中回忆高频点、错题和 Anki 卡。",
        ]
        summary = (
            f"已生成 {len(days)} 天学习路径。"
            + (f"距离考试 {days_until} 天。" if days_until is not None else "未设置明确考试日期。")
        )
        return LearningPathPlan(
            exam_id=profile.exam_id,
            profile_id=profile.profile_id,
            generated_at=now,
            exam_date=exam_day.isoformat() if exam_day else "",
            days_until_exam=days_until,
            horizon_days=horizon,
            stage_goals=stage_goals,
            days=days,
            summary=summary,
            warnings=warnings,
        )

    def _build_exam_units(self, toc_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rows = [dict(row) for row in list(toc_rows or []) if isinstance(row, dict)]
        if not rows:
            return [{"nodes": [{"title": "全书", "page": 1, "level": 1}], "page_start": 1, "page_end": None}]
        min_level = min(self._coerce_optional_int(row.get("level")) or 1 for row in rows)
        top_indices = [
            index for index, row in enumerate(rows)
            if (self._coerce_optional_int(row.get("level")) or 1) == min_level
        ]
        if not top_indices:
            top_indices = [0]
        units: list[dict[str, Any]] = []
        for ordinal, start_index in enumerate(top_indices):
            next_index = top_indices[ordinal + 1] if ordinal + 1 < len(top_indices) else len(rows)
            nodes = rows[start_index:next_index] or [rows[start_index]]
            next_page = rows[next_index].get("page") if next_index < len(rows) else None
            page_start = self._coerce_optional_int(nodes[0].get("page")) or 1
            page_end = self._coerce_optional_int(next_page)
            if page_end is not None:
                page_end = max(page_start, page_end - 1)
            units.append({"nodes": nodes, "page_start": page_start, "page_end": page_end})
        return units

    def _exam_unit_title(self, unit_titles: list[str], *, index: int) -> str:
        primary = str(unit_titles[0] if unit_titles else f"章节 {index + 1}").strip()
        clean_primary = primary or f"章节 {index + 1}"
        if clean_primary.startswith(("考试单元", "复习单元")):
            return clean_primary
        topic = self._topic_label(clean_primary)
        if topic and topic != clean_primary:
            return f"{clean_primary}：{topic}"
        return clean_primary

    def _topic_label(self, title: str) -> str:
        clean = re.sub(r"\s+", " ", str(title or "")).strip()
        clean = re.sub(r"^(第[一二三四五六七八九十百\d]+[章节编篇部]\s*)", "", clean).strip(" ：:-")
        return clean

    def _toc_nodes_for_plan(self, nodes: Any) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for node in list(nodes or []):
            if not isinstance(node, dict):
                continue
            title = str(node.get("title", "") or "").strip()
            if not title:
                continue
            result.append(
                {
                    "title": title,
                    "page": self._coerce_optional_int(node.get("page")),
                    "level": self._coerce_optional_int(node.get("level")) or 1,
                }
            )
        return result[:24]

    def _extract_refs_for_unit(
        self,
        unit_titles: list[str],
        source_text: str,
        *,
        source_type: str,
        default_page: int | None = None,
        max_refs: int = 3,
    ) -> list[dict[str, Any]]:
        text = str(source_text or "").strip()
        if not text:
            return []
        terms = self._unit_match_terms(unit_titles)
        if not terms:
            return []
        refs: list[dict[str, Any]] = []
        for fragment in self._evidence_fragments(text):
            normalized = self._compact_text(fragment).lower()
            if not normalized:
                continue
            matched = [term for term in terms if term and term.lower() in normalized]
            if not matched:
                continue
            ref: dict[str, Any] = {
                "source_type": source_type,
                "text": fragment[:280],
                "matched_terms": matched[:4],
            }
            if default_page is not None:
                ref["page"] = default_page
            refs.append(ref)
            if len(refs) >= max(1, int(max_refs or 3)):
                break
        return refs

    def _evidence_fragments(self, text: str) -> list[str]:
        clean = re.sub(r"[ \t]+", " ", str(text or "").replace("\r", "\n")).strip()
        if not clean:
            return []
        fragments = [
            item.strip()
            for item in re.split(r"[\n。！？!?；;]+", clean)
            if item.strip()
        ]
        if fragments:
            return fragments[:120]
        return [clean[:280]]

    def _unit_match_terms(self, unit_titles: list[str]) -> list[str]:
        terms: list[str] = []
        for title in list(unit_titles or []):
            clean = self._compact_text(title)
            if clean and clean not in terms:
                terms.append(clean)
            chapter_match = re.search(r"第[一二三四五六七八九十百\d]+[章节编篇部]", str(title or ""))
            if chapter_match:
                chapter = self._compact_text(chapter_match.group(0))
                if chapter and chapter not in terms:
                    terms.append(chapter)
            topic = self._compact_text(self._topic_label(title))
            if len(topic) >= 2 and topic not in terms:
                terms.append(topic)
        return terms[:12]

    def _compact_text(self, text: str) -> str:
        return re.sub(r"\s+", "", str(text or "")).strip()

    def _parse_weight_sequence(self, text: str, expected_count: int) -> list[float | None]:
        if expected_count <= 0:
            return []
        clean = str(text or "")
        matches = re.findall(r"(?<!\d)(\d{1,3}(?:\.\d+)?(?:\s*/\s*\d{1,3}(?:\.\d+)?)+)(?!\d)", clean)
        for match in matches:
            values: list[float] = []
            for part in re.split(r"\s*/\s*", match):
                try:
                    values.append(float(part))
                except Exception:
                    values = []
                    break
            if len(values) == expected_count and sum(values) > 0:
                total = sum(values)
                return [round(value * 100.0 / total, 2) for value in values]
        percent_values = [float(item) for item in re.findall(r"(?<!\d)(\d{1,3}(?:\.\d+)?)\s*%", clean)]
        if len(percent_values) == expected_count and sum(percent_values) > 0:
            total = sum(percent_values)
            return [round(value * 100.0 / total, 2) for value in percent_values]
        return []

    def _exam_unit_signal(
        self,
        unit_titles: list[str],
        syllabus_refs: list[dict[str, Any]],
        past_paper_refs: list[dict[str, Any]],
        textbook_refs: list[dict[str, Any]],
        titles_text: str,
    ) -> float:
        signal = 1.0
        signal += len(syllabus_refs) * 2.0
        signal += len(past_paper_refs) * 2.4
        signal += len(textbook_refs) * 1.2
        terms = self._unit_match_terms(unit_titles)
        for term in terms[:4]:
            if term and term.lower() in str(titles_text or ""):
                signal += 0.5
        return max(0.1, signal)

    def _chapter_plan_confidence(
        self,
        *,
        syllabus_refs: list[dict[str, Any]],
        past_paper_refs: list[dict[str, Any]],
        textbook_refs: list[dict[str, Any]],
        explicit_weight: bool,
        has_toc: bool,
    ) -> float:
        score = 0.32
        if has_toc:
            score += 0.12
        if syllabus_refs:
            score += 0.18
        if past_paper_refs:
            score += 0.18
        if textbook_refs:
            score += 0.12
        if explicit_weight:
            score += 0.08
        return round(max(0.2, min(0.92, score)), 2)

    def _merge_plan_evidence(
        self,
        source_toc_nodes: list[dict[str, Any]],
        syllabus_refs: list[dict[str, Any]],
        past_paper_refs: list[dict[str, Any]],
        textbook_refs: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        evidence: list[dict[str, Any]] = []
        for node in source_toc_nodes[:3]:
            evidence.append(
                {
                    "source_type": "toc",
                    "text": str(node.get("title", "") or ""),
                    "page": node.get("page"),
                    "level": node.get("level"),
                }
            )
        evidence.extend(dict(item) for item in syllabus_refs[:3])
        evidence.extend(dict(item) for item in past_paper_refs[:3])
        evidence.extend(dict(item) for item in textbook_refs[:3])
        return evidence

    def _assign_signal_weights(self, plans: list[ExamChapterPlan], signals: list[float]) -> None:
        if not plans:
            return
        clean_signals = [max(0.1, float(value or 0.1)) for value in signals[:len(plans)]]
        if len(clean_signals) < len(plans):
            clean_signals.extend([1.0] * (len(plans) - len(clean_signals)))
        total = sum(clean_signals)
        if total <= 0:
            share = round(100.0 / len(plans), 2)
            for plan in plans:
                plan.weight_percent = share
            return
        for plan, signal in zip(plans, clean_signals):
            plan.weight_percent = round(signal * 100.0 / total, 2)

    def _normalize_toc(self, rows: list[Any]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for index, row in enumerate(list(rows or [])):
            if isinstance(row, dict):
                title = str(row.get("title", row.get("name", "")) or "").strip()
                page = self._coerce_optional_int(row.get("page", row.get("page_start")))
                level = self._coerce_optional_int(row.get("level")) or 1
            elif isinstance(row, (list, tuple)) and len(row) >= 3:
                level = self._coerce_optional_int(row[0]) or 1
                title = str(row[1] or "").strip()
                page = self._coerce_optional_int(row[2])
            else:
                continue
            if not title:
                title = f"章节 {index + 1}"
            result.append({"title": title, "page": page or 1, "level": level})
        return result

    def _infer_question_types(self, text: str) -> list[QuestionTypeSpec]:
        clean = str(text or "")
        mapping = [
            ("blank", "填空题", "填空", True),
            ("choice", "选择题", "选择", True),
            ("judgement", "判断题", "判断", True),
            ("calculation", "计算题", "计算", False),
            ("short_answer", "简答题", "简答", False),
            ("essay", "论述题", "论述", False),
        ]
        result: list[QuestionTypeSpec] = []
        for item_type, label, marker, objective in mapping:
            if marker in clean or item_type in clean.lower():
                result.append(QuestionTypeSpec(type=item_type, label=label, score_percent=0.0, grading_mode="exact" if objective else "llm_rubric", objective=objective))
        if result:
            share = round(100.0 / len(result), 2)
            for item in result:
                item.score_percent = share
        return result

    def _normalize_weights(self, plans: list[ExamChapterPlan]) -> None:
        if not plans:
            return
        total = sum(float(plan.weight_percent or 0.0) for plan in plans)
        if total <= 0:
            share = round(100.0 / len(plans), 2)
            for plan in plans:
                plan.weight_percent = share
            total = sum(plan.weight_percent for plan in plans)
        diff = round(100.0 - total, 2)
        plans[-1].weight_percent = round(float(plans[-1].weight_percent or 0.0) + diff, 2)

    def _split_fragments(self, text: str) -> list[str]:
        clean = re.sub(r"\s+", " ", str(text or "")).strip()
        if not clean:
            return []
        parts = re.split(r"(?<=[。！？?!；;])\s*", clean)
        result = [part.strip() for part in parts if len(part.strip()) >= 4]
        if result:
            return result[:100]
        return [clean[:160]]

    def _split_question_fragments(self, text: str) -> list[str]:
        clean = str(text or "").replace("\r", "\n")
        clean = re.sub(r"[ \t]+", " ", clean)
        marker_pattern = re.compile(r"(?=(?:^|\n|\s)(?:\d{1,3}[\.．、)]|[（(]?\d{1,3}[）)]|[一二三四五六七八九十]+[、.．])\s*)")
        starts = [match.start() for match in marker_pattern.finditer(clean)]
        fragments: list[str] = []
        if starts:
            starts.append(len(clean))
            for index in range(len(starts) - 1):
                fragment = clean[starts[index]:starts[index + 1]].strip()
                if len(fragment) >= 4:
                    fragments.append(fragment)
        if not fragments:
            pieces = re.split(r"(?<=[。！？?!])\s*", re.sub(r"\s+", " ", clean).strip())
            fragments = [piece.strip() for piece in pieces if len(piece.strip()) >= 6 and self._looks_like_question(piece)]
        if not fragments and clean.strip():
            fragments = [part.strip() for part in self._split_fragments(clean) if self._looks_like_question(part)]
        return fragments[:200]

    def _source_locator_text(self, question_text: str, fragment: str) -> str:
        clean_question = re.sub(r"\s+", " ", str(question_text or "")).strip()
        if clean_question:
            return clean_question[:160]
        clean_fragment = re.sub(r"\s+", " ", str(fragment or "")).strip()
        return clean_fragment[:160]

    def _workbook_question_confidence(
        self,
        question_text: str,
        reference_answer: str,
        fragment: str,
        *,
        objective: bool,
    ) -> float:
        score = 0.42
        if self._looks_like_question(question_text):
            score += 0.18
        if str(reference_answer or "").strip():
            score += 0.18
        else:
            score -= 0.22
        if objective:
            score += 0.08
        if str(question_text or "").strip() and str(question_text or "").strip() in str(fragment or ""):
            score += 0.08
        return round(max(0.0, min(0.94, score)), 2)

    def _build_rubric(self, reference_answer: str, *, objective: bool = False) -> list[dict[str, Any]]:
        reference = re.sub(r"\s+", " ", str(reference_answer or "")).strip()
        if objective:
            return [{"point": reference or "客观题答案", "score": 1.0}]
        if not reference:
            return [{"point": "待人工确认参考答案", "score": 1.0}]
        parts = [
            part.strip(" ：:;；,.，。")
            for part in re.split(r"[；;。]\s*|(?:\s*[、,，]\s*)", reference)
            if len(part.strip(" ：:;；,.，。")) >= 2
        ]
        if not parts:
            parts = [reference]
        parts = parts[:6]
        score = round(1.0 / max(1, len(parts)), 4)
        rubric = [{"point": part, "score": score} for part in parts]
        if rubric:
            diff = round(1.0 - sum(float(item["score"]) for item in rubric), 4)
            rubric[-1]["score"] = round(float(rubric[-1]["score"]) + diff, 4)
        return rubric

    def _rubric_points(self, item: PracticeItem, reference_answer: str) -> list[tuple[str, float]]:
        raw_rubric = list(getattr(item, "rubric", []) or [])
        points: list[tuple[str, float]] = []
        for row in raw_rubric:
            if not isinstance(row, dict):
                continue
            point = str(row.get("point", "") or "").strip()
            if not point or point in {"参考答案要点", "客观题答案", "待人工确认参考答案"}:
                continue
            try:
                score = float(row.get("score", 0.0) or 0.0)
            except Exception:
                score = 0.0
            points.append((point, score if score > 0 else 1.0))
        if points:
            return points
        return [
            (str(row.get("point", "") or "").strip(), float(row.get("score", 0.0) or 0.0) or 1.0)
            for row in self._build_rubric(reference_answer, objective=False)
            if str(row.get("point", "") or "").strip() not in {"待人工确认参考答案"}
        ]

    def _answer_covers_point(self, answer: str, point: str) -> bool:
        answer_compact = re.sub(r"\s+", "", str(answer or "").lower())
        point_compact = re.sub(r"\s+", "", str(point or "").lower())
        if not answer_compact or not point_compact:
            return False
        if point_compact in answer_compact:
            return True
        if len(answer_compact) >= 4 and answer_compact in point_compact:
            return True
        answer_terms = self._semantic_terms(answer_compact)
        point_terms = self._semantic_terms(point_compact)
        if not point_terms:
            return False
        return len(answer_terms & point_terms) / max(1, len(point_terms)) >= 0.5

    def _looks_like_question(self, text: str) -> bool:
        clean = str(text or "")
        return bool(
            "？" in clean
            or "?" in clean
            or "选择" in clean
            or "判断" in clean
            or "填空" in clean
            or "简述" in clean
            or "论述" in clean
            or "计算" in clean
            or re.search(r"\b[A-D][\.．、]\s*\S+", clean)
            or re.search(r"_{2,}|（\s*）|\(\s*\)", clean)
        )

    def _extract_reference_answer(self, fragment: str) -> tuple[str, str]:
        clean = re.sub(r"\s+", " ", str(fragment or "")).strip()
        patterns = [
            r"(?:答案|参考答案|正确答案|答)[:：]\s*([^。；;\n]+)",
            r"(?:Ans|Answer)[:：]\s*([^。；;\n]+)",
        ]
        reference = ""
        for pattern in patterns:
            match = re.search(pattern, clean, re.IGNORECASE)
            if match:
                reference = match.group(1).strip()
                clean = clean[:match.start()].strip()
                break
        return clean, reference

    def _infer_single_question_type(self, text: str) -> tuple[str, bool]:
        clean = str(text or "")
        lower = clean.lower()
        if "选择" in clean or re.search(r"\b[A-D][\.．、]\s*\S+", clean):
            return "choice", True
        if "判断" in clean or "对错" in clean or "正误" in clean:
            return "judgement", True
        if "填空" in clean or re.search(r"_{2,}|（\s*）|\(\s*\)", clean):
            return "blank", True
        if "计算" in clean or "求" in clean:
            return "calculation", False
        if "论述" in clean or "分析" in clean:
            return "essay", False
        if "简述" in clean or "说明" in clean or "解释" in clean or "why" in lower or "how" in lower:
            return "short_answer", False
        return "short_answer", False

    def _normalize_objective_answer(self, text: str) -> str:
        clean = str(text or "").strip().upper()
        clean = re.sub(r"^(答案|参考答案|正确答案|答)[:：]\s*", "", clean)
        choices = re.findall(r"\b[A-D]\b", clean)
        if choices:
            return "|".join(choices)
        if clean in {"对", "正确", "TRUE", "T", "YES", "Y"}:
            return "TRUE"
        if clean in {"错", "错误", "FALSE", "F", "NO", "N"}:
            return "FALSE"
        return re.sub(r"\s+", "", clean)

    def _ordered_question_types(
        self,
        chapter_plan: ExamChapterPlan,
        difficulty_profile: ExamDifficultyProfile | None = None,
    ) -> list[str]:
        base = [str(item or "").strip() for item in list(chapter_plan.question_types or []) if str(item or "").strip()]
        distribution = dict(getattr(difficulty_profile, "question_type_distribution", {}) or {}) if difficulty_profile else {}
        ordered = [key for key, _value in sorted(distribution.items(), key=lambda item: float(item[1] or 0.0), reverse=True) if str(key).strip()]
        result: list[str] = []
        for item in [*ordered, *base, "short_answer"]:
            clean = str(item or "").strip()
            if clean and clean not in result:
                result.append(clean)
        return result

    def _chapter_difficulty(
        self,
        chapter_plan: ExamChapterPlan,
        difficulty_profile: ExamDifficultyProfile | None = None,
    ) -> str:
        if difficulty_profile is None:
            return "normal"
        chapter_map = dict(getattr(difficulty_profile, "chapter_difficulty", {}) or {})
        clean = str(chapter_map.get(chapter_plan.chapter_id, "") or getattr(difficulty_profile, "overall_difficulty", "normal") or "normal").strip()
        return clean if clean in {"easy", "normal", "hard"} else "normal"

    def _resolve_question_count(
        self,
        requested: int,
        chapter_plan: ExamChapterPlan,
        difficulty_profile: ExamDifficultyProfile | None,
        *,
        default: int,
        upper: int = 30,
    ) -> int:
        try:
            value = int(requested or 0)
        except Exception:
            value = 0
        if value > 0:
            return max(1, min(value, int(upper or 30)))
        recommended = {}
        if difficulty_profile is not None:
            recommended = dict(getattr(difficulty_profile, "recommended_question_count", {}) or {})
        try:
            value = int(recommended.get(chapter_plan.chapter_id, default) or default)
        except Exception:
            value = int(default or 5)
        return max(1, min(value, int(upper or 30)))

    def _extract_common_points(self, text: str) -> list[str]:
        clean = str(text or "")
        candidates = re.findall(r"[\u4e00-\u9fff]{2,12}|[a-zA-Z][a-zA-Z0-9_\-]{2,}", clean)
        stop = {"答案", "选择", "判断", "填空", "简答", "论述", "计算", "下列", "正确", "错误", "说明", "解释", "分析"}
        counts: dict[str, int] = {}
        for item in candidates:
            word = item.strip()
            if len(word) < 2 or word in stop:
                continue
            counts[word] = counts.get(word, 0) + 1
        ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return [word for word, count in ordered[:12] if count >= 1]

    def _parse_exam_date(self, profile: ExamProfile, today: date) -> date | None:
        text = " ".join([
            str(getattr(profile, "exam_summary", "") or ""),
            str(getattr(profile, "syllabus_text", "") or ""),
            str(getattr(profile, "score_distribution_text", "") or ""),
            str(getattr(profile, "past_paper_text", "") or ""),
            str(getattr(profile, "notes", "") or ""),
        ])
        for pattern in [
            r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?",
            r"考试日期[:：\s]*(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})",
        ]:
            match = re.search(pattern, text)
            if not match:
                continue
            try:
                return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            except Exception:
                pass
        match = re.search(r"(?<!\d)(\d{1,2})月(\d{1,2})日", text)
        if match:
            try:
                candidate = date(today.year, int(match.group(1)), int(match.group(2)))
                if candidate < today:
                    candidate = date(today.year + 1, candidate.month, candidate.day)
                return candidate
            except Exception:
                pass
        return None

    def _learning_phase(self, remaining_days: int | None, day_index: int, horizon_days: int) -> str:
        if remaining_days is not None:
            if remaining_days <= 2:
                return "final_review"
            if remaining_days <= 7:
                return "sprint"
            if remaining_days <= 21:
                return "mistake_recycle"
            return "foundation"
        ratio = day_index / max(1, horizon_days)
        if ratio >= 0.82:
            return "final_review"
        if ratio >= 0.62:
            return "sprint"
        if ratio >= 0.38:
            return "mistake_recycle"
        return "foundation"

    def _learning_phase_focus(self, phase: str) -> str:
        return {
            "foundation": "基础过一遍",
            "mistake_recycle": "错题回炉",
            "sprint": "真题冲刺",
            "final_review": "考前速记",
        }.get(str(phase or ""), "滚动复习")

    def _learning_task_type(self, phase: str, mistake_count: int, mastery_record: Any) -> str:
        score = float(getattr(mastery_record, "score", 0.0) or 0.0) if mastery_record is not None else 0.0
        practice_count = int(getattr(mastery_record, "practice_count", 0) or 0) if mastery_record is not None else 0
        if int(mistake_count or 0) > 0 and phase in {"mistake_recycle", "sprint", "final_review"}:
            return "mistake_review"
        if phase == "final_review":
            return "anki_review"
        if phase == "sprint":
            return "past_paper"
        if practice_count <= 0 or score < 0.45:
            return "foundation"
        return "chapter_practice"

    def _learning_question_types(
        self,
        plan: ExamChapterPlan,
        difficulty_profile: ExamDifficultyProfile | None,
        task_type: str,
    ) -> list[str]:
        ordered = self._ordered_question_types(plan, difficulty_profile)
        if task_type == "anki_review":
            objective = [item for item in ordered if item in {"choice", "judgement", "blank"}]
            return (objective or ["blank"])[:3]
        if task_type in {"past_paper", "mistake_review"}:
            subjective = [item for item in ordered if item not in {"choice", "judgement", "blank"}]
            return (subjective + ordered)[:3] or ["short_answer"]
        return ordered[:3] or ["short_answer"]

    def _learning_source_mode(
        self,
        task_type: str,
        question_types: list[str],
        *,
        has_workbook: bool,
        has_anki: bool,
    ) -> str:
        if task_type == "anki_review" and has_anki:
            return "anki_export"
        has_subjective = any(item not in {"choice", "judgement", "blank"} for item in list(question_types or []))
        if has_workbook and (has_subjective or task_type in {"chapter_practice", "mistake_review", "past_paper"}):
            return "workbook"
        return "generated"

    def _learning_source_detail(self, source_mode: str, task_type: str) -> str:
        if source_mode == "anki_export":
            return "使用已导出的 Anki 题卡做考前速记。"
        if source_mode == "workbook":
            return "优先使用已绑定习题分册的真实题源。"
        if task_type == "mistake_review":
            return "根据错题本和章节内容生成回炉题。"
        if task_type == "past_paper":
            return "根据真题信息和章节权重生成冲刺题。"
        return "根据主教材、考纲和掌握度生成练习题。"

    def _format_question_type_list(self, question_types: list[str]) -> str:
        labels = {
            "choice": "选择",
            "judgement": "判断",
            "blank": "填空",
            "calculation": "计算",
            "short_answer": "简答",
            "essay": "论述",
        }
        items = [labels.get(str(item or ""), str(item or "")) for item in list(question_types or []) if str(item or "").strip()]
        return "、".join(items) if items else "综合题"

    def _terms(self, text: str) -> set[str]:
        clean = str(text or "").lower()
        terms = set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]{2,}", clean))
        if not terms and clean.strip():
            terms = {clean.strip()}
        return terms

    def _semantic_terms(self, text: str) -> set[str]:
        clean = str(text or "").lower()
        terms = set(re.findall(r"[a-z0-9_]+", clean))
        for segment in re.findall(r"[\u4e00-\u9fff]{2,}", clean):
            terms.add(segment)
            if len(segment) >= 4:
                terms.update(segment[index:index + 2] for index in range(len(segment) - 1))
        if not terms and clean.strip():
            terms = {clean.strip()}
        return terms

    def _make_cloze(self, text: str) -> str:
        clean = str(text or "").strip()
        terms = sorted(self._terms(clean), key=len, reverse=True)
        if not terms:
            return f"{{{{c1::{clean}}}}}"
        target = terms[0]
        return clean.replace(target, f"{{{{c1::{target}}}}}", 1)

    def _coerce_optional_int(self, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        try:
            result = int(value)
        except Exception:
            return None
        return result if result > 0 else None
