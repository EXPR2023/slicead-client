"""
测试脚本：验证内嵌气泡 + 全部执行按钮 的行为。

用法：
    python tests/manual/test_action_popup.py              # 合并+气泡模式
    python tests/manual/test_action_popup.py --split      # 分裂模式（修改前对照）
"""

import sys
import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def merge_actions(action_items):
    """模拟 _normalize_actions 中的合并逻辑。"""
    collected_notes = []
    collected_bookmarks = []
    normalized = []

    for item in action_items:
        atype = str(item.get("type", "")).strip().lower()
        if atype in {"add_text_note", "add_note", "add_comment"}:
            collected_notes.append({
                "page": item.get("page"),
                "text": item.get("text"),
                "note": item.get("note"),
            })
        elif atype == "add_bookmark":
            collected_bookmarks.append({
                "page": item.get("page"),
                "title": item.get("title"),
            })
        else:
            normalized.append(dict(item))

    if collected_notes:
        pages = sorted(set(n["page"] for n in collected_notes))
        page_desc = f"{len(pages)} 页" if len(pages) > 1 else f"第 {pages[0]} 页"
        normalized.append({
            "type": "add_text_note",
            "notes": collected_notes,
            "label": f"添加 {len(collected_notes)} 条文本注释（{page_desc}）",
        })

    if collected_bookmarks:
        pages = sorted(set(b["page"] for b in collected_bookmarks))
        page_desc = f"{len(pages)} 页" if len(pages) > 1 else f"第 {pages[0]} 页"
        normalized.append({
            "type": "add_bookmark",
            "bookmarks": collected_bookmarks,
            "label": f"添加 {len(collected_bookmarks)} 个书签（{page_desc}）",
        })

    return normalized


def make_label_single(action):
    """修改前的标签生成（每条独立）。"""
    atype = action.get("type", "")
    page = action.get("page", "?")
    if atype == "add_text_note":
        return f"添加第 {page} 页文本注释"
    elif atype == "add_bookmark":
        return f"添加书签到第 {page} 页"
    return atype


MOCK_ACTIONS = [
    {"type": "add_text_note", "page": 3, "text": "convolution", "note": "卷积运算"},
    {"type": "add_text_note", "page": 3, "text": "pooling", "note": "池化操作"},
    {"type": "add_bookmark", "page": 3, "title": "CNN基础"},
    {"type": "add_bookmark", "page": 12, "title": "BatchNorm"},
    {"type": "add_bookmark", "page": 15, "title": "Dropout"},
]


def run_bubble_demo():
    """内嵌气泡 + 全部执行"""
    from PySide6.QtWidgets import (
        QApplication, QDialog, QVBoxLayout, QHBoxLayout,
        QPushButton, QLabel, QScrollArea, QWidget, QFrame, QMessageBox,
    )
    from PySide6.QtCore import Qt

    app = QApplication.instance() or QApplication(sys.argv)
    visible_actions = merge_actions(MOCK_ACTIONS)

    dlg = QDialog()
    dlg.setWindowTitle("词语解释 — 内嵌气泡 + 全部执行")
    dlg.resize(580, 500)
    dlg.setStyleSheet("""
        QDialog { background-color: #1e1e2e; }
        QLabel { color: #cdd6f4; font-size: 10pt; }
    """)

    layout = QVBoxLayout(dlg)
    layout.setContentsMargins(12, 12, 12, 12)
    layout.setSpacing(8)

    # 模拟对话区域
    title = QLabel("🤖 LLM 回复完成 — 动作确认内嵌气泡")
    title.setStyleSheet("font-weight: bold; font-size: 11pt; color: #89b4fa;")
    layout.addWidget(title)

    info = QLabel(
        f"原始动作：{len(MOCK_ACTIONS)} 个 → 合并后：{len(visible_actions)} 个按钮\n"
        "提供「全部执行」一键确认 + 每个操作独立执行 + 「忽略」关闭"
    )
    info.setWordWrap(True)
    info.setStyleSheet("color: #a6adc8; font-size: 9pt;")
    layout.addWidget(info)

    sep = QFrame()
    sep.setFrameShape(QFrame.Shape.HLine)
    sep.setStyleSheet("background-color: #45475a;")
    sep.setFixedHeight(1)
    layout.addWidget(sep)

    # 模拟 assistant 消息
    assistant_bubble = QFrame()
    assistant_bubble.setStyleSheet("""
        QFrame {
            background-color: #313244; border: 1px solid #45475a;
            border-radius: 8px; padding: 10px;
        }
    """)
    ab_layout = QVBoxLayout(assistant_bubble)
    ab_text = QLabel("已准备好以下操作：")
    ab_text.setStyleSheet("color: #cdd6f4;")
    ab_layout.addWidget(ab_text)
    layout.addWidget(assistant_bubble)

    # ========== 动作确认气泡 ==========
    bubble_frame = QFrame()
    bubble_frame.setStyleSheet("""
        QFrame#actionBubble {
            background-color: #1e2030; border: 2px solid #89b4fa;
            border-radius: 10px; padding: 12px;
        }
    """)
    bubble_frame.setObjectName("actionBubble")
    bubble_layout = QVBoxLayout(bubble_frame)
    bubble_layout.setSpacing(8)

    count = len(visible_actions)
    labels = [a.get("label", "") for a in visible_actions]
    summary_text = f"以下 {count} 个操作需要确认后执行：\n" + "\n".join(f"  • {l}" for l in labels)
    summary_label = QLabel(summary_text)
    summary_label.setStyleSheet("color: #cdd6f4; font-size: 10pt;")
    summary_label.setWordWrap(True)
    bubble_layout.addWidget(summary_label)

    # 按钮行
    btn_row = QWidget()
    btn_layout = QHBoxLayout(btn_row)
    btn_layout.setContentsMargins(0, 0, 0, 0)
    btn_layout.setSpacing(8)

    executed_log = []

    def execute_all():
        for a in visible_actions:
            executed_log.append(a)
        QMessageBox.information(dlg, "✅ 全部执行",
            f"已执行全部 {len(visible_actions)} 个操作\n"
            + "\n".join(f"  ✓ {a.get('label','?')}" for a in visible_actions))
        btn_all.setEnabled(False)
        for b in action_btns:
            b.setEnabled(False)
            b.setText(b.text() + " ✓")

    def execute_one(action, btn):
        executed_log.append(action)
        btn.setEnabled(False)
        btn.setText(btn.text() + " ✓")
        QMessageBox.information(dlg, "✅ 已执行",
            f"已执行：{action.get('label', '?')}")
        if all(not b.isEnabled() for b in action_btns):
            btn_all.setEnabled(False)

    # 全部执行
    btn_all = QPushButton(f"全部执行 ({count})")
    btn_all.setStyleSheet("""
        QPushButton {
            background-color: #89b4fa; color: #1e1e2e;
            border-radius: 6px; padding: 8px 18px;
            font-weight: bold;
        }
        QPushButton:hover { background-color: #b4d0fb; }
        QPushButton:disabled { background-color: #45475a; color: #6c7086; }
    """)
    btn_all.clicked.connect(execute_all)
    btn_layout.addWidget(btn_all)

    # 每个操作独立按钮
    action_btns = []
    for a in visible_actions:
        label = a.get("label", "")[:24]
        btn = QPushButton(label)
        btn.setStyleSheet("""
            QPushButton {
                background-color: #45475a; color: #cdd6f4;
                border-radius: 4px; padding: 6px 14px;
                font-size: 9pt;
            }
            QPushButton:hover { background-color: #585b70; border: 1px solid #89b4fa; }
            QPushButton:disabled { background-color: #313244; color: #585b70; }
        """)
        btn.clicked.connect(lambda checked=False, a=a, b=btn: execute_one(a, b))
        btn_layout.addWidget(btn)
        action_btns.append(btn)

    # 忽略
    btn_ignore = QPushButton("忽略")
    btn_ignore.setStyleSheet("""
        QPushButton {
            background: transparent; color: #6c7086;
            border: 1px solid #45475a; border-radius: 4px;
            padding: 6px 14px;
        }
        QPushButton:hover { color: #f38ba8; border-color: #f38ba8; }
    """)
    btn_ignore.clicked.connect(dlg.accept)
    btn_layout.addWidget(btn_ignore)
    btn_layout.addStretch(1)

    bubble_layout.addWidget(btn_row)
    layout.addWidget(bubble_frame)
    # ========== 气泡结束 ==========

    layout.addStretch(1)

    dlg.exec()

    print(f"\n{'='*60}")
    print(f"合并后按钮：{len(visible_actions)} 个 + 全部执行 + 忽略")
    if executed_log:
        print(f"已执行：{len(executed_log)} 个操作")
    else:
        print("未执行任何操作")


if __name__ == "__main__":
    split_mode = "--split" in sys.argv
    if split_mode:
        # 分裂模式对照
        visible = [{**a, "label": make_label_single(a)} for a in MOCK_ACTIONS]
        print(f"分裂模式：{len(MOCK_ACTIONS)} 个原始动作 → {len(visible)} 个独立按钮（无合并、无全部执行）")
        print("各按钮标签：")
        for v in visible:
            print(f"  - {v['label']}")
    else:
        print(f"合并+气泡模式：{len(MOCK_ACTIONS)} 原始动作 → {len(merge_actions(MOCK_ACTIONS))} 个按钮 + 全部执行")
        run_bubble_demo()
