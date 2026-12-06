"""Replicant - interface. Roda na bandeja do sistema; fechar a janela NÃO desmonta a unidade."""
import sys

if "--mount" in sys.argv:                      # processo da unidade (iniciado pela própria interface)
    import core
    i = sys.argv.index("--mount")
    core.run_mount(sys.argv[i + 1], sys.argv[i + 2])
    sys.exit(0)

import json, os, queue, socket, string, subprocess, threading, webbrowser
import tkinter as tk
from tkinter import ttk

import branding as B
import core

APP_NAME, VERSION = "Replicant", "1.1"
API_URL = "https://my.telegram.org/apps"
WINFSP_URL = "https://winfsp.dev/rel/"
PORT = 47835                                   # trava de instância única (127.0.0.1)
NOWIN = 0x08000000                             # CREATE_NO_WINDOW
W = 460


def font(size, bold=False, mono=False):
    return ("Consolas" if mono else "Segoe UI", size, "bold" if bold else "normal")


# ---------------------------------------------------------------- widgets
class Btn(tk.Label):
    """Botão plano: contorno escuro; no hover (ou se for o principal) vira bloco escuro com texto claro."""
    def __init__(self, parent, text, cmd, primary=False, small=False, danger=False):
        self.cmd, self.primary, self.danger, self.enabled, self.hover = cmd, primary, danger, True, False
        super().__init__(parent, text=text, cursor="hand2", font=font(9 if small else 11, True, True),
                         padx=14, pady=3 if small else 9, bd=0, highlightthickness=1)
        self.bind("<Enter>", lambda e: self._h(True)); self.bind("<Leave>", lambda e: self._h(False))
        self.bind("<ButtonRelease-1>", self._click); self.paint()

    def _h(self, v): self.hover = v; self.paint()
    def _click(self, e):
        if self.enabled and 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height(): self.cmd()

    def paint(self):
        fg = B.ALERT if self.danger else B.DARK
        if not self.enabled:
            self.config(bg=B.TAN, fg=B.TAN_DEEP, highlightbackground=B.TAN_DEEP, cursor="arrow"); return
        filled = self.primary != self.hover                      # principal = cheio; hover inverte
        c = B.ALERT if self.danger else B.DARK
        self.config(bg=c if filled else B.TAN, fg=B.TAN if filled else fg, highlightbackground=c, cursor="hand2")

    def set(self, text=None, enabled=None):
        if text is not None: self.config(text=text)
        if enabled is not None: self.enabled = enabled
        self.paint()


def tag(parent, text):
    return tk.Label(parent, text="■  " + text, bg=B.DARK, fg=B.TAN, font=font(9, True, True), anchor="w", padx=8, pady=3)


def field(parent, var, show=None):
    box = tk.Frame(parent, bg=B.DARK, padx=1, pady=1)
    e = tk.Entry(box, textvariable=var, show=show, bd=0, relief="flat", bg=B.TAN_LIGHT, fg=B.DARK,
                 insertbackground=B.DARK, font=font(11, mono=True), highlightthickness=0,
                 disabledbackground=B.TAN_DEEP, disabledforeground=B.DARK_SOFT)
    e.pack(fill="x", ipady=5, ipadx=6); box.entry = e
    return box


def label(parent, text, color=B.DARK, size=10, bold=False, mono=False, wrap=W - 56, **kw):
    return tk.Label(parent, text=text, bg=B.TAN, fg=color, font=font(size, bold, mono), justify="left",
                    anchor="w", wraplength=wrap, **kw)


class Dialog(tk.Toplevel):
    """Caixinha no mesmo estilo do app. `buttons` = lista de textos; o resultado é o texto clicado (ou None)."""
    def __init__(self, parent, title, text, buttons, entry=None, secret=False):
        super().__init__(parent, bg=B.TAN)
        self.title(APP_NAME); self.resizable(False, False); self.result = None
        try: self.transient(parent)
        except tk.TclError: pass
        tag(self, title).pack(fill="x")
        body = tk.Frame(self, bg=B.TAN, padx=18, pady=14); body.pack(fill="both")
        label(body, text, wrap=340).pack(anchor="w")
        self.var = tk.StringVar(); self.box = None
        if entry:
            self.box = field(body, self.var, "•" if secret else None); self.box.pack(fill="x", pady=(10, 0))
        row = tk.Frame(body, bg=B.TAN); row.pack(anchor="e", pady=(14, 0))
        for i, b in enumerate(buttons):
            Btn(row, b, lambda b=b: self.done(b), primary=(i == 0), small=True, danger=(b.startswith("SAIR AGORA"))
                ).pack(side="left", padx=(6, 0))
        self.buttons = buttons
        self.bind("<Return>", lambda e: self.done(buttons[0])); self.bind("<Escape>", lambda e: self.done(None))
        self.protocol("WM_DELETE_WINDOW", lambda: self.done(None))
        self.update_idletasks()
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
            y = parent.winfo_rooty() + 80
            self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        except tk.TclError: pass
        self.grab_set()
        (self.box.entry if self.box else self).focus_force()

    def done(self, r): self.result = (r, self.var.get().strip()); self.destroy()

    def run(self):
        self.wait_window(self)
        return self.result or (None, "")


# ---------------------------------------------------------------- app
class App(tk.Tk):
    def __init__(self, hidden=False):
        super().__init__()
        core.migrate_old()
        self.title(APP_NAME); self.configure(bg=B.TAN); self.resizable(False, False)
        self.q, self.proc, self.stopping, self.quitting = queue.Queue(), None, False, False
        self.qr_cancel, self.tray, self.view, self.busy_login = False, None, None, False
        c = core.load_cfg()
        self.v = {k: tk.StringVar(value=c.get(k, d)) for k, d in
                  [("api_id", ""), ("api_hash", ""), ("label", "Replicant"), ("letter", "R")]}
        self.v["label"].trace_add("write", lambda *a: self.v["label"].set(self.v["label"].get()[:32]))
        self.auto_mount = tk.BooleanVar(value=bool(c.get("auto_mount")))
        self.auto_start = tk.BooleanVar(value=bool(c.get("auto_start")))
        self.setup_style()
        try:
            from PIL import ImageTk
            self._icon = ImageTk.PhotoImage(B.draw_icon(64)); self.iconphoto(True, self._icon)
        except Exception: pass

        self.header()
        self.body = tk.Frame(self, bg=B.TAN, padx=28); self.body.pack(fill="both", expand=True)
        self.views = {"setup": self.build_setup(), "qr": self.build_qr(), "main": self.build_main(),
                      "cfg": self.build_cfg()}
        self.show_view("main" if core.logged_in() and c.get("api_id") else "setup")

        self.protocol("WM_DELETE_WINDOW", self.hide)
        self.start_tray()
        self.after(200, self.style_titlebar)
        self.after(150, self.pump); self.after(700, self.tick)
        if hidden and self.tray: self.withdraw()
        if c.get("auto_mount") and core.logged_in(): self.after(1200, self.mount)

    # ---------- estilo ----------
    def setup_style(self):
        s = ttk.Style(self); s.theme_use("clam")
        s.configure("Y.TCombobox", fieldbackground=B.TAN_LIGHT, background=B.TAN_DEEP, foreground=B.DARK,
                    arrowcolor=B.DARK, bordercolor=B.DARK, lightcolor=B.TAN_LIGHT, darkcolor=B.TAN_LIGHT, padding=4)
        s.map("Y.TCombobox", fieldbackground=[("disabled", B.TAN_DEEP), ("readonly", B.TAN_LIGHT)],
              foreground=[("disabled", B.DARK_SOFT)], selectbackground=[("readonly", B.TAN_LIGHT)],
              selectforeground=[("readonly", B.DARK)], background=[("active", B.TAN_DEEP)])
        for k, v in [("background", B.TAN_LIGHT), ("foreground", B.DARK), ("selectBackground", B.DARK),
                     ("selectForeground", B.TAN)]:
            self.option_add(f"*TCombobox*Listbox.{k}", v)
        self.option_add("*TCombobox*Listbox.font", font(10, mono=True))

    def style_titlebar(self):
        """Barra de título escura (Windows 11); em versões antigas simplesmente não faz nada."""
        if os.name != "nt": return
        try:
            import ctypes
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            rgb = lambda h: int(h[5:7], 16) << 16 | int(h[3:5], 16) << 8 | int(h[1:3], 16)
            for attr, col in ((35, B.DARK), (36, B.TAN)):                 # fundo / texto da barra
                v = ctypes.c_int(rgb(col)); ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), 4)
        except Exception: pass

    def header(self):
        h = tk.Frame(self, bg=B.TAN, padx=28); h.pack(fill="x", pady=(22, 0))
        top = tk.Frame(h, bg=B.TAN); top.pack(fill="x")
        tk.Label(top, text="REPLICANT", bg=B.TAN, fg=B.DARK, font=font(26, True, True)).pack(side="left")
        tk.Label(top, text="■ ■ ■", bg=B.TAN, fg=B.DARK_SOFT, font=font(8, mono=True)).pack(side="right", pady=(12, 0))
        tk.Frame(h, bg=B.DARK, height=3).pack(fill="x", pady=(2, 4))
        tk.Label(h, text=f"YoRHa // UNIDADE VIRTUAL NO TELEGRAM   v{VERSION}", bg=B.TAN, fg=B.DARK_SOFT,
                 font=font(8, mono=True), anchor="w").pack(fill="x")

    def show_view(self, name):
        if name == "cfg":
            c = core.load_cfg()
            for key in self.cv_: self.cv_[key].set(str(core.cfg_int(c, key)))
            self.cfg_msg.config(text="")
        for k, f in self.views.items(): f.pack_forget()
        self.views[name].pack(fill="both", expand=True, pady=(16, 22)); self.view = name
        self.refresh(); self.update_idletasks()
        self.geometry(f"{W}x{self.winfo_reqheight()}")

    # ---------- view: entrar ----------
    def build_setup(self):
        f = tk.Frame(self.body, bg=B.TAN)
        tag(f, "01 // CHAVE DA API (grátis, 1 minuto)").pack(fill="x")
        steps = ["Clique no botão abaixo e entre com o seu número do Telegram.",
                 'Em "App title" e "Short name" escreva qualquer nome (ex.: Replicant).',
                 'Em "Platform" marque DESKTOP (não Android, nem Bot).',
                 'Clique em "Create application" e copie api_id e api_hash para cá.']
        box = tk.Frame(f, bg=B.TAN); box.pack(fill="x", pady=(10, 8))
        for i, t in enumerate(steps, 1):
            r = tk.Frame(box, bg=B.TAN); r.pack(fill="x", pady=2)
            tk.Label(r, text=str(i), bg=B.DARK, fg=B.TAN, font=font(8, True, True), width=2).pack(side="left", anchor="n", pady=2)
            label(r, t, size=9, wrap=W - 110).pack(side="left", padx=(8, 0))
        Btn(f, "ABRIR my.telegram.org/apps  »", lambda: webbrowser.open(API_URL)).pack(fill="x")
        g = tk.Frame(f, bg=B.TAN); g.pack(fill="x", pady=(12, 0)); g.columnconfigure(1, weight=1)
        label(g, "API ID", B.DARK_SOFT, 9, True, True).grid(row=0, column=0, sticky="w", padx=(0, 12), pady=3)
        field(g, self.v["api_id"]).grid(row=0, column=1, sticky="ew", pady=3)
        label(g, "API HASH", B.DARK_SOFT, 9, True, True).grid(row=1, column=0, sticky="w", padx=(0, 12), pady=3)
        field(g, self.v["api_hash"], "•").grid(row=1, column=1, sticky="ew", pady=3)
        tag(f, "02 // ENTRAR NA CONTA").pack(fill="x", pady=(16, 0))
        r = tk.Frame(f, bg=B.TAN); r.pack(fill="x", pady=(10, 0)); r.columnconfigure((0, 1), weight=1, uniform="a")
        self.b_qr = Btn(r, "QR CODE", lambda: self.login(True), primary=True)
        self.b_qr.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.b_sms = Btn(r, "CÓDIGO / SMS", lambda: self.login(False))
        self.b_sms.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        self.setup_msg = label(f, "O login fica só neste computador. Ninguém mais tem acesso.", B.DARK_SOFT, 9)
        self.setup_msg.pack(fill="x", pady=(10, 0))
        self.b_back = Btn(f, "VOLTAR", lambda: self.show_view("main"), small=True)
        return f

    def build_qr(self):
        f = tk.Frame(self.body, bg=B.TAN)
        tag(f, "ENTRAR COM QR CODE").pack(fill="x")
        label(f, "No Telegram do celular: Configurações > Dispositivos > Conectar dispositivo, e aponte a câmera.",
              wrap=W - 56).pack(fill="x", pady=(10, 10))
        self.cv = tk.Canvas(f, width=264, height=264, bg="white", highlightthickness=1, highlightbackground=B.DARK)
        self.cv.pack()
        Btn(f, "CANCELAR", self.cancel_login, small=True).pack(pady=(14, 0))
        return f

    def draw_qr(self, url):
        import qrcode
        q = qrcode.QRCode(border=2); q.add_data(url); q.make(fit=True); m = q.get_matrix()
        s = 264 // len(m); off = (264 - s * len(m)) // 2; self.cv.delete("all")
        for y, row in enumerate(m):
            for x, on in enumerate(row):
                if on: self.cv.create_rectangle(off + x * s, off + y * s, off + (x + 1) * s, off + (y + 1) * s,
                                                fill=B.DARK, width=0)

    # ---------- view: unidade ----------
    def build_main(self):
        f = tk.Frame(self.body, bg=B.TAN)
        tag(f, "STATUS").pack(fill="x")
        self.st = tk.Label(f, text="", bg=B.TAN, fg=B.DARK, font=font(18, True, True), anchor="w")
        self.st.pack(fill="x", pady=(10, 0))
        self.info = label(f, "", B.DARK_SOFT, 10); self.info.pack(fill="x", pady=(2, 0))
        self.err = label(f, "", B.ALERT, 9); self.err.pack(fill="x")
        self.warn = tk.Frame(f, bg=B.TAN, highlightthickness=1, highlightbackground=B.ALERT, padx=10, pady=8)
        label(self.warn, "Falta o WinFsp, o componente que cria a unidade no Explorer.", B.ALERT, 9, wrap=W - 90).pack(anchor="w")
        self.b_winfsp = Btn(self.warn, "INSTALAR WINFSP", self.install_winfsp, small=True, danger=True)
        self.b_winfsp.pack(anchor="w", pady=(6, 0))
        self.mb = Btn(f, "MONTAR", self.toggle, primary=True); self.mb.pack(fill="x", pady=(12, 0))
        self.ob = Btn(f, "ABRIR UNIDADE", self.open_drive); self.fb = Btn(f, "FORÇAR SAÍDA", self.force_stop, danger=True)

        tag(f, "UNIDADE").pack(fill="x", pady=(18, 0))
        g = tk.Frame(f, bg=B.TAN); g.pack(fill="x", pady=(10, 0)); g.columnconfigure(1, weight=1)
        label(g, "NOME", B.DARK_SOFT, 9, True, True).grid(row=0, column=0, sticky="w", padx=(0, 12), pady=3)
        self.f_label = field(g, self.v["label"]); self.f_label.grid(row=0, column=1, sticky="ew", pady=3)
        label(g, "LETRA", B.DARK_SOFT, 9, True, True).grid(row=1, column=0, sticky="w", padx=(0, 12), pady=3)
        free = [x for x in string.ascii_uppercase[3:] if not os.path.exists(f"{x}:\\")]
        cur = self.v["letter"].get().rstrip(":").upper() or "R"
        self.cb = ttk.Combobox(g, textvariable=self.v["letter"], width=5, style="Y.TCombobox", state="readonly",
                               font=font(11, mono=True), values=sorted(set(free + [cur])))
        self.cb.grid(row=1, column=1, sticky="w", pady=3)
        for var, text in ((self.auto_mount, "Montar sozinho ao abrir o Replicant"),
                          (self.auto_start, "Abrir junto com o Windows (fica na bandeja)")):
            tk.Checkbutton(f, text=text, variable=var, command=self.save_prefs, bg=B.TAN, fg=B.DARK, bd=0,
                           activebackground=B.TAN, activeforeground=B.DARK, selectcolor=B.TAN_LIGHT,
                           highlightthickness=0, font=font(9), anchor="w", cursor="hand2").pack(fill="x", pady=(6, 0))
        r = tk.Frame(f, bg=B.TAN); r.pack(fill="x", pady=(18, 0))
        Btn(r, "CONTA / API", lambda: self.show_view("setup"), small=True).pack(side="left")
        Btn(r, "AJUSTES", lambda: self.show_view("cfg"), small=True).pack(side="left", padx=6)
        Btn(r, "REGISTRO", self.open_log, small=True).pack(side="left")
        Btn(r, "SAIR", self.quit_app, small=True).pack(side="right")
        return f

    # ---------- view: ajustes de envio ----------
    CFG_FIELDS = [
        ("envios_paralelos", "ARQUIVOS POR VEZ",
         "Quantos arquivos sobem ao mesmo tempo. Menos = mais calmo; mais = mais rápido para arquivos grandes."),
        ("limite_por_minuto", "MENSAGENS POR MINUTO",
         "Teto de envios por minuto, somando todos os arquivos (cada arquivo, ou parte de 1,9 GB, é uma mensagem). "
         "É isto que evita o bloqueio do Telegram ao copiar milhares de arquivos pequenos."),
        ("folga_flood", "FOLGA APÓS PAUSA (segundos)",
         "Quando o Telegram manda esperar, TODOS os envios param até o fim da espera, mais esta folga de segurança."),
    ]

    def build_cfg(self):
        f = tk.Frame(self.body, bg=B.TAN)
        tag(f, "AJUSTES DE ENVIO").pack(fill="x")
        label(f, "Valem na próxima vez que você montar a unidade. Se o Telegram já bloqueou a conta, o app reduz o "
                 "ritmo sozinho e espera o tempo pedido.", B.DARK_SOFT, 9).pack(fill="x", pady=(10, 4))
        self.cv_ = {}
        c = core.load_cfg()
        for key, title, hint in self.CFG_FIELDS:
            d, lo, hi = core.LIMITS[key]
            self.cv_[key] = tk.StringVar(value=str(core.cfg_int(c, key)))
            row = tk.Frame(f, bg=B.TAN); row.pack(fill="x", pady=(10, 0))
            label(row, title, B.DARK, 9, True, True).pack(side="left")
            label(row, f"({lo} a {hi}, padrão {d})", B.DARK_SOFT, 8, mono=True).pack(side="right")
            field(f, self.cv_[key]).pack(fill="x", pady=(3, 0))
            label(f, hint, B.DARK_SOFT, 8).pack(fill="x", pady=(3, 0))
        self.cfg_msg = label(f, "", B.DARK_SOFT, 9); self.cfg_msg.pack(fill="x", pady=(12, 0))
        r = tk.Frame(f, bg=B.TAN); r.pack(fill="x", pady=(6, 0))
        Btn(r, "SALVAR", self.save_cfg_view, primary=True, small=True).pack(side="left")
        Btn(r, "PADRÃO", self.reset_cfg_view, small=True).pack(side="left", padx=6)
        Btn(r, "VOLTAR", lambda: self.show_view("main"), small=True).pack(side="right")
        return f

    def save_cfg_view(self):
        c, notes = core.load_cfg(), []
        for key, title, _ in self.CFG_FIELDS:
            d, lo, hi = core.LIMITS[key]
            try: raw = int(self.cv_[key].get().strip())
            except ValueError: raw = d; notes.append(f"{title.split(' (')[0].lower()}: valor inválido, voltou ao padrão")
            v = max(lo, min(hi, raw))
            if v != raw and not notes: notes.append(f"{title.split(' (')[0].lower()}: ajustado para {v} (limite {lo} a {hi})")
            c[key] = v; self.cv_[key].set(str(v))
        core.save_cfg(c)
        msg = "Salvo. " + ("Desmonte e monte de novo para valer." if self.proc else "Vale a partir da próxima montagem.")
        self.cfg_msg.config(text=(" ".join(notes) + " " if notes else "") + msg, fg=B.DARK)

    def reset_cfg_view(self):
        for key, _, _ in self.CFG_FIELDS: self.cv_[key].set(str(core.LIMITS[key][0]))
        self.cfg_msg.config(text="Valores padrão na tela. Clique em SALVAR para aplicar.", fg=B.DARK_SOFT)

    # ---------- configuração ----------
    def save_prefs(self):
        c = core.load_cfg()
        c.update({k: v.get().strip() for k, v in self.v.items()})
        c["letter"] = (c["letter"].rstrip(":").upper() or "R")[:1]
        c["auto_mount"], c["auto_start"] = self.auto_mount.get(), self.auto_start.get()
        core.save_cfg(c)
        if os.name == "nt":
            try: self.set_autostart(c["auto_start"])
            except Exception: pass
        return c

    @staticmethod
    def set_autostart(on):
        import winreg
        if getattr(sys, "frozen", False): cmd = f'"{sys.executable}" --hidden'
        else: cmd = f'"{sys.executable.replace("python.exe", "pythonw.exe")}" "{os.path.abspath(__file__)}" --hidden'
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                            winreg.KEY_SET_VALUE) as k:
            if on: winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try: winreg.DeleteValue(k, APP_NAME)
                except FileNotFoundError: pass

    # ---------- login ----------
    def say(self, text, err=False): self.setup_msg.config(text=text, fg=B.ALERT if err else B.DARK_SOFT)

    def ask_from_thread(self, prompt, secret=False):
        """Chamado pela thread do login: pergunta na janela e devolve a resposta."""
        done, out = threading.Event(), [""]
        def go():
            r, text = Dialog(self, "TELEGRAM", prompt, ["OK", "CANCELAR"], entry=True, secret=secret).run()
            out[0] = text if r == "OK" else ""; done.set()
        self.post(go); done.wait(); return out[0]

    def login(self, by_qr):
        if self.busy_login: return
        c = self.save_prefs()
        if not c["api_id"].isdigit() or len(c["api_hash"]) < 20:
            return self.say("Preencha o API ID (só números) e o API Hash. Veja o passo a passo acima.", True)
        self.busy_login, self.qr_cancel = True, False
        self.b_qr.set(enabled=False); self.b_sms.set(enabled=False); self.say("Conectando ao Telegram…")

        def work():
            try:
                core.login(c, self.ask_from_thread, (lambda url: self.post(lambda: self.on_qr(url))) if by_qr else None,
                           lambda: self.qr_cancel)
                self.post(self.login_ok)
            except Exception as e: self.post(lambda: self.login_fail(e))
        threading.Thread(target=work, daemon=True).start()

    def on_qr(self, url):
        if self.qr_cancel: return
        if self.view != "qr": self.show_view("qr")
        self.draw_qr(url)

    def cancel_login(self): self.qr_cancel = True

    def login_end(self): self.busy_login = False; self.b_qr.set(enabled=True); self.b_sms.set(enabled=True)

    def login_ok(self):
        self.login_end(); self.say("Pronto! Conta conectada."); self.show_view("main")

    def login_fail(self, e):
        self.login_end(); self.show_view("setup")
        m = str(e) or type(e).__name__
        if "api_id" in m.lower() or "ApiId" in type(e).__name__: m = "Chave inválida. Confira o API ID e o API Hash."
        self.say(m, True)

    # ---------- montar / desmontar ----------
    @property
    def letter(self): return (self.v["letter"].get().rstrip(":").upper() or "R")[:1]
    @property
    def mounted(self): return self.proc is not None and os.path.exists(f"{self.letter}:\\")

    def toggle(self):
        if self.proc: self.stop()
        else: self.mount()

    def mount(self):
        if self.proc or self.busy_login: return
        c = self.save_prefs()
        if not core.logged_in(): return self.show_view("setup")
        if os.name == "nt" and not core.find_winfsp(): return self.refresh()
        if os.path.exists(f"{c['letter']}:\\"):
            self.err.config(text=f"A letra {c['letter']}: já está em uso. Escolha outra."); return
        core.DATA.mkdir(parents=True, exist_ok=True)
        for f in (core.STOP, core.STATE):
            try: f.unlink()
            except OSError: pass
        label_ = c.get("label") or "Replicant"
        cmd = ([sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(__file__)]) \
            + ["--mount", c["letter"], label_]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     creationflags=NOWIN if os.name == "nt" else 0)
        self.stopping = False; self.err.config(text=""); self.refresh()

    def stop(self):
        """Desmontar com calma: espera os envios acabarem. Se demorar, o botão FORÇAR SAÍDA aparece."""
        try: core.STOP.write_text("1")
        except OSError: pass
        self.stopping = True; self.refresh()

    def force_stop(self):
        """Encerra já. O que não terminou de subir continua guardado e sobe na próxima vez que montar."""
        if not self.proc: return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], creationflags=NOWIN,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else: self.proc.kill()
        except Exception: pass

    def read_state(self):
        try: return json.loads(core.STATE.read_text("utf-8"))
        except Exception: return {}

    def open_drive(self):
        if self.mounted:
            try: os.startfile(f"{self.letter}:\\")
            except Exception: pass

    def open_log(self):
        try: os.startfile(str(core.LOG))
        except Exception: self.err.config(text="Ainda não há registro.")

    def install_winfsp(self):
        self.b_winfsp.set("INSTALANDO… (aceite o pedido de administrador)", False)
        def work():
            try:
                subprocess.run(["winget", "install", "-e", "--id", "WinFsp.WinFsp", "--accept-package-agreements",
                                "--accept-source-agreements"], creationflags=NOWIN)
            except Exception: pass
            if not core.find_winfsp(): webbrowser.open(WINFSP_URL)       # sem winget: baixa na mão
            self.post(lambda: (self.b_winfsp.set("INSTALAR WINFSP", True), self.refresh()))
        threading.Thread(target=work, daemon=True).start()

    # ---------- atualização da tela ----------
    def refresh(self):
        if self.view == "setup":
            (self.b_back.pack(anchor="w", pady=(14, 0)) if core.logged_in() else self.b_back.pack_forget())
        if self.view != "main": return
        mounted, st = self.mounted, self.read_state() if self.proc else {}
        busy, err = st.get("busy", 0), st.get("error")
        stopping = self.stopping or st.get("stopping")
        no_winfsp = os.name == "nt" and not core.find_winfsp()
        (self.warn.pack(fill="x", pady=(10, 0), before=self.mb) if no_winfsp else self.warn.pack_forget())
        for w in (self.ob, self.fb): w.pack_forget()
        locked = self.proc is not None
        self.f_label.entry.config(state="disabled" if locked else "normal"); self.cb.config(state="disabled" if locked else "readonly")
        if not self.proc:
            self.st.config(text="■ DESMONTADO", fg=B.DARK_SOFT)
            self.info.config(text="A unidade aparece no Explorer quando você montar." if core.logged_in() else "")
            self.mb.set("MONTAR", not no_winfsp)
        elif stopping:
            self.st.config(text="■ ENCERRANDO…", fg=B.DARK)
            self.info.config(text=(f"Enviando {busy} arquivo(s) para o Telegram. A unidade fecha quando terminar." if busy
                                   else "Fechando a unidade…"))
            self.mb.set("AGUARDE…", False)
            self.fb.pack(fill="x", pady=(8, 0), after=self.mb)
        elif not mounted:
            self.st.config(text="■ MONTANDO…", fg=B.DARK)
            self.info.config(text="Conectando ao Telegram. Leva alguns segundos."); self.mb.set("CANCELAR", True)
        else:
            self.st.config(text=f"■ MONTADO EM {self.letter}:", fg=B.DARK)
            self.info.config(text=st.get("note") or (f"Enviando {busy} arquivo(s) para o Telegram…" if busy else "Tudo sincronizado."))
            self.mb.set("DESMONTAR", True)
            self.ob.config(text=f"ABRIR {self.letter}:"); self.ob.pack(fill="x", pady=(8, 0), after=self.mb)
        if self.proc and err and busy: self.err.config(text=f"Falha no envio, tentando de novo: {err}")
        elif self.proc: self.err.config(text="")
        if self.proc and stopping and busy: self.fb.pack(fill="x", pady=(8, 0), after=self.mb)
        self.update_idletasks(); self.geometry(f"{W}x{self.winfo_reqheight()}")

    def tick(self):
        self.after(700, self.tick)
        if self.proc and self.proc.poll() is not None:
            code, self.proc, self.stopping = self.proc.returncode, None, False
            for f in (core.STOP, core.STATE):
                try: f.unlink()
                except OSError: pass
            if code and not self.quitting:
                try: last = [l for l in core.LOG.read_text("utf-8", "ignore").splitlines() if l.strip()][-1]
                except Exception: last = "sem detalhes (veja o REGISTRO)"
                self.err.config(text="A montagem falhou: " + last[:200])
            if self.quitting: return self.finish()
        self.refresh()

    # ---------- fila de tarefas vindas de outras threads ----------
    def post(self, fn): self.q.put(fn)

    def pump(self):
        self.after(150, self.pump)                 # reagenda antes: caixas de diálogo abrem um loop próprio
        while True:
            try: fn = self.q.get_nowait()
            except queue.Empty: return
            try: fn()
            except Exception: pass

    # ---------- bandeja ----------
    def start_tray(self):
        try:
            import pystray
            item = pystray.MenuItem
            self.tray = pystray.Icon(APP_NAME, B.draw_icon(64), APP_NAME, pystray.Menu(
                item("Abrir Replicant", lambda *a: self.post(self.show), default=True),
                item("Abrir unidade", lambda *a: self.post(self.open_drive), enabled=lambda i: self.mounted),
                item(lambda i: "Desmontar" if self.proc else "Montar", lambda *a: self.post(self.toggle)),
                pystray.Menu.SEPARATOR,
                item("Sair", lambda *a: self.post(self.quit_app))))
            self.tray.run_detached()
        except Exception: self.tray = None

    def show(self):
        self.deiconify(); self.lift(); self.focus_force()

    def hide(self):
        """Fechar a janela só esconde: a unidade continua montada e os envios continuam."""
        if not self.tray: return self.iconify()
        self.withdraw()
        c = core.load_cfg()
        if not c.get("tray_hint"):
            try: self.tray.notify("O Replicant continua rodando aqui. Clique com o botão direito no ícone para sair.", APP_NAME)
            except Exception: pass
            c["tray_hint"] = True; core.save_cfg(c)

    # ---------- sair ----------
    def quit_app(self):
        if self.quitting: return
        if not self.proc: return self.finish()
        busy = self.read_state().get("busy", 0)
        if busy:
            self.show()
            r, _ = Dialog(self, "SAIR DO REPLICANT",
                          f"Ainda há {busy} arquivo(s) subindo para o Telegram.\n\nEsperar termina tudo e fecha. "
                          "Sair agora fecha na hora; o que faltar fica guardado e sobe na próxima vez que você montar.",
                          ["ESPERAR E SAIR", "SAIR AGORA", "CANCELAR"]).run()
            if r == "SAIR AGORA": self.quitting = True; self.force_stop(); return
            if r != "ESPERAR E SAIR": return
        self.quitting = True; self.stop()

    def finish(self):
        try:
            if self.tray: self.tray.stop()
        except Exception: pass
        self.destroy()


def single_instance():
    s = socket.socket()
    try: s.bind(("127.0.0.1", PORT)); s.listen(2); return s
    except OSError:                                # já está rodando: só pede para a outra janela aparecer
        try:
            c = socket.create_connection(("127.0.0.1", PORT), 1); c.sendall(b"show"); c.close()
        except OSError: pass
        return None


if __name__ == "__main__":
    srv = single_instance()
    if srv is None: sys.exit(0)
    app = App(hidden="--hidden" in sys.argv)

    def listen():
        while True:
            try: c, _ = srv.accept(); c.close(); app.post(app.show)
            except OSError: return
    threading.Thread(target=listen, daemon=True).start()
    app.mainloop()
