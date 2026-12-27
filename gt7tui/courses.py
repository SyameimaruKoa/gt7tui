"""Course layout learning for the demo overlay map.

Implements docs spec (draft release): learn layouts from the
driving trail, adopt saved layouts instead of relearning,
keep variant layouts as diffs against a base layout, and
keep learning state in RAM. Storage is written only on
completion and on a 30 s periodic save, never per frame.
"""
from __future__ import annotations

import json
import math
import os
import time

_PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COURSE_FILE = os.path.join(_PROJECT_DIR, "gt7tui_courses.json")

PERIODIC_SAVE_S = 30.0
POINT_SPACING_M = 10.0
TELEPORT_M = 300.0
# Demo driving repeats the learned line within ~1 m, so
# 8 m sustained for 3 sampler hits (0.6 s) is already a
# different layout. 15 m x 5 missed short variant links
# (a brief chicane bypass) entirely.
DEVIATION_M = 8.0
DEVIATION_HITS = 3
MATCH_M = 40.0


def _dist(a, b):
    # Points are (x, z, y). Grade-separated crossings share
    # x/z but differ in y, so distance is always 3D.
    return math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2])


def clean_trail(trail):
    """Longest coherent segment; jumps over 80 m split segments."""
    segs, cur = [], []
    for q in trail or []:
        if not q or (cur and _dist(q, cur[-1]) > 80):
            if cur:
                segs.append(cur)
            cur = []
        if q:
            cur.append((float(q[0]), float(q[1]), float(q[2])))
    if cur:
        segs.append(cur)
    if not segs:
        return []
    return max(segs, key=lambda sg: sum(
        _dist(b, a) for a, b in zip(sg, sg[1:])))


def dist_to_trail(x, z, trail, y):
    best2 = 1e36
    pts = [q for q in trail if q]
    for a, b in zip(pts, pts[1:]):
        dx, dz = b[0] - a[0], b[1] - a[1]
        dy = b[2] - a[2]
        denom = dx * dx + dz * dz + dy * dy
        if denom == 0:
            t = 0.0
        else:
            t = ((x - a[0]) * dx + (z - a[1]) * dz
                 + (y - a[2]) * dy) / denom
            t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
        ex = x - (a[0] + t * dx)
        ez = z - (a[1] + t * dz)
        ey = y - (a[2] + t * dy)
        d2 = ex * ex + ez * ez + ey * ey
        if d2 < best2:
            best2 = d2
            if best2 < 0.25:
                break
    if len(pts) == 1:
        return _dist((x, z, y), pts[0])
    return math.sqrt(best2)


def sparse(trail, limit=200):
    pts = [q for q in trail if q]
    if len(pts) <= limit:
        return pts
    step = len(pts) / limit
    return [pts[int(i * step)] for i in range(limit)]


def frac_on(trail, target, th=25.0):
    pts = [q for q in trail if q]
    if not pts:
        return 0.0
    sample = pts[::max(1, len(pts) // 60)]
    sp = sparse(target)
    return (sum(1 for q in sample
                if dist_to_trail(q[0], q[1], sp, q[2]) < th)
            / len(sample))


def bbox(trail):
    xs = [q[0] for q in trail]
    zs = [q[1] for q in trail]
    ys = [q[2] for q in trail]
    return (min(xs), max(xs), min(zs), max(zs),
            min(ys), max(ys))


def trail_length(trail):
    return sum(_dist(b, a) for a, b in zip(trail, trail[1:])
               if _dist(b, a) <= 80)


def course_key(trail):
    cal = bbox(trail)
    return [round(cal[1] - cal[0]), round(cal[3] - cal[2]),
            round(trail_length(trail)),
            round(cal[5] - cal[4])]


def same_trail(a, b):
    """Same layout: >99% of sampled points within 12 m.

    A variant sharing most of the lap (measured 96.7% for a
    chicane difference) is distinct by this test.
    """
    if not a or not b:
        return False
    ba, bb = bbox(a), bbox(b)
    if any(abs(x - y) > 200 for x, y in zip(ba, bb)):
        return False
    # Both directions: a shortcut layout's points can all
    # lie on the base while the base extends far beyond it.
    return frac_on(a, b, th=12) > 0.99 and frac_on(b, a, th=12) > 0.99


def close_loop(pts):
    """Trim the duplicated head segment of a collected lap.

    A lap ends where it rejoins its own head, usually well
    past the first point. Closing end->first would draw a
    long straight chord across the course, worst when both
    points sit on a curve. Start the loop at the rejoin
    point so the closing segment is one step.
    """
    pts = [tuple(q) for q in pts if q]
    if len(pts) < 30:
        return pts
    head = pts[:max(3, len(pts) // 4)]
    dists = [_dist(pts[-1], q) for q in head]
    hi = min(range(len(dists)), key=lambda i: dists[i])
    if dists[hi] < 30:
        return pts[hi:]
    return pts


def make_diff(base, variant):
    """Diff segments of variant against base, or None.

    Returns (segments, base_rot): replacing
    rotated_base[start:end] with each segment trail, where
    rotated_base is base rotated by base_rot, reconstructs
    the variant. Rotating first keeps every segment inside
    the base instead of wrapping past its end, which used
    to duplicate most of the base on reconstruction.
    Shared sections are not stored. Returns None when the
    variant shares too little to be a variant.
    """
    if frac_on(variant, base, th=25) <= 0.7:
        return None
    sp = sparse(base)
    off = [dist_to_trail(q[0], q[1], sp, q[2]) > 20
           for q in variant]
    if not any(off):
        return [], 0
    if all(off):
        return None
    # Start both loops in the middle of the longest shared
    # run so no diff segment wraps past either trail's end.
    doubled = off + off
    best_start, best_len, run_start = 0, 0, None
    for i, is_off in enumerate(doubled):
        if not is_off and run_start is None:
            run_start = i
        if is_off or i == len(doubled) - 1:
            if run_start is not None:
                length = i - run_start + (0 if is_off else 1)
                if length > best_len:
                    best_start, best_len = run_start, length
                run_start = None
    s0 = (best_start + best_len // 2) % len(variant)
    variant = variant[s0:] + variant[:s0]
    rot = min(range(len(base)),
              key=lambda k: _dist(base[k], variant[0]))
    base = base[rot:] + base[:rot]
    sp = sparse(base)
    off = [dist_to_trail(q[0], q[1], sp, q[2]) > 20
           for q in variant]
    if not any(off):
        return [], rot
    # Runs of off-base points, in variant order. A run may
    # wrap around the start of the trail.
    runs = []
    i = 0
    n = len(variant)
    while i < n:
        if not off[i]:
            i += 1
            continue
        j = i
        while j < n and off[j]:
            j += 1
        runs.append([i, j])
        i = j
    if len(runs) > 1 and runs[0][0] == 0 and runs[-1][1] == n:
        first = runs.pop(0)
        runs[-1][1] = n + first[1]
    segments = []
    for a, b in runs:
        # Connection points: the shared points either side.
        start_pt = variant[(a - 1) % n]
        end_pt = variant[b % n]
        start = min(range(len(base)),
                    key=lambda k: _dist(base[k], start_pt))
        end = min(range(len(base)),
                  key=lambda k: _dist(base[k], end_pt))
        seg = [variant[k % n] for k in range(a, b)]
        segments.append({"start": start, "end": end,
                         "trail": [list(q) for q in seg]})
    # Segments must apply in base order without overlap.
    segments.sort(key=lambda s: s["start"])
    for prev, cur in zip(segments, segments[1:]):
        if cur["start"] < prev["end"]:
            return None
    if sum(len(s["trail"]) for s in segments) > 0.5 * n:
        return None
    if any(seg["end"] < seg["start"] for seg in segments):
        return None
    return segments, rot


def rotate_loop(trail):
    """Start a closed loop on its straightest point.

    The closing segment end->start is a straight chord; on a
    curve it shows as a kink at the start/end. Rotating the
    loop so that point sits on a straight makes it invisible.
    """
    pts = [tuple(q) for q in trail if q]
    if len(pts) < 10:
        return pts
    best, best_turn = 0, None
    for i in range(len(pts)):
        a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
        v1 = (b[0] - a[0], b[1] - a[1])
        v2 = (c[0] - b[0], c[1] - b[1])
        n1, n2 = math.hypot(*v1), math.hypot(*v2)
        if n1 == 0 or n2 == 0:
            continue
        turn = 1.0 - (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)
        if best_turn is None or turn < best_turn:
            best, best_turn = i, turn
    return pts[best:] + pts[:best]


def apply_diff(base, segments):
    out = []
    pos = 0
    for seg in sorted(segments, key=lambda s: s["start"]):
        out.extend(base[pos:seg["start"]])
        out.extend(tuple(q) for q in seg["trail"])
        pos = seg["end"]
    out.extend(base[pos:])
    return out


class CourseStore:
    """Learning state machine, advanced by the sampler thread.

    States: collecting (append points in driving order) and
    frozen (a complete saved/closed layout is displayed;
    only sustained deviation drops back to collecting).
    """

    def __init__(self, path=COURSE_FILE, clock=time.time):
        self.path = path
        self.clock = clock
        self.courses = self._load()
        self._recon = {}
        self.trail = []
        self.cal = None
        self.car_id = None
        self.dev_count = 0
        self.rejected = set()
        self.recent = []
        self.match_t = 0.0
        self.cand_t = 0.0
        self.cand_list = []
        self.dirty = False
        self.last_write = clock()
        self.pending_partial = None
        self.display_cal = None
        self.adopted_entry = None
        self.episode_trail = []
        self.last_lap = None
        self.last_pos_t = None
        self.repair_gap = None
        self.repair_points = []

    # -- storage -------------------------------------------------

    def _load(self):
        try:
            with open(self.path, encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, list):
                return [c for c in data if isinstance(c, dict)]
        except Exception:
            pass
        # Corrupt or missing file: start empty and relearn.
        return []

    def _write(self):
        # Round coordinates once: full float repr made the
        # file 1.5 MB and each dump ~0.6 s of CPU.
        for e in self.courses:
            if e.get("_rounded"):
                continue
            for seg in [e] + list(e.get("diff") or []):
                if seg.get("trail"):
                    seg["trail"] = [[round(v, 1) for v in q]
                                     for q in seg["trail"]]
            e["_rounded"] = True
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.courses, f,
                          separators=(",", ":"))
            os.replace(tmp, self.path)
            self.dirty = False
            self.last_write = self.clock()
        except Exception:
            pass

    def _maybe_write_periodic(self):
        # Merge/write only when the periodic save is due.
        # Doing it on every sampler tick put trail math on
        # the learning path for no benefit.
        if self.clock() - self.last_write < PERIODIC_SAVE_S:
            return
        if self.pending_partial is not None:
            self._merge_partial(self.pending_partial)
            self.pending_partial = None
            self.dirty = True
        if self.dirty:
            self._write()

    # -- entry helpers -------------------------------------------

    def reconstruct(self, entry):
        """Full trail of an entry, from base + diff if variant."""
        key = id(entry)
        hit = self._recon.get(key)
        if hit is not None:
            return hit
        if entry.get("trail"):
            trail = [tuple(q) for q in entry["trail"]]
        elif entry.get("base") is not None and entry.get("diff") is not None:
            base = self._find_base(entry["base"])
            if base is None:
                trail = []
            else:
                bt = self.reconstruct(base)
                rot = entry.get("base_rot") or 0
                trail = apply_diff(bt[rot:] + bt[:rot],
                                   entry["diff"])
        else:
            trail = []
        self._recon[key] = trail
        return trail

    def _find_base(self, base_key):
        for c in self.courses:
            if c.get("key") == base_key and c.get("trail"):
                return c
        return None

    def _entry_id(self, entry):
        return tuple(entry.get("key") or ())

    def _complete_entries(self):
        return [c for c in self.courses if not c.get("partial")]

    def _drop_contained_partials(self, trail):
        kept = []
        for c in self.courses:
            if c.get("partial"):
                ct = clean_trail(c.get("trail") or [])
                if ct and (same_trail(ct, trail)
                           or frac_on(ct, trail, th=25) > 0.9):
                    continue
            kept.append(c)
        self.courses = kept

    def _merge_partial(self, trail):
        trail = clean_trail(trail)
        if len(trail) < 30:
            return
        for c in self._complete_entries():
            if frac_on(trail, self.reconstruct(c), th=25) > 0.99:
                return
        for c in self.courses:
            if not c.get("partial"):
                continue
            ct = clean_trail(c.get("trail") or [])
            if not ct:
                continue
            if (same_trail(trail, ct)
                    or frac_on(ct, trail, th=25) > 0.9
                    or frac_on(trail, ct, th=25) > 0.9):
                if len(trail) > len(ct):
                    c["trail"] = [list(q) for q in trail]
                    c["key"] = course_key(trail)
                    c["cal"] = list(bbox(trail))
                return
            stitched = self._stitch(ct, trail)
            if stitched is not None:
                c["trail"] = [list(q) for q in stitched]
                c["key"] = course_key(stitched)
                c["cal"] = list(bbox(stitched))
                return
        self.courses.append({
            "key": course_key(trail), "cal": list(bbox(trail)),
            "partial": True,
            "trail": [list(q) for q in trail]})

    @staticmethod
    def _stitch(a, b):
        """Join two partial arcs that overlap at the seam."""
        for first, second in ((a, b), (b, a)):
            for k in range(min(10, len(first))):
                seam = first[len(first) - 1 - k]
                near = min(range(min(10, len(second))),
                           key=lambda i: _dist(second[i], seam))
                if _dist(second[near], seam) < 15:
                    return first[:len(first) - k] + second[near + 1:]
        return None

    def save_complete(self, trail):
        """Save a closed lap immediately (completion write)."""
        # Telemetry gaps leave >80 m jumps in a genuine lap;
        # clean_trail would keep only the longest segment and
        # the lap would never close. Keep every point: the
        # display breaks the line at jumps.
        trail = close_loop(list(trail))
        if len(trail) < 30:
            return None
        bb = bbox(trail)
        if bb[1] - bb[0] > 12000 or bb[3] - bb[2] > 12000:
            # No single layout spans this: stitched across
            # courses during transitions.
            self.pending_partial = trail
            return None
        if max((_dist(a, b) for a, b in zip(trail, trail[1:])),
               default=0) > 300:
            # A jump no packet loss explains: stitched
            # together, not one layout.
            self.pending_partial = trail
            return None
        if _dist(trail[-1], trail[0]) > 60:
            # Does not actually close: never a complete course.
            self.pending_partial = trail
            return None
        trail = rotate_loop(trail)
        for c in self._complete_entries():
            ct = self.reconstruct(c)
            if same_trail(trail, ct) or (
                    frac_on(trail, ct, th=25) >= 0.995
                    and frac_on(ct, trail, th=25) >= 0.995):
                # Same layout learned again (gaps made the
                # strict test fail): merge into the existing
                # entry, keeping whichever trail has fewer
                # packet-loss gaps.
                def gaps(t):
                    return sum(1 for a, b in zip(t, t[1:])
                               if _dist(a, b) > 35)
                if gaps(trail) < gaps(ct) and c.get("trail"):
                    c["trail"] = [list(q) for q in trail]
                    c["key"] = course_key(trail)
                    c["cal"] = list(bbox(trail))
                self._drop_contained_partials(trail)
                self.dirty = True
                self._write()
                return c
        # Variant of a known base layout: store diff only.
        best = None
        for c in self._complete_entries():
            root = c if c.get("trail") else self._find_base(
                c.get("base"))
            if root is None:
                continue
            base_trail = self.reconstruct(root)
            frac = frac_on(trail, base_trail, th=25)
            if best is None or frac > best[0]:
                best = (frac, root, base_trail)
        entry = {"key": course_key(trail),
                 "cal": list(bbox(trail)), "partial": False}
        segments = None
        if best is not None and best[0] > 0.7:
            made = make_diff(best[2], trail)
            if made is not None:
                segments, rot = made
                bt = best[2]
                recon = apply_diff(bt[rot:] + bt[:rot], segments)
                # Never store a diff that does not rebuild
                # the learned layout; fall back to full.
                if (abs(trail_length(recon) - trail_length(trail))
                        > 0.05 * trail_length(trail)
                        or frac_on(trail, recon, th=8) < 0.99
                        or frac_on(recon, trail, th=8) < 0.99):
                    segments = None
        if segments:
            entry["base"] = best[1]["key"]
            entry["base_rot"] = rot
            entry["diff"] = segments
        else:
            entry["trail"] = [list(q) for q in trail]
        self.courses.append(entry)
        self._recon.pop(id(entry), None)
        self._drop_contained_partials(trail)
        self._write()
        return entry

    # -- identification ------------------------------------------

    def _candidates_at(self, x, z, y):
        found = []
        for c in self._complete_entries():
            if self._entry_id(c) in self.rejected:
                continue
            trail = self.reconstruct(c)
            if len(trail) < 30:
                continue
            cal = bbox(trail)
            if not (cal[0] - MATCH_M <= x <= cal[1] + MATCH_M
                    and cal[2] - MATCH_M <= z <= cal[3] + MATCH_M):
                continue
            if dist_to_trail(x, z, sparse(trail), y) < MATCH_M:
                found.append((cal[1] - cal[0], cal[3] - cal[2],
                              c, trail))
        if not found:
            return []
        # Variants share bbox size; a different course whose
        # coordinates happen to overlap (Sarthe vs Fuji) does
        # not. Keep only the size group of the smallest.
        w0, h0 = min((w + h, w, h) for w, h, _c, _t in found)[1:]
        return [(c, t) for w, h, c, t in found
                if abs(w - w0) < 0.25 * w0
                and abs(h - h0) < 0.25 * h0]

    def candidates(self, x, z, y, collected=None):
        now = self.clock()
        if now - self.cand_t < 1.0:
            return self.cand_list
        self.cand_t = now
        found = self._candidates_at(x, z, y)
        if collected and len(collected) >= 30:
            # A candidate must explain the path driven so
            # far, not merely pass near the current point:
            # coordinate-overlapping courses from elsewhere
            # touched the point but none of the trail.
            found = [(c, t) for c, t in found
                     if frac_on(collected, t, th=25) > 0.8]
        self.cand_list = [
            t[::max(1, len(t) // 400)] for _c, t in found]
        return self.cand_list

    def _adopt(self, entry, trail):
        self.trail = list(trail)
        self.adopted_entry = entry
        self.cal = bbox(self.trail)
        self.display_cal = self.cal
        self.dev_count = 0
        # Rejections persist through adoption: a momentary
        # misidentification (another course whose coordinates
        # overlap) must not resurrect the layout the car just
        # deviated from and discard the learning in progress.
        # They clear on car change, teleport, or completion.
        return self.cal

    def _try_adopt(self, x, z, y):
        # While learning a variant (something was rejected),
        # require collected evidence before adopting anything:
        # a short seed near an overlapping course is not proof.
        if self.rejected and len(self.trail) < 30:
            return None
        for entry, trail in sorted(
                self._candidates_at(x, z, y),
                key=lambda et: -len(et[1])):
            # Do not adopt a layout the collected trail has
            # already deviated from: that is a variant being
            # learned, not this layout. Evidence is the whole
            # collected trail past the seed (the seed can hold
            # points from before the deviation was detected).
            # A combined layout made of individual courses
            # deviates from each of them somewhere, so none
            # of them is adopted and learning continues.
            if len(self.trail) >= 30 and any(
                    dist_to_trail(q[0], q[1], sparse(trail), q[2]) > 25
                    for q in self.trail[15::max(
                        1, len(self.trail) // 60)]):
                continue
            if self.rejected:
                self.episode_trail = list(self.trail)
            self.pending_partial = None
            return self._adopt(entry, trail)
        return None

    def _try_resume_partial(self, x, z, y):
        best = None
        if self.pending_partial:
            ct = clean_trail(self.pending_partial)
            if len(ct) >= 30:
                k = min(range(len(ct)),
                        key=lambda i: _dist(ct[i], (x, z, y)))
                if _dist(ct[k], (x, z, y)) < 25:
                    best = (ct, k)
        for c in self.courses:
            if not c.get("partial"):
                continue
            ct = clean_trail(c.get("trail") or [])
            if len(ct) < 30:
                continue
            k = min(range(len(ct)),
                    key=lambda i: _dist(ct[i], (x, z, y)))
            if _dist(ct[k], (x, z, y)) < 25:
                if best is None or len(ct) > len(best[0]):
                    best = (ct, k)
        if best is None:
            return False
        ct, k = best
        # Keep the arc ahead of the car; the arc behind is
        # re-collected before the lap closes.
        self.trail = list(ct[k:])
        return True

    # -- state machine -------------------------------------------

    def update(self, frame):
        x, z = frame.position_xyz.x, frame.position_xyz.z
        y = frame.position_xyz.y
        if self.car_id != frame.car_id:
            self.car_id = frame.car_id
            self.cal = None
            self.trail = []
            self.dev_count = 0
            self.rejected.clear()
            self.recent = []
            self.episode_trail = []
        self.recent.append((x, z, y))
        self.recent = self.recent[-12:]
        self._maybe_write_periodic()
        now_t = self.clock()
        dt = (now_t - self.last_pos_t
              if self.last_pos_t is not None else 0.2)
        self.last_pos_t = now_t
        # Sampler stalls (heavy trail math, GC) stretch dt;
        # at 300 km/h a 0.8 s stall is a 67 m step, which is
        # driving, not a menu transition.
        # Telemetry interruptions freeze the position, then
        # it jumps by the distance driven meanwhile (seen
        # repeatedly, ~30 s apart, on the long course).
        # That is a recording gap, not a menu transition:
        # only jumps no interruption explains reset state.
        jump_limit = max(300.0, 120.0 * dt + 30.0)
        if (len(self.recent) >= 2
                and _dist(self.recent[-1], self.recent[-2])
                > jump_limit):
            # Position jump no driving can make in one sampler
            # step (0.2 s): menu transition to another course.
            # Episode/rejection state from the previous course
            # must not carry over, or learning never closes.
            keep = self.episode_trail or (
                [] if self.frozen else self.trail)
            if len(keep) >= 30:
                self.pending_partial = clean_trail(keep)
            self.cal = None
            self.adopted_entry = None
            self.trail = [(x, z, y)]
            self.dev_count = 0
            self.rejected.clear()
            self.episode_trail = []
            self.display_cal = None
            return None

        if self.cal is not None:
            # Gap repair: while driving an adopted layout,
            # collect points across a packet-loss gap and
            # splice them in, so complete data heals itself
            # on later laps instead of keeping straight cuts.
            if self.repair_gap is not None:
                i = self.repair_gap
                if i + 1 < len(self.trail):
                    if (not self.repair_points
                            or _dist((x, z, y),
                                     self.repair_points[-1])
                            > POINT_SPACING_M):
                        self.repair_points.append((x, z, y))
                    if _dist((x, z, y), self.trail[i + 1]) < 25:
                        # Partial repair: keep the coherent
                        # runs, drop points across a telemetry
                        # jump, and splice what fits. The gap
                        # shrinks even if it does not vanish.
                        rp = []
                        for q in self.repair_points:
                            if rp and _dist(q, rp[-1]) > 300:
                                continue
                            rp.append(q)
                        self.repair_points = rp
                        merged = (self.trail[:i + 1]
                                  + self.repair_points
                                  + self.trail[i + 1:])
                        self.trail = merged
                        self.cal = bbox(merged)
                        self.display_cal = self.cal
                        if self.adopted_entry is not None:
                            e = self.adopted_entry
                            e.pop("base", None)
                            e.pop("base_rot", None)
                            e.pop("diff", None)
                            e["trail"] = [list(q) for q in merged]
                            e["key"] = course_key(merged)
                            e["cal"] = list(self.cal)
                            self.dirty = True
                            self._write()
                        self.repair_gap = None
                        self.repair_points = []
                        return self.cal
                else:
                    self.repair_gap = None
                    self.repair_points = []
            elif (self.adopted_entry is not None
                    and self.adopted_entry.get("trail")):
                for i in range(len(self.trail) - 1):
                    if (_dist(self.trail[i], self.trail[i + 1]) > 35
                            and _dist((x, z, y),
                                      self.trail[i]) < 25):
                        self.repair_gap = i
                        self.repair_points = []
                        break
            if self.trail and dist_to_trail(x, z, self.trail, y) > DEVIATION_M:
                self.dev_count += 1
                if self.dev_count >= DEVIATION_HITS:
                    # Sustained deviation: wrong layout. Reject
                    # it, then adopt another saved layout if
                    # one matches, else learn from here.
                    for c in self._complete_entries():
                        if same_trail(self.trail,
                                      self.reconstruct(c)):
                            self.rejected.add(self._entry_id(c))
                    self.cal = None
                    self.adopted_entry = None
                    # Seed learning with the recent path so
                    # the map switches to LEARNING at once
                    # instead of freezing on the old layout
                    # until enough new points accumulate.
                    seed = []
                    for q in self.recent:
                        if not seed or _dist(q, seed[-1]) > POINT_SPACING_M:
                            seed.append(q)
                    if self.episode_trail:
                        # A section-matching layout was adopted
                        # mid-episode and deviated again: resume
                        # the whole collected path, do not start
                        # learning over from the seed.
                        trail = list(self.episode_trail)
                        for q in seed:
                            if _dist(q, trail[-1]) > POINT_SPACING_M:
                                trail.append(q)
                        self.trail = trail
                    else:
                        self.trail = seed
                    self.episode_trail = list(self.trail)
                    self.dev_count = 0
                    self.match_t = 0.0
                else:
                    return self.cal
            else:
                self.dev_count = 0
                # Rejections accumulate for the whole session
                # on this course: a combined layout matches
                # each individual course for a whole section,
                # so clearing on sustained on-layout driving
                # resurrects the previous individual course
                # at every section change. They clear only on
                # car change, teleport, or completion.
                if self.episode_trail and (
                        _dist((x, z, y),
                              self.episode_trail[-1])
                        > POINT_SPACING_M):
                    self.episode_trail.append((x, z, y))
                    self.pending_partial = list(self.episode_trail)
                    if (len(self.episode_trail) % 25 == 0
                            and frac_on(self.episode_trail,
                                        self.trail, th=25.0)
                            > 0.99):
                        # Collected path lies entirely on the
                        # adopted layout: genuine switch-back,
                        # episode over. A combined layout's
                        # path deviates somewhere, so it stays.
                        self.episode_trail = []
                        self.pending_partial = None
                        self.rejected.clear()
                return self.cal

        # Collecting: adopt a saved complete layout if on one.
        now = self.clock()
        if now - self.match_t > 1.0:
            self.match_t = now
            adopted = self._try_adopt(x, z, y)
            if adopted is not None:
                return adopted
            if len(self.trail) <= 1:
                self._try_resume_partial(x, z, y)

        if not self.trail:
            self.trail = [(x, z, y)]
            return self.display_cal
        jump = _dist((x, z, y), self.trail[-1])
        if jump > TELEPORT_M:
            # Teleport / course change: start over. The RAM
            # partial is kept for the next periodic save.
            if len(self.trail) >= 30:
                self.pending_partial = list(self.trail)
            self.trail = [(x, z, y)]
            self.rejected.clear()
            self.episode_trail = []
            self.display_cal = None
            return None
        if jump > POINT_SPACING_M:
            self.trail.append((x, z, y))
            self.pending_partial = list(self.trail)
            if self.rejected:
                self.episode_trail = list(self.trail)
        # Display scale: keep the previous layout's bbox
        # while learning, growing it only as the new trail
        # exceeds it. Scaling to the short collected trail
        # made the map zoom and its start/end jump around.
        cal = bbox(self.trail)
        # Anchor scale to the collected trail with headroom.
        # Union with the previous layout's bbox kept growing
        # across courses and shrank the map to a corner.
        mx = max(100.0, 0.2 * (cal[1] - cal[0]))
        mz = max(100.0, 0.2 * (cal[3] - cal[2]))
        cal = (cal[0] - mx, cal[1] + mx, cal[2] - mz,
               cal[3] + mz, cal[4], cal[5])
        self.display_cal = cal
        lap = getattr(frame, "current_lap", None)
        lap_changed = (lap is not None and self.last_lap is not None
                       and lap > self.last_lap)
        if lap is not None:
            self.last_lap = lap
        if len(self.trail) <= 60:
            return cal
        cal = bbox(self.trail)
        w, h = cal[1] - cal[0], cal[3] - cal[2]
        length = trail_length(self.trail)
        head = self.trail[:max(3, len(self.trail) // 4)]
        dists = [_dist((x, z, y), q) for q in head]
        hi = min(range(len(dists)), key=lambda i: dists[i])
        # Closure: lap counter advancing is proof a full lap
        # was driven. Otherwise arc length must cover the
        # bbox (elongated courses are ~1.4*(w+h); the old
        # 2.2*max(w,h) never closed them, learning ran for
        # laps). Head rejoin within 30 m either way.
        if ((lap_changed and length > 1.25 * (w + h))
                or (length > 1.25 * (w + h) and dists[hi] < 30)):
            trimmed = self.trail[hi:]
            if _dist((x, z, y), trimmed[-1]) > 1:
                trimmed.append((x, z, y))
            entry = self.save_complete(trimmed)
            if entry is not None:
                self.pending_partial = None
                self.rejected.clear()
                self.episode_trail = []
                return self._adopt(entry, self.reconstruct(entry)
                                   if entry.get("diff") is not None
                                   else trimmed)
            # Save failed (trimmed arc does not close):
            # keep the whole collected trail, do not throw
            # away everything before the rejoin point.
            return self.display_cal
        return self.display_cal

    @property
    def frozen(self):
        return self.cal is not None

    def display_trail(self):
        trail = rotate_loop(self.trail) if self.frozen else self.trail
        step = max(1, len(trail) // 400)
        return list(trail[::step])
