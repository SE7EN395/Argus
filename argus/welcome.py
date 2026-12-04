"""The first-run setup window: what Argus found, a fan style and a few everyday choices.

Nothing changes until Finish. Closing or skipping leaves every setting as it is. It is shown once on a new
install, and again only from Settings.
"""
import customtkinter as ctk

from argus import capabilities
from argus import ui_widgets as ui
from argus.control_constants import MODE_AUTO, MODE_BIOS
from argus.ui_widgets import ACCENT, BG, BORDER, DIM, MUTED, SURFACE_2, TEXT, YELLOW

KEEP, HP = "keep", "hp"
# (choice, title, description, fan curve preset or None)
STYLES = (
    ("Quiet", "Quiet", "Fans stay slow longer. The laptop runs warmer.", "Quiet"),
    ("Balanced", "Balanced", "A middle way between noise and temperature.", "Balanced"),
    ("Cool", "Cool", "Fans speed up early. Cooler, and louder.", "Performance"),
    (HP, "Leave the fans to HP", "The laptop's own fan control, as without Argus.", None),
)
KEEP_STYLE = (KEEP, "Keep what I have", "Your fan mode and curves stay as they are.", None)
# (setting, switch on the Settings tab, its handler, title, description, needs permission to change the laptop)
SWITCHES = (
    ("cooler_idle", "cooler_cb", "on_cooler_cb", "Cooler idle",
     "Stops the processor boosting outside games, for a cooler, quieter desktop. Changes the Windows power plan.",
     True),
    ("heat_guard", "guard_cb", "on_guard_cb", "Heat guard",
     "Lowers the processor's top speed if it stays too hot outside games.", True),
    ("alerts_enabled", "alerts_cb", "on_alerts_cb", "Alerts",
     "Tells you when temperatures stay too high or a fan stops.", False),
    ("close_to_tray", "tray_cb", "on_tray_cb", "Keep running when the window is closed",
     "Argus stays in the system tray.", False),
)


class WelcomeWindow(ctk.CTkToplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("Welcome to Argus")
        self.geometry("540x580")
        self.resizable(False, False)
        self.configure(fg_color=BG)
        may_control = app.support.can_control()
        first_run = not app.settings.get("welcome_done")
        self.styles = STYLES if first_run else (KEEP_STYLE,) + STYLES
        self.style = ctk.StringVar(self, "Balanced" if first_run else KEEP)
        self.switches = [row for row in SWITCHES if may_control or not row[5]]
        self.values = {row[0]: ctk.BooleanVar(self, bool(app.settings.get(row[0]))) for row in self.switches}
        self.pages = ["found"] + (["fans"] if may_control else []) + ["everyday", "games"]
        self.page = 0

        self.heading = ctk.CTkLabel(self, text="", font=("Segoe UI Semibold", 20), text_color=TEXT, anchor="w")
        self.heading.pack(fill="x", padx=22, pady=(18, 4))
        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(side="bottom", fill="x", padx=22, pady=16)
        ui.ghost_button(buttons, "Skip setup", self.close, width=96).pack(side="left")
        self.next_btn = ctk.CTkButton(buttons, text="Next", command=self.forward, width=110, height=30,
                                      fg_color=ACCENT, hover_color="#4b7cf0", text_color=BG,
                                      font=("Segoe UI Semibold", 12))
        self.next_btn.pack(side="right")
        self.back_btn = ui.ghost_button(buttons, "Back", self.back, width=80)
        self.back_btn.configure(text_color_disabled=DIM)
        self.back_btn.pack(side="right", padx=(0, 8))
        self.step = ctk.CTkLabel(buttons, text="", font=("Segoe UI", 11), text_color=DIM)
        self.step.pack(side="right", padx=14)
        self.body = ctk.CTkFrame(self, fg_color="transparent")
        self.body.pack(fill="both", expand=True, padx=22)

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.transient(app)
        self.after(200, self.lift)
        self.show()

    # ---- pages ---------------------------------------------------------------
    def show(self):
        for child in self.body.winfo_children():
            child.destroy()
        getattr(self, "_page_" + self.pages[self.page])()
        last = self.page == len(self.pages) - 1
        self.next_btn.configure(text="Finish" if last else "Next")
        self.back_btn.configure(state="normal" if self.page else "disabled")
        self.step.configure(text=f"{self.page + 1} of {len(self.pages)}")

    def _text(self, text, color=MUTED, **pack):
        label = ctk.CTkLabel(self.body, text=text, font=("Segoe UI", 12), text_color=color, anchor="w",
                             justify="left", wraplength=480)
        label.pack(fill="x", **{"pady": (4, 4), **pack})
        return label

    def _box(self):
        box = ctk.CTkFrame(self.body, fg_color=SURFACE_2, corner_radius=12)
        box.pack(fill="x", pady=(6, 4))
        return box

    def _page_found(self):
        app = self.app
        self.heading.configure(text="Welcome to Argus")
        self._text("Fan and temperature control for HP Victus laptops. This is an early version, tested on one "
                   "laptop model, so keep an eye on your temperatures at first.")
        support = app.support
        box = self._box()
        ctk.CTkLabel(box, text=support.product or "Unknown PC", font=("Segoe UI Semibold", 14), text_color=TEXT,
                     anchor="w", justify="left", wraplength=450).pack(fill="x", padx=14, pady=(12, 2))
        found = "\n".join(f"{part}: {what}" for part, what in app.features.summary(support))
        ctk.CTkLabel(box, text=found, font=("Segoe UI", 12), text_color=MUTED, anchor="w", justify="left",
                     wraplength=450).pack(fill="x", padx=14, pady=(0, 12))
        if support.status == capabilities.VERIFIED:
            self._text("This model has been tested with Argus.", TEXT)
        elif support.status == capabilities.UNVERIFIED and not support.confirmed:
            self._text(support.message() + " You can allow that with the button on the Fans tab, after setup.",
                       YELLOW)
        elif support.message():
            self._text(support.message(), YELLOW)

    def _page_fans(self):
        self.heading.configure(text="Choose a fan style")
        self._text("You can change this, or draw your own curve, on the Fans tab at any time.")
        for choice, title, description, _ in self.styles:
            box = self._box()
            ctk.CTkRadioButton(box, text=title, variable=self.style, value=choice, font=("Segoe UI Semibold", 13),
                               text_color=TEXT, fg_color=ACCENT, border_color=BORDER
                               ).pack(anchor="w", padx=14, pady=(9, 0))
            ctk.CTkLabel(box, text=description, font=("Segoe UI", 11), text_color=MUTED, anchor="w", height=16
                         ).pack(fill="x", padx=44, pady=(0, 8))

    def _page_everyday(self):
        self.heading.configure(text="Everyday options")
        for key, _, _, title, description, _ in self.switches:
            box = self._box()
            ctk.CTkSwitch(box, text=title, variable=self.values[key], font=("Segoe UI Semibold", 13),
                          text_color=TEXT, progress_color=ACCENT).pack(anchor="w", padx=14, pady=(10, 0))
            ctk.CTkLabel(box, text=description, font=("Segoe UI", 11), text_color=MUTED, anchor="w",
                         justify="left", wraplength=450).pack(fill="x", padx=14, pady=(2, 10))

    def _page_games(self):
        self.heading.configure(text="Your games")
        self._text("Games from Steam, EA, Epic, Ubisoft, Riot and Xbox are found automatically. If yours are in "
                   "other folders, add them here or later on the Game tab.")
        ui.ghost_button(self.body, "Choose game folders…", self.app.on_game_folders, width=180
                        ).pack(anchor="w", pady=(8, 16))
        self._text("Argus starts with Windows and waits in the system tray. To remove it, run Uninstall.cmd from "
                   "the folder you installed it from.")

    # ---- buttons -------------------------------------------------------------
    def back(self):
        if self.page:
            self.page -= 1
            self.show()

    def forward(self):
        if self.page < len(self.pages) - 1:
            self.page += 1
            self.show()
            return
        self.apply()
        self.close()

    def apply(self):
        """Make the choices, through the same handlers the tabs use."""
        app = self.app
        if "fans" in self.pages:
            choice = self.style.get()
            preset = next((s[3] for s in self.styles if s[0] == choice), None)
            if preset:
                app.on_curve_preset(preset)             # the curve first, then the mode that uses it
                app.set_mode(MODE_AUTO)
            elif choice == HP:
                app.set_mode(MODE_BIOS)
        for key, switch, handler, *_ in self.switches:
            wanted = self.values[key].get()
            if wanted != bool(app.settings.get(key)):
                row = getattr(app, switch)
                row.select() if wanted else row.deselect()
                getattr(app, handler)()

    def close(self):
        self.app.finish_welcome()
        self.destroy()
