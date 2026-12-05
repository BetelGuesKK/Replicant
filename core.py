"""Replicant - motor: unidade virtual do Windows (WinFsp) com os arquivos guardados num canal privado do Telegram.

Este módulo não tem janela. A interface (app.py) inicia a montagem em um processo separado, que conversa com ela
por dois arquivos na pasta de dados: `estado.json` (o processo escreve) e `parar.flag` (a interface cria).
Apagar um arquivo na unidade apaga a mensagem no Telegram de vez (não há lixeira).
"""
import asyncio, errno, json, os, queue, shutil, stat, sys, threading, time, uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def find_winfsp():
    """Caminho da DLL do WinFsp, ou None se não estiver instalado."""
    base = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)") / "WinFsp" / "bin"
    for name in ("winfsp-x64.dll", "winfsp-a64.dll", "winfsp-x86.dll"):
        if (base / name).exists(): return str(base / name)
    return None


_DLL = find_winfsp() if os.name == "nt" else None
if _DLL: os.environ.setdefault("FUSE_LIBRARY_PATH", _DLL)      # precisa vir antes de importar o fuse
try:
    from fuse import FUSE, FuseOSError, Operations
except Exception:                                               # sem WinFsp/fusepy (ex.: testes no Linux)
    FUSE = None
    class Operations: pass
    class FuseOSError(OSError):
        def __init__(self, e): super().__init__(e, os.strerror(e))

DATA = Path(os.environ.get("APPDATA") or Path.home()) / "Replicant"
OLD = Path(os.environ.get("APPDATA") or Path.home()) / "TgDrive"        # nome antigo do programa
CONFIG, INDEX, SPOOL, LOG = DATA / "config.json", DATA / "indice.json", DATA / "spool", DATA / "replicant.log"
STATE, STOP = DATA / "estado.json", DATA / "parar.flag"
SESSION = str(DATA / "sessao")
BLOCK = 1024 * 1024            # cada pedido de download (máximo aceito pelo Telegram)
PART = 1900 * 1024 * 1024      # tamanho máximo de cada mensagem (conta grátis ~2 GB)
FREE = 1 << 50                 # espaço "livre" exibido: 1 PB


def log(*a): print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)
def load_cfg():
    try: return json.loads(CONFIG.read_text("utf-8"))
    except Exception: return {}
def save_cfg(c): DATA.mkdir(parents=True, exist_ok=True); CONFIG.write_text(json.dumps(c, indent=2), "utf-8")
def logged_in(): return Path(SESSION + ".session").exists() and bool(load_cfg().get("channel"))


def migrate_old():
    """Quem já usava o TgDrive: copia login, configuração e índice para a pasta nova (a antiga fica intacta)."""
    if DATA.exists() or not OLD.exists(): return
    shutil.copytree(OLD, DATA)
    try:
        idx = json.loads(INDEX.read_text("utf-8"))
        for n in idx.values():
            if n.get("spool"): n["spool"] = n["spool"].replace(str(OLD), str(DATA))
        INDEX.write_text(json.dumps(idx), "utf-8")
    except Exception: pass


class Slice:
    """Janela [start, start+length) de um arquivo, com cara de arquivo para o Telethon (envio em partes)."""
    def __init__(self, path, start, length, name):
        self.f, self.start, self.length, self.name, self.pos = open(path, "rb"), start, length, name, 0
    def read(self, n=-1):
        n = self.length - self.pos if n is None or n < 0 else min(n, self.length - self.pos)
        self.f.seek(self.start + self.pos); b = self.f.read(max(n, 0)); self.pos += len(b); return b
    def seek(self, off, whence=0):
        self.pos = {0: off, 1: self.pos + off, 2: self.length + off}[whence]; return self.pos
    def tell(self): return self.pos
    def seekable(self): return True        # sem isto o Telethon carregaria a parte inteira na RAM
    def readable(self): return True
    def close(self): self.f.close()


class TG:
    """Cliente Telegram (conta de usuário, MTProto) rodando num loop próprio; chamadas síncronas."""
    def __init__(self, cfg):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.client, self.msgs, self.ml = self.run(self._open(cfg)), OrderedDict(), threading.Lock()

    def run(self, coro): return asyncio.run_coroutine_threadsafe(coro, self.loop).result()

    async def _open(self, cfg):
        from telethon import TelegramClient
        c = TelegramClient(SESSION, int(cfg["api_id"]), cfg["api_hash"])
        await c.connect()
        if not await c.is_user_authorized(): raise RuntimeError("Sem login: entre na conta do Telegram primeiro.")
        await c.get_dialogs()          # carrega os canais no cache de entidades
        return c

    @staticmethod
    def peer(chat):
        from telethon.tl.types import PeerChannel
        return PeerChannel(int(chat))

    def msg(self, chat, mid, fresh=False):
        with self.ml:
            m = None if fresh else self.msgs.get((chat, mid))
        if m is None:
            m = self.run(self.client.get_messages(self.peer(chat), ids=mid))
            if m is None or not m.media: raise FileNotFoundError(f"mensagem {mid} não existe mais no canal {chat}")
            with self.ml:
                self.msgs[(chat, mid)] = m
                while len(self.msgs) > 512: self.msgs.popitem(last=False)
        return m

    def block(self, chat, mid, idx):
        async def go(m):
            async for c in self.client.iter_download(m.media, offset=idx * BLOCK, limit=1,
                                                     chunk_size=BLOCK, request_size=BLOCK):
                return bytes(c)
            return b""
        try: return self.run(go(self.msg(chat, mid)))
        except Exception: return self.run(go(self.msg(chat, mid, fresh=True)))   # file_reference pode expirar

    def upload(self, path, spool, size, chat):
        n, base, parts = max(1, -(-size // PART)), os.path.basename(path), []
        for i in range(n):
            length = min(PART, size - i * PART)
            sl = Slice(spool, i * PART, length, base if n == 1 else f"{base}.{i + 1:03d}")
            try:
                m = self.run(self.client.send_file(self.peer(chat), sl, force_document=True,
                                                   caption=f"tgd|{i + 1}/{n}|{path}"[:1000]))
            finally: sl.close()
            parts.append({"chat": str(chat), "msgId": m.id, "size": length})
        return parts

    def delete(self, parts):
        by = {}
        for p in parts: by.setdefault(p["chat"], []).append(p["msgId"])
        for chat, ids in by.items(): self.run(self.client.delete_messages(self.peer(chat), ids))


class Handle:
    def __init__(self, node, writer): self.node, self.writer = node, writer


class Drive(Operations):
    """Índice {caminho: nó} em JSON. Leitura: blocos de 1 MiB baixados sob demanda (com leitura antecipada).
    Escrita: vai para uma cópia local (spool) e sobe para o Telegram em segundo plano ao fechar o arquivo.
    Um arquivo com `spool` no índice ainda não terminou de subir; se o programa fechar antes, ele continua
    na fila e sobe na próxima vez que a unidade for montada."""

    def __init__(self, tg, cfg):
        self.tg, self.cfg, self.chat = tg, cfg, cfg["channel"]
        self.lock, self.io, self.sl = threading.RLock(), threading.RLock(), threading.Lock()
        self.cache, self.pool, self.uq = OrderedDict(), ThreadPoolExecutor(6), queue.Queue()
        self.dq, self.erasing, self.err = ThreadPoolExecutor(1), 0, None      # fila de apagamentos no Telegram
        self.sp, self.fhs, self.nfh = {}, {}, 0
        SPOOL.mkdir(parents=True, exist_ok=True)
        try: self.idx = json.loads(INDEX.read_text("utf-8"))
        except Exception: self.idx = {}
        self.idx.setdefault("/", {"type": "dir", "mtime": time.time()})
        for n in self.idx.values():
            n.pop("w", None); n.pop("fails", None)
            if n.get("spool"):
                if os.path.exists(n["spool"]): self.uq.put(n)           # upload que ficou pela metade
                else: n.pop("spool")                                    # cópia local sumiu: nada a enviar
        threading.Thread(target=self.uploader, daemon=True).start()

    def busy(self):
        """Quantos arquivos ainda estão subindo (ou abertos para escrita) + apagamentos pendentes."""
        return sum(1 for n in list(self.idx.values()) if n.get("spool")) + self.erasing

    # ---------- utilidades ----------
    def save(self):
        with self.lock:
            tmp = INDEX.with_suffix(".tmp"); tmp.write_text(json.dumps(self.idx), "utf-8"); os.replace(tmp, INDEX)

    def node(self, p):
        n = self.idx.get(p)
        if n is None: raise FuseOSError(errno.ENOENT)
        return n

    def kids(self, p):
        pre = p.rstrip("/") + "/"
        return [q[len(pre):] for q in list(self.idx) if q != p and q.startswith(pre) and "/" not in q[len(pre):]]

    def path_of(self, n): return next((p for p, x in list(self.idx.items()) if x is n), None)
    def touch(self, n): n["mtime"], n["rev"], n["dirty"] = time.time(), n.get("rev", 0) + 1, True
    def newfh(self, node=None, writer=False):
        with self.lock:
            self.nfh += 1; self.fhs[self.nfh] = Handle(node, writer); return self.nfh

    def spfile(self, sp):
        with self.io:
            if sp not in self.sp: self.sp[sp] = open(sp, "r+b")
            return self.sp[sp]

    def rm_spool(self, sp):
        with self.io:
            f = self.sp.pop(sp, None)
            if f: f.close()
        try: os.remove(sp)
        except OSError: pass

    def drop(self, n, parts=None):
        """Descarta um nó/partes antigas: apaga o spool e as mensagens no Telegram (sem volta)."""
        if n.get("spool"): self.rm_spool(n["spool"]); n.pop("spool", None)
        parts = n.get("parts") if parts is None else parts
        if parts:
            with self.lock: self.erasing += 1
            self.dq.submit(self.erase, parts)

    def erase(self, parts):
        try:
            for _ in range(4):
                try: return self.tg.delete(parts)
                except Exception as e: log("falha ao apagar no Telegram:", repr(e)); time.sleep(5)
        finally:
            with self.lock: self.erasing -= 1

    # ---------- leitura ----------
    def fut(self, p, i):
        k = (p["chat"], p["msgId"], i)
        with self.lock:
            f = self.cache.get(k)
            if f is None:
                f = self.cache[k] = self.pool.submit(self.tg.block, p["chat"], p["msgId"], i)
                while len(self.cache) > 96: self.cache.popitem(last=False)
            else: self.cache.move_to_end(k)
            return f

    def read_remote(self, n, offset, size):
        size, out, base = max(0, min(size, n["size"] - offset)), [], 0
        for p in n["parts"]:
            lo, hi = max(offset, base), min(offset + size, base + p["size"])
            if lo < hi:
                first, last = (lo - base) // BLOCK, (hi - 1 - base) // BLOCK
                for i in range(last + 1, min(last + 5, (p["size"] - 1) // BLOCK + 1)): self.fut(p, i)   # leitura antecipada
                futs = [(i, self.fut(p, i)) for i in range(first, last + 1)]
                for i, f in futs:
                    try: data = f.result()
                    except Exception as e:
                        log("erro lendo bloco", p["msgId"], i, repr(e))
                        with self.lock: self.cache.pop((p["chat"], p["msgId"], i), None)
                        raise FuseOSError(errno.EIO)
                    out.append(data[max(lo - base, i * BLOCK) - i * BLOCK: min(hi - base, (i + 1) * BLOCK) - i * BLOCK])
            base += p["size"]
        return b"".join(out)

    def read(self, path, size, offset, fh):
        n = self.node(path)
        if n.get("spool"):
            f = self.spfile(n["spool"])
            with self.io: f.seek(offset); return f.read(size)
        return self.read_remote(n, offset, size)

    # ---------- escrita ----------
    def stage(self, n, hydrate=True):
        """Garante uma cópia local do arquivo (baixa o conteúdo atual, a menos que vá ser truncado)."""
        with self.sl:
            if n.get("spool"): return
            sp, off = str(SPOOL / uuid.uuid4().hex), 0
            with open(sp, "wb") as f:
                while hydrate and off < n["size"]:
                    b = self.read_remote(n, off, 8 * BLOCK)
                    if not b: break
                    f.write(b); off += len(b)
            n["spool"] = sp

    def create(self, path, mode, fi=None):
        with self.lock:
            old = self.idx.get(path)
            if old and old["type"] == "dir": raise FuseOSError(errno.EISDIR)
            if old: self.drop(old)
            sp = str(SPOOL / uuid.uuid4().hex); open(sp, "wb").close()
            n = self.idx[path] = {"type": "file", "size": 0, "mtime": time.time(), "parts": [],
                                  "spool": sp, "w": 1, "rev": 0}
        return self.newfh(n, True)

    def open(self, path, flags):
        n = self.node(path)
        if n["type"] == "dir": raise FuseOSError(errno.EISDIR)
        writer = bool(flags & (os.O_WRONLY | os.O_RDWR))
        if writer:
            with self.lock: n["w"] = n.get("w", 0) + 1
        return self.newfh(n, writer)

    def write(self, path, data, offset, fh):
        n = self.node(path)
        self.stage(n)
        f = self.spfile(n["spool"])
        with self.io:
            f.seek(offset); f.write(data); n["size"] = max(n["size"], offset + len(data))
        self.touch(n); return len(data)

    def truncate(self, path, length, fh=None):
        n = self.node(path)
        self.stage(n, hydrate=length > 0)
        f = self.spfile(n["spool"])
        with self.io: f.truncate(length)
        n["size"] = length; self.touch(n)

    def release(self, path, fh):
        h = self.fhs.pop(fh, None)
        if h and h.writer:
            with self.lock:
                h.node["w"] = max(0, h.node.get("w", 1) - 1)
                if h.node["w"] == 0 and h.node.get("spool"): self.uq.put(h.node)
        self.save(); return 0

    def uploader(self):
        while True:
            n = self.uq.get()
            try:
                sp, path = n.get("spool"), self.path_of(n)
                if not sp: continue                              # já enviado ou descartado
                if not path: self.drop(n); continue              # apagado enquanto esperava
                if n.get("w", 0) > 0: continue                   # ainda aberto; release() põe de volta na fila
                with self.io:                                    # grava no disco o que ainda está no buffer
                    f = self.sp.get(sp)
                    if f: f.flush()
                rev, size = n.get("rev", 0), n["size"]
                parts = self.tg.upload(path, sp, size, self.chat) if size else []
                with self.lock:
                    if n.get("rev", 0) != rev or n.get("w", 0) > 0:     # mudou durante o envio: refaz depois
                        if parts: self.tg.delete(parts)
                        self.uq.put(n); continue
                    old, n["parts"] = n.get("parts", []), parts
                    n.pop("spool", None); n.pop("fails", None); n["dirty"] = False
                self.err = None
                self.rm_spool(sp); self.drop(n, old); self.save()
                log("enviado:", path, f"({size} bytes, {len(parts)} parte(s))")
            except Exception as e:
                self.err = f"{type(e).__name__}: {e}"[:300]
                n["fails"] = n.get("fails", 0) + 1
                wait = min(60, 5 * n["fails"])
                log(f"falha no envio ({self.err}); nova tentativa em {wait}s")
                t = threading.Timer(wait, self.uq.put, (n,)); t.daemon = True; t.start()   # não trava a fila dos outros

    # ---------- estrutura de pastas ----------
    def getattr(self, path, fh=None):
        n = self.node(path); t = n["mtime"]
        if n["type"] == "dir": return dict(st_mode=stat.S_IFDIR | 0o777, st_nlink=2, st_ctime=t, st_mtime=t, st_atime=t)
        return dict(st_mode=stat.S_IFREG | 0o666, st_nlink=1, st_size=n["size"], st_ctime=t, st_mtime=t, st_atime=t)

    def readdir(self, path, fh): return [".", ".."] + self.kids(path)
    def statfs(self, path):
        b = FREE // 4096
        return dict(f_bsize=4096, f_frsize=4096, f_blocks=b, f_bfree=b, f_bavail=b, f_files=1 << 30, f_ffree=1 << 30)

    def mkdir(self, path, mode):
        with self.lock:
            if path in self.idx: raise FuseOSError(errno.EEXIST)
            self.idx[path] = {"type": "dir", "mtime": time.time()}
        self.save()

    def rmdir(self, path):
        with self.lock:
            self.node(path)
            if self.kids(path): raise FuseOSError(errno.ENOTEMPTY)
            del self.idx[path]
        self.save()

    def unlink(self, path):
        with self.lock: n = self.node(path); del self.idx[path]
        self.drop(n); self.save()

    def rename(self, old, new):
        with self.lock:
            self.node(old)
            if new in self.idx and self.idx[new]["type"] == "file": self.drop(self.idx.pop(new))
            for p in [p for p in self.idx if p == old or p.startswith(old + "/")]:
                self.idx[new + p[len(old):]] = self.idx.pop(p)
        self.save()

    def utimens(self, path, times=None):
        n = self.node(path)
        if times: n["mtime"] = times[1]
        return 0
    def chmod(self, path, mode): return 0
    def chown(self, path, uid, gid): return 0
    def flush(self, path, fh): return 0
    def fsync(self, path, datasync, fh): return 0


# ---------- login ----------
async def _qr_flow(c, on_qr, cancelled, ask):
    from telethon import errors
    q = await c.qr_login()
    while True:
        on_qr(q.url)
        w = asyncio.ensure_future(q.wait(timeout=25))
        while not w.done():
            if cancelled(): w.cancel(); raise RuntimeError("Login cancelado.")
            await asyncio.sleep(0.2)
        try: w.result(); return
        except asyncio.TimeoutError: await q.recreate()                      # o QR expira em ~30 s
        except errors.SessionPasswordNeededError:
            await c.sign_in(password=ask("Senha da verificação em duas etapas:", True)); return


def login(cfg, ask, on_qr=None, cancelled=lambda: False):
    """Roda em uma thread. ask(pergunta, secreto=False) -> texto; on_qr(url) mostra o QR (se for None, login por código).
    Cria o canal privado se ainda não existir."""
    from telethon import TelegramClient, errors
    from telethon.tl.functions.channels import CreateChannelRequest
    DATA.mkdir(parents=True, exist_ok=True)
    async def go():
        c = TelegramClient(SESSION, int(cfg["api_id"]), cfg["api_hash"])
        await c.connect()
        try:
            if not await c.is_user_authorized() and on_qr: await _qr_flow(c, on_qr, cancelled, ask)
            if not await c.is_user_authorized():
                phone = ask("Telefone com DDI (ex.: +5585999999999):")
                if not phone: raise RuntimeError("Login cancelado.")
                await c.send_code_request(phone)
                code = ask("Código que chegou no Telegram:")
                if not code: raise RuntimeError("Login cancelado.")
                try: await c.sign_in(phone, code)
                except errors.SessionPasswordNeededError:
                    await c.sign_in(password=ask("Senha da verificação em duas etapas:", True))
            if not cfg.get("channel"):
                r = await c(CreateChannelRequest(title="Replicant", about="Armazenamento do Replicant", broadcast=True))
                cfg["channel"] = str(r.chats[0].id)
        finally: await c.disconnect()
    asyncio.run(go()); save_cfg(cfg)


# ---------- montagem (roda em processo próprio) ----------
def _write_state(**kw):
    try:
        tmp = STATE.with_suffix(".tmp"); tmp.write_text(json.dumps(kw), "utf-8"); os.replace(tmp, STATE)
    except OSError: pass


def run_mount(letter, label):
    DATA.mkdir(parents=True, exist_ok=True)
    sys.stderr = open(LOG, "w", encoding="utf-8", buffering=1)      # o app sem console não tem stderr: grava no registro
    try: _mount(letter, label)
    except SystemExit: raise
    except BaseException:
        import traceback; traceback.print_exc(); log("A montagem falhou."); sys.exit(1)


def _mount(letter, label):
    if FUSE is None: sys.exit("WinFsp não encontrado. Instale o WinFsp (https://winfsp.dev/rel/) e tente de novo.")
    for f in (STOP, STATE):
        try: f.unlink()
        except OSError: pass
    cfg = load_cfg()
    drive = Drive(TG(cfg), cfg)

    def control():
        """Atualiza o estado a cada segundo; ao ver `parar.flag`, espera os envios acabarem e encerra."""
        stopping = False
        while True:
            stopping = stopping or STOP.exists()
            busy = drive.busy()
            _write_state(pid=os.getpid(), busy=busy, error=drive.err, stopping=stopping, t=time.time())
            if stopping and busy == 0:
                drive.save(); os._exit(0)
            time.sleep(1)
    threading.Thread(target=control, daemon=True).start()

    label = label.replace(",", " ")[:32]                      # limite de 32 caracteres do WinFsp
    base = dict(foreground=True, fsname="Replicant", uid=-1, gid=-1, umask=0)
    try: FUSE(drive, f"{letter}:", volname=label, **base)
    except RuntimeError:
        log("montagem com nome falhou; tentando sem o nome do volume")
        FUSE(drive, f"{letter}:", **base)
    drive.save()                                              # unidade ejetada por fora: o que faltar sobe na próxima vez
