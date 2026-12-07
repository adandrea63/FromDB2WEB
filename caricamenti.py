import asyncio
import logging
import os
import secrets
import sqlite3
from contextlib import asynccontextmanager, closing, contextmanager, suppress
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile, gettempdir
from time import monotonic, time

from python_multipart.exceptions import MultipartParseError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect


COOKIE = "catalogo_sqlite_file"
MAX_UPLOAD = 50 * 1024 * 1024
MAX_REQUEST = MAX_UPLOAD + 64 * 1024
SIZE_MESSAGE = "Il file supera il limite di 50 MiB."
INTERRUPTED_MESSAGE = "Il caricamento è stato interrotto. Seleziona nuovamente il file."
LIFETIME = 60 * 60
SQLITE_SIGNATURE = b"SQLite format 3\x00"
PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}
LOGGER = logging.getLogger(__name__)


class UploadError(MultiPartException):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def connect_readonly(path, *, immutable=False):
    uri = path.resolve().as_uri() + "?mode=ro"
    if immutable:
        uri += "&immutable=1"
    db = sqlite3.connect(uri, uri=True, timeout=2)
    try:
        if hasattr(db, "setconfig") and hasattr(sqlite3, "SQLITE_DBCONFIG_DEFENSIVE"):
            db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA cell_size_check=ON")
        deadline = monotonic() + 6
        db.set_progress_handler(lambda: monotonic() >= deadline, 2000)
    except Exception:
        db.close()
        raise
    return db


def verify_sqlite(path):
    with path.open("rb") as source:
        if source.read(len(SQLITE_SIGNATURE)) != SQLITE_SIGNATURE:
            raise UploadError("Scegli un file SQLite 3 leggibile.", 422)
    try:
        with closing(connect_readonly(path, immutable=True)) as db:
            db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except sqlite3.Error as error:
        raise UploadError("SQLite non riesce a leggere questo file. Verifica che il database sia integro e salvo.", 422) from error


@dataclass(frozen=True)
class Upload:
    path: Path
    name: str


class Uploads:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, exist_ok=True)
        if self.directory.is_symlink() or (
            os.name == "posix" and self.directory.stat().st_uid != os.getuid()
        ):
            raise OSError("La cartella temporanea dei caricamenti non appartiene all'applicazione.")
        if os.name == "posix":
            self.directory.chmod(0o700)
        self.index = self.directory / "sessioni.sqlite"
        self.slots = asyncio.Semaphore(3)
        with self.write_index() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS uploads (
                    token TEXT PRIMARY KEY,
                    filename TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    expires REAL NOT NULL
                )
            """)

    @contextmanager
    def write_index(self):
        with closing(sqlite3.connect(self.index, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def get(self, token):
        if not token:
            return None
        with closing(sqlite3.connect(self.index, timeout=5)) as db:
            row = db.execute(
                "SELECT filename, name FROM uploads WHERE token = ? AND expires > ?", (token, time())
            ).fetchone()
        return Upload(self.directory / row[0], row[1]) if row else None

    def install(self, path, name, size, prior):
        now = time()
        token = secrets.token_urlsafe(32)
        with self.write_index() as db:
            count, total_size = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM uploads WHERE expires > ? AND token <> ?",
                (now, prior or ""),
            ).fetchone()
            if count >= 64 or total_size + size > 300 * 1024 * 1024:
                raise UploadError("Lo spazio per i caricamenti è momentaneamente occupato. Riprova tra poco.", 503)
            db.execute(
                "INSERT INTO uploads (token, filename, name, size, expires) VALUES (?, ?, ?, ?, ?)",
                (token, path.name, name, size, now + LIFETIME),
            )
            if prior:
                db.execute("UPDATE uploads SET expires = 0 WHERE token = ?", (prior,))
        return token

    def close(self, token):
        if token:
            with self.write_index() as db:
                db.execute("UPDATE uploads SET expires = 0 WHERE token = ?", (token,))
            self.prune()

    def prune(self):
        now = time()
        with self.write_index() as db:
            registered = set()
            for filename, expires in db.execute("SELECT filename, expires FROM uploads").fetchall():
                if expires <= now and self.remove_file(self.directory / filename):
                    db.execute("DELETE FROM uploads WHERE filename = ?", (filename,))
                else:
                    registered.add(filename)
            for path in self.directory.glob("db-*.db"):
                # A worker may have stopped before recording a file in the index.
                with suppress(FileNotFoundError):
                    if path.name not in registered and path.stat().st_mtime < now - LIFETIME:
                        self.remove_file(path)

    @staticmethod
    def remove_file(path):
        try:
            path.unlink(missing_ok=True)
        except PermissionError:
            # Windows may retain the file until an in-progress query closes it.
            return False
        return True


@asynccontextmanager
async def upload_lifespan(app):
    project = str(Path(__file__).resolve().parent)
    suffix = sha256(os.fsencode(project)).hexdigest()[:20]
    directory = Path(gettempdir()) / f"catalogo-sqlite-{suffix}"
    store = Uploads(directory)
    app.state.uploads = store

    async def purge_expired():
        while True:
            try:
                await run_in_threadpool(store.prune)
            except (OSError, sqlite3.Error):
                LOGGER.exception("Impossibile eliminare i caricamenti scaduti.")
            await asyncio.sleep(60)

    cleanup = asyncio.create_task(purge_expired())
    try:
        yield
    finally:
        cleanup.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup


def secure_cookie(request):
    return request.url.scheme == "https" or os.environ.get("RENDER") == "true"


def cookie_path(request):
    return request.scope.get("root_path", "").rstrip("/") + "/"


def import_file(store, file, prior):
    filename = file.filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in filename if c.isprintable()).strip()[:160] or "database.db"
    path = None
    try:
        with NamedTemporaryFile(dir=store.directory, prefix="db-", suffix=".db", delete=False) as target:
            path = Path(target.name)
            copyfileobj(file.file, target, 64 * 1024)
        verify_sqlite(path)
        token = store.install(path, name, file.size, prior)
        path = None
        return token
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


async def upload_stream(request):
    received = 0
    try:
        async for chunk in request.stream():
            received += len(chunk)
            if received > MAX_REQUEST:
                # The multipart parser closes its temporary files on this exception.
                raise UploadError(SIZE_MESSAGE, 413)
            yield chunk
    except ClientDisconnect as error:
        raise UploadError(INTERRUPTED_MESSAGE, 400) from error


async def load_file(request):
    store = request.app.state.uploads
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise UploadError("Scegli un file SQLite dal modulo di caricamento.", 415)
    try:
        declared_size = int(request.headers.get("content-length", "0"))
    except ValueError as error:
        raise UploadError("La dimensione dichiarata del caricamento non è valida.", 400) from error
    if declared_size > MAX_REQUEST:
        raise UploadError(SIZE_MESSAGE, 413)
    if declared_size < 0:
        raise UploadError("La dimensione dichiarata del caricamento non è valida.", 400)
    try:
        async with store.slots:
            parser = MultiPartParser(request.headers, upload_stream(request), max_files=1, max_fields=0)
            form = await parser.parse()
            try:
                file = form.get("file-db")
                if not isinstance(file, UploadFile) or not file.filename or not file.size:
                    raise UploadError("Scegli un file SQLite dal computer.", 422)
                if file.size > MAX_UPLOAD:
                    raise UploadError(SIZE_MESSAGE, 413)
                return await run_in_threadpool(import_file, store, file, request.cookies.get(COOKIE))
            finally:
                await form.close()
    except UploadError:
        raise
    except (MultiPartException, MultipartParseError) as error:
        raise UploadError(INTERRUPTED_MESSAGE, 400) from error
    except (OSError, sqlite3.Error) as error:
        LOGGER.exception("Impossibile conservare la copia temporanea.")
        raise UploadError("Il server non è riuscito a conservare la copia temporanea. Riprova tra poco.", 503) from error
