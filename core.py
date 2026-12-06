"""Replicant - motor: unidade virtual do Windows (WinFsp) com os arquivos guardados num canal privado do Telegram.

Este módulo não tem janela. A interface (app.py) inicia a montagem em um processo separado, que conversa com ela
por dois arquivos na pasta de dados: `estado.json` (o processo escreve) e `parar.flag` (a interface cria).
Apagar um arquivo na unidade apaga a mensagem no Telegram de vez (não há lixeira).
"""
import asyncio, errno, json, os, queue, random, shutil, stat, sys, threading, time, uuid
import concurrent.futures as cf
from collections import OrderedDict, deque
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
RESERVE = 1 << 30              # folga mínima no disco do spool (o login do Telegram também precisa gravar lá)
UPLOADERS = 3                  # arquivos enviados ao mesmo tempo (mude com "envios_paralelos" no config.json)
STALL = 300                    # segundos sem NENHUM byte andando = conexão travada: cancela e tenta de novo
WAIT_MAX = 1800                # a escrita só falha por falta de espaço se nada subir por 30 min seguidos
BLOCK_TRIES = 5                # tentativas para baixar cada bloco de 1 MiB
RATE = 20                      # mensagens enviadas por minuto, somando todos os envios (mude com "limite_por_minuto")
FLOOD_EXTRA = 30               # segundos a mais de folga depois que o Telegram manda esperar (mude com "folga_flood")
# padrão, mínimo e máximo de cada ajuste numérico do config.json (a tela AJUSTES usa esta mesma tabela)
LIMITS = {"envios_paralelos": (UPLOADERS, 1, 6), "limite_por_minuto": (RATE, 1, 120), "folga_flood": (FLOOD_EXTRA, 0, 600)}


def cfg_int(cfg, key):
    """Lê um ajuste numérico do config, dentro dos limites; valor ausente ou inválido vira o padrão."""
    d, lo, hi = LIMITS[key]
    try: return max(lo, min(hi, int(cfg.get(key, d))))
    except (TypeError, ValueError): return d
MAX_OPEN = 200                 # no máximo este tanto de cópias locais (spool) abertas ao mesmo tempo; as mais antigas são
                               # fechadas e reabertas quando precisar (evita "Too many open files" com milhares de arquivos)


def raise_fd_limit(n=8192):
    """Sobe o limite de arquivos abertos do runtime C do Windows (o padrão é baixo e dá Errno 24)."""
    if os.name != "nt": return
    import ctypes
    for dll in ("ucrtbase", "msvcrt"):                         # o Python moderno usa o ucrtbase
        try: ctypes.cdll.LoadLibrary(dll)._setmaxstdio(n)
        except Exception: pass


raise_fd_limit()


def log(*a):
    try: print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)
    except Exception: pass                                     # disco cheio: o registro não pode derrubar o programa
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
        self.rl = threading.Lock()
        self.alive = time.time()       # última vez que algum byte andou (serve para saber se o envio está travado)
        self.fl, self.sent, self.pause_until = threading.Lock(), deque(), 0.0   # limitador de envios (vale p/ todos juntos)
        self.rate, self.extra = cfg_int(cfg, "limite_por_minuto"), cfg_int(cfg, "folga_flood")
        self.client, self.msgs, self.ml = self.run(self._open(cfg)), OrderedDict(), threading.Lock()

    def run(self, coro, timeout=None):
        """Roda uma tarefa no loop do Telegram e espera. Com `timeout`, cancela e dá erro se o Telegram não responder."""
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        done, _ = cf.wait([fut], timeout=timeout)
        if not done:
            fut.cancel(); raise TimeoutError("o Telegram não respondeu a tempo")
        return fut.result()

    def reconnect(self):
        with self.rl:
            try:
                if not self.client.is_connected():
                    log("reconectando ao Telegram…"); self.run(self.client.connect(), timeout=60)
            except Exception as e: log("reconexão falhou:", repr(e))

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
            m = self.run(self.client.get_messages(self.peer(chat), ids=mid), timeout=60)
            if m is None or not m.media: raise FileNotFoundError(f"mensagem {mid} não existe mais no canal {chat}")
            with self.ml:
                self.msgs[(chat, mid)] = m
                while len(self.msgs) > 512: self.msgs.popitem(last=False)
        return m

    def block(self, chat, mid, idx, size):
        """Baixa o bloco `idx` (1 MiB) de uma parte de `size` bytes. Tenta de novo se falhar ou vier incompleto."""
        want = min(BLOCK, size - idx * BLOCK)
        async def go(m):
            async for c in self.client.iter_download(m.media, offset=idx * BLOCK, limit=1,
                                                     chunk_size=BLOCK, request_size=BLOCK):
                return bytes(c)
            return b""
        err = None
        for t in range(BLOCK_TRIES):
            try:
                data = self.run(go(self.msg(chat, mid, fresh=t > 0)), timeout=120)   # fresh: file_reference pode expirar
                if len(data) == want: return data
                err = IOError(f"bloco {idx} veio com {len(data)} bytes em vez de {want}")
            except FileNotFoundError: raise
            except Exception as e: err = e
            log(f"erro baixando bloco {idx} da mensagem {mid} (tentativa {t + 1}/{BLOCK_TRIES}):", repr(err))
            if t: self.reconnect()
            time.sleep(min(2 ** t, 15))
        raise err

    def check(self, chat, mid, size):
        """Confere no Telegram que a mensagem ainda existe e que o arquivo dela tem exatamente `size` bytes."""
        try:
            m = self.run(self.client.get_messages(self.peer(chat), ids=mid), timeout=60)
            return bool(m and m.media and m.file and m.file.size == size)
        except Exception: return False

    def wait_turn(self):
        """Espera a vez de enviar uma mensagem: respeita a pausa pedida pelo Telegram e o limite por minuto.
        Vale para todos os envios juntos, então muitos arquivos pequenos não estouram o limite da conta."""
        while True:
            with self.fl:
                now = time.time()
                if now >= self.pause_until:
                    while self.sent and now - self.sent[0] >= 60: self.sent.popleft()
                    if len(self.sent) < self.rate:
                        self.sent.append(now); return
                    wait = self.sent[0] + 60 - now
                else: wait = self.pause_until - now
            time.sleep(min(max(wait, 0.2), 5))

    def flood(self, secs):
        """O Telegram mandou esperar `secs` segundos: para TODOS os envios até lá (+ folga) e, se for um aviso novo,
        diminui o ritmo em 25% (até o mínimo de 5 por minuto) para não repetir."""
        with self.fl:
            now = time.time()
            if now >= self.pause_until:
                self.rate = max(min(self.rate, 5), int(self.rate * 0.75))
                log(f"O Telegram pediu pausa de {secs}s: todos os envios param até lá; ritmo reduzido para {self.rate}/min")
            self.pause_until = max(self.pause_until, now + secs + self.extra)

    def _send(self, chat, sl, caption):
        """Envia uma parte. Se nenhum byte andar por STALL segundos, cancela (conexão travada) e dá erro."""
        self.wait_turn()
        st = {"t": time.time()}
        def cb(sent, total): st["t"] = self.alive = time.time()
        fut = asyncio.run_coroutine_threadsafe(
            self.client.send_file(self.peer(chat), sl, force_document=True, caption=caption, progress_callback=cb), self.loop)
        while True:
            done, _ = cf.wait([fut], timeout=5)
            if done: return fut.result()
            if time.time() - st["t"] > STALL:
                fut.cancel(); raise TimeoutError(f"envio travado: nenhum byte andou em {STALL // 60} minutos")

    def upload(self, path, spool, size, chat, prev=(), on_part=None):
        """Envia o arquivo em partes e CONFERE cada uma no Telegram (tamanho exato). `prev`: partes que já subiram
        inteiras numa tentativa anterior (não são reenviadas). `on_part(partes_até_agora)` guarda o progresso."""
        n, base, parts = max(1, -(-size // PART)), os.path.basename(path), []
        for i in range(n):
            length = min(PART, size - i * PART)
            old = prev[i] if i < len(prev) else None
            if old and old["size"] == length and str(old["chat"]) == str(chat) and self.check(chat, old["msgId"], length):
                parts.append(old); continue                          # esta parte já está lá, inteira
            sl = Slice(spool, i * PART, length, base if n == 1 else f"{base}.{i + 1:03d}")
            try: m = self._send(chat, sl, f"tgd|{i + 1}/{n}|{path}"[:1000])
            finally: sl.close()
            got = getattr(getattr(m, "file", None), "size", None)
            if got != length:                                        # chegou incompleta: apaga e deixa tentar de novo
                try: self.run(self.client.delete_messages(self.peer(chat), [m.id]), timeout=60)
                except Exception: pass
                raise IOError(f"a parte {i + 1}/{n} chegou com {got} bytes em vez de {length}")
            parts.append({"chat": str(chat), "msgId": m.id, "size": length})
            self.alive = time.time()
            if on_part: on_part(list(parts))
        return parts

    def delete(self, parts):
        by = {}
        for p in parts: by.setdefault(p["chat"], []).append(p["msgId"])
        for chat, ids in by.items(): self.run(self.client.delete_messages(self.peer(chat), ids), timeout=120)


class Handle:
    def __init__(self, node, writer): self.node, self.writer = node, writer


class Drive(Operations):
    """Índice {caminho: nó} em JSON. Leitura: blocos de 1 MiB baixados sob demanda (com leitura antecipada).
    Escrita: vai para uma cópia local (spool) e sobe para o Telegram em segundo plano ao fechar o arquivo.
    Um arquivo com `spool` no índice ainda não terminou de subir; se o programa fechar antes, ele continua
    na fila e sobe na próxima vez que a unidade for montada.

    Robustez: cada parte enviada é conferida no Telegram (tamanho exato); se um envio falha, tenta de novo sem
    reenviar o que já subiu; a cópia local só é apagada depois que o índice novo está gravado no disco."""

    def __init__(self, tg, cfg):
        self.tg, self.cfg, self.chat = tg, cfg, cfg["channel"]
        self.lock, self.io, self.sl, self.wl = threading.RLock(), threading.RLock(), threading.Lock(), threading.Lock()
        self.cache, self.pool, self.uq = OrderedDict(), ThreadPoolExecutor(6), queue.Queue()
        self.dq, self.erasing, self.err = ThreadPoolExecutor(1), 0, None      # fila de apagamentos no Telegram
        self.sp, self.fhs, self.nfh = {}, {}, 0
        self.inflight, self.later, self.sv, self.last_bak, self.waiting = set(), [], False, 0.0, 0
        SPOOL.mkdir(parents=True, exist_ok=True)
        self.idx, self.idx_ok = self.load_index()
        self.idx.setdefault("/", {"type": "dir", "mtime": time.time()})
        for n in self.idx.values():
            n.pop("w", None); n.pop("fails", None)
            if n.get("spool"):
                if os.path.exists(n["spool"]): self.uq.put(n)           # upload que ficou pela metade
                else: n.pop("spool")                                    # cópia local sumiu: nada a enviar
        for p in [p for p, n in self.idx.items()                        # arquivo sem conteúdo em lugar nenhum: tira da lista,
                  if n.get("type") == "file" and n.get("size") and not n.get("parts") and not n.get("spool")]:
            log("arquivo perdido (a cópia local sumiu antes de subir):", p)     # senão ele "existiria" vazio
            self.forget((self.idx.pop(p).get("done") or {}).get("parts"))
        if self.idx_ok: self.clean_spool()
        for _ in range(cfg_int(cfg, "envios_paralelos")):
            threading.Thread(target=self.uploader, daemon=True).start()
        threading.Thread(target=self.saver, daemon=True).start()

    def busy(self):
        """Quantos arquivos ainda estão subindo (ou abertos para escrita) + apagamentos pendentes."""
        return sum(1 for n in list(self.idx.values()) if n.get("spool")) + self.erasing

    # ---------- índice (gravado no máximo 1x por segundo, com cópia de segurança) ----------
    def load_index(self):
        for f in (INDEX, INDEX.with_suffix(".bak")):
            try:
                idx = json.loads(f.read_text("utf-8"))
                if f != INDEX: log("índice principal ilegível; usando a cópia de segurança")
                return idx, True
            except FileNotFoundError: continue
            except Exception as e: log("índice ilegível:", f.name, repr(e))
        return {}, not INDEX.exists()

    def clean_spool(self):
        """Apaga do spool o que nenhum arquivo do índice usa (sobras de apagamentos que falharam)."""
        keep = {os.path.basename(n["spool"]) for n in self.idx.values() if n.get("spool")}
        try:
            for f in SPOOL.iterdir():
                if f.is_file() and f.name not in keep:
                    try: f.unlink(); log("sobra do spool apagada:", f.name)
                    except OSError: pass
        except OSError: pass

    def save(self): self.sv = True                                      # o saver grava logo em seguida

    def saver(self):
        while True:
            time.sleep(1)
            if self.sv or self.later:
                try: self.save_now()
                except Exception as e: log("erro no saver:", repr(e))

    def save_now(self):
        """Grava o índice agora. Só DEPOIS disso apaga as cópias locais e as mensagens antigas do Telegram que
        já não fazem falta, assim uma queda no meio nunca deixa o índice apontando para algo que sumiu."""
        with self.wl:
            self.sv = False
            with self.lock: later, self.later = self.later, []
            try:
                with self.lock: data = json.dumps(self.idx)
                tmp = INDEX.with_suffix(".tmp"); tmp.write_text(data, "utf-8")
                if INDEX.exists() and time.time() - self.last_bak > 120:
                    try: shutil.copyfile(INDEX, INDEX.with_suffix(".bak")); self.last_bak = time.time()
                    except OSError: pass
                os.replace(tmp, INDEX)
            except Exception as e:
                log("falha ao gravar o índice (tento de novo já já):", repr(e))
                self.sv = True
                with self.lock: self.later = later + self.later
                return False
            for item in later:
                if item[0] == "rm":
                    if not self.rm_spool(item[1]) and item[2] < 600:      # arquivo preso (antivírus?): tenta de novo
                        with self.lock: self.later.append(("rm", item[1], item[2] + 1))
                else: self.forget(item[1])
            return True

    # ---------- utilidades ----------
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
        """Handle da cópia local. Guarda no máximo MAX_OPEN abertos: os mais antigos são fechados (o conteúdo vai
        para o disco) e reabertos sob demanda. Quem usa o handle deve segurar self.io durante o uso."""
        with self.io:
            f = self.sp.get(sp)
            if f is not None and not f.closed:
                self.sp[sp] = self.sp.pop(sp)                  # vira o mais recente
                return f
            self.sp.pop(sp, None)
            while len(self.sp) >= MAX_OPEN:
                try: self.sp.pop(next(iter(self.sp))).close()
                except Exception: pass
            f = self.sp[sp] = open(sp, "r+b")
            return f

    def reopen(self, sp):
        """Fecha o handle guardado do spool para reabrir limpo na próxima vez (depois de um erro de disco)."""
        with self.io:
            f = self.sp.pop(sp, None)
            if f:
                try: f.close()
                except Exception: pass

    def rm_spool(self, sp):
        self.reopen(sp)
        for _ in range(3):
            try: os.remove(sp); return True
            except FileNotFoundError: return True
            except OSError: time.sleep(0.3)
        log("não consegui apagar agora:", sp)
        return False

    def drop(self, n, parts=None):
        """Descarta um nó: marca como apagado e agenda a limpeza da cópia local e das mensagens no Telegram
        (sem volta) para depois que o índice for gravado."""
        n["gone"] = True
        sp = n.pop("spool", None)
        parts = (n.get("parts") or []) + ((n.get("done") or {}).get("parts") or []) if parts is None else parts
        with self.lock:
            if sp: self.later.append(("rm", sp, 0))
            if parts: self.later.append(("erase", parts))
        self.save()

    def forget(self, parts):
        """Apaga mensagens do Telegram em segundo plano."""
        if not parts: return
        with self.lock: self.erasing += 1
        self.dq.submit(self.erase, parts)

    def erase(self, parts):
        try:
            for _ in range(6):
                try: return self.tg.delete(parts)
                except Exception as e:
                    log("falha ao apagar no Telegram:", repr(e))
                    secs = getattr(e, "seconds", None)
                    if isinstance(secs, int) and secs > 0:                  # FloodWait: espera o que o Telegram mandou
                        self.tg.flood(secs); time.sleep(min(secs + self.tg.extra, 3600)); continue
                    self.tg.reconnect(); time.sleep(5)
        finally:
            with self.lock: self.erasing -= 1

    # ---------- leitura ----------
    def fut(self, p, i):
        k = (p["chat"], p["msgId"], i)
        with self.lock:
            f = self.cache.get(k)
            if f is None:
                f = self.cache[k] = self.pool.submit(self.tg.block, p["chat"], p["msgId"], i, p["size"])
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
            with self.io:
                f = self.spfile(n["spool"]); f.seek(offset); return f.read(size)
        return self.read_remote(n, offset, size)

    # ---------- escrita ----------
    def room(self, need):
        """Freio: o spool fica no disco do PC. Se estiver quase cheio, espera os envios liberarem espaço (pode
        demorar horas, sem problema, desde que os envios estejam andando). Só devolve 'sem espaço' se não há nada
        para liberar, ou se nenhum byte andou em WAIT_MAX segundos."""
        if shutil.disk_usage(SPOOL).free >= RESERVE + need: return
        t0 = time.time()
        with self.lock: self.waiting += 1
        try:
            while shutil.disk_usage(SPOOL).free < RESERVE + need:
                draining = any(n.get("spool") and n.get("w", 0) == 0 for n in list(self.idx.values()))
                moved = max(t0, getattr(self.tg, "alive", 0))
                if not draining or time.time() - moved > WAIT_MAX:
                    log("sem espaço no disco do spool; recusando a escrita")
                    raise FuseOSError(errno.ENOSPC)
                time.sleep(1)
        finally:
            with self.lock: self.waiting -= 1

    def stage(self, n, hydrate=True):
        """Garante uma cópia local do arquivo (baixa o conteúdo atual, a menos que vá ser truncado)."""
        with self.sl:
            if n.get("spool"): return
            sp, off = str(SPOOL / uuid.uuid4().hex), 0
            try:
                with open(sp, "wb") as f:
                    while hydrate and off < n["size"]:
                        b = self.read_remote(n, off, 8 * BLOCK)
                        if not b: break
                        f.write(b); off += len(b)
            except BaseException:
                try: os.remove(sp)
                except OSError: pass
                raise
            n["spool"] = sp

    def create(self, path, mode, fi=None):
        with self.lock:
            old = self.idx.get(path)
            if old and old["type"] == "dir": raise FuseOSError(errno.EISDIR)
            if old: self.drop(old)
            sp = str(SPOOL / uuid.uuid4().hex)
            for t in range(5):                                          # antivírus/indexador podem travar por instantes
                try: open(sp, "wb").close(); break
                except OSError as e:
                    log(f"erro criando cópia local ({e!r}); tentativa {t + 1}/5")
                    if t == 4: raise FuseOSError(errno.ENOSPC if e.errno == errno.ENOSPC else errno.EIO)
                    time.sleep(1 + t)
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
        for t in range(6):                                              # erro de gravação: espera e tenta de novo
            try:
                self.room(len(data) + (0 if n.get("spool") else n["size"]))
                self.stage(n)
                with self.io:
                    f = self.spfile(n["spool"])
                    f.seek(offset); f.write(data); n["size"] = max(n["size"], offset + len(data))
                break
            except FuseOSError: raise
            except OSError as e:
                log(f"erro gravando no spool ({e!r}); tentativa {t + 1}/6")
                if n.get("spool"): self.reopen(n["spool"])
                if t == 5: raise FuseOSError(errno.ENOSPC if e.errno == errno.ENOSPC else errno.EIO)
                time.sleep(min(2 ** t, 10))
        self.touch(n); return len(data)

    def truncate(self, path, length, fh=None):
        n = self.node(path)
        cur = n["size"]
        need = (0 if n.get("spool") or length == 0 else cur) + max(0, length - cur)
        if need: self.room(need)                                        # pré-alocar (Steam faz isso) também usa disco
        self.stage(n, hydrate=length > 0)
        with self.io:
            f = self.spfile(n["spool"]); f.truncate(length)
        n["size"] = length; self.touch(n)

    def release(self, path, fh):
        h = self.fhs.pop(fh, None)
        if h and h.writer:
            with self.lock:
                h.node["w"] = max(0, h.node.get("w", 1) - 1)
                if h.node["w"] == 0 and h.node.get("spool"): self.uq.put(h.node)
        self.save(); return 0

    # ---------- envio ----------
    def push(self, n):
        """Sobe um arquivo. Devolve 'ok' (terminou ou nada a fazer), 'open' (ainda aberto) ou 'again' (mudou no meio)."""
        sp, path = n.get("spool"), self.path_of(n)
        if not sp: return "ok"                                          # já enviado ou descartado
        if not path: self.drop(n); return "ok"                          # apagado enquanto esperava
        if n.get("w", 0) > 0: return "open"                             # ainda aberto; release() põe de volta na fila
        rev, size = n.get("rev", 0), n["size"]
        with self.io:                                                   # grava no disco o que ainda está no buffer
            f = self.spfile(sp); f.flush()
            if os.path.getsize(sp) < size: f.truncate(size)             # cópia curta: completa com zeros (como um "buraco")
        done = n.get("done") or {}
        prev = done.get("parts", []) if (done.get("rev"), done.get("size")) == (rev, size) else []
        def keep(parts): n["done"] = {"rev": rev, "size": size, "parts": parts}; self.save()
        parts = self.tg.upload(path, sp, size, self.chat, prev, keep) if size else []
        stale = [p for p in done.get("parts", []) if p not in parts]    # partes de tentativas velhas que não serviram
        with self.lock:
            if n.get("gone") or n.get("rev", 0) != rev or n.get("w", 0) > 0:   # apagado/mudou durante o envio: refaz depois
                n.pop("done", None); self.later.append(("erase", parts + stale))
                return "ok" if n.get("gone") else "again"
            old = n.get("parts", [])
            n["parts"] = parts
            for k in ("spool", "fails", "done"): n.pop(k, None)
            n["dirty"] = False
            self.later.append(("rm", sp, 0))
            if old or stale: self.later.append(("erase", old + stale))
        self.err = None
        self.save()
        log("enviado:", path, f"({size} bytes, {len(parts)} parte(s))")
        return "ok"

    def fail(self, n, e):
        """Registra a falha e devolve quantos segundos esperar antes de tentar de novo."""
        try:
            self.err = f"{type(e).__name__}: {e}"[:300]
            secs = getattr(e, "seconds", None)
            if isinstance(secs, int) and secs > 0:                      # FloodWait: o Telegram mandou esperar
                self.tg.flood(secs)                                     # todos os envios param; este espera o fim + folga
                return max(1.0, self.tg.pause_until - time.time()) + random.uniform(0, 20)   # (sem contar como falha)
            n["fails"] = n.get("fails", 0) + 1
            wait = min(120, 5 * n["fails"])
            log(f"falha no envio ({self.err}); tentativa {n['fails']}, nova tentativa em {wait}s")
            self.tg.reconnect()
            return wait
        except Exception: return 10

    def uploader(self):
        while True:
            n = self.uq.get()
            with self.lock:
                if id(n) in self.inflight: continue                     # outra thread já está cuidando deste arquivo
                self.inflight.add(id(n))
            res, retry = "ok", None
            try: res = self.push(n)
            except Exception as e: retry = self.fail(n, e)              # nunca deixa a thread de envio morrer
            finally:
                with self.lock: self.inflight.discard(id(n))
            if retry is not None:
                t = threading.Timer(retry, self.uq.put, (n,)); t.daemon = True; t.start()   # não trava a fila dos outros
            elif res != "ok" and n.get("spool") and n.get("w", 0) == 0: self.uq.put(n)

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
            note = "Disco quase cheio: esperando os envios liberarem espaço…" if drive.waiting else None
            left = drive.tg.pause_until - time.time()
            if left > 0: note = f"O Telegram pediu uma pausa nos envios. Retomando em {int(left // 60) + 1} min."
            _write_state(pid=os.getpid(), busy=busy, error=drive.err, note=note, stopping=stopping, t=time.time())
            if stopping and busy == 0:
                drive.save_now()                                  # grava o índice e solta o que estava agendado
                if drive.busy() == 0: os._exit(0)
            time.sleep(1)
    threading.Thread(target=control, daemon=True).start()

    label = label.replace(",", " ")[:32]                      # limite de 32 caracteres do WinFsp
    base = dict(foreground=True, fsname="Replicant", uid=-1, gid=-1, umask=0)
    try: FUSE(drive, f"{letter}:", volname=label, **base)
    except RuntimeError:
        log("montagem com nome falhou; tentando sem o nome do volume")
        FUSE(drive, f"{letter}:", **base)
    drive.save_now()                                          # unidade ejetada por fora: o que faltar sobe na próxima vez
