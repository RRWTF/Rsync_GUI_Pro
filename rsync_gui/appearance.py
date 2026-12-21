"""平台字体、原生主题及随容器宽度换行的说明文字。"""

from __future__ import annotations

import tkinter as tk
from tkinter import font, ttk


def configure_appearance(app):
    app.is_macos = app.tk.call("tk", "windowingsystem") == "aqua"
    style = ttk.Style(app)
    if app.is_macos:
        style.theme_use("aqua")
    app.muted_color = "systemSecondaryLabelColor" if app.is_macos else "#666666"
    app.detail_color = "systemLabelColor" if app.is_macos else "#334155"
    app.danger_color = "#e05252" if app.is_macos else "#b91c1c"
    app.body_font = font.nametofont("TkDefaultFont")
    app.mono_font = font.nametofont("TkFixedFont")
    app.title_font = app.body_font.copy()
    app.title_font.configure(size=16 if app.is_macos else 17, weight="bold")
    # Aqua's default 18px rows clip Chinese text and selection marks on Retina.
    rowheight = max(26 if app.is_macos else 23, app.body_font.metrics("linespace") + 10)
    style.configure("Treeview", rowheight=rowheight, font=app.body_font)
    style.configure("Treeview.Heading", font=app.body_font)
    style.configure("CompactNav.Treeview", font=app.mono_font,
                    rowheight=max(rowheight, app.mono_font.metrics("linespace") + 8))
    style.configure("Title.TLabel", font=app.title_font)
    style.configure("Muted.TLabel", foreground=app.muted_color)
    # Keep the Ubuntu theme's own button and tab metrics.
    if app.is_macos:
        style.configure("TButton", padding=(0, 1))
        style.configure("TNotebook.Tab", padding=(12, 2))
    preferred_width, preferred_height = (1180, 800) if app.is_macos else (1130, 830)
    width = min(preferred_width, app.winfo_screenwidth() - 80)
    height = min(preferred_height, app.winfo_screenheight() - 100)
    app.geometry(f"{width}x{height}")
    app.minsize(830, 630)


def wrapping_label(parent, **kwargs):
    """文字请求宽度不参与撑大窗口；实际换行宽度由容器决定。"""
    label = ttk.Label(parent, width=1, wraplength=1, **kwargs)

    def resize(event):
        label.configure(wraplength=max(1, event.width - 4))

    label.bind("<Configure>", resize)
    return label


def bind_settings_scroll(app, canvas):
    """只让端点列表响应其所在区域的滚轮。"""
    def scroll(event):
        widget = event.widget
        while widget is not None and widget is not canvas:
            if isinstance(widget, (tk.Text, ttk.Combobox, ttk.Treeview)):
                return
            widget = getattr(widget, "master", None)
        if widget is None or not canvas.winfo_ismapped():
            return
        bounds = canvas.bbox("all")
        if not bounds or bounds[3] <= canvas.winfo_height():
            return
        if getattr(event, "num", None) in (4, 5):
            units = -1 if event.num == 4 else 1
        elif app.is_macos:
            units = -int(event.delta)
        else:
            units = -int(event.delta / 120)
        if units:
            canvas.yview_scroll(units, "units")
            return "break"

    # A toplevel binding is scoped to this application and dies with the window.
    app.bind("<MouseWheel>", scroll, add="+")
    app.bind("<Button-4>", scroll, add="+")
    app.bind("<Button-5>", scroll, add="+")


def style_editor(editor):
    """多行文本控件不走 ttk，需单独跟随 Aqua 的系统颜色。"""
    editor.configure(font=font.nametofont("TkFixedFont"))
    if editor.tk.call("tk", "windowingsystem") == "aqua":
        editor.configure(background="systemTextBackgroundColor", foreground="systemTextColor",
                         insertbackground="systemTextColor", selectbackground="systemSelectedTextBackgroundColor",
                         selectforeground="systemSelectedTextColor", relief="flat", borderwidth=0,
                         highlightthickness=1, highlightbackground="systemSeparatorColor")
