"""Settings window (`jarvis --settings`, or Settings in the tray menu). Plain tkinter: no extra download.

Changes are written to .env and take effect the next time Jarvis starts.
"""

from __future__ import annotations

from pathlib import Path

from jarvis import startup
from jarvis.settings_file import FIELDS, current, update_env


def open_window(env_path: Path) -> None:
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title("Jarvis settings")
    root.resizable(False, False)
    frame = ttk.Frame(root, padding=14)
    frame.grid()
    values = current(env_path)
    variables: dict[str, tk.Variable] = {}

    for row, field in enumerate(FIELDS):
        ttk.Label(frame, text=field.label).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 12))
        if field.kind == "bool":
            var: tk.Variable = tk.BooleanVar(value=values[field.key] in ("1", "true", "battery"))
            widget = ttk.Checkbutton(frame, variable=var)
        elif field.kind == "choice":
            var = tk.StringVar(value=values[field.key])
            widget = ttk.Combobox(frame, textvariable=var, values=field.choices, state="readonly", width=28)
        else:
            var = tk.StringVar(value=values[field.key])
            widget = ttk.Entry(frame, textvariable=var, width=31, show="*" if field.kind == "secret" else "")
        widget.grid(row=row, column=1, sticky="w")
        variables[field.key] = var

    start_var = tk.BooleanVar(value="off" not in startup.status())
    ttk.Label(frame, text="Start Jarvis when I sign in").grid(row=len(FIELDS), column=0, sticky="w", pady=3)
    ttk.Checkbutton(frame, variable=start_var).grid(row=len(FIELDS), column=1, sticky="w")

    def save() -> None:
        changes = {}
        for key, var in variables.items():
            value = var.get()
            changes[key] = ("1" if value else "0") if isinstance(value, bool) else str(value)
        try:
            changed = update_env(env_path, changes)
            (startup.enable if start_var.get() else startup.disable)()
        except ValueError as exc:
            messagebox.showerror("Jarvis settings", str(exc), parent=root)
            return
        note = "Saved. Restart Jarvis to apply." if changed else "Nothing changed."
        messagebox.showinfo("Jarvis settings", note, parent=root)
        root.destroy()

    buttons = ttk.Frame(frame)
    buttons.grid(row=len(FIELDS) + 1, column=0, columnspan=2, pady=(12, 0), sticky="e")
    ttk.Button(buttons, text="Cancel", command=root.destroy).grid(row=0, column=0, padx=4)
    ttk.Button(buttons, text="Save", command=save).grid(row=0, column=1)
    root.mainloop()
