# --- "午夜石板蓝" 全局样式表 (V5) ---
# [Fix] 所有 font-weight 必须配合 font-size，防止 Qt 把 point size 重置为 -1
MIDNIGHT_SLATE_BLUE_QSS = """
/* ... (QSS样式表) ... */
QWidget{font-family:"Segoe UI","Microsoft YaHei UI","Source Han Sans",sans-serif;font-size:10pt;background-color:#1e2127;color:#d1d5db;border:none}QMainWindow,QStackedWidget{background-color:#1e2127}QSplitter::handle{background:#3c414f}QSplitter::handle:horizontal{width:1px}QSplitter::handle:vertical{height:1px}QPushButton{background-color:#4f86f7;color:#fff;padding:8px 16px;border-radius:4px;font-size:10pt;font-weight:700}QPushButton:hover{background-color:#6b9eff}QPushButton:pressed{background-color:#3b76f0}QPushButton:disabled{background-color:#3c414f;color:#8a919f}QToolBar{background-color:#2a2e37;padding:6px;spacing:4px}QToolBar QToolButton{padding:5px;border-radius:4px;background-color:transparent;font-size:10pt}QToolBar QToolButton:hover{background-color:#3c414f}QToolBar QToolButton:pressed{background-color:#1e2127}QToolBar QToolButton:checked{background-color:#4f86f7}QListWidget,QTreeWidget{background-color:#2a2e37;border-radius:4px;padding:4px;outline:0;font-size:10pt}QListWidget::item,QTreeWidget::item{padding:10px 8px;border-radius:4px;color:#d1d5db;border-left:3px solid transparent}QListWidget::item:hover,QTreeWidget::item:hover{background-color:#3c414f}QListWidget::item:selected,QTreeWidget::item:selected{background-color:#3c414f;color:#fff;font-size:10pt;font-weight:700;border-left:3px solid #4f86f7}QTabWidget::pane{border:none}QTabWidget{font-size:10pt}QTabBar::tab{background:transparent;color:#8a919f;padding:8px 12px;border-bottom:2px solid transparent;font-size:10pt}QTabBar::tab:hover{color:#d1d5db}QTabBar::tab:selected{color:#fff;font-size:10pt;font-weight:700;border-bottom:2px solid #4f86f7}QLineEdit{background-color:#1e2127;border:1px solid #3c414f;border-radius:4px;padding:6px;color:#d1d5db;font-size:10pt}QLineEdit:focus{border:1px solid #4f86f7}QLineEdit::placeholder-text{color:#8a919f}QScrollBar:vertical,QScrollBar:horizontal{border:none;background:#2a2e37;width:12px;margin:0}QScrollBar::handle{background:#3c414f;border-radius:6px;min-height:25px}QScrollBar::handle:hover{background:#8a919f}QScrollBar::add-line,QScrollBar::sub-line{height:0;background:none}QScrollBar::add-page,QScrollBar::sub-page{background:none}QMenu{background-color:#2a2e37;border:1px solid #3c414f;padding:5px;font-size:10pt}QMenu::item{padding:8px 20px;border-radius:3px}QMenu::item:selected{background-color:#4f86f7}QDialog,QMessageBox,QInputDialog{background-color:#2a2e37;font-size:10pt}QPdfView{background-color:#525252}#CustomTitleBar{background-color:#2a2e37}#TitleLabel{color:#d1d5db;font-size:10pt;font-weight:700;padding-left:10px}#WindowControlButton{background-color:transparent;padding:0;font-size:10pt}#WindowControlButton:hover{background-color:#3c414f}#CloseButton:hover{background-color:#e81123}QToolTip{background-color:#2a2e37;color:#d1d5db;border:1px solid #3c414f;font-size:10pt}QProgressBar{font-size:10pt;border:1px solid #3c414f;color:#d1d5db;text-align:center}QProgressBar::chunk{background-color:#4f86f7}

/* 全局下拉栏样式 (QComboBox) - 双形态箭头 */
QComboBox {
    font-size: 10pt;
    background-color: #1e2127;
    border: 1px solid #3c414f;
    border-radius: 4px;
    padding: 5px 8px;
    color: #d1d5db;
    min-height: 20px;
}
QComboBox:hover {
    border: 1px solid #5c6370;
}
QComboBox:on { 
    /* 下拉打开时 */
    border-bottom-left-radius: 0;
    border-bottom-right-radius: 0;
    background-color: #2a2e37;
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 25px;
    border-left-width: 0px;
    border-top-right-radius: 4px; 
    border-bottom-right-radius: 4px;
}
/* 默认闭合状态：实心下箭头 */
QComboBox::down-arrow {
    image: none;
    width: 0px; 
    height: 0px;
    margin-right: 8px;
    
    /* 实心下三角 */
    border-left: 5px solid transparent;
    border-right: 5px solid transparent;
    border-top: 6px solid #8a919f;
    border-bottom: 0px;
}
QComboBox::down-arrow:hover {
    border-top-color: #d1d5db;
}
QComboBox::down-arrow:on {
    /* 打开状态：翻转为上箭头 */
    border-top: 0px;
    border-bottom: 6px solid #4f86f7;
    border-left: 5px solid transparent;
    border-right: 5px solid transparent;
}

QComboBox QAbstractItemView {
    font-size: 10pt;
    background-color: #2a2e37;
    border: 1px solid #3c414f;
    selection-background-color: #4f86f7;
    selection-color: #ffffff;
    outline: none;
    padding: 2px;
}
QComboBox QAbstractItemView::item {
    min-height: 24px;
    padding: 4px 8px;
}
QComboBox QAbstractItemView::item:hover {
    background-color: #3c414f;
}
"""
