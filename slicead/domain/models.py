from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional, Dict
from enum import Enum
import uuid


@dataclass
class TerminalResult:
    """工具循环 / Planner 的结构化返回值。

    与 Claude Code 的 Terminal 类型对齐。
    位于 domain 层，供 conversation、llm、agent 等模块共享使用。
    """
    reason: str = "completed"              # completed / aborted / max_rounds / max_tool_calls / max_total_ms / user_stopped / model_error / prompt_too_long
    explanation: str = ""
    followups: list[str] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    error_message: str | None = None
    tool_calls_used: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_ms: int = 0

    @property
    def ok(self) -> bool:
        return self.reason == "completed" and not self.error_message

    @property
    def as_tuple(self) -> tuple[str, list[str], list[dict[str, Any]]]:
        """向后兼容：解构为三元组。"""
        return self.explanation, self.followups, self.actions

    def __iter__(self):
        """向后兼容：支持 explanation, followups, actions = result 解构。"""
        yield self.explanation
        yield self.followups
        yield self.actions

    @classmethod
    def completed(cls, explanation: str, followups: list[str] | None = None, actions: list[dict] | None = None, **kwargs) -> TerminalResult:
        return cls(reason="completed", explanation=explanation, followups=followups or [], actions=actions or [], **kwargs)

    @classmethod
    def aborted(cls, reason: str, message: str = "", **kwargs) -> TerminalResult:
        return cls(reason=reason, explanation=message, **kwargs)

    @classmethod
    def error(cls, message: str, error_type: str = "model_error", **kwargs) -> TerminalResult:
        return cls(reason=error_type, explanation=message, error_message=message, **kwargs)


def normalize_tool_capability_mode(value: Any, default: str = "manual") -> str:
    mode = str(value or default or "manual").strip().lower()
    legacy_map = {
        "auto": "manual",
        "safe": "readonly",
        "read_only": "readonly",
        "read-only": "readonly",
    }
    mode = legacy_map.get(mode, mode)
    if mode not in {"manual", "readonly", "full"}:
        return str(default or "manual").strip().lower() if str(default or "").strip().lower() in {"manual", "readonly", "full"} else "manual"
    return mode


class SyncMergeStatus(str, Enum):
    CLEAN = "clean"
    PENDING = "pending"
    MERGED = "merged"
    CONFLICT = "conflict"

class StructureStatus(str, Enum):
    NONE = "none"
    STRUCTURED = "structured"
    TEXT_ONLY = "text_only"
    TOC_ONLY = "toc_only"
    IMAGE = "image"
    ERROR = "error"

@dataclass
class OcrSettings:
    mode: str = "cpu"  # cpu, gpu
    quality: str = "balanced"  # speed, balanced, accuracy, ultra

@dataclass
class LlmSettings:
    provider: str = "copilot"  # 主模式固定为 copilot，保留兼容字段
    model: str = "gpt-4o-mini"
    api_key: str = ""
    api_base_url: str = ""
    ollama_model: str = ""
    copilot_token: str = ""
    byok_enabled: bool = False
    byok_api_key: str = ""
    byok_base_url: str = ""
    byok_model: str = ""
    differential_enabled: bool = False
    differential_function: str = "chat_candidate"
    differential_api_key: str = ""
    differential_base_url: str = ""
    differential_model: str = ""
    differential_models: List[Dict[str, str]] = field(default_factory=list)
    history_turns: int = 8
    context_max_chars: int = 1200
    model_context_window_tokens: int = 0
    system_prompt_explain: str = ""
    user_prompt_explain: str = ""
    system_prompt_toc_image: str = ""
    user_prompt_toc_image: str = ""
    system_prompt_toc_text: str = ""
    user_prompt_toc_text: str = ""
    review_results_csv_path: str = ""
    rag_enabled: bool = False
    cross_book_rag_enabled: bool = True
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = ""
    vector_store_dir: str = ""
    embedding_top_k: int = 5
    embedding_chunk_size: int = 800
    embedding_chunk_overlap: int = 120
    tool_result_store_persist_enabled: bool = True
    tool_result_store_persist_path: str = ""
    orchestration_mode: str = "auto"  # auto, fast, deep
    planner_user_chars_threshold: int = 220
    planner_force_for_toc: bool = True
    max_local_replan_rounds: int = 2
    max_parallel_workers: int = 3
    tool_loop_continue_interval: int = 10
    tool_loop_intermediate_retry_limit: int = 2
    max_tool_loop_rounds: int = 40
    max_tool_calls_per_request: int = 120
    max_request_duration_ms: int = 120000
    tool_capability_mode: str = "manual"  # manual, readonly, full
    llm_trace_enabled: bool = True
    conversation_default_mode: str = "default"  # default, socratic, exam; review is legacy-compatible
    socratic_max_hint_rounds: int = 2
    socratic_allow_direct_explain_on_request: bool = True

@dataclass
class SyncAccountSettings:
    username: str = ""
    session_token: str = ""
    server_url: str = ""
    last_login_at: float = 0.0
    active_profile_id: str = "__guest__"
    last_profile_id: str = "__guest__"
    membership_status: str = "free"
    membership_expires_at: float = 0.0
    cloud_quota_bytes: int = 100 * 1024 * 1024

@dataclass
class StyleSettings:
    theme_preset: str = "default_dark"  # default_dark, deep_ocean, graphite, custom
    primary_color: str = "#4f86f7"      # 主色调
    secondary_color: str = "#202225"    # 副色调
    background_color: str = "#181a1d"   # 背景色
    text_color: str = "#d1d5db"         # 文本色
    settings_save_mode: str = "manual"  # manual, autosave
    application_language: str = "zh"     # zh, en
    auto_sync_enabled: bool = False      # 自动同步开关
    
    # [新增] 列表排序偏好 (默认按文件名升序)
    sort_by: str = "filename"     # filename, import_time, last_accessed, open_count, ocr_status
    sort_asc: bool = True         # True=Ascending, False=Descending
    
    # [新增] 正在阅读卡片限制数量 (实际上作为分隔位置索引，默认3表示前3个为Active)
    active_book_limit: int = 3
    
    # [新增] Dashboard 总槽位数 (默认6个，一行)
    dashboard_total_slots: int = 6
    
    # [新增] 快速访问槽位 (存储书籍路径)
    quick_access_slots: List[str] = field(default_factory=lambda: ["", "", ""]) 

    # [新增] 快捷键自定义绑定（每个动作支持多个序列）
    # 说明：这里只存“全局可配置”的部分。部分阅读手势/按键仍可能在控件内部处理。
    shortcuts: Dict[str, List[str]] = field(
        default_factory=lambda: {
            # Global (MainWindow)
            "global.open_settings": ["Ctrl+,"],
            "global.import_books": ["Ctrl+O"],
            "global.focus_search": ["Ctrl+F"],
            "global.go_bookshelf": ["Ctrl+B"],

            # BookshelfView
            "bookshelf.open_selected": ["Return", "Enter"],
            "bookshelf.delete_selected": ["Delete", "Backspace"],
            "bookshelf.refresh": ["F5"],
            "bookshelf.new_collection": ["Ctrl+Shift+N"],
            "bookshelf.rename_collection": ["F2"],

            # ViewerWindow
            "viewer.toggle_immersive": ["F"],
            "viewer.quick_switch": ["D"],
            "viewer.prev_page": ["PgUp"],
            "viewer.next_page": ["PgDn"],
            "viewer.toggle_focus_line": ["H"],
            "viewer.zoom_in": ["Ctrl++"],
            "viewer.zoom_out": ["Ctrl+-"],
            "viewer.back_to_shelf": ["Alt+Left"],
            "viewer.mark_quick_switch_anchor": ["Shift+D"],
            "viewer.toggle_sidebar": ["Tab"],
            "viewer.ai_explain": ["Ctrl+E"],
            "viewer.focus_line_hold": ["Space"],
            "viewer.focus_line_step_up": ["Shift+Space"],
            
            # 滚动控制
            "viewer.scroll_up": ["Up"],
            "viewer.scroll_down": ["Down"],
            "viewer.scroll_left": ["Left"],
            "viewer.scroll_right": ["Right"],
            
            # 可选：阅读页专用打开设置（默认留空，避免与 global.open_settings 重复）
            "viewer.open_settings": [],
        }
    )

    # [新增] 视图设置
    view_mode: str = "continuous" # 视图模式: "continuous" | "discrete"
    view_page_spacing: int = 10   # 垂直页间距
    page_number_standard: str = "physical"  # 页码标准: 固定为书籍实际页 "physical"
    
    # 离散滚动模式设置
    view_discrete_auto_flip_h: bool = True # 横向滚动边缘翻页
    view_discrete_auto_flip_v: bool = True # 竖向滚动边缘翻页
    view_discrete_page_extend: bool = False # 离散模式页底补偿下边距
    view_discrete_page_extend_px: int = 74 # 离散模式页底补偿下边距值(px)

    # 交互偏好
    hide_expand_button_in_immersive: bool = False
    immersive_auto_hide_cursor: bool = True   # 沉浸模式下自动隐藏阅读区光标
    auto_select_sentence_punct: bool = True
    allow_wheel_adjust_parameters: bool = False

    # 聚焦辅助线参数
    focus_line_k_ms: int = 320
    focus_line_cwnd_initial: float = 2.0
    focus_line_cwnd_min: float = 1.0
    focus_line_cwnd_max: float = 90.0
    focus_line_speed_boost: float = 1.6
    focus_line_shrink_ramp_ms: int = 500
    focus_line_logistic_a: float = 8.0
    focus_line_shrink_min_speed: float = 1.0
    focus_line_shrink_max_speed: float = 80.0
    focus_line_threshold_p: int = 10
    focus_line_cs_decay_ms: int = 2000
    focus_line_shrink_delay_ms: int = 5000
    focus_line_custom_colors_enabled: bool = False
    focus_line_current_line_color: str = "#4f86f7"
    focus_line_other_line_color: str = "#9fbcfb"
    focus_line_non_current_max_lines: int = 3
    focus_line_scroll_ahead_lines: int = 3
    focus_line_algorithm: str = "extend_hold"  # extend_hold | line_by_line

    # 阅读区夜间模式（统一开关，同时控制 PDF 与 EPUB）
    reader_night_mode_enabled: bool = False

    # PDF 阅读区设置
    pdf_night_mode_opacity: float = 0.45        # 蒙版透明度 (0.0 ~ 1.0)
    pdf_night_mode_color: str = "#808080"       # 蒙版颜色 (灰色)

    # EPUB 阅读区设置
    epub_line_height: float = 1.6              # 行间距倍数
    epub_letter_spacing: float = 0.0           # 字间距 (px)
    epub_font_size: int = 18                   # 字体大小 (px)

    ai_chat_presentation: str = "sidebar"  # sidebar only
    ai_chat_dialog_geometry: Dict[str, int] = field(default_factory=dict)
    ai_chat_sidebar_width: int = 420
    ai_chat_settings_panel_open: bool = False

@dataclass
class Bookmark:
    page: int
    title: str
    pinned: bool = False

@dataclass
class Book:
    filepath: str
    book_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    last_page: int = 0
    zoom_factor: float = 1.0
    structure_status: StructureStatus = StructureStatus.NONE
    
    # [新增] 时间戳与统计数据
    created_at: float = 0.0          # 导入时间
    last_accessed: float = 0.0       # 最后阅读时间
    
    # [新增] 文件系统跟踪 (用于处理外部重命名)
    file_inode: int = 0              # 文件系统索引节点 (Win/nix通用，配合大小校验)
    file_size: int = 0               # 文件大小 (字节)
    file_sample_fingerprint: str = ""  # 轻量采样指纹，用于跨盘迁移时认回同一文件内容

    # [新增] 交互数据 (保留字典用于扩展，如 'total_read_seconds', 'open_count', 'session_avg')
    interaction_stats: Dict = field(default_factory=dict)
    
    # [新增] 用户偏好
    is_favorite: bool = False
    custom_title: Optional[str] = None # 用于重命名显示
    rag_index_status: str = "none"  # none, indexed, stale, broken, indexing
    rag_indexed_at: float = 0.0
    rag_embedding_model: str = ""
    rag_index_version: int = 0
    rag_cross_book_enabled: bool = True
    rag_chunks_count: int = 0
    related_book_ids: List[str] = field(default_factory=list)
    selected_chat_model: str = ""
    document_format: str = "pdf"
    last_location: str = ""
    # [新增] 每本书的 LLM 可读写资源目录
    resource_directory: str = ""            # 用户指定的可读写目录绝对路径
    resource_dir_enabled: bool = False      # 是否激活该目录


@dataclass
class SyncState:
    local_version: int = 0
    synced_version: int = 0
    merge_status: SyncMergeStatus = SyncMergeStatus.CLEAN
    pending_fields: List[str] = field(default_factory=list)
    field_updated_at: Dict[str, float] = field(default_factory=dict)
    conflict_fields: List[str] = field(default_factory=list)
    conflict_reasons: Dict[str, str] = field(default_factory=dict)
    last_local_updated_at: float = 0.0
    last_remote_updated_at: float = 0.0
    last_synced_at: float = 0.0

@dataclass
class Collection:
    id: str
    name: str
    type: str = "user_folder" # user_folder, system_folder
    book_paths: List[str] = field(default_factory=list)

@dataclass
class CustomAgent:
    id: str
    name: str
    book_ids: List[str] = field(default_factory=list)

@dataclass
class BookAgent:
    id: str
    name: str
    book_ids: List[str] = field(default_factory=list)



@dataclass
class ExamProfile:
    exam_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    profile_id: str = "__guest__"
    main_book_id: str = ""
    name: str = ""
    status: str = "draft"
    exam_summary: str = ""
    syllabus_text: str = ""
    score_distribution_text: str = ""
    question_type_text: str = ""
    past_paper_text: str = ""
    syllabus_book_ids: List[str] = field(default_factory=list)
    past_paper_book_ids: List[str] = field(default_factory=list)
    created_at: float = 0.0
    updated_at: float = 0.0
    confirmed_at: float = 0.0
    analysis_version: int = 1
    llm_model: str = ""
    notes: str = ""


@dataclass
class ExamChapterPlan:
    chapter_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    exam_id: str = ""
    book_id: str = ""
    title: str = ""
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    weight_percent: float = 0.0
    question_types: List[str] = field(default_factory=list)
    confidence: float = 0.0
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    source_toc_nodes: List[Dict[str, Any]] = field(default_factory=list)
    syllabus_refs: List[Dict[str, Any]] = field(default_factory=list)
    past_paper_refs: List[Dict[str, Any]] = field(default_factory=list)
    textbook_refs: List[Dict[str, Any]] = field(default_factory=list)
    planning_mode: str = "legacy"
    low_confidence_reason: str = ""
    user_confirmed: bool = False
    user_note: str = ""


@dataclass
class QuestionTypeSpec:
    type: str = "unknown"
    label: str = "未知题型"
    score_percent: float = 0.0
    grading_mode: str = "manual"
    objective: bool = False
    notes: str = ""


@dataclass
class BookExamBinding:
    binding_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    exam_id: str = ""
    main_book_id: str = ""
    workbook_book_id: str = ""
    status: str = "active"
    created_at: float = 0.0
    notes: str = ""


@dataclass
class FeedbackToolRecommendation:
    tool_id: str = ""
    label: str = ""
    reason: str = ""
    status: str = "recommended"
    action: str = ""


@dataclass
class PracticeSession:
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    exam_id: str = ""
    chapter_id: str = ""
    source_mode: str = "generated"
    status: str = "created"
    started_at: float = 0.0
    ended_at: Optional[float] = None
    target_question_count: int = 5
    completed_question_count: int = 0
    score_total: float = 0.0
    score_obtained: float = 0.0
    current_book_id: str = ""
    current_page: Optional[int] = None
    llm_model: str = ""
    summary: str = ""


@dataclass
class PracticeItem:
    item_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str = ""
    question_type: str = "short_answer"
    question_text: str = ""
    reference_answer: str = ""
    rubric: List[Dict[str, Any]] = field(default_factory=list)
    source_book_id: str = ""
    source_page: Optional[int] = None
    source_excerpt: str = ""
    user_answer: str = ""
    score_obtained: Optional[float] = None
    score_total: float = 1.0
    feedback: str = ""
    status: str = "unanswered"


@dataclass
class PracticeEvaluation:
    evaluation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str = ""
    chapter_id: str = ""
    score_rate: float = 0.0
    accuracy_rate: float = 0.0
    time_seconds: int = 0
    strengths: List[str] = field(default_factory=list)
    weaknesses: List[str] = field(default_factory=list)
    mastery_delta: float = 0.0
    suggested_mastery_status: str = "unknown"
    next_action: str = ""
    created_at: float = 0.0


@dataclass
class ExamConversationState:
    state_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    profile_id: str = "__guest__"
    exam_id: str = ""
    conversation_id: str = ""
    current_book_id: str = ""
    current_book_role: str = ""
    status: str = "idle"
    session_id: str = ""
    run_id: str = ""
    chapter_id: str = ""
    active_item_id: str = ""
    pending_actions: List[Dict[str, Any]] = field(default_factory=list)
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class ExamConversationEvent:
    event_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    profile_id: str = "__guest__"
    exam_id: str = ""
    conversation_id: str = ""
    event_type: str = ""
    session_id: str = ""
    run_id: str = ""
    chapter_id: str = ""
    item_id: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0


@dataclass
class MasteryRecord:
    exam_id: str = ""
    chapter_id: str = ""
    status: str = "unknown"
    score: float = 0.0
    confidence: float = 0.0
    practice_count: int = 0
    mistake_count: int = 0
    last_session_id: str = ""
    last_practiced_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class MistakeRecord:
    mistake_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    exam_id: str = ""
    chapter_id: str = ""
    session_id: str = ""
    item_id: str = ""
    question_type: str = ""
    question_text: str = ""
    user_answer: str = ""
    reference_answer: str = ""
    error_reason: str = ""
    source_book_id: str = ""
    source_page: Optional[int] = None
    status: str = "open"
    created_at: float = 0.0
    resolved_at: Optional[float] = None


@dataclass
class AnkiCardDraft:
    draft_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    exam_id: str = ""
    chapter_id: str = ""
    card_type: str = "basic"
    front: str = ""
    back: str = ""
    tags: List[str] = field(default_factory=list)
    deck_name: str = ""
    source_book_id: str = ""
    source_page: Optional[int] = None
    source_excerpt: str = ""
    difficulty: str = "normal"
    user_confirmed: bool = False


@dataclass
class AnkiExportBatch:
    batch_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    profile_id: str = "__guest__"
    exam_id: str = ""
    chapter_id: str = ""
    deck_name: str = ""
    export_mode: str = "anki_connect"
    note_model: str = "Basic"
    card_count_requested: int = 0
    card_count_drafted: int = 0
    card_count_exported: int = 0
    card_count_failed: int = 0
    status: str = "drafted"
    note_ids: List[int] = field(default_factory=list)
    card_ids: List[int] = field(default_factory=list)
    csv_path: str = ""
    fallback_reason: str = ""
    created_at: float = 0.0
    exported_at: float = 0.0
    error: str = ""


@dataclass
class ExternalPracticeRun:
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    profile_id: str = "__guest__"
    exam_id: str = ""
    chapter_id: str = ""
    batch_id: str = ""
    tool_id: str = "anki"
    status: str = "running"
    started_at: float = 0.0
    ended_at: Optional[float] = None
    target_card_count: int = 0
    reviewed_card_count: int = 0
    completed_card_count: int = 0
    correct_count: int = 0
    incorrect_count: int = 0
    accuracy_rate: float = 0.0
    time_seconds: int = 0
    card_ids: List[int] = field(default_factory=list)
    note_ids: List[int] = field(default_factory=list)
    deck_name: str = ""
    connection_status: str = "unknown"
    start_snapshot: Dict[str, Any] = field(default_factory=dict)
    last_snapshot: Dict[str, Any] = field(default_factory=dict)
    session_id: str = ""
    message: str = ""
    error: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class WorkbookQuestionIndex:
    question_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    profile_id: str = "__guest__"
    exam_id: str = ""
    chapter_id: str = ""
    main_book_id: str = ""
    workbook_book_id: str = ""
    question_type: str = "short_answer"
    objective: bool = False
    question_text: str = ""
    reference_answer: str = ""
    rubric: List[Dict[str, Any]] = field(default_factory=list)
    source_page: Optional[int] = None
    source_excerpt: str = ""
    locator_text: str = ""
    locator_confidence: float = 0.0
    confidence: float = 0.0
    requires_confirmation: bool = False
    status: str = "active"
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class ExamDifficultyProfile:
    difficulty_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    profile_id: str = "__guest__"
    exam_id: str = ""
    overall_difficulty: str = "normal"
    confidence: float = 0.0
    source_summary: str = ""
    question_type_distribution: Dict[str, float] = field(default_factory=dict)
    chapter_frequency: Dict[str, float] = field(default_factory=dict)
    chapter_difficulty: Dict[str, str] = field(default_factory=dict)
    common_points: List[str] = field(default_factory=list)
    weak_points: List[str] = field(default_factory=list)
    strategy_notes: List[str] = field(default_factory=list)
    recommended_question_count: Dict[str, int] = field(default_factory=dict)
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class LearningPathTask:
    task_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    profile_id: str = "__guest__"
    exam_id: str = ""
    chapter_id: str = ""
    day_index: int = 0
    scheduled_date: str = ""
    phase: str = "foundation"
    task_type: str = "chapter_practice"
    priority: float = 0.0
    target_question_count: int = 5
    source_mode: str = "auto"
    question_types: List[str] = field(default_factory=list)
    source_detail: str = ""
    reason: str = ""
    status: str = "planned"
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class LearningPathDay:
    date: str = ""
    day_index: int = 0
    phase: str = "foundation"
    focus: str = ""
    tasks: List[LearningPathTask] = field(default_factory=list)
    summary: str = ""


@dataclass
class LearningPathPlan:
    exam_id: str = ""
    profile_id: str = "__guest__"
    generated_at: float = 0.0
    exam_date: str = ""
    days_until_exam: Optional[int] = None
    horizon_days: int = 14
    stage_goals: List[str] = field(default_factory=list)
    days: List[LearningPathDay] = field(default_factory=list)
    summary: str = ""
    warnings: List[str] = field(default_factory=list)


@dataclass
class ExamSyncStatus:
    exam_id: str = ""
    profile_id: str = "__guest__"
    checked_at: float = 0.0
    ok: bool = True
    missing_main_book: bool = False
    missing_workbook_book_ids: List[str] = field(default_factory=list)
    missing_reference_book_ids: List[str] = field(default_factory=list)
    data_counts: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    suggested_actions: List[str] = field(default_factory=list)


@dataclass
class AnkiExportPreview:
    exam_id: str = ""
    chapter_id: str = ""
    deck_name: str = ""
    cards: List[AnkiCardDraft] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    can_export_to_anki: bool = True
    can_fallback_to_csv: bool = True


@dataclass
class AnkiExportResult:
    ok: bool = False
    batch: AnkiExportBatch = field(default_factory=AnkiExportBatch)
    exported_cards: List[AnkiCardDraft] = field(default_factory=list)
    failed_cards: List[Dict[str, Any]] = field(default_factory=list)
    message: str = ""
    open_actions: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class ExamAnalysisResult:
    summary: str = ""
    chapter_plans: List[ExamChapterPlan] = field(default_factory=list)
    question_types: List[QuestionTypeSpec] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    required_user_confirmation: bool = True
    confidence: float = 0.0


@dataclass
class PracticePlanResult:
    source_mode: str = "generated"
    items: List[PracticeItem] = field(default_factory=list)
    navigation_target: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)


@dataclass
class PracticeGradeResult:
    score_obtained: float = 0.0
    score_total: float = 1.0
    covered_points: List[str] = field(default_factory=list)
    missing_points: List[str] = field(default_factory=list)
    wrong_points: List[str] = field(default_factory=list)
    feedback: str = ""
    should_mark_mistake: bool = False
    error_reason: str = ""


@dataclass
class AnkiCardPlanResult:
    deck_name: str = ""
    cards: List[AnkiCardDraft] = field(default_factory=list)
    generation_basis: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    confidence: float = 0.0
