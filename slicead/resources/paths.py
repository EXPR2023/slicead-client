import sys
import os

def get_resource_path(relative_path):
    """
    获取资源的绝对路径。
    统一逻辑：
    1. 打包环境 (_MEIPASS)
    2. 开发环境 (相对于项目根目录)
    """
    try:
        # PyInstaller 打包后的临时目录
        meipass = getattr(sys, '_MEIPASS', None)
        if isinstance(meipass, str) and meipass:
            return os.path.join(meipass, relative_path)
        
        # 开发环境：定位到 slicead 包目录
        # 本文件位于: slicead/resources/paths.py
        # 向上回退 2 层: 
        # 1. resources
        # 2. slicead
        current_file = os.path.abspath(__file__)
        pkg_root = os.path.dirname(os.path.dirname(current_file))
        
        # 拼接路径
        return os.path.join(pkg_root, relative_path)
        
    except Exception as e:
        print(f"Error resolving path: {e}")
        return os.path.abspath(relative_path)
