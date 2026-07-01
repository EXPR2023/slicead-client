from PySide6.QtWidgets import QWidget, QHBoxLayout, QLabel, QPushButton
from PySide6.QtCore import Qt, QPoint

class CustomTitleBar(QWidget):
    def __init__(self, parent, show_minimize=True, show_maximize=True, show_close=True):
        super().__init__(parent)
        self.setObjectName("CustomTitleBar")
        self.setAutoFillBackground(True)
        self.old_pos = None
        self.parent_window = parent
        self._allow_maximize = bool(show_maximize)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 0, 0) # 增加左边距
        layout.setSpacing(8) # 增加控件间距

        # --- 添加应用图标 ---
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(18, 18)
        self.icon_label.setScaledContents(True)
        # 获取父窗口图标并设置
        window_icon = self.parent_window.windowIcon()
        if not window_icon.isNull():
            self.icon_label.setPixmap(window_icon.pixmap(32, 32))
        layout.addWidget(self.icon_label)

        self.title_label = QLabel(self.parent_window.windowTitle())
        self.title_label.setObjectName("TitleLabel")
        layout.addWidget(self.title_label)
        
        # 预留给状态组件的位置 (index=2)
        # layout.insertWidget(2, widget) will be used
        
        layout.addStretch()

        self.minimize_button = QPushButton(">_<")
        self.maximize_button = QPushButton("O_O")
        self.close_button = QPushButton("X_X")

        font = self.font()
        font.setPointSize(10)
        
        buttons = [self.minimize_button, self.maximize_button, self.close_button]
        for btn in buttons:
            # 增加一点宽度，防止 "O_O" 等字符显示不全
            btn.setFixedSize(55, 30)
            btn.setObjectName("WindowControlButton")
            # [Fix] 显式设置字体大小，防止 inheriting weird sizes
            btn.setFont(font)
            layout.addWidget(btn)

        self.close_button.setObjectName("CloseButton")

        self.minimize_button.clicked.connect(self.parent_window.showMinimized)
        self.maximize_button.clicked.connect(self.toggle_maximize_restore)
        self.close_button.clicked.connect(self.parent_window.close)

        self.minimize_button.setVisible(bool(show_minimize))
        self.maximize_button.setVisible(bool(show_maximize))
        self.close_button.setVisible(bool(show_close))
        
        # 初始图标设置
        if self._allow_maximize:
            self.update_maximize_button_icon(self.parent_window.isMaximized())

    def toggle_maximize_restore(self):
        window = self.window()
        state = window.windowState()
        # 兼容 WindowFullScreen 状态 (无边框窗口最大化时有时会被识别为全屏)
        if state & Qt.WindowState.WindowMaximized or state & Qt.WindowState.WindowFullScreen:
            window.setWindowState(Qt.WindowState.WindowNoState)
        else:
            window.setWindowState(Qt.WindowState.WindowMaximized)
        
        # 更新图标状态
        new_state = window.windowState()
        is_max = (new_state & Qt.WindowState.WindowMaximized) or (new_state & Qt.WindowState.WindowFullScreen)
        self.update_maximize_button_icon(is_max)

    def update_maximize_button_icon(self, is_maximized):
        if is_maximized:
            self.maximize_button.setText("•_•") 
        else:
            self.maximize_button.setText("O_O") 

    def add_status_widget(self, widget):
        """插入组件到标题和弹簧之间，并增加前置弹簧以实现居中"""
        # index 0: icon, 1: title. 
        # 原布局: [0:Icon] [1:Title] [2:Stretch] [3:Min] ...
        # 目标: [Icon] [Title] [Stretch] [Widget] [Stretch] [Min] ...

        layout = self.layout()
        if isinstance(layout, QHBoxLayout):
            layout.insertStretch(2)  # 在 Title 后插入新的弹簧
            layout.insertWidget(3, widget) # 插入 Widget

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            # Always capture press to support standard click behaviors, 
            # even if maximized. We block movement in mouseMoveEvent instead.
            self.old_pos = event.globalPosition().toPoint()
            event.accept()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._allow_maximize:
                self.toggle_maximize_restore()
                self.old_pos = None # Reset to prevent immediate drag after restore
                event.accept()

    def mouseMoveEvent(self, event):
        # Prevent dragging if maximized
        if self.parent_window.isMaximized():
            return
            
        if self.old_pos:
            delta = QPoint(event.globalPosition().toPoint() - self.old_pos)
            self.parent_window.move(self.parent_window.x() + delta.x(), self.parent_window.y() + delta.y())
            self.old_pos = event.globalPosition().toPoint()
            event.accept()

    def mouseReleaseEvent(self, event):
        self.old_pos = None
        event.accept()
