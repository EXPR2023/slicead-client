from __future__ import annotations

import re
from typing import Any, cast

from PySide6.QtCore import QObject, QEvent, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QTabWidget,
    QTableWidget,
    QTreeWidget,
    QWidget,
)

try:
    from shiboken6 import isValid as _shiboken_is_valid
except Exception:  # pragma: no cover - fallback for unusual PySide packaging
    def _shiboken_is_valid(arg__1: object) -> bool:
        return arg__1 is not None


LANGUAGES = {"zh", "en"}
DEFAULT_LANGUAGE = "zh"
MANAGER_PROPERTY = "slicead.i18n.manager"
EVENT_FILTER_PROPERTY = "slicead.i18n.event_filter_installed"
ITEM_SOURCE_ROLE = 0x0100 + 91

TEXT_EN = {
    "登录": "Log in",
    "同步": "Sync",
    "账号": "Account",
    "账号:": "Account:",
    "账号登录": "Account Login",
    "账号注册": "Create Account",
    "账号校验": "Account Check",
    "账号退出": "Sign Out",
    "账号退出失败": "Sign Out Failed",
    "修改密码": "Change Password",
    "订阅与会员": "Subscription",
    "关于 Slicead": "About Slicead",
    "切换账号": "Switch Account",
    "退出登录": "Sign Out",
    "设置": "Settings",
    "全局设置 (Settings)": "Settings",
    "视图设置": "View",
    "通用设置": "General",
    "OCR 引擎": "OCR Engine",
    "语言模型": "Language Model",
    "界面风格": "Appearance",
    "快捷键": "Shortcuts",
    "取消": "Cancel",
    "保存": "Save",
    "应用语言:": "Application Language:",
    "中文": "Chinese",
    "English": "English",
    "设置后自动保存": "Auto-save after changes",
    "文本选择时自动纳入句尾符号": "Include sentence-ending punctuation when selecting text",
    "允许滚轮调整参数": "Allow mouse wheel to adjust parameters",
    "聚焦线算法:": "Focus line algorithm:",
    "按住延展": "Hold to extend",
    "逐行聚焦": "Line by line",
    "展开聚焦辅助线设置": "Expand focus line settings",
    "收起聚焦辅助线设置": "Collapse focus line settings",
    "OCR处理模式": "OCR Processing Mode",
    "OCR处理模式": "OCR Processing Mode",
    "识别模式": "Recognition Mode",
    "其他设置": "Other Settings",
    "CPU 本地处理 (兼容性最佳)": "CPU local processing (best compatibility)",
    "GPU 加速处理(需 NVIDIA 显卡 + CUDA)": "GPU acceleration (requires NVIDIA GPU + CUDA)",
    "极速模式 (低分辨率)": "Fast mode (low resolution)",
    "平衡模式 (推荐)": "Balanced mode (recommended)",
    "高精度模式 (高分辨率)": "High accuracy mode (high resolution)",
    "自动纠正倾斜": "Automatically correct skew",
    "视图模式": "View Mode",
    "连续滚动": "Continuous scrolling",
    "离散翻页": "Discrete paging",
    "展开连续模式设置": "Expand continuous mode settings",
    "收起连续模式设置": "Collapse continuous mode settings",
    "展开离散模式设置": "Expand discrete mode settings",
    "收起离散模式设置": "Collapse discrete mode settings",
    "垂直页间距:": "Vertical page spacing:",
    "页码标准": "Page Number Standard",
    "显示与 AI 页码解释:": "Display and AI page reference:",
    "沉浸模式": "Immersive Mode",
    "主题预设 (Presets)": "Theme Presets",
    "色彩配置": "Color Configuration",
    "主色调 (Primary):": "Primary:",
    "副色调 (Secondary/Contrast):": "Secondary/Contrast:",
    "聚焦线配置": "Focus Line Colors",
    "颜色自定义:": "Custom colors:",
    "当前行颜色:": "Current line color:",
    "非所在行颜色:": "Other line color:",
    "个人 API": "Personal API",
    "模型:": "Model:",
    "操作:": "Action:",
    "状态:": "Status:",
    "向量检索": "Vector Retrieval",
    "Embedding 模型:": "Embedding model:",
    "向量目录:": "Vector directory:",
    "检索 Top-K:": "Retrieval Top-K:",
    "分片长度:": "Chunk size:",
    "分片重叠:": "Chunk overlap:",
    "提示:": "Hint:",
    "高级设置": "Advanced Settings",
    "历史问题窗口:": "History window:",
    "候选上下文上限:": "Candidate context limit:",
    "工具调用轮数上限:": "Tool loop round limit:",
    "耗时预算:": "Time budget:",
    "解释系统提示词:": "Explanation system prompt:",
    "解释用户提示词:": "Explanation user prompt:",
    "差异化模型": "Differential Model",
    "功能指定:": "Feature:",
    "正在阅读 Continue Reading": "Continue Reading",
    "快速访问 Quick Access": "Quick Access",
    "书库列表 Library": "Library",
    "排序方式:": "Sort by:",
    "书籍名称": "Book title",
    "导入时间": "Import time",
    "最近访问": "Last accessed",
    "打开次数": "Open count",
    "OCR状态": "OCR status",
    "切换升序/降序": "Toggle ascending/descending",
    "导入": "Import",
    "正在处理...": "Processing...",
    "同步状态: Idle": "Sync status: Idle",
    "云同步不可用": "Cloud sync unavailable",
    "云同步未登录": "Cloud sync not signed in",
    "正在同步...": "Syncing...",
    "同步完成": "Sync complete",
    "同步失败": "Sync failed",
    "同步失败，点击同步查看": "Sync failed, click Sync for details",
    "自动同步开启 · 有变更时同步": "Auto sync on - syncs when changes exist",
    "自动同步关闭": "Auto sync off",
    "本地有变更，稍后自动同步": "Local changes, auto-syncing soon",
    "打开手动同步面板": "Open manual sync panel",
    "登录或注册云同步账号": "Log in or create a cloud sync account",
    "书架侧边栏账号按钮": "Bookshelf sidebar account button",
    "书架侧边栏同步按钮": "Bookshelf sidebar sync button",
    "书架设置": "Bookshelf settings",
    "搜索...": "Search...",
    "新建收纳集": "New Collection",
    "重命名": "Rename",
    "删除收纳集": "Delete Collection",
    "替换书籍": "Replace Book",
    "清空槽位": "Clear Slot",
    "添加书籍": "Add Book",
    "查看同步占位信息": "View Sync Placeholder",
    "删除缺失书籍占位": "Delete Missing Book Placeholder",
    "打开文件所在位置": "Open File Location",
    "移出该收纳集": "Remove from Collection",
    "从书库中移除": "Remove from Library",
    "管理关联书籍": "Manage Related Books",
    "已关联书籍": "Related Books",
    "候选书籍": "Candidate Books",
    "移除选中": "Remove Selected",
    "添加选中": "Add Selected",
    "搜索书名或文件名": "Search title or filename",
    "登录云同步账号": "Log in to Cloud Sync",
    "创建云同步账号": "Create Cloud Sync Account",
    "重置云同步账号密码": "Reset Cloud Sync Password",
    "修改当前账号密码": "Change Current Account Password",
    "请输入账号": "Enter account",
    "请输入密码": "Enter password",
    "请输入邮箱": "Enter email",
    "请输入验证码": "Enter verification code",
    "请输入新密码": "Enter new password",
    "确认新密码": "Confirm new password",
    "发送验证码": "Send Code",
    "立即注册": "Sign up now",
    "忘记密码？": "Forgot password?",
    "还没有账号？立即注册": "No account yet? Sign up now",
    "已有账号？返回登录": "Already have an account? Back to login",
    "返回登录": "Back to login",
    "下一步": "Next",
    "返回": "Back",
    "重置密码": "Reset Password",
    "确定": "OK",
    "关闭": "Close",
    "刷新": "Refresh",
    "提示": "Notice",
    "成功": "Success",
    "错误": "Error",
    "警告": "Warning",
    "确认": "Confirm",
    "全部": "All",
    "全部章节": "All chapters",
    "其他": "Other",
    "结果": "Result",
    "未分类": "Uncategorized",
    "操作": "Actions",
    "工具": "Tool",
    "状态": "Status",
    "理由": "Reason",
    "建议": "Suggestion",
    "建议动作": "Suggested action",
    "来源": "Source",
    "定位": "Locate",
    "确认": "Confirm",
    "章节": "Chapter",
    "章节进度": "Chapter Progress",
    "权重": "Weight",
    "掌握度": "Mastery",
    "最近练习": "Recent practice",
    "错题": "Mistakes",
    "题型": "Question type",
    "类别": "Category",
    "题目": "Question",
    "答案": "Answer",
    "评分点": "Scoring points",
    "目标": "Target",
    "已做": "Done",
    "正确率": "Accuracy",
    "开始时间": "Start time",
    "说明": "Notes",
    "错因": "Error reason",
    "应试工作台": "Exam Workbench",
    "应试模式": "Exam Mode",
    "考试档案": "Exam Profile",
    "创建档案": "Create Profile",
    "初始化/确认": "Initialize / Confirm",
    "归档档案": "Archive Profile",
    "恢复档案": "Restore Profile",
    "绑定习题分册": "Bind Workbook",
    "反馈工具": "Feedback Tools",
    "近期记录": "Recent Records",
    "Anki 练习": "Anki Practice",
    "习题索引": "Workbook Index",
    "应试策略": "Exam Strategy",
    "学习路径": "Learning Path",
    "同步迁移": "Sync Migration",
    "开始练习": "Start Practice",
    "导出 Anki": "Export to Anki",
    "开始 Anki 练习": "Start Anki Practice",
    "刷新 Anki": "Refresh Anki",
    "结束 Anki": "Finish Anki",
    "打开 Anki": "Open Anki",
    "验证 Anki 连接": "Check Anki Connection",
    "生成习题索引": "Build Workbook Index",
    "打开题目来源": "Open Question Source",
    "重建策略": "Rebuild Strategy",
    "刷新路径": "Refresh Path",
    "错题本": "Mistake Book",
    "打开章节来源": "Open Chapter Source",
    "跳转来源": "Open Source",
    "标记复习中": "Mark Reviewing",
    "标记已解决": "Mark Resolved",
    "重新打开": "Reopen",
    "忽略": "Ignore",
    "草稿": "Draft",
    "初始化中": "Initializing",
    "待确认": "Needs confirmation",
    "已启用": "Active",
    "需重新确认": "Needs reconfirmation",
    "已停用": "Disabled",
    "已归档": "Archived",
    "未知": "Unknown",
    "未评估": "Not assessed",
    "薄弱": "Weak",
    "一般": "Normal",
    "熟练": "Strong",
    "待处理": "Open",
    "复习中": "Reviewing",
    "已解决": "Resolved",
    "已忽略": "Ignored",
    "当前没有绑定习题分册。": "No workbook is bound yet.",
    "Anki 连接状态：未验证。": "Anki connection: not checked.",
    "关于 Slicead": "About Slicead",
    "版本": "Version",
    "构建": "Build",
    "许可证": "License",
    "服务条款": "Terms of Service",
    "版权信息": "Copyright",
    "下载页面": "Download Page",
    "可在这里检查并安装 Slicead 新版本。": "Check for and install new Slicead versions here.",
    "检查更新": "Check for Updates",
    "下载并安装": "Download and Install",
    "正在检查更新...": "Checking for updates...",
    "检查更新失败。": "Update check failed.",
    "未配置更新检查地址。": "Update check URL is not configured.",
    "未找到安装包下载地址。": "Installer download URL was not found.",
    "更新服务返回格式不正确。": "The update service returned an invalid response.",
    "更新信息里没有安装包地址，请打开下载页面手动获取。": "No installer URL was found in the update information. Open the download page to get it manually.",
    "安装更新": "Install Update",
    "将下载最新安装包并启动安装程序。请先保存正在编辑的内容。是否继续？": "The latest installer will be downloaded and launched. Save your current work first. Continue?",
    "正在下载安装包...": "Downloading installer...",
    "下载安装包失败。": "Installer download failed.",
    "安装程序已启动。请按安装向导完成更新。": "Installer launched. Follow the setup wizard to complete the update.",
    "安装包已下载，但无法自动启动。请从下载页面手动安装。": "The installer was downloaded but could not be launched automatically. Install it manually from the download page.",
    "对话": "Chat",
    "功能区": "Workspace",
    "主工具栏": "Main Toolbar",
    "阅读页设置": "Reader Settings",
    "默认模式": "Default",
    "引导学习": "Guided Study",
    "附页": "Page+",
    "返回书架": "Back to Bookshelf",
    "书架 (Back)": "Bookshelf (Back)",
    "导出此页": "Export Page",
    "导出当前页 (Export Page)": "Export Current Page",
    "上一页 (PgUp)": "Previous Page (PgUp)",
    "下一页 (PgDn)": "Next Page (PgDn)",
    "页码跳转": "Page jump",
    "点击输入页码跳转": "Click to enter page number",
    "添加书签": "Add Bookmark",
    "添加书签 (Add Bookmark)": "Add Bookmark",
    "插入文本框": "Insert Text Box",
    "插入文本框 (Insert Text Box)": "Insert Text Box",
    "快速跳转(往返) (Jump) - Shortcut: D": "Quick jump (round trip) - Shortcut: D",
    "主动快切标记": "Active Quick-Switch Marker",
    "主动快切标记（第3次清空重开）": "Active quick-switch marker (third click clears and restarts)",
    "注意力聚焦线 (Focus Line)": "Focus Line",
    "连续": "Continuous",
    "连续滚动 (Continuous Scroll Mode)": "Continuous Scroll Mode",
    "向上滚动": "Scroll Up",
    "向下滚动": "Scroll Down",
    "向左滚动": "Scroll Left",
    "向右滚动": "Scroll Right",
    "放大 (Zoom In)": "Zoom In",
    "缩小 (Zoom Out)": "Zoom Out",
    "沉浸模式 (Immersive Mode) - Shortcut: F": "Immersive Mode - Shortcut: F",
    "进入沉浸模式": "Enter Immersive Mode",
    "退出沉浸模式": "Exit Immersive Mode",
    "设置 (Settings)": "Settings",
    "展开AI边栏": "Open AI Sidebar",
    "收起AI边栏": "Close AI Sidebar",
    "展开侧边栏": "Open Sidebar",
    "收起侧边栏": "Close Sidebar",
    "切换侧边栏": "Toggle Sidebar",
    "后台处理中...": "Processing in background...",
    "暂停/继续": "Pause / Resume",
    "暂停": "Pause",
    "继续": "Resume",
    "取消任务": "Cancel task",
    "正在启动...": "Starting...",
    "正在打开对话区...": "Opening chat panel...",
    "AI 对话": "AI Chat",
    "AI 解释": "AI Explanation",
    "AI 操作": "AI Action",
    "AI 撤回": "AI Undo",
    "复制": "Copy",
    "解释": "Explain",
    "高亮": "Highlight",
    "下划线": "Underline",
    "黄色": "Yellow",
    "绿色": "Green",
    "蓝色": "Blue",
    "粉色": "Pink",
    "橙色": "Orange",
    "红色": "Red",
    "导出单页": "Export Page",
    "导出失败": "Export Failed",
    "选择高亮颜色": "Choose Highlight Color",
    "发现纯图片文档": "Image-only Document Detected",
    "发现未结构化文档": "Unstructured Document Detected",
    "该文档缺少文字层": "This document has no text layer",
    "该文档缺少目录结构": "This document has no table of contents",
    "增强建议": "Enhancement Suggestion",
    "忙碌": "Busy",
    "后台已有任务正在运行。": "A background task is already running.",
    "处理完成": "Processing Complete",
    "倾斜校正完成": "Deskew Complete",
    "EPUB 不可用": "EPUB Unavailable",
    "EPUB 阅读需要 EbookLib，请先安装 EbookLib==0.20。": "EPUB reading requires EbookLib. Install EbookLib==0.20 first.",
    "EPUB 阅读模式需要 QtWebEngine。当前运行环境未加载 QtWebEngine。": "EPUB reading requires QtWebEngine, but QtWebEngine is not loaded in this environment.",
    "EPUB 阅读模式不支持此 PDF 功能": "This PDF feature is not available in EPUB reading mode.",
    "EPUB 阅读模式": "EPUB Reading Mode",
    "EPUB 章节位置": "EPUB chapter position",
    "EPUB 书签": "EPUB Bookmark",
    "EPUB 标注已保存到本地": "EPUB annotation saved locally",
    "EPUB 阅读模式不支持此 PDF 功能。": "This PDF feature is not available in EPUB reading mode.",
    "EPUB 阅读模式不需要刷新 PDF 目录。": "EPUB reading mode does not need to refresh a PDF table of contents.",
    "EPUB 暂不支持引导学习临时焦点标记。": "Temporary guided-study focus marks are not supported for EPUB yet.",
    "文本框": "Text Box",
    "新建文本框": "New Text Box",
    "插入文本框": "Insert Text Box",
    "书签名称:": "Bookmark name:",
    "请输入文本，Ctrl+Enter 确认，Esc 取消": "Enter text. Ctrl+Enter to confirm, Esc to cancel.",
    "请输入文本内容后按 Ctrl+Enter 提交，或按 Esc 取消": "Enter text, then press Ctrl+Enter to submit or Esc to cancel.",
    "请先输入文本内容。": "Enter text first.",
    "已进入文本框编辑模式": "Text box edit mode enabled",
    "编辑文本框：修改内容后按 Ctrl+Enter 提交，Esc 取消": "Edit the text box, then press Ctrl+Enter to submit or Esc to cancel.",
    "文本框插入模式：移动到目标位置后左键点击，右键或 Esc 取消": "Text box insert mode: move to the target position and left-click. Right-click or press Esc to cancel.",
    "文本框插入模式：按住左键拖出文本框大小，松开后输入文字；右键或 Esc 取消": "Text box insert mode: drag with the left mouse button to set the box size, then enter text. Right-click or press Esc to cancel.",
    "请按住左键拖出文本框大小，松开后再输入文字": "Hold the left mouse button and drag to set the text box size, then enter text.",
    "未定位到同一页内的有效区域，请在页面内容区内拖拽绘制。": "No valid area was found on the same page. Drag within the page content area.",
    "未定位到有效页面区域，请在页面内容区域点击。": "No valid page area was found. Click inside the page content area.",
    "文本框已更新": "Text box updated",
    "文本框已删除": "Text box deleted",
    "文本框已插入": "Text box inserted",
    "文本框样式已更新": "Text box style updated",
    "文本框已隐藏": "Text box hidden",
    "文本框已显示": "Text box shown",
    "未找到文本框": "Text box not found",
    "文本框覆盖层未初始化": "Text box overlay is not initialized",
    "文本框区域无效": "Text box area is invalid",
    "文本框内容不能为空": "Text box content cannot be empty",
    "当前无法定位文本框屏幕位置": "Cannot locate the text box on screen right now",
    "添加文本注释失败": "Failed to add text note",
    "文本注释已添加": "Text note added",
    "文本注释已更新": "Text note updated",
    "更新文本注释失败": "Failed to update text note",
    "标记已删除": "Mark deleted",
    "标记样式已更新": "Mark style updated",
    "PDF 标记样式已更新": "PDF mark style updated",
    "标记覆盖层未初始化": "Mark overlay is not initialized",
    "未找到可删除的标记": "No deletable mark found",
    "未找到可注释的文本": "No text found for annotation",
    "目标标记不是文本注释": "Target mark is not a text note",
    "颜色参数无效": "Invalid color parameter",
    "mark_id 无效": "Invalid mark_id",
    "当前未打开文档": "No document is open",
    "当前未打开文档。": "No document is open.",
    "当前未打开 PDF 文档。": "No PDF document is open.",
    "目标页码超出范围": "Target page is out of range",
    "目标页码超出范围。": "Target page is out of range.",
    "目标实际页码超出范围。": "Target physical page is out of range.",
    "无法识别页码": "Could not recognize the page number",
    "无法识别目标页码。": "Could not recognize the target page number.",
    "缺少要聚焦的原文语段。": "Missing source passage to focus.",
    "未找到可聚焦的原文语段。": "No focusable source passage was found.",
    "已聚焦到引导学习语段。": "Focused the guided-study passage.",
    "请提供 annot_xref 或文本内容": "Provide annot_xref or text content.",
    "请提供 annot_xref 或文本框内容": "Provide annot_xref or text box content.",
    "AI 书签": "AI Bookmark",
    "添加书签失败，请检查页码参数。": "Failed to add bookmark. Check the page parameter.",
    "添加 EPUB 书签失败，请确认当前 EPUB 位置已加载。": "Failed to add EPUB bookmark. Make sure the current EPUB location is loaded.",
    "当前 EPUB 阅读位置尚未就绪。": "Current EPUB reading position is not ready yet.",
    "标注失败，未找到对应页码文本。": "Annotation failed. No text was found on the target page.",
    "请先在设置中配置 LLM 服务。": "Configure the LLM service in Settings first.",
    "来源跳转": "Source Jump",
    "来源文件路径无效。": "Source file path is invalid.",
    "来源书籍不在当前书库中。": "Source book is not in the current library.",
    "无法识别 EPUB 跳转锚点。": "Could not recognize the EPUB jump anchor.",
    "当前不是 EPUB 阅读模式，无法跳转锚点。": "The current reader is not in EPUB mode, so the anchor cannot be opened.",
    "目录修改预览已改为在对话区继续处理。": "TOC edit preview now continues in the chat panel.",
    "目录已写入其他文档，当前阅读区未刷新。": "The TOC was written to another document, so the current reader was not refreshed.",
    "当前未打开文档，无法刷新目录。": "No document is open, so the TOC cannot be refreshed.",
    "阅读区目录控件不可用。": "Reader TOC widget is unavailable.",
    "正在刷新目录...": "Refreshing TOC...",
    "目录已刷新": "TOC refreshed",
    "目录刷新失败": "TOC refresh failed",
    "当前未打开文档，无法预览目录修改。": "No document is open, so TOC edits cannot be previewed.",
    "目录修改已应用到文档。": "TOC edits have been applied to the document.",
    "跳转页码": "Jump to Page",
    "无法跳转": "Cannot Jump",
    "聚焦模式已开启": "Focus mode enabled",
    "聚焦模式已关闭": "Focus mode disabled",
    "主动快切已失效": "Active quick-switch expired",
    "主动快切起始点设置": "Active quick-switch start point set",
    "主动快切终点设置": "Active quick-switch end point set",
    "主动快切锚点已清空": "Active quick-switch anchors cleared",
    "仅设置起点，普通快切已禁用": "Only the start point is set; normal quick-switch is disabled",
    "没有可撤回的 AI 操作": "No AI action to undo",
    "该回答没有可关联的 AI 操作": "This response has no associated AI action",
    "该回答没有已执行的 AI 操作": "This response has no executed AI action",
    "撤回该回答的 AI 操作失败": "Failed to undo AI actions for this response",
    "已撤回上一步 AI 跳转": "Undid the previous AI jump",
    "已撤回上一步 AI 书签": "Undid the previous AI bookmark",
    "已撤回上一步 AI 标注": "Undid the previous AI annotation",
    "已撤回上一步 AI 删除标记": "Undid the previous AI mark deletion",
    "已撤回上一步 AI 文本注释更新": "Undid the previous AI text-note update",
    "已撤回上一步 AI 标记样式更新": "Undid the previous AI mark-style update",
    "已撤回上一步 AI 文本框隐藏状态": "Undid the previous AI text-box visibility change",
    "已撤回上一步 AI 文本框更新": "Undid the previous AI text-box update",
    "已撤回上一步 AI 文本框": "Undid the previous AI text box",
    "已撤回上一步 AI 删除文本框": "Undid the previous AI text-box deletion",
    "单书知识服务未初始化": "Single-book knowledge service is not initialized",
    "当前未打开书籍，无法保存知识": "No book is open, so knowledge cannot be saved",
    "暂无可保存的解释内容": "No explanation content to save",
    "自动扩展未命中": "Auto expansion found no match",
    "Ready": "Ready",
    "继续执行中...": "Resuming...",
    "向量化已暂停": "Vectorization paused",
    "倾斜校正已暂停": "Deskew paused",
    "OCR 已暂停": "OCR paused",
    "倾斜校正中...": "Deskewing...",
    "OCR 处理中...": "OCR processing...",
    "向量化处理中...": "Vectorizing...",
    "目录": "Contents",
    "书签": "Bookmarks",
    "检索": "Search",
    "输入关键词，回车搜索": "Enter keywords and press Enter",
    "搜索": "Search",
    "输入关键词开始检索": "Enter keywords to search",
    "请输入检索关键词": "Enter search keywords",
    "未找到匹配内容": "No matches found",
    "⚙ 设置": "⚙ Settings",
    "创建收纳集": "Create Collection",
    "重命名收纳集": "Rename Collection",
    "删除收纳集": "Delete Collection",
    "收纳集名称:": "Collection name:",
    "新名称:": "New name:",
    "收纳集名称已存在": "Collection name already exists",
    "取消置顶": "Unpin",
    "置顶": "Pin",
    "重命名书签": "Rename Bookmark",
    "删除书签": "Delete Bookmark",
    "当前文档缺少文字层，建议先进行 OCR": "The current document has no text layer. Run OCR first.",
    "请先打开文档": "Open a document first.",
    "当前阅读器不支持检索": "The current reader does not support search.",
    "添加快速访问": "Add Quick Access",
    "选择一本书籍:": "Choose a book:",
    "书库为空": "Library is empty",
    "请先导入书籍到书库。": "Import books to the library first.",
    "文件不存在": "File not found",
    "该快速访问书籍的本地文件已不存在，请替换槽位或重新导入该书籍。": "The local file for this quick-access book no longer exists. Replace the slot or import the book again.",
    "编辑应试档案": "Edit Exam Profile",
    "创建应试档案": "Create Exam Profile",
}

PHRASE_EN = [
    ("账号:", "Account:"),
    ("同步状态:", "Sync status:"),
    ("上次同步", "Last sync"),
    ("正在上传云端", "Uploading to cloud"),
    ("正在载入本地", "Loading local data"),
    ("正在上传云书库", "Uploading cloud library"),
    ("正在下载云书库", "Downloading cloud library"),
    ("正在处理云书库", "Processing cloud library"),
    ("主题更改将在重启应用后生效", "Theme changes will take effect after restarting the app"),
    ("是否立即重启", "Restart now"),
    ("版本：", "Version: "),
    ("构建：", "Build: "),
    ("许可证：", "License: "),
    ("服务条款", "Terms of Service"),
    ("版权信息", "Copyright"),
    ("下载页面", "Download Page"),
    ("发现新版本", "New version"),
    ("可下载并安装。", "is available to download and install."),
    ("当前已是最新版本", "You are on the latest version"),
    ("读取章节计划失败:", "Failed to load chapter plan:"),
    ("启动 Anki 练习失败:", "Failed to start Anki practice:"),
    ("刷新 Anki 练习失败:", "Failed to refresh Anki practice:"),
    ("结束 Anki 练习失败:", "Failed to finish Anki practice:"),
    ("打开 Anki 失败:", "Failed to open Anki:"),
    ("读取错题失败:", "Failed to load mistakes:"),
    ("更新错题状态失败:", "Failed to update mistake status:"),
    ("无法连接更新服务：", "Could not connect to the update service: "),
    ("检查更新失败：", "Update check failed: "),
    ("下载安装包失败：", "Installer download failed: "),
    ("无法打开文件，文件可能已被移动或删除:", "Could not open the file. It may have been moved or deleted:"),
    ("无法打开 EPUB 文件:", "Could not open EPUB file:"),
    ("无法打开文件:", "Could not open file:"),
    ("文档加载失败", "Document Load Failed"),
    ("无法启动任务。", "Could not start task."),
    ("更新文本框失败", "Failed to update text box"),
    ("删除文本框失败", "Failed to delete text box"),
    ("切换文本框隐藏状态失败", "Failed to toggle text-box visibility"),
    ("更新标记样式失败", "Failed to update mark style"),
    ("更新文本框样式失败", "Failed to update text-box style"),
    ("插入文本框失败", "Failed to insert text box"),
    ("删除标记失败", "Failed to delete mark"),
    ("添加文本注释失败:", "Failed to add text note:"),
    ("目录写入失败:", "Failed to write TOC:"),
    ("检索失败:", "Search failed:"),
    ("页码", "Page"),
    ("不在当前文档范围内。", "is outside the current document range."),
    ("读取考试档案失败:", "Failed to load exam profile:"),
    ("创建考试档案失败:", "Failed to create exam profile:"),
    ("初始化考试档案失败:", "Failed to initialize exam profile:"),
    ("保存考试档案失败:", "Failed to save exam profile:"),
    ("绑定习题分册失败:", "Failed to bind workbook:"),
    ("生成练习失败:", "Failed to generate practice:"),
    ("提交答案失败:", "Failed to submit answer:"),
    ("结束练习失败:", "Failed to finish practice:"),
    ("生成 Anki 预览失败:", "Failed to generate Anki preview:"),
    ("导出 Anki 题卡失败:", "Failed to export Anki cards:"),
    ("文件不存在:", "File not found:"),
    ("同步流程异常:", "Sync workflow error:"),
    ("导入已有向量库时出错:", "Error importing existing vector store:"),
    ("恢复云端向量库时出错:", "Error restoring cloud vector store:"),
    ("当前章节：", "Current chapter: "),
    ("EPUB 章节：", "EPUB chapter: "),
    ("点击输入页码跳转", "Click to enter page number"),
    ("第 ", "Page "),
    (" 页", ""),
    (" 条", " matches"),
    ("（", " ("),
    ("）", ")"),
]

REGEX_EN = [
    (re.compile(r"^账号:\s*(.+)$"), r"Account: \1"),
    (re.compile(r"^同步状态:\s*(.+)$"), r"Sync status: \1"),
    (re.compile(r"^上次同步\s+(.+)$"), r"Last sync \1"),
    (re.compile(r"^向量库导入\s+(\d+)\s+个，跳过\s+(\d+)\s+个$"), r"Imported \1 vector stores, skipped \2"),
    (re.compile(r"^版本：(.+?)\s+构建：(.+)$"), r"Version: \1    Build: \2"),
    (re.compile(r"^发现新版本\s+(.+)，可下载并安装。(.*)$"), r"New version \1 is available to download and install.\2"),
    (re.compile(r"^当前已是最新版本（(.+)）。$"), r"You are on the latest version (\1)."),
    (re.compile(r"^找到\s+(\d+)\s+条匹配，显示\s+(\d+)\s+条$"), r"Found \1 matches, showing \2"),
    (re.compile(r"^找到\s+(\d+)\s+条匹配，涉及\s+(\d+)\s+页$"), r"Found \1 matches across \2 pages"),
    (re.compile(r"^找到\s+(\d+)\s+条结果$"), r"Found \1 results"),
    (re.compile(r"^第\s+(\d+)\s+页\s*（(\d+)条）\s*·\s*(.*)$"), r"Page \1 (\2 matches) - \3"),
    (re.compile(r"^第\s+(\d+)\s+页\s*（(\d+)条）$"), r"Page \1 (\2 matches)"),
    (re.compile(r"^第\s+(\d+)\s+页\s*(.*)$"), r"Page \1 \2"),
    (re.compile(r"^(.+)\s+\((\d+)页\)$"), r"\1 (\2 pages)"),
    (re.compile(r"^(.+)\s*/\s*(\d+)%\s*/\s*置信\s*(\d+)%$"), r"\1 / \2% / confidence \3%"),
    (re.compile(r"^Anki 连接状态：已连接，可读取\s+(\d+)\s+个牌组。$"), r"Anki connection: connected. \1 decks available."),
    (re.compile(r"^Anki 连接状态：不可用。(.*)$"), r"Anki connection: unavailable. \1"),
    (re.compile(r"^向量化进度\s+(\d+)%$"), r"Vectorizing \1%"),
]


def normalize_language(language: str | None) -> str:
    value = str(language or "").strip().lower()
    if value in {"en", "english", "en-us", "en_us"}:
        return "en"
    if value in {"zh", "cn", "zh-cn", "zh_cn", "chinese"}:
        return "zh"
    return DEFAULT_LANGUAGE


def translate_text(text: Any, language: str | None = None) -> str:
    source = str(text or "")
    lang = normalize_language(language)
    if lang != "en" or not source.strip():
        return source

    stripped = source.strip()
    translated = TEXT_EN.get(stripped)
    if translated is None:
        for pattern, replacement in REGEX_EN:
            if pattern.search(stripped):
                translated = pattern.sub(replacement, stripped)
                break
    if translated is None:
        translated = stripped
        for old, new in PHRASE_EN:
            translated = translated.replace(old, new)
        if translated == stripped:
            translated = None

    if translated is None:
        return source
    return source.replace(stripped, translated)


def get_repository_language(repository: Any) -> str:
    try:
        settings = repository.get_style_settings()
        return normalize_language(getattr(settings, "application_language", DEFAULT_LANGUAGE))
    except Exception:
        return DEFAULT_LANGUAGE


def _is_qt_object_alive(obj: Any) -> bool:
    try:
        return obj is not None and bool(_shiboken_is_valid(obj))
    except RuntimeError:
        return False
    except Exception:
        return obj is not None


class AppI18n(QObject):
    def __init__(self, app: QApplication, repository: Any = None):
        super().__init__(app)
        self.app = app
        self.repository = repository
        self.language = get_repository_language(repository) if repository is not None else DEFAULT_LANGUAGE

    def set_language(self, language: str | None, *, persist: bool = False, force: bool = True) -> None:
        next_language = normalize_language(language)
        changed = next_language != self.language
        self.language = next_language
        if persist and self.repository is not None:
            try:
                settings = self.repository.get_style_settings()
                settings.application_language = self.language
                self.repository.save_style_settings(settings)
            except Exception:
                pass
        if force or changed:
            self.apply_all()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in {
            QEvent.Type.Show,
            QEvent.Type.LanguageChange,
            QEvent.Type.WindowTitleChange,
        }:
            if _is_qt_object_alive(watched) and isinstance(watched, QWidget):
                QTimer.singleShot(0, lambda widget=watched: self.apply_widget(widget))
        return super().eventFilter(watched, event)

    def apply_all(self) -> None:
        for widget in self.app.topLevelWidgets():
            self.apply_widget(widget)

    def _source_text(self, obj: QObject, prop_name: str, current: str) -> str:
        if not _is_qt_object_alive(obj):
            return current
        try:
            original = obj.property(prop_name)
            if isinstance(original, str) and original:
                known_values = {original, translate_text(original, "zh"), translate_text(original, "en")}
                if current in known_values:
                    return original
            obj.setProperty(prop_name, current)
        except RuntimeError:
            return current
        return current

    def _set_text(self, obj: QObject, getter: str, setter: str, prop_name: str) -> None:
        if not _is_qt_object_alive(obj):
            return
        try:
            get_fn = getattr(obj, getter, None)
            set_fn = getattr(obj, setter, None)
            if not callable(get_fn) or not callable(set_fn):
                return
            current = str(get_fn() or "")
            source = self._source_text(obj, prop_name, current)
            target = translate_text(source, self.language)
            if target != current:
                set_fn(target)
        except RuntimeError:
            return

    def apply_widget(self, widget: QWidget | None) -> None:
        if widget is None or not _is_qt_object_alive(widget):
            return
        self._apply_one_widget(widget)
        try:
            children = list(widget.findChildren(QWidget))
        except RuntimeError:
            return
        for child in children:
            self._apply_one_widget(child)

    def _apply_one_widget(self, widget: QWidget) -> None:
        if not _is_qt_object_alive(widget):
            return
        try:
            self._set_text(widget, "windowTitle", "setWindowTitle", "slicead.i18n.windowTitle")
            if isinstance(widget, QLabel):
                self._set_text(widget, "text", "setText", "slicead.i18n.text")
            if isinstance(widget, QGroupBox):
                self._set_text(widget, "title", "setTitle", "slicead.i18n.title")
            if isinstance(widget, QAbstractButton):
                self._set_text(widget, "text", "setText", "slicead.i18n.text")
            if isinstance(widget, QLineEdit):
                self._set_text(widget, "placeholderText", "setPlaceholderText", "slicead.i18n.placeholder")
            if isinstance(widget, QMenu):
                self._translate_actions(widget.actions())
            if isinstance(widget, QTabWidget):
                self._translate_tabs(widget)
            if isinstance(widget, QComboBox):
                self._translate_combo(widget)
            if isinstance(widget, QTableWidget):
                self._translate_table(widget)
            if isinstance(widget, QTreeWidget):
                self._translate_tree(widget)
            if isinstance(widget, QListWidget):
                self._translate_list(widget)
            actions = widget.actions()
            if actions:
                self._translate_actions(actions)
            tooltip = str(widget.toolTip() or "")
            if tooltip:
                source = self._source_text(widget, "slicead.i18n.tooltip", tooltip)
                widget.setToolTip(translate_text(source, self.language))
            accessible = str(widget.accessibleName() or "")
            if accessible:
                source = self._source_text(widget, "slicead.i18n.accessible", accessible)
                widget.setAccessibleName(translate_text(source, self.language))
        except RuntimeError:
            return

    def _translate_actions(self, actions: list[QAction]) -> None:
        for action in actions:
            if not _is_qt_object_alive(action):
                continue
            try:
                current = str(action.text() or "")
                if current:
                    source = self._source_text(action, "slicead.i18n.text", current)
                    action.setText(translate_text(source, self.language))
                tooltip = str(action.toolTip() or "")
                if tooltip:
                    source = self._source_text(action, "slicead.i18n.tooltip", tooltip)
                    action.setToolTip(translate_text(source, self.language))
                menu = action.menu()
                if isinstance(menu, QMenu) and _is_qt_object_alive(menu):
                    self._translate_actions(menu.actions())
            except RuntimeError:
                continue

    def _translate_combo(self, combo: QComboBox) -> None:
        originals = combo.property("slicead.i18n.items")
        current_items = [str(combo.itemText(i) or "") for i in range(combo.count())]
        if not isinstance(originals, list) or len(originals) != combo.count():
            originals = current_items
            combo.setProperty("slicead.i18n.items", originals)
        blocked = combo.blockSignals(True)
        try:
            for index, source in enumerate(originals):
                target = translate_text(source, self.language)
                if combo.itemText(index) != target:
                    combo.setItemText(index, target)
        finally:
            combo.blockSignals(blocked)

    def _translate_tabs(self, tabs: QTabWidget) -> None:
        originals = tabs.property("slicead.i18n.tabs")
        current_items = [str(tabs.tabText(i) or "") for i in range(tabs.count())]
        if not isinstance(originals, list) or len(originals) != tabs.count():
            originals = current_items
            tabs.setProperty("slicead.i18n.tabs", originals)
        for index, source in enumerate(originals):
            tabs.setTabText(index, translate_text(source, self.language))

    def _translate_tree(self, tree: QTreeWidget) -> None:
        def walk(item) -> None:
            for col in range(item.columnCount()):
                current = str(item.text(col) or "")
                if current:
                    prop = f"slicead.i18n.col.{col}"
                    original = item.data(col, ITEM_SOURCE_ROLE)
                    if not isinstance(original, str) or not original:
                        original = current
                        item.setData(col, ITEM_SOURCE_ROLE, original)
                    item.setText(col, translate_text(original, self.language))
            for idx in range(item.childCount()):
                walk(item.child(idx))

        for idx in range(tree.topLevelItemCount()):
            walk(tree.topLevelItem(idx))

    def _translate_table(self, table: QTableWidget) -> None:
        for col in range(table.columnCount()):
            item = table.horizontalHeaderItem(col)
            if item is None:
                continue
            current = str(item.text() or "")
            if not current:
                continue
            original = item.data(ITEM_SOURCE_ROLE)
            if not isinstance(original, str) or not original:
                original = current
                item.setData(ITEM_SOURCE_ROLE, original)
            item.setText(translate_text(original, self.language))

        for row in range(table.rowCount()):
            item = table.verticalHeaderItem(row)
            if item is None:
                continue
            current = str(item.text() or "")
            if not current:
                continue
            original = item.data(ITEM_SOURCE_ROLE)
            if not isinstance(original, str) or not original:
                original = current
                item.setData(ITEM_SOURCE_ROLE, original)
            item.setText(translate_text(original, self.language))

    def _translate_list(self, list_widget: QListWidget) -> None:
        for idx in range(list_widget.count()):
            item = list_widget.item(idx)
            current = str(item.text() or "")
            if not current:
                continue
            original = item.data(ITEM_SOURCE_ROLE)
            if not isinstance(original, str) or not original:
                original = current
                item.setData(ITEM_SOURCE_ROLE, original)
            item.setText(translate_text(original, self.language))


def _ensure_event_filter_installed(app: QApplication, manager: AppI18n) -> None:
    if bool(app.property(EVENT_FILTER_PROPERTY)):
        return
    app.installEventFilter(manager)
    app.setProperty(EVENT_FILTER_PROPERTY, True)


def install_app_i18n(app: QApplication | None = None, repository: Any = None) -> AppI18n | None:
    if app is None:
        app = cast(QApplication, QApplication.instance())
    if app is None:
        return None
    manager = app.property(MANAGER_PROPERTY)
    if isinstance(manager, AppI18n):
        _ensure_event_filter_installed(app, manager)
        if repository is not None:
            manager.repository = repository
            next_language = get_repository_language(repository)
            if next_language != manager.language:
                manager.set_language(next_language)
        return manager
    manager = AppI18n(app, repository)
    app.setProperty(MANAGER_PROPERTY, manager)
    _ensure_event_filter_installed(app, manager)
    manager.apply_all()
    return manager


def set_app_language(language: str | None, repository: Any = None) -> None:
    app = QApplication.instance()
    manager = install_app_i18n(app if isinstance(app, QApplication) else None, repository)
    if manager is not None:
        manager.set_language(language)


def apply_i18n_to_widget(widget: QWidget | None, repository: Any = None) -> None:
    app = QApplication.instance()
    manager = install_app_i18n(app if isinstance(app, QApplication) else None, repository)
    if manager is not None:
        manager.apply_widget(widget)
