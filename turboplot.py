#!/usr/bin/env python3
"""
TurboPlot - fseek-first CSV Plotter (PyGame)

Goals:
- Instant preview without full initial indexing
- No UI lag during zoom/pan
- Date/time on X axis
- Gaps visible (line breaks)
- Very large CSV files (100+ MB)

CSV format: DATE; TIME; COL1; COL2; ...
Example: 2026-02-27; 00:00:02; 17672.23; 3.278; 509
"""

import os
import sys
import math
import time
import bisect
import threading
import queue
from datetime import datetime, timezone

# TurboPlot renders entirely in software on pygame.Surface.
# These defaults avoid GLX/OpenGL issues with SSH/X11 forwarding.
os.environ.setdefault("SDL_RENDER_DRIVER", "software")
os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")

import pygame


BG_COLOR = (16, 18, 24)
GRID_COLOR = (42, 45, 56)
AXIS_COLOR = (95, 100, 120)
LABEL_COLOR = (205, 208, 220)
FOOTER_BG_COLOR = (24, 28, 40)
FOOTER_TEXT_COLOR = (238, 242, 255)
FOOTER_ACCENT_COLOR = (132, 200, 255)

SERIES_COLORS = [
    (110, 220, 120),
    (110, 185, 255),
    (255, 190, 85),
    (255, 95, 140),
    (170, 120, 255),
    (85, 225, 200),
]

MARKER_COLORS = [(255, 90, 90), (90, 205, 255)]

HEADER_H = 36
FOOTER_H = 46
FONT_SIZE = 13

PREVIEW_POINTS_PER_PIXEL = 2
REFINE_POINTS_PER_PIXEL = 12
INITIAL_Y_AUTOSCALE_SETTLE_SEC = 1.5
# If True: always perform a final full-scan pass (stride=1) for true peak min/max hold.
# Set to False to disable if too slow.
EXACT_PEAK_FINAL_PASS = True


class FastTimeParser:
    """Fast parser for DATE+TIME with per-day cache."""

    def __init__(self):
        self.day_cache = {}

    def to_ts(self, d: str, t: str):
        d = d.strip()
        t = t.strip()
        if len(d) < 10 or len(t) < 8:
            return None
        try:
            base = self.day_cache.get(d)
            if base is None:
                y = int(d[0:4])
                m = int(d[5:7])
                dd = int(d[8:10])
                base = datetime(y, m, dd, tzinfo=timezone.utc).timestamp()
                self.day_cache[d] = base

            hh = int(t[0:2])
            mm = int(t[3:5])
            ss = int(t[6:8])
            return base + hh * 3600 + mm * 60 + ss
        except Exception:
            return None


def fmt_ts(ts: float, short: bool = False) -> str:
    dt = datetime.utcfromtimestamp(ts)
    if short:
        return dt.strftime("%H:%M:%S")
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def fmt_dur(seconds: float) -> str:
    seconds = abs(seconds)
    if seconds < 60:
        return f"{seconds:.3f}s"
    if seconds < 3600:
        m, s = divmod(seconds, 60)
        return f"{int(m)}m {s:.1f}s"
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}h {int(m)}m {s:.0f}s"


class CsvBackend:
    """
    fseek-centric CSV access without full index.

    Strategy:
    - Determine t_min/t_max quickly (file start + file end)
    - Approximate ts<->byte mapping linearly
    - Preview: fseek per pixel to target byte and read next valid row
    - Refinement: sequential scan in relevant byte window with adaptive stride
    """

    def __init__(self, filepath: str):
        self.filepath = filepath
        self.file_size = os.path.getsize(filepath)
        self.tp = FastTimeParser()

        self.num_y_cols = 0
        self.col_names = []

        self.t_min = None
        self.t_max = None
        self._anchor_ts = []
        self._anchor_bytes = []

        self.median_interval = 3.0
        self.gap_threshold = 10.0

        self._read_basic_metadata()
        self._build_anchor_index()
        self._start_stats_thread()

    def _read_ts_after_pos(self, f, pos: int, max_lines: int = 64):
        pos = max(0, min(pos, self.file_size - 1))
        f.seek(pos)
        if pos > 0:
            f.readline()
        for _ in range(max_lines):
            raw = f.readline()
            if not raw:
                return None
            parsed = self._parse_line(raw)
            if parsed is not None:
                return parsed[0], f.tell()
        return None

    def _build_anchor_index(self):
        """Builds a lightweight ts<->byte anchor index for more robust zoom mappings."""
        target_anchors = 512
        step = max(1, self.file_size // target_anchors)

        ts_list = []
        byte_list = []

        with open(self.filepath, "rb") as f:
            pos = 0
            last_ts = None
            while pos < self.file_size:
                hit = self._read_ts_after_pos(f, pos)
                if hit is not None:
                    ts, b = hit
                    if last_ts is None or ts >= last_ts:
                        ts_list.append(ts)
                        byte_list.append(b)
                        last_ts = ts
                pos += step

            end_hit = self._read_ts_after_pos(f, max(0, self.file_size - step))
            if end_hit is not None:
                ts, b = end_hit
                if not ts_list or ts > ts_list[-1] or b > byte_list[-1]:
                    ts_list.append(ts)
                    byte_list.append(b)

        if len(ts_list) >= 2:
            self._anchor_ts = ts_list
            self._anchor_bytes = byte_list

    def _parse_line(self, raw: bytes):
        try:
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        except Exception:
            return None
        parts = line.split(";")
        if len(parts) < 3:
            return None
        ts = self.tp.to_ts(parts[0], parts[1])
        if ts is None:
            return None

        if self.num_y_cols == 0:
            self.num_y_cols = len(parts) - 2
            self.col_names = [f"Column {i+1}" for i in range(self.num_y_cols)]

        vals = []
        for p in parts[2:]:
            try:
                vals.append(float(p.strip()))
            except Exception:
                vals.append(float("nan"))
        return ts, vals

    def _find_first_valid(self):
        with open(self.filepath, "rb") as f:
            for _ in range(250000):
                raw = f.readline()
                if not raw:
                    break
                parsed = self._parse_line(raw)
                if parsed is not None:
                    return parsed[0]
        return None

    def _find_last_valid(self):
        chunk = 1 << 20
        with open(self.filepath, "rb") as f:
            fs = self.file_size
            start = max(0, fs - chunk)
            while True:
                f.seek(start)
                block = f.read(fs - start)
                lines = block.splitlines()
                for raw in reversed(lines):
                    parsed = self._parse_line(raw)
                    if parsed is not None:
                        return parsed[0]
                if start == 0:
                    break
                fs = start
                start = max(0, start - chunk)
        return None

    def _read_basic_metadata(self):
        self.t_min = self._find_first_valid()
        self.t_max = self._find_last_valid()
        if self.t_min is None or self.t_max is None or self.t_max <= self.t_min:
            raise RuntimeError("No valid DATE;TIME rows found")

    def _start_stats_thread(self):
        def worker():
            intervals = []
            prev_ts = None
            max_lines = 120000
            with open(self.filepath, "rb") as f:
                for _ in range(max_lines):
                    raw = f.readline()
                    if not raw:
                        break
                    parsed = self._parse_line(raw)
                    if parsed is None:
                        continue
                    ts = parsed[0]
                    if prev_ts is not None:
                        dt = ts - prev_ts
                        if 0 < dt < 3600:
                            intervals.append(dt)
                    prev_ts = ts
            if intervals:
                intervals.sort()
                med = intervals[len(intervals) // 2]
                self.median_interval = med
                self.gap_threshold = max(2.0, med * 3.0)

        threading.Thread(target=worker, daemon=True).start()

    def ts_to_byte(self, ts: float) -> int:
        """Linear approximation ts->byte.
        Stable, fast, and sufficient for preview/refinement with margin.
        """
        if self._anchor_ts:
            if ts <= self._anchor_ts[0]:
                return self._anchor_bytes[0]
            if ts >= self._anchor_ts[-1]:
                return self._anchor_bytes[-1]

            i = bisect.bisect_left(self._anchor_ts, ts)
            lo_i = max(0, i - 1)
            hi_i = min(len(self._anchor_ts) - 1, i)
            t_lo = self._anchor_ts[lo_i]
            t_hi = self._anchor_ts[hi_i]
            b_lo = self._anchor_bytes[lo_i]
            b_hi = self._anchor_bytes[hi_i]

            dt = t_hi - t_lo
            if dt <= 0:
                return b_lo
            a = (ts - t_lo) / dt
            return int(b_lo + a * (b_hi - b_lo))

        span = self.t_max - self.t_min
        if span <= 0:
            return 0
        p = (ts - self.t_min) / span
        p = 0.0 if p < 0 else (1.0 if p > 1 else p)
        return int(p * (self.file_size - 1))

    def preview_points(self, t0: float, t1: float, width: int, col_idx: int):
        """Instant preview: one fseek sample per pixel."""
        if width <= 0 or t1 <= t0:
            return []

        out = []
        with open(self.filepath, "rb") as f:
            for x in range(width):
                a = x / max(1, width - 1)
                ts_target = t0 + a * (t1 - t0)
                b = self.ts_to_byte(ts_target)
                p = self._seek_next_valid(f, b, col_idx)
                if p is None:
                    out.append(None)
                else:
                    out.append({
                        "x": x,
                        "y_min": p[1],
                        "y_max": p[1],
                        "y_avg": p[1],
                        "gap": False,
                    })
        return out

    def _seek_next_valid(self, f, pos: int, col_idx: int):
        pos = max(0, min(pos, self.file_size - 1))
        f.seek(pos)
        if pos > 0:
            f.readline()
        for _ in range(64):
            raw = f.readline()
            if not raw:
                return None
            parsed = self._parse_line(raw)
            if parsed is None:
                continue
            ts, vals = parsed
            if col_idx >= len(vals):
                continue
            y = vals[col_idx]
            if math.isnan(y):
                continue
            return ts, y
        return None

    def refined_buckets(self, t0: float, t1: float, width: int, col_idx: int, stride: int, cancel_check=None):
        """Refinement: sequential read in the time window with adaptive stride."""
        if width <= 0 or t1 <= t0:
            return []

        b0 = self.ts_to_byte(t0)
        b1 = self.ts_to_byte(t1)
        if b0 > b1:
            b0, b1 = b1, b0

        margin = 256 * 1024
        if stride <= 1:
            # For the final peak-hold pass use a larger window
            # so mapping inaccuracies don't clip peaks.
            margin = max(margin, 2 * 1024 * 1024)
        b0 = max(0, b0 - margin)
        b1 = min(self.file_size - 1, b1 + margin)

        span = t1 - t0
        buckets = [None] * width
        prev_ts = None
        prev_x = None

        with open(self.filepath, "rb") as f:
            f.seek(b0)
            if b0 > 0:
                f.readline()

            processed = 0
            while True:
                if cancel_check is not None and cancel_check():
                    return None

                pos = f.tell()
                if pos > b1:
                    break
                raw = f.readline()
                if not raw:
                    break

                parsed = self._parse_line(raw)
                if parsed is None:
                    continue
                ts, vals = parsed

                if ts < t0:
                    prev_ts = ts
                    continue
                if ts > t1:
                    break

                if col_idx >= len(vals):
                    continue
                y = vals[col_idx]
                if math.isnan(y):
                    continue

                x = int((ts - t0) / span * width)
                if x < 0:
                    x = 0
                if x >= width:
                    x = width - 1

                gap_before = False
                if prev_ts is not None and (ts - prev_ts) > self.gap_threshold:
                    gap_before = True
                    if prev_x is not None and x - prev_x > 1:
                        for gx in range(prev_x + 1, x):
                            if 0 <= gx < width:
                                buckets[gx] = "gap"

                b = buckets[x]
                if b is None or b == "gap":
                    buckets[x] = [y, y, y, 1, gap_before]
                else:
                    b[0] = min(b[0], y)
                    b[1] = max(b[1], y)
                    b[2] += y
                    b[3] += 1

                prev_ts = ts
                prev_x = x

                processed += 1
                if processed % 256 == 0 and cancel_check is not None and cancel_check():
                    return None

                # Real speedup: rows between two evaluated samples
                # are discarded without parsing.
                if stride > 1:
                    for _ in range(stride - 1):
                        if f.tell() > b1:
                            break
                        if not f.readline():
                            break

        out = []
        for x, b in enumerate(buckets):
            if b is None:
                out.append(None)
            elif b == "gap":
                out.append("gap")
            else:
                out.append({
                    "x": x,
                    "y_min": b[0],
                    "y_max": b[1],
                    "y_avg": b[2] / b[3],
                    "gap": b[4],
                })
        return out


class RenderRequest:
    def __init__(
        self,
        t0,
        t1,
        width,
        height,
        col_idx,
        trim_outliers,
        y_fixed_lo,
        y_fixed_hi,
        gen,
    ):
        self.t0 = t0
        self.t1 = t1
        self.width = width
        self.height = height
        self.col_idx = col_idx
        self.trim_outliers = trim_outliers
        self.y_fixed_lo = y_fixed_lo
        self.y_fixed_hi = y_fixed_hi
        self.gen = gen


class RenderResult:
    def __init__(
        self,
        surface,
        t0,
        t1,
        col_idx,
        y_lo,
        y_hi,
        y_auto_lo,
        y_auto_hi,
        trim_outliers,
        gen,
        quality,
        used_autoscale,
    ):
        self.surface = surface
        self.t0 = t0
        self.t1 = t1
        self.col_idx = col_idx
        self.y_lo = y_lo
        self.y_hi = y_hi
        self.y_auto_lo = y_auto_lo
        self.y_auto_hi = y_auto_hi
        self.trim_outliers = trim_outliers
        self.gen = gen
        self.quality = quality
        self.used_autoscale = used_autoscale


class RenderWorker(threading.Thread):
    """Async: immediate preview, then progressive refinement passes."""

    def __init__(self, backend: CsvBackend):
        super().__init__(daemon=True)
        self.backend = backend
        self.req_q = queue.Queue(maxsize=1)
        self._latest = None
        self._lock = threading.Lock()
        self._active_gen = -1
        self._busy_gen = -1
        self._busy = False

    def request(self, req: RenderRequest):
        with self._lock:
            self._active_gen = req.gen
            self._busy_gen = req.gen
            self._busy = True
        try:
            self.req_q.get_nowait()
        except queue.Empty:
            pass
        try:
            self.req_q.put_nowait(req)
        except queue.Full:
            pass

    def get_latest(self):
        with self._lock:
            return self._latest

    def is_busy(self, gen=None):
        with self._lock:
            if not self._busy:
                return False
            if gen is None:
                return True
            return self._busy_gen == gen

    def _publish(self, result: RenderResult):
        with self._lock:
            if result.gen >= self._active_gen:
                self._latest = result

    def _finish_gen(self, gen: int):
        with self._lock:
            if self._busy_gen == gen:
                self._busy = False

    def _build_surface(
        self,
        data,
        width,
        height,
        col_idx,
        trim_outliers=0,
        y_fixed_lo=None,
        y_fixed_hi=None,
        connect_lines=True,
    ):
        ys = [d["y_avg"] for d in data if isinstance(d, dict)]
        if not ys:
            surf = pygame.Surface((width, height))
            surf.fill(BG_COLOR)
            return surf, 0.0, 1.0, 0.0, 1.0

        sorted_ys = sorted(ys)
        trim = max(0, int(trim_outliers))
        max_trim = max(0, (len(sorted_ys) - 2) // 2)
        trim = min(trim, max_trim)

        if trim > 0:
            y_min = sorted_ys[trim]
            y_max = sorted_ys[-trim - 1]
        else:
            y_min = sorted_ys[0]
            y_max = sorted_ys[-1]

        margin = (y_max - y_min) * 0.05 + 1e-9
        y_auto_lo = y_min - margin
        y_auto_hi = y_max + margin

        if y_fixed_lo is None or y_fixed_hi is None or y_fixed_hi <= y_fixed_lo:
            y_lo = y_auto_lo
            y_hi = y_auto_hi
        else:
            y_lo = y_fixed_lo
            y_hi = y_fixed_hi

        y_span = max(1e-12, y_hi - y_lo)

        surf = pygame.Surface((width, height))
        surf.fill(BG_COLOR)
        color = SERIES_COLORS[col_idx % len(SERIES_COLORS)]
        lo_color = tuple(max(0, c - 65) for c in color)

        def draw_marker(px: int, py: int):
            # 3x3 cross instead of single pixel: robust against grid-line overdraw.
            pts = ((px, py), (px - 1, py), (px + 1, py), (px, py - 1), (px, py + 1))
            for mx, my in pts:
                if 0 <= mx < width and 0 <= my < height:
                    surf.set_at((mx, my), color)

        def to_y(v):
            if not math.isfinite(v):
                return None
            py = int(height - (v - y_lo) / y_span * height)
            if py < -1000000 or py > 1000000:
                return None
            return py

        prev_x = None
        prev_y = None
        blocked = False

        for d in data:
            if d is None:
                # Empty bucket (no sample in this pixel) – do not break line
                continue
            if d == "gap":
                prev_x = None
                prev_y = None
                blocked = True
                continue

            x = d.get("x")
            y_avg = d.get("y_avg")
            y_minp = d.get("y_min")
            y_maxp = d.get("y_max")

            if x is None or y_avg is None or y_minp is None or y_maxp is None:
                prev_x = None
                prev_y = None
                blocked = True
                continue

            try:
                x = int(x)
            except (TypeError, ValueError):
                prev_x = None
                prev_y = None
                blocked = True
                continue

            if not (0 <= x < width):
                prev_x = None
                prev_y = None
                blocked = True
                continue

            py = to_y(y_avg)
            py_lo = to_y(y_minp)
            py_hi = to_y(y_maxp)

            if py is None or py_lo is None or py_hi is None:
                prev_x = None
                prev_y = None
                blocked = True
                continue

            if py_lo != py_hi:
                pygame.draw.line(surf, lo_color, (x, py_hi), (x, py_lo), 1)
            if 0 <= py < height:
                draw_marker(x, py)

            if connect_lines and prev_x is not None and prev_y is not None and not blocked and not d.get("gap", False):
                pygame.draw.line(surf, color, (prev_x, prev_y), (x, py), 1)

            blocked = d.get("gap", False)
            prev_x = x
            prev_y = py

        return surf, y_lo, y_hi, y_auto_lo, y_auto_hi

    def run(self):
        while True:
            req = self.req_q.get()
            with self._lock:
                self._active_gen = req.gen
                self._busy_gen = req.gen
                self._busy = True

            preview = self.backend.preview_points(req.t0, req.t1, req.width, req.col_idx)
            if req.gen != self._active_gen:
                continue

            # preview already returns bucket format, no conversion needed
            pdata = preview
            use_autoscale = req.y_fixed_lo is None or req.y_fixed_hi is None

            surf, y_lo, y_hi, y_auto_lo, y_auto_hi = self._build_surface(
                pdata,
                req.width,
                req.height,
                req.col_idx,
                trim_outliers=req.trim_outliers,
                y_fixed_lo=req.y_fixed_lo,
                y_fixed_hi=req.y_fixed_hi,
                connect_lines=False,
            )
            self._publish(
                RenderResult(
                    surf,
                    req.t0,
                    req.t1,
                    req.col_idx,
                    y_lo,
                    y_hi,
                    y_auto_lo,
                    y_auto_hi,
                    req.trim_outliers,
                    req.gen,
                    "preview",
                    use_autoscale,
                )
            )

            # Progressive refinement; aborts immediately when a new request arrives.
            span = max(1e-6, req.t1 - req.t0)
            est_points = span / max(0.001, self.backend.median_interval)
            target_points = max(2000, req.width * REFINE_POINTS_PER_PIXEL)
            base_stride = max(1, int(est_points / target_points))

            # Progressive passes: fast coarse -> fine.
            # Optionally always append final full-scan pass for peak hold.
            passes = [
                max(1, min(base_stride * 4, base_stride + 16)),
                max(1, base_stride * 2),
                max(1, base_stride),
            ]
            if EXACT_PEAK_FINAL_PASS:
                passes.append(1)
            seen = set()
            uniq_passes = []
            for s in passes:
                if s not in seen:
                    seen.add(s)
                    uniq_passes.append(s)

            for stride in uniq_passes:
                if req.gen != self._active_gen:
                    break
                data = self.backend.refined_buckets(
                    req.t0,
                    req.t1,
                    req.width,
                    req.col_idx,
                    stride,
                    cancel_check=lambda: req.gen != self._active_gen,
                )
                if data is None:
                    break
                if req.gen != self._active_gen:
                    break
                surf, y_lo, y_hi, y_auto_lo, y_auto_hi = self._build_surface(
                    data,
                    req.width,
                    req.height,
                    req.col_idx,
                    trim_outliers=req.trim_outliers,
                    y_fixed_lo=req.y_fixed_lo,
                    y_fixed_hi=req.y_fixed_hi,
                    connect_lines=True,
                )
                q = f"refine/stride={stride}"
                self._publish(
                    RenderResult(
                        surf,
                        req.t0,
                        req.t1,
                        req.col_idx,
                        y_lo,
                        y_hi,
                        y_auto_lo,
                        y_auto_hi,
                        req.trim_outliers,
                        req.gen,
                        q,
                        use_autoscale,
                    )
                )

            self._finish_gen(req.gen)


class TurboPlotApp:
    def __init__(self, filepath: str):
        self.backend = CsvBackend(filepath)

        pygame.init()
        info = pygame.display.Info()
        w = min(1600, max(900, info.current_w - 80))
        h = min(920, max(550, info.current_h - 80))

        self.screen = pygame.display.set_mode((w, h), pygame.RESIZABLE)
        pygame.display.set_caption("TurboPlot - fseek realtime")

        self.font = pygame.font.SysFont("monospace", FONT_SIZE)
        self.font_b = pygame.font.SysFont("monospace", FONT_SIZE + 2, bold=True)
        self.clock = pygame.time.Clock()

        self.t0 = self.backend.t_min
        self.t1 = self.backend.t_max

        self.col_idx = 0
        self.trim_outliers = 0
        self.markers = [None, None]

        # Y axis stays fixed until explicitly re-autoscaled.
        self.y_locked_lo = None
        self.y_locked_hi = None
        self._startup_autoscale_deadline = time.perf_counter() + INITIAL_Y_AUTOSCALE_SETTLE_SEC
        self._startup_autoscale_pending = True

        self._render_gen = 0
        self._result = None
        self._dirty = True
        self._pan_anchor = None

        self.worker = RenderWorker(self.backend)
        self.worker.start()

    def _plot_rect(self):
        w = self.screen.get_width()
        h = self.screen.get_height()
        return pygame.Rect(0, HEADER_H, w, h - HEADER_H - FOOTER_H)

    def _ts_to_px(self, ts: float) -> int:
        pr = self._plot_rect()
        span = max(1e-9, self.t1 - self.t0)
        return int((ts - self.t0) / span * pr.width)

    def _px_to_ts(self, px: int) -> float:
        pr = self._plot_rect()
        span = self.t1 - self.t0
        return self.t0 + (px / max(1, pr.width)) * span

    def _clamp_view(self):
        lo = self.backend.t_min
        hi = self.backend.t_max
        span = max(1.0, self.t1 - self.t0)

        if self.t0 < lo:
            self.t0 = lo
            self.t1 = lo + span
        if self.t1 > hi:
            self.t1 = hi
            self.t0 = hi - span
        if self.t0 < lo:
            self.t0 = lo

    def _request_render(self, autoscale_y=False):
        pr = self._plot_rect()
        self._render_gen += 1
        y_lo = None if autoscale_y else self.y_locked_lo
        y_hi = None if autoscale_y else self.y_locked_hi
        req = RenderRequest(
            self.t0,
            self.t1,
            pr.width,
            pr.height,
            self.col_idx,
            self.trim_outliers,
            y_lo,
            y_hi,
            self._render_gen,
        )
        self.worker.request(req)

    def _blit_projected_result(self, pr: pygame.Rect, result: RenderResult):
        """Only show results that exactly match the current view.
        This eliminates pan/zoom jumps and empty edge areas.
        """
        img = result.surface
        if img.get_height() != pr.height:
            img = pygame.transform.scale(img, (img.get_width(), pr.height))

        if abs(result.t0 - self.t0) < 1e-9 and abs(result.t1 - self.t1) < 1e-9 and img.get_width() == pr.width:
            self.screen.blit(img, pr.topleft)

    def _zoom(self, factor: float, pivot_px: int):
        span = max(1e-6, self.t1 - self.t0)
        t_p = self._px_to_ts(pivot_px)
        new_span = span * factor
        max_span = self.backend.t_max - self.backend.t_min
        new_span = min(max_span, max(0.5, new_span))

        left_ratio = (t_p - self.t0) / span
        self.t0 = t_p - left_ratio * new_span
        self.t1 = self.t0 + new_span
        self._clamp_view()
        self._dirty = True

    def _draw_grid(self, pr: pygame.Rect, y_lo: float, y_hi: float):
        y_span = max(1e-12, y_hi - y_lo)

        # Y grid
        step_raw = y_span / 6
        mag = 10 ** math.floor(math.log10(abs(step_raw) + 1e-12))
        step = max(1e-12, round(step_raw / mag) * mag)

        y = math.ceil(y_lo / step) * step
        while y <= y_hi + step * 0.5:
            py = pr.top + int(pr.height - (y - y_lo) / y_span * pr.height)
            if pr.top <= py <= pr.bottom:
                pygame.draw.line(self.screen, GRID_COLOR, (pr.left, py), (pr.right, py), 1)
                lbl = self.font.render(f"{y:.4g}", True, AXIS_COLOR)
                self.screen.blit(lbl, (4, py - FONT_SIZE // 2))
            y += step

        # X grid
        span = max(1.0, self.t1 - self.t0)
        choices = [1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600, 7200, 21600, 86400, 604800]
        step_t = choices[-1]
        for c in choices:
            px = c / span * pr.width
            if px >= 90:
                step_t = c
                break

        t = math.ceil(self.t0 / step_t) * step_t
        while t <= self.t1:
            px = pr.left + self._ts_to_px(t)
            if pr.left <= px <= pr.right:
                pygame.draw.line(self.screen, GRID_COLOR, (px, pr.top), (px, pr.bottom), 1)
                lbl = self.font.render(fmt_ts(t, short=(step_t < 86400)), True, AXIS_COLOR)
                self.screen.blit(lbl, (px + 2, pr.bottom + 4))
            t += step_t

    def _draw_markers(self, pr: pygame.Rect):
        for i, ts in enumerate(self.markers):
            if ts is None:
                continue
            px = pr.left + self._ts_to_px(ts)
            if pr.left <= px <= pr.right:
                pygame.draw.line(self.screen, MARKER_COLORS[i], (px, pr.top), (px, pr.bottom), 2)
                lbl = self.font.render(f"M{i+1}: {fmt_ts(ts, short=True)}", True, MARKER_COLORS[i])
                xlbl = px + 4 if i == 0 else px - lbl.get_width() - 4
                self.screen.blit(lbl, (xlbl, pr.top + 4 + i * 18))

        if self.markers[0] is not None and self.markers[1] is not None:
            dt = self.markers[1] - self.markers[0]
            lbl = self.font_b.render(f"Delta T: {fmt_dur(dt)}", True, (255, 230, 100))
            self.screen.blit(lbl, (pr.left + 8, pr.bottom - 22))

    def _draw_header(self):
        w = self.screen.get_width()
        self.screen.fill(BG_COLOR, (0, 0, w, HEADER_H))
        pygame.draw.line(self.screen, GRID_COLOR, (0, HEADER_H - 1), (w, HEADER_H - 1), 1)

        quality = "-"
        if self._result is not None:
            quality = self._result.quality

        title = (
            f"{fmt_ts(self.t0)} -> {fmt_ts(self.t1)} "
            f"[{fmt_dur(self.t1 - self.t0)}]  "
            f"Column {self.col_idx + 1}/{max(1, self.backend.num_y_cols)}  "
            f"Render: {quality}"
        )
        lbl = self.font_b.render(title, True, LABEL_COLOR)
        self.screen.blit(lbl, (8, (HEADER_H - lbl.get_height()) // 2))

        if self.worker.is_busy(self._render_gen):
            badge_txt = self.font_b.render("LOADING", True, (255, 255, 255))
            pad_x = 8
            pad_y = 4
            badge_w = badge_txt.get_width() + pad_x * 2
            badge_h = badge_txt.get_height() + pad_y * 2
            badge_x = w - badge_w - 8
            badge_y = max(2, (HEADER_H - badge_h) // 2)
            self.screen.fill((190, 32, 32), (badge_x, badge_y, badge_w, badge_h))
            self.screen.blit(badge_txt, (badge_x + pad_x, badge_y + pad_y))

    def _draw_footer(self):
        w = self.screen.get_width()
        h = self.screen.get_height()
        y = h - FOOTER_H
        self.screen.fill(FOOTER_BG_COLOR, (0, y, w, FOOTER_H))
        pygame.draw.line(self.screen, FOOTER_ACCENT_COLOR, (0, y), (w, y), 1)

        tips = "Scroll=Zoom  LMB=Pan  RMB/MMB=Marker  1-9=Column  y=AutoscaleY  Y=Y+10%  F/Shift+F=Outliers  R=Reset  Q/Esc=Exit"
        gap = f"Gap>{self.backend.gap_threshold:.2f}s"
        filt = f"Y outlier filter per side: {self.trim_outliers}"
        t1 = self.font.render(tips, True, FOOTER_TEXT_COLOR)
        t2 = self.font.render(gap, True, FOOTER_ACCENT_COLOR)
        t3 = self.font.render(filt, True, FOOTER_ACCENT_COLOR)
        self.screen.blit(t1, (8, y + 6))
        self.screen.blit(t2, (8, y + 22))
        self.screen.blit(t3, (220, y + 22))

    def run(self):
        running = True

        while running:
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    running = False

                elif ev.type == pygame.KEYDOWN:
                    if ev.key in (pygame.K_ESCAPE, pygame.K_q):
                        running = False
                    elif ev.key == pygame.K_r:
                        self.t0 = self.backend.t_min
                        self.t1 = self.backend.t_max
                        self.y_locked_lo = None
                        self.y_locked_hi = None
                        self._startup_autoscale_deadline = time.perf_counter() + INITIAL_Y_AUTOSCALE_SETTLE_SEC
                        self._startup_autoscale_pending = True
                        self._dirty = True
                    elif pygame.K_1 <= ev.key <= pygame.K_9:
                        idx = ev.key - pygame.K_1
                        if idx < self.backend.num_y_cols:
                            self.col_idx = idx
                            self._dirty = True
                    elif ev.key == pygame.K_g:
                        mods = pygame.key.get_mods()
                        if mods & pygame.KMOD_SHIFT:
                            self.backend.gap_threshold = max(0.5, self.backend.gap_threshold / 2.0)
                        else:
                            self.backend.gap_threshold *= 2.0
                        self._dirty = True
                    elif ev.key == pygame.K_f:
                        mods = pygame.key.get_mods()
                        if mods & pygame.KMOD_SHIFT:
                            self.trim_outliers = max(0, self.trim_outliers - 1)
                        else:
                            self.trim_outliers += 1
                        self._startup_autoscale_pending = False
                        self._request_render(autoscale_y=True)
                    elif ev.key == pygame.K_y:
                        mods = pygame.key.get_mods()
                        if mods & pygame.KMOD_SHIFT:
                            if self.y_locked_lo is not None and self.y_locked_hi is not None:
                                c = 0.5 * (self.y_locked_lo + self.y_locked_hi)
                                span = max(1e-12, self.y_locked_hi - self.y_locked_lo)
                                new_span = span * 1.10
                                self.y_locked_lo = c - 0.5 * new_span
                                self.y_locked_hi = c + 0.5 * new_span
                                self._startup_autoscale_pending = False
                                self._dirty = True
                        else:
                            self._startup_autoscale_pending = False
                            self._request_render(autoscale_y=True)

                elif ev.type == pygame.MOUSEBUTTONDOWN:
                    pr = self._plot_rect()
                    mx, my = ev.pos
                    inside = pr.collidepoint(mx, my)

                    if ev.button == 1 and inside:
                        self._pan_anchor = (mx, self.t0, self.t1)
                    elif ev.button == 3 and inside:
                        self.markers[0] = self._px_to_ts(mx - pr.left)
                    elif ev.button == 2 and inside:
                        self.markers[1] = self._px_to_ts(mx - pr.left)
                    elif ev.button == 4 and inside:
                        self._zoom(0.78, mx - pr.left)
                    elif ev.button == 5 and inside:
                        self._zoom(1.28, mx - pr.left)

                elif ev.type == pygame.MOUSEBUTTONUP:
                    if ev.button == 1:
                        self._pan_anchor = None

                elif ev.type == pygame.MOUSEMOTION:
                    if self._pan_anchor is not None:
                        pr = self._plot_rect()
                        mx, _ = ev.pos
                        dx = mx - self._pan_anchor[0]
                        span = self._pan_anchor[2] - self._pan_anchor[1]
                        dt = -dx / max(1, pr.width) * span
                        self.t0 = self._pan_anchor[1] + dt
                        self.t1 = self._pan_anchor[2] + dt
                        self._clamp_view()
                        self._dirty = True

                elif ev.type == pygame.VIDEORESIZE:
                    self._dirty = True

            if self._dirty:
                self._request_render(autoscale_y=(self.y_locked_lo is None or self.y_locked_hi is None))
                self._dirty = False

            latest = self.worker.get_latest()
            if latest is not None and latest.gen >= (self._result.gen if self._result else -1):
                self._result = latest
                if latest.used_autoscale and not self._startup_autoscale_pending:
                    self.y_locked_lo = latest.y_auto_lo
                    self.y_locked_hi = latest.y_auto_hi

            if self._startup_autoscale_pending and self._result is not None and self._result.used_autoscale:
                if time.perf_counter() >= self._startup_autoscale_deadline:
                    self.y_locked_lo = self._result.y_auto_lo
                    self.y_locked_hi = self._result.y_auto_hi
                    self._startup_autoscale_pending = False

            self.screen.fill(BG_COLOR)
            pr = self._plot_rect()

            if self._result is not None:
                self._blit_projected_result(pr, self._result)
                self._draw_grid(pr, self._result.y_lo, self._result.y_hi)
                self._draw_markers(pr)
            else:
                lbl = self.font_b.render("Loading preview...", True, LABEL_COLOR)
                self.screen.blit(lbl, (pr.centerx - lbl.get_width() // 2, pr.centery))

            self._draw_header()
            self._draw_footer()
            pygame.display.flip()
            self.clock.tick(60)

        pygame.quit()


def main():
    if len(sys.argv) > 1:
        path = sys.argv[1]
    else:
        csvs = [f for f in os.listdir(".") if f.lower().endswith(".csv")]
        if not csvs:
            print("Usage: python3 turboplot.py <file.csv>")
            sys.exit(1)
        path = csvs[0]
        print(f"No file specified, using: {path}")

    if not os.path.isfile(path):
        print(f"File not found: {path}")
        sys.exit(1)

    app = TurboPlotApp(path)
    app.run()


if __name__ == "__main__":
    main()
