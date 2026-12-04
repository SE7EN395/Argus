"""The window where the user picks their own game folders and sees which games Argus finds in them."""
import logging
import os
import threading
from tkinter import filedialog, messagebox

import customtkinter as ctk

from argus import games
from argus import ui_widgets as ui
from argus.ui_widgets import ACCENT, BG, MUTED, SURFACE_2, TEXT

log = logging.getLogger("argus")


class GameFoldersWindow(ctk.CTkToplevel):
    def __init__(self, parent, folders, save, add_profile):
        """folders: the saved list. save(list) stores it. add_profile(exe name, display name) makes a profile."""
        super().__init__(parent)
        self.title("Game folders")
        self.geometry("520x520")
        self.configure(fg_color=BG)
        self._folders = list(folders)
        self._save = save
        self._add_profile = add_profile
        self._scan = 0              # newest search; results of older ones are dropped
        self._found = None          # [(name, exe)] once a search has finished

        ctk.CTkLabel(self, text="Anything run from these folders counts as a game. Steam, EA, Epic, Ubisoft, Riot "
                               "and Xbox games are already found.", font=("Segoe UI", 12), text_color=MUTED,
                     wraplength=480, justify="left").pack(anchor="w", padx=16, pady=(14, 8))
        ctk.CTkButton(self, text="Add folder…", command=self._add, fg_color=ACCENT, hover_color="#4b7cf0",
                      height=30).pack(anchor="w", padx=16)
        self._list = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self._list.pack(fill="both", expand=True, padx=8, pady=8)
        self.transient(parent)
        self.after(200, self.lift)
        self._search()

    def _add(self):
        path = filedialog.askdirectory(title="Choose the folder your games are in", parent=self)
        if not path:
            return
        path = os.path.normpath(path)
        problem = games.folder_problem(path)
        if problem:
            messagebox.showinfo("Game folders", problem, parent=self)
            return
        if os.path.normcase(path) not in (os.path.normcase(f) for f in self._folders):
            self._folders.append(path)
            self._save(self._folders)
        self._search()

    def _remove(self, folder):
        self._folders.remove(folder)
        self._save(self._folders)
        self._search()

    def _search(self):
        """Look through the folders off the UI thread: a big library takes a few seconds."""
        self._scan += 1
        self._found = None
        self._show()
        result = []

        def work(folders):
            try:
                result.append([g for f in folders for g in games.find_games(f)])
            except Exception:
                log.exception("searching the game folders failed")
                result.append([])

        threading.Thread(target=work, args=(list(self._folders),), daemon=True).start()
        self._poll(self._scan, result)

    def _poll(self, scan, result):
        if scan != self._scan or not self.winfo_exists():
            return
        if not result:
            self.after(150, self._poll, scan, result)
            return
        self._found = result[0]
        self._show()

    def _row(self, text, button, command):
        row = ctk.CTkFrame(self._list, fg_color=SURFACE_2, corner_radius=8)
        row.pack(fill="x", pady=2)
        ui.ghost_button(row, button, command, width=90).pack(side="right", padx=8, pady=6)
        ctk.CTkLabel(row, text=text, font=("Segoe UI", 12), text_color=TEXT, anchor="w", justify="left",
                     wraplength=350).pack(side="left", fill="x", expand=True, padx=10)

    def _heading(self, text):
        ctk.CTkLabel(self._list, text=text, font=("Segoe UI Semibold", 13), text_color=TEXT, anchor="w",
                     justify="left", wraplength=470).pack(fill="x", padx=4, pady=(8, 2))

    def _show(self):
        for w in self._list.winfo_children():
            w.destroy()
        if not self._folders:
            self._heading("No folders added yet.")
            return
        self._heading("Your folders")
        for f in self._folders:
            self._row(f, "Remove", lambda f=f: self._remove(f))
        if self._found is None:
            self._heading("Searching…")
            return
        self._heading(f"Games found: {len(self._found)}. Argus can profile any of them for you.")
        for name, exe in self._found:
            self._row(f"{name}  ·  {os.path.basename(exe)}", "Add profile",
                      lambda n=name, e=exe: self._profile(n, e))

    def _profile(self, name, exe):
        self._add_profile(os.path.basename(exe), name)
        messagebox.showinfo("Game folders", f"A profile for {name} is ready in the Profiles tab.", parent=self)
