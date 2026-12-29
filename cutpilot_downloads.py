"""Install pinned model releases with an atomic activation record."""
import atexit
from dataclasses import dataclass
import fcntl
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import shutil
import threading
import urllib.request

from cutpilot_project import atomic_json, model_root

CHUNK = 1024 * 1024
RESERVE = 512 * CHUNK
SOURCES = {"modelscope": "魔搭 ModelScope · Qwen 官方", "huggingface": "Hugging Face · Qwen 官方"}


@dataclass(frozen=True)
class ModelFile:
    name: str
    size: int
    sha256: str

    def __post_init__(self):
        if not re.fullmatch(r"[\w.-]+", self.name) or self.name.startswith("."):
            raise ValueError("模型清单包含无效文件名。")
        if self.size <= 0 or not re.fullmatch(r"[a-f0-9]{64}", self.sha256):
            raise ValueError("模型清单包含无效文件校验值。")


@dataclass(frozen=True)
class Release:
    repo: str
    revision: str
    files: tuple[ModelFile, ...]
    modelscope_revision: str | None = None

    def __post_init__(self):
        if not re.fullmatch(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*", self.repo) or not re.fullmatch(r"[a-f0-9]{40}", self.revision):
            raise ValueError("模型清单缺少固定的官方版本。")
        if self.modelscope_revision and not re.fullmatch(r"[a-f0-9]{40}", self.modelscope_revision):
            raise ValueError("模型清单缺少固定的魔搭版本。")
        if not self.files or len({file.name for file in self.files}) != len(self.files):
            raise ValueError("模型清单为空或包含重复文件。")

    @property
    def size(self):
        return sum(file.size for file in self.files)


    def sources(self):
        return tuple(SOURCES) if self.modelscope_revision else ("huggingface",)

    def file_url(self, source, name):
        if source == "modelscope" and self.modelscope_revision:
            return f"https://modelscope.cn/models/{self.repo}/resolve/{self.modelscope_revision}/{name}"
        if source == "huggingface":
            return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{name}"
        raise ValueError("此版本没有经核对的下载源。")


def load_releases():
    manifest = Path(__file__).with_name("cutpilot_model_manifest.json")
    return tuple(Release(item["repo"], item["revision"], tuple(ModelFile(**file) for file in item["files"]),
                         item.get("modelscope_revision"))
                 for item in json.loads(manifest.read_text(encoding="utf-8")))


RELEASES = load_releases()


class DownloadCancelled(Exception):
    pass


class ModelStore:
    def __init__(self, root, releases=RELEASES):
        self.root = model_root(root)
        self.releases = releases

    def versions(self, repo):
        return [release for release in self.releases if release.repo == repo]

    def directory(self, release):
        return self.root / ".cutpilot-managed" / release.repo / release.revision

    def activation_path(self, repo):
        return self.root / ".cutpilot-managed" / repo / "active.json"

    def installed(self, release):
        directory = self.directory(release)
        try:
            return directory.is_dir() and all(
                (directory / file.name).is_file() and (directory / file.name).stat().st_size == file.size
                for file in release.files
            )
        except OSError:
            return False

    @staticmethod
    def verified(path, file, cancelled=None):
        if not path.is_file() or path.stat().st_size != file.size:
            return False
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(CHUNK), b""):
                if cancelled is not None and cancelled.is_set():
                    raise DownloadCancelled()
                digest.update(block)
        return digest.hexdigest() == file.sha256

    def selection(self, repo):
        try:
            return json.loads(self.activation_path(repo).read_text(encoding="utf-8"))["revision"]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @staticmethod
    @lru_cache(maxsize=256)
    def _checked_file(path, file, fingerprint):
        # Reuse a digest only while the file identity and timestamps match.
        return ModelStore.verified(path, file)

    def active(self, repo):
        revision = self.selection(repo)
        for release in self.versions(repo):
            if release.revision == revision and self.installed(release):
                directory = self.directory(release)
                try:
                    for file in release.files:
                        path = directory / file.name
                        info = path.stat()
                        stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                        if not self._checked_file(path, file, stamp):
                            return None
                except OSError:
                    return None
                return directory
        return None

    def activate(self, repo, revision):
        if revision is None:
            self.activation_path(repo).unlink(missing_ok=True)
            return
        release = next((item for item in self.versions(repo) if item.revision == revision), None)
        if release is None or not self.installed(release):
            raise ValueError("请先安装此版本。")
        if not all(self.verified(self.directory(release) / f.name, f) for f in release.files):
            raise ValueError("模型文件损坏，请校验并修复。")
        atomic_json(self.activation_path(repo), {"revision": revision})

    def install(self, release, cancelled, progress, opener=urllib.request.urlopen, *, source="huggingface"):
        if release not in self.releases or source not in release.sources():
            raise ValueError("无法安装可信清单之外的模型。")
        model_root(self.root, create=True)
        destination = self.directory(release)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with (destination.parent / ".install.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("同一模型已有下载任务。") from error
            pending = [f for f in release.files if not self.verified(destination / f.name, f, cancelled)]
            if not pending:
                progress(release.size)
                return
            partial = destination.with_name(destination.name + ".partial")
            partial.mkdir(exist_ok=True)
            needed = 0
            for file in pending:
                path = partial / file.name
                present = path.stat().st_size if path.is_file() else 0
                if present > file.size:
                    path.unlink()
                    present = 0
                needed += file.size - present
            if shutil.disk_usage(partial).free < needed + RESERVE:
                raise OSError("模型磁盘空间不足，请释放空间后重试。")
            done = release.size - sum(f.size for f in pending)
            for file in pending:
                self.download_file(release, file, partial / file.name, cancelled,
                                   lambda count: progress(done + count), opener, source)
                done += file.size
            if cancelled.is_set():
                raise DownloadCancelled()
            if destination.exists():
                for file in pending:
                    (partial / file.name).replace(destination / file.name)
                if not any(partial.iterdir()):
                    partial.rmdir()
            else:
                partial.rename(destination)

    @staticmethod
    def download_file(release, file, path, cancelled, progress, opener, source):
        def check_cancel():
            if cancelled.is_set():
                raise DownloadCancelled()

        check_cancel()
        offset = path.stat().st_size if path.exists() else 0
        if offset < file.size:
            headers = {"Accept-Encoding": "identity"}
            if offset:
                headers["Range"] = f"bytes={offset}-"
            url = release.file_url(source, file.name)
            with opener(urllib.request.Request(url, headers=headers), timeout=10) as response:
                content_range = response.headers.get("Content-Range")
                # ModelScope serves ranges of some small Git blobs with status 200.
                is_range = response.status == 206 or (
                    source == "modelscope" and response.status == 200 and content_range
                )
                if is_range and offset:
                    expected_range = f"bytes {offset}-{file.size - 1}/{file.size}"
                    if content_range != expected_range:
                        raise OSError("下载源返回了不匹配的断点范围，请重试。")
                elif response.status == 200 and not content_range:
                    if offset and shutil.disk_usage(path.parent).free + offset < file.size + RESERVE:
                        raise OSError("下载源要求重新传输，此磁盘空间不足。")
                    offset = 0
                else:
                    raise OSError("下载源返回了意外的响应，请重试。")
                with path.open("ab" if offset else "wb") as output:
                    progress(offset)
                    while offset < file.size:
                        check_cancel()
                        block = response.read(min(CHUNK, file.size - offset))
                        if not block:
                            raise OSError("下载中断，重试将继续下载。")
                        output.write(block)
                        offset += len(block)
                        progress(offset)
                    if response.read(1):
                        output.close()
                        path.unlink()
                        raise OSError("下载文件大小与清单不符，请重试。")
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(CHUNK), b""):
                check_cancel()
                digest.update(block)
        if digest.hexdigest() != file.sha256:
            path.unlink()
            raise OSError(f"{file.name} 的 SHA-256 校验失败，重试会重新下载此文件。")
        progress(file.size)


class DownloadJob:
    def __init__(self, store, release, source):
        self.store = store
        self.release = release
        self.source = source
        self.received = 0
        self.status = "running"
        self.error = None
        self.cancel = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        try:
            self.store.install(self.release, self.cancel, lambda size: setattr(self, "received", size),
                               source=self.source)
        except DownloadCancelled:
            self.status = "cancelled"
        except Exception as error:
            self.error = str(error)
            self.status = "failed"
        else:
            self.status = "installed"


_jobs = {}
_job_lock = threading.Lock()


def start_download(store, release, source):
    with _job_lock:
        existing = _jobs.get(store.root)
        if existing and existing.status == "running":
            raise RuntimeError("模型目录已有下载任务。")
        job = DownloadJob(store, release, source)
        _jobs[store.root] = job
        return job


def current_download(store):
    with _job_lock:
        return _jobs.get(store.root)


def cancel_downloads():
    with _job_lock:
        jobs = list(_jobs.values())
    for job in jobs:
        job.cancel.set()
    for job in jobs:
        job.thread.join(timeout=.2)


atexit.register(cancel_downloads)
