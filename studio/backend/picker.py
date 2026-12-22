from pathlib import Path
import sys


def choose(initial):
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes('-topmost', True)
        root.update_idletasks()
        path = Path(initial) if initial else Path.home()
        return filedialog.askdirectory(parent=root, title='选择论文工作区', mustexist=True,
                                       initialdir=str(path if path.is_dir() else Path.home()))
    finally:
        root.destroy()


if __name__ == '__main__':
    print(choose(sys.argv[1]) or '')
