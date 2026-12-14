"""Serve one selected movie from disk, including byte-range requests for seeking."""
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import math
import mimetypes
import secrets
import threading
import weakref
import shutil
import subprocess
import tempfile


class MovieHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, movie, route, **kwargs):
        self.movie, self.route = movie, route
        super().__init__(*args, **kwargs)

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.serve(False)

    def do_GET(self):
        self.serve(True)

    def serve(self, body):
        if self.path != self.route:
            self.send_error(404)
            return
        try:
            file = self.movie.open("rb")
        except OSError:
            self.send_error(404)
            return
        with file:
            size = file.seek(0, 2)
            start, end = 0, size - 1
            header = self.headers.get("Range")
            if header:
                try:
                    unit, bounds = header.split("=")
                    left, right = bounds.split("-")
                    if unit != "bytes" or not (left or right):
                        raise ValueError()
                    start = int(left) if left else max(0, size - int(right))
                    if left and right:
                        end = min(int(right), end)
                    if not 0 <= start <= end:
                        raise ValueError()
                except ValueError:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
            self.send_response(206 if header else 200)
            self.send_header("Content-Type", mimetypes.guess_type(self.movie.name)[0] or "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            if header:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            remaining = end - start + 1
            self.send_header("Content-Length", str(remaining))
            self.end_headers()
            if body:
                file.seek(start)
                try:
                    while remaining:
                        chunk = file.read(min(remaining, 256 * 1024))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass


def stop(server):
    server.shutdown()
    server.server_close()


def selected_track_movie(media):
    # WebKit may expose no audioTracks even when it plays a multi-track MP4.
    # Give the player exactly one choice, keeping the original video bitstream.
    required = media["size"] + math.ceil(media["duration"] * 24000) + 8 * 1024**2
    if shutil.disk_usage(tempfile.gettempdir()).free < required:
        raise ValueError("临时磁盘空间不足，无法准备多音轨画面。仍可单独生成试听音频。")
    with tempfile.NamedTemporaryFile(prefix="cutpilot-track-", suffix=".mp4", delete=False) as file:
        path = Path(file.name)
    try:
        result = subprocess.run(["ffmpeg", "-y", "-nostdin", "-v", "error", "-i", media["path"],
                                 "-map", f"0:{media['video_index']}", "-map", f"0:{media['audio_index']}",
                                 "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(path)],
                                capture_output=True, text=True)
        if result.returncode:
            raise ValueError("此素材无法生成单音轨视频预览，仍可单独生成试听音频。")
        return path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


class MoviePreview:
    def __init__(self, path):
        route = "/" + secrets.token_urlsafe(32)
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(MovieHandler, movie=Path(path), route=route))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{server.server_port}{route}"
        self.close = weakref.finalize(self, stop, server)
