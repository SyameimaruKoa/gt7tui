"""OBS browser-source overlays.

Three layouts share one JSON feed:
  /overlay       transparent, corner panel over the game video
  /overlay/21-9  top/bottom letterbox bars (21:9 content in 16:9)
  /overlay/4-3   left/right pillarbox panels (4:3 content in 16:9)

Content policy matches the TUI: information the game does not show
(or shows only roughly) is the subject. Pedal in/out, intervention
and TCS/ASM lamps are on the game screen already, so they are not
the subject here.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


_TRAIL = []
_CAL = None
_CAL_CAR = None
_COURSE_FILE = os.path.join(os.path.expanduser("~"), ".gt7tui_courses.json")
_SAVED = None
_CAND = None
_CAND_HITS = []
_CAND_CAL = None
_REJECTED_TRAILS = []
_CAND_DEV = 0
_DEV_PTS = []
_LAST_SAVE_LEN = 0
_DEV_COUNT = 0
_CAL_KEY = None
_SIG = None
_SIG_SINCE = 0.0
_CAND_LIST = []
_CAND_LIST_T = 0.0
_MATCH_T = 0.0
_CAL_T = 0.0
_MAP_CACHE = None
_MAP_CACHE_T = 0.0
_CLEAN_CACHE = {}


def _load_courses():
    global _SAVED
    if _SAVED is None:
        try:
            with open(_COURSE_FILE, encoding="utf-8") as f:
                _SAVED = json.load(f)
        except Exception:
            _SAVED = []
    return _SAVED


def _save_course(trail, cal, partial=False):
    trail = _clean_trail(trail)
    if len(trail) < 30:
        return
    xs = [q[0] for q in trail]; zs = [q[1] for q in trail]
    cal = (min(xs), max(xs), min(zs), max(zs))
    # No course ID in telemetry: identify a course by its trail
    # bbox dimensions + lap length, accumulate across sessions.
    pts = [q for q in trail if q]
    length = sum(math.hypot(b[0] - a[0], b[1] - a[1])
                 for a, b in zip(pts, pts[1:])
                 if math.hypot(b[0] - a[0], b[1] - a[1]) <= 80)
    key = [round(cal[1] - cal[0]), round(cal[3] - cal[2]), round(length)]
    courses = _load_courses()
    merged = None
    for c in courses:
        ct = _clean_trail(c["trail"])
        # Partial saves grow by inclusion: a 50-point partial is
        # contained in the 100-point one, not _same_trail. Merge
        # by containment or every save spawns a new entry.
        if (_same_trail(trail, ct)
                or _frac_on(ct, trail, th=25) > 0.9
                or _frac_on(trail, ct, th=25) > 0.9):
            if merged is None:
                merged = c
                if len(trail) >= len(c["trail"]) or not partial:
                    c["trail"] = [list(q) for q in trail]
                    c["cal"] = list(cal)
                    c["key"] = key
                    c["partial"] = partial
    if merged is None:
        courses.append({"key": key, "cal": list(cal), "partial": partial,
                        "trail": [list(q) for q in trail]})
        if not partial:
            courses[:] = [c for c in courses
                          if not (c.get("partial")
                                  and _frac_on(_clean_trail(c["trail"]),
                                               trail, th=25) > 0.9)]
    else:
        # Collapse duplicate partials of the same course/variant:
        # they were the re-adoption source after a rejection.
        # Drop partials contained in the merged trail too: a
        # subset partial is not _same_trail, so it survived and
        # kept competing with the complete course.
        courses[:] = [c for c in courses if c is merged
                      or not (_same_trail(_clean_trail(c["trail"]),
                                          _clean_trail(merged["trail"]))
                              or (c.get("partial")
                                  and _frac_on(_clean_trail(c["trail"]),
                                               _clean_trail(merged["trail"]),
                                               th=25) > 0.9))]
    try:
        with open(_COURSE_FILE, "w", encoding="utf-8") as f:
            json.dump(courses, f)
    except Exception:
        pass


def _clean_cached(trail):
    key = (id(trail), len(trail))
    hit = _CLEAN_CACHE.get(key)
    if hit is None:
        hit = _clean_trail(trail)
        if len(_CLEAN_CACHE) > 64:
            _CLEAN_CACHE.clear()
        _CLEAN_CACHE[key] = hit
    return hit


def _clean_trail(trail):
    # A merged trail can contain two offset copies of the loop
    # (jump between them). Keep only the longest coherent segment.
    segs, cur = [], []
    for q in trail:
        if not q or (cur and math.hypot(q[0] - cur[-1][0],
                                        q[1] - cur[-1][1]) > 80):
            if cur:
                segs.append(cur)
            cur = []
        if q:
            cur.append(tuple(q))
    if cur:
        segs.append(cur)
    if not segs:
        return []
    return max(segs, key=lambda sg: sum(
        math.hypot(b[0] - a[0], b[1] - a[1])
        for a, b in zip(sg, sg[1:])))


def _dist_to_trail(x, z, trail):
    best = 1e18
    pts = [q for q in trail if q]
    for a, b in zip(pts, pts[1:]):
        dx, dz = b[0] - a[0], b[1] - a[1]
        t = 0.0 if dx == dz == 0 else max(0.0, min(1.0,
            ((x - a[0]) * dx + (z - a[1]) * dz) / (dx * dx + dz * dz)))
        best = min(best, math.hypot(x - (a[0] + t * dx),
                                    z - (a[1] + t * dz)))
    return best


def _sparse(trail, limit=200):
    pts = [q for q in trail if q]
    if len(pts) <= limit:
        return pts
    step = len(pts) / limit
    return [pts[int(i * step)] for i in range(limit)]


def _frac_on(trail, target, th=12.0):
    pts = [q for q in trail if q]
    sample = pts[::max(1, len(pts) // 60)]
    if not sample:
        return 0.0
    return (sum(1 for q in sample
                if _dist_to_trail(q[0], q[1], _sparse(target)) < th)
            / len(sample))


_BBOX_CACHE = {}

def _bbox(trail):
    key = (id(trail), len(trail))
    hit = _BBOX_CACHE.get(key)
    if hit is not None:
        return hit
    pts = [q for q in trail if q]
    if not pts:
        return None
    box = (min(q[0] for q in pts), max(q[0] for q in pts),
           min(q[1] for q in pts), max(q[1] for q in pts))
    if len(_BBOX_CACHE) > 64:
        _BBOX_CACHE.clear()
    _BBOX_CACHE[key] = box
    return box


def _same_trail(a, b):
    # Same course/variant (incl. a partial contained in a longer
    # trail): >99% of sampled points within 12 m. Chicane vs
    # no-chicane measured 96.7% -- distinct.
    ba = _bbox(a); bb = _bbox(b)
    if ba is None or bb is None:
        return False
    if any(abs(x - y) > 200 for x, y in zip(ba, bb)):
        return False
    return _frac_on(a, b) > 0.99 or _frac_on(b, a) > 0.99


def _is_rejected(trail):
    return any(_same_trail(trail, r) for r in _REJECTED_TRAILS)


def _reject(trail):
    trail = [tuple(q) for q in trail if q]
    if trail and not _is_rejected(trail):
        _REJECTED_TRAILS.append(trail)


def _match_saved(x, z):
    for c in sorted(_load_courses(),
                    key=lambda c: -len(c["trail"])):
        cleaned = _clean_cached(c["trail"])
        if len(cleaned) < 30 or _is_rejected(cleaned):
            continue
        xs = [q[0] for q in cleaned]; zs = [q[1] for q in cleaned]
        cal = (min(xs), max(xs), min(zs), max(zs))
        if cal[0] - 40 <= x <= cal[1] + 40 and \
                cal[2] - 40 <= z <= cal[3] + 40:
            if _dist_to_trail(x, z, _sparse(cleaned)) < 40:
                return c
    return None


def _map_cal(frame):
    # Trail/calibration live server-side: an OBS browser-source
    # refresh must not wipe the lap of trail the calibration
    # needs (that was why the dot never settled).
    global _CAL, _CAL_CAR, _CAND, _CAND_HITS, _CAND_CAL, _DEV_COUNT, _CAL_KEY, _CAND_DEV, _LAST_SAVE_LEN, _CAL_T
    x, z = frame.position_xyz.x, frame.position_xyz.z
    # A rejection is scoped to its course area: it survives car
    # changes (clearing it there restarted the reject/re-adopt
    # loop) and is forgotten only far from that course.
    _REJECTED_TRAILS[:] = [
        r for r in _REJECTED_TRAILS
        if min(q[0] for q in r) - 1000 <= x <= max(q[0] for q in r) + 1000
        and min(q[1] for q in r) - 1000 <= z <= max(q[1] for q in r) + 1000]
    pts = [q for q in _TRAIL if q]
    now = time.time()
    dt = now - _CAL_T if _CAL_T else 0.0
    _CAL_T = now
    # A slow /data poll at 500 km/h moves >500 m between calls:
    # that is not a teleport. Allow distance by elapsed time.
    teleport = max(500.0, frame.speed_kph / 3.6 * dt * 1.5 + 100.0)
    near_last = min((math.hypot(x - q[0], z - q[1]) for q in _sparse(pts)),
                    default=0.0)
    if _CAL_CAR != frame.car_id or (pts and _CAL is None
                                    and near_last > teleport):
        if _CAL is None and len(pts) > 40:
            xs = [q[0] for q in pts]; zs = [q[1] for q in pts]
            _save_course(_TRAIL, (min(xs), max(xs), min(zs), max(zs)),
                         partial=True)
        _TRAIL.clear()
        _CAL = None
        _CAL_KEY = None
        _CAL_CAR = frame.car_id
        _CAND = _match_saved(x, z)
        _CAND_HITS = [(x, z)] if _CAND else []
        _CAND_CAL = None
    if _CAL is not None or len(pts) > 60:
        # Frozen or adopted: keep the first lap only. But if the car is far
        # from every trail point, the frozen/saved course is the
        # wrong one (false match / early close): reset and relearn.
        if pts and _dist_to_trail(x, z, _sparse(pts)) > 25:
            _DEV_COUNT += 1
            _DEV_PTS.append((x, z))
            if _DEV_COUNT >= 5:
                # Wrong variant (e.g. chicane vs no-chicane): the
                # car leaves the saved line where they differ.
                # Reject by trail similarity so duplicate partials
                # of the same variant cannot be re-adopted, and
                # seed relearning with the deviating points.
                _reject(pts)
                _TRAIL.clear()
                _TRAIL.extend(_DEV_PTS)
                _DEV_PTS.clear()
                _CAL = None
                _CAL_KEY = None
                _DEV_COUNT = 0
                _LAST_SAVE_LEN = 0
            elif _CAL is not None:
                return _CAL
        else:
            _DEV_COUNT = 0
            _DEV_PTS.clear()
            if _CAL is not None:
                return _CAL
    global _MATCH_T
    if _CAL is None and _CAND is None and time.time() - _MATCH_T > 1.0:
        # Retry: the first frame may miss the saved trail (line /
        # poll spacing), and then adoption would never happen.
        # Throttled: matching every 100 ms poll stalls /data.
        _MATCH_T = time.time()
        _CAND = _match_saved(x, z)
        _CAND_HITS = [(x, z)] if _CAND else []
    if _CAND is not None:
        cleaned = _clean_cached(_CAND["trail"])
        xs = [q[0] for q in cleaned]; zs = [q[1] for q in cleaned]
        _CAND_CAL = (min(xs), max(xs), min(zs), max(zs))
        # Unknown-course guard: a saved map is adopted only after
        # the car stays on its trail at 3 points >150 m apart.
        # Until then the fresh trail below is what gets drawn.
        if _dist_to_trail(x, z, _sparse(cleaned)) > 40:
            _CAND_DEV += 1
            if _CAND_DEV >= 5:
                _reject(cleaned)
                _CAND = None
                _CAND_HITS = []
                _CAND_CAL = None
                _CAND_DEV = 0
        elif not (_CAND_DEV := 0) and all(
                math.hypot(x - a, z - b) > 150 for a, b in _CAND_HITS):
            _CAND_HITS.append((x, z))
            if len(_CAND_HITS) >= 3:
                _TRAIL.clear()
                _TRAIL.extend(cleaned)
                partial = (_CAND.get("partial", False)
                           or len(cleaned) < len(
                               [q for q in _CAND["trail"] if q]))
                _CAL = None if partial else tuple(_CAND["cal"])
                _CAL_KEY = None if partial else tuple(_CAND["key"])
                _CAND = None
                _CAND_HITS = []
                _CAND_CAL = None
                if not partial:
                    return _CAL
    pts = [q for q in _TRAIL if q]
    if not pts:
        _TRAIL.append((x, z))
    else:
        jump = math.hypot(x - pts[-1][0], z - pts[-1][1])
        near_i = min(range(len(_TRAIL)),
                     key=lambda i: 1e18 if not _TRAIL[i] else
                     math.hypot(x - _TRAIL[i][0], z - _TRAIL[i][1]))
        near_d = math.hypot(x - _TRAIL[near_i][0], z - _TRAIL[near_i][1])
        if len(pts) > 200 and near_d < 12:
            pass  # already covered: no duplicate lap over the trail
        elif jump > 80 and near_d <= 300:
            # Merging a partial trail: the car resumes mid-arc, so
            # insert in lap order at the nearest point instead of
            # appending at the end (that drew chords / disorder).
            if near_i == 0:
                _TRAIL.insert(0, (x, z))
            elif near_i == len(_TRAIL) - 1:
                _TRAIL.append((x, z))
            else:
                _TRAIL.insert(near_i + 1, (x, z))
        elif jump > 80:
            # Teleport to somewhere unrelated: break the segment
            # instead of drawing a straight chord across the map.
            _TRAIL.append(None)
            _TRAIL.append((x, z))
        elif jump > 10:
            _TRAIL.append((x, z))
    if _TRAIL and None in _TRAIL:
        last = _TRAIL[len(_TRAIL) - 1 - _TRAIL[::-1].index(None) + 1:]
        last_pts = [q for q in last if q]
        seg_len = sum(math.hypot(b[0] - a[0], b[1] - a[1])
                      for a, b in zip(last_pts, last_pts[1:]))
        if seg_len > 1000:
            _TRAIL[:] = last
    pts = [q for q in _TRAIL if q]
    if len(pts) > 30:
        xs = [q[0] for q in pts]
        zs = [q[1] for q in pts]
        cal = (min(xs), max(xs), min(zs), max(zs))
        length = sum(math.hypot(b[0] - a[0], b[1] - a[1])
                     for a, b in zip(pts, pts[1:])
                     if math.hypot(b[0] - a[0], b[1] - a[1]) <= 80)
        steps = [math.hypot(b[0] - a[0], b[1] - a[1])
                 for a, b in zip(pts, pts[1:])]
        coherent = (sum(1 for v in steps if v <= 80)
                    >= 0.95 * max(1, len(steps)))
        # Closed when back near the early trail after a full lap
        # of arc length. First-3-points only never fired when
        # merging inserted points ahead of the start.
        head = pts[:max(3, len(pts) // 10)]
        # A closed loop's arc length must cover its bbox: a
        # partial lap returning near an early point (hairpin)
        # is not a complete course. GT7 has no non-loop courses.
        w = cal[1] - cal[0]; h = cal[3] - cal[2]
        closed = (coherent and length > 700 and len(pts) > 60
                  and length > 1.8 * (w + h) and any(
                      math.hypot(x - q[0], z - q[1]) < 30 for q in head))
        if closed:
            _CAL = cal
            _save_course(_TRAIL, cal)
        elif len(pts) - _LAST_SAVE_LEN >= 50:
            _LAST_SAVE_LEN = len(pts)
            _save_course(_TRAIL, cal, partial=True)
        return _CAND_CAL or cal
    return _CAND_CAL


def _map_candidates(frame):
    # Ambiguous identification only; throttled, this runs on the
    # 100 ms /data poll and the trail math is not cheap.
    global _CAND_LIST, _CAND_LIST_T
    if _CAL is not None:
        return []
    now = time.time()
    if now - _CAND_LIST_T < 1.0:
        return _CAND_LIST
    _CAND_LIST_T = now
    x, z = frame.position_xyz.x, frame.position_xyz.z
    out = []
    for c in _load_courses():
        cleaned = _clean_cached(c["trail"])
        if len(cleaned) < 30 or _is_rejected(cleaned):
            continue
        if _dist_to_trail(x, z, _sparse(cleaned)) < 40:
            out.append(cleaned[::max(1, len(cleaned) // 400)])
    _CAND_LIST = out
    return out


def _map_fields(frame):
    # Read-only: trail state is advanced by the background
    # sampler thread, never by a /data poll. Poll-driven
    # mutation made the map reset/disappear with poll timing
    # and put seconds of trail math on the request path.
    if _MAP_CACHE is not None:
        return _MAP_CACHE
    return {"map_cal": None, "map_frozen": False,
            "map_trail": [], "map_candidates": []}


def _map_sampler(store):
    global _MAP_CACHE
    while True:
        time.sleep(0.2)
        try:
            snap = store.snapshot()
            frame = snap.frame
            if frame is None:
                continue
            if time.time() - snap.last_packet_time > 5.0:
                continue
            cal = _map_cal(frame)
            cands = _map_candidates(frame)
            trail = list(_TRAIL[::max(1, len(_TRAIL) // 400)])
            # Exactly one candidate: unambiguous, show it at once.
            # Several: ambiguous, show none as the main line.
            if len(trail) < 15 and len(cands) == 1:
                trail = cands[0]
            _MAP_CACHE = {
                "map_cal": cal,
                "map_frozen": _CAL is not None,
                "map_trail": trail,
                "map_candidates": cands,
            }
        except Exception:
            pass


def overlay_data(snap) -> dict:
    frame = snap.frame
    if frame is None:
        return {"waiting": True, "error": True, "age_s": None,
                "last_time": None}
    age = time.time() - snap.last_packet_time if snap.last_packet_time else 999.0
    # Menu is flags 0 / lap -1 while stationary. Demo auto-drive can
    # share flags 0 / lap -1 (time trial) while moving: that is auto.
    # Menu packets keep arriving with frozen content (speed included),
    # so a speed test never hides the HUD there. Frozen signature
    # with flags 0 = menu/result: hide, but it is not an error.
    global _SIG, _SIG_SINCE
    sig = (round(frame.position_xyz.x, 2), round(frame.position_xyz.z, 2),
           round(frame.speed_kph, 2), round(frame.rpm))
    if sig != _SIG:
        _SIG = sig
        _SIG_SINCE = time.time()
    frozen = time.time() - _SIG_SINCE > 2.0
    menu = (frame.flags_8e == 0 and frame.current_lap < 0
            and (frame.speed_kph <= 5 or frozen))
    if age > 5.0:
        return {"waiting": True, "error": True, "car_id": frame.car_id,
                "age_s": round(age),
                "last_time": time.strftime(
                    "%H:%M:%S", time.localtime(snap.last_packet_time))}
    if menu:
        return {"waiting": True, "error": False, "car_id": frame.car_id}
    q = frame.rotation_pyr
    qw = frame.north_south
    fwd_y = -2.0 * (q.y * q.z + q.x * qw)
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, fwd_y))))
    roll = math.degrees(math.asin(max(-1.0, min(1.0, 2.0 * (q.x * qw - q.y * q.z)))))
    vel = frame.velocity_xyz
    beta = 0.0
    if math.hypot(vel.x, vel.z) > 3.0:
        car_h = 2.0 * math.atan2(q.y, qw) + math.pi
        vel_h = math.atan2(vel.x, vel.z)
        beta = math.degrees(math.atan2(
            math.sin(vel_h - car_h), math.cos(vel_h - car_h)))
    bank = grade = 0.0
    if abs(frame.road_plane_y) > 0.5 and math.hypot(vel.x, vel.z) > 5:
        heading = math.atan2(vel.x, vel.z)
        lat_n = (frame.road_plane_x * math.cos(heading)
                 - frame.road_plane_z * math.sin(heading))
        lon_n = (frame.road_plane_x * math.sin(heading)
                 + frame.road_plane_z * math.cos(heading))
        bank = math.degrees(math.atan2(lat_n, frame.road_plane_y))
        grade = math.degrees(math.atan2(lon_n, frame.road_plane_y))
    rt = snap.racing_time_s
    tyres = {}
    for key, w in frame.tyres.items():
        tyres[key] = {
            "temp": round(w.temp_c),
            "slip": None if w.slip_ratio is None else round(w.slip_ratio, 3),
            "lock": bool(w.slip_ratio is not None and w.slip_ratio <= 0.90
                         and frame.speed_kph > 20),
            "spin": bool(w.slip_ratio is not None and w.slip_ratio >= 1.15
                         and frame.speed_kph > 20),
            "hot": bool(w.temp_c >= 110.0),
        }
    return {
        "waiting": False,
        "pit": bool(snap.in_pit),
        # Pre-race demo/auto-drive: no position (pos/total -1)
        # while moving; lap keeps counting. Menu is lap -1
        # with flags 0 (waiting).
        "auto": bool(frame.position < 0 and frame.speed_kph > 5),
        "stale": age > 2.5,
        "car_id": frame.car_id,
        "speed": round(frame.speed_kph),
        "gear": frame.gear,
        "lap": frame.current_lap,
        "pos": frame.position,
        "pos_x": round(frame.position_xyz.x,1),
        "pos_z": round(frame.position_xyz.z,1),
        **_map_fields(frame),
        "total_pos": frame.total_positions,
        "total_laps": frame.total_laps,
        "delta": None if snap.lap_delta_s is None else round(snap.lap_delta_s, 2),
        "progress": None if snap.lap_progress is None else round(snap.lap_progress, 3),
        "elec": None if frame.energy_recovery is None else round(frame.energy_recovery, 2),
        "engine": None if frame.is_ev else round(frame.engine_output or 0.0, 2),
        "eng_on": bool(not frame.is_ev and (
            (frame.engine_output or 0.0) > 0.05
            or frame.oil_pressure_bar >= 1.5)),
        "motors": [round(v, 2) for v in (frame.motor_outputs or (0, 0, 0, 0))],
        "tyres": tyres,
        "g_lat": round(-frame.sway / 15.4, 2) if frame.sway is not None
                 else round(-snap.g_lateral, 2),
        "g_long": round(-frame.surge / 10.4, 2) if frame.surge is not None
                  else round(-snap.g_longitudinal, 2),
        "beta": round(beta, 1),
        "pitch": round(pitch, 1),
        "roll": round(roll, 1),
        "bank": round(bank, 1),
        "grade": round(grade, 1),
        "fuel": round(frame.fuel_or_charge, 1),
        "fuel_cap": frame.fuel_capacity,
        "charge_peak": round(snap.ev_peak_charge, 1),
        "is_ev": frame.is_ev,
        "fuel_per_lap": round(snap.fuel_per_lap, 1),
        "fuel_rate": round(snap.fuel_rate_l_min, 1),
        "laps_left": (round(frame.fuel_or_charge / snap.fuel_per_lap, 1)
                      if snap.fuel_per_lap > 0 else None),
        "interv": {
            "tcs_pct": round(snap.tcs_time_s / rt * 100) if rt > 1 else 0,
            "tcs_count": snap.tcs_count,
            "asm_pct": round(snap.asm_time_s / rt * 100) if rt > 1 else 0,
            "asm_count": snap.asm_count,
        },
        "peak_g": [round(snap.peak_g_lat/15.4,2), round(snap.peak_g_long/10.4,2)],
        "boost_kpa": round(frame.boost_kpa),
        "oilp_bar": round(frame.oil_pressure_bar, 1),
        "clutch_pct": round(frame.clutch * 100),
        "steer_deg": round(-(frame.wheel_rotation_rad or 0) * 57.2958),
        "yaw_dps": round(-frame.angular_velocity_xyz.y * 57.2958),
        "ride_mm": round(frame.ride_height_mm),
        "sugg_gear": frame.suggested_gear,
        "rpm": round(frame.rpm),
        "rev_warn": frame.rev_warning,
        "rev_limit": frame.rev_limiter,
        "thr_in": round((frame.throttle_filtered or 0) / 2.55),
        "thr_out": round(frame.throttle),
        "brk_in": round(frame.brake),
        "brk_out": round((frame.brake_filtered or 0) / 2.55),
        "stats": {
            "full": round(snap.full_throttle_time_s / rt * 100) if rt > 1 else 0,
            "brake": round(snap.brake_time_s / rt * 100) if rt > 1 else 0,
            "coast": round(snap.coast_time_s / rt * 100) if rt > 1 else 0,
            "both": round(snap.both_pedals_time_s / rt * 100) if rt > 1 else 0,
            "dist_km": round(snap.distance_km, 1),
            "eng_pct": round(snap.engine_on_time_s / rt * 100) if rt > 1 else 0,
            "shift_rpm": (round(snap.shift_rpm_delta_sum / snap.shift_count)
                          if snap.shift_count else None),
            "shift_count": snap.shift_count,
        },
    }


_CSS = """
body{margin:0;background:transparent;color:#fff;
 font-family:'Helvetica Neue',Arial,'Segoe UI',sans-serif;overflow:hidden}
.panel{background:rgba(10,10,12,.85);padding:8px 12px 9px;border-radius:8px;letter-spacing:.02em;text-shadow:0 1px 2px #000}
.panel .lbl{color:#b8bcc2;font-size:.62em;letter-spacing:.14em;text-transform:uppercase}
.bar{height:10px;background:#333;border-radius:3px;position:relative}
.bar>i{position:absolute;top:0;bottom:0;border-radius:3px}
.num{font-weight:bold}
.tcard{background:rgba(255,255,255,.06);border-radius:6px;padding:4px 8px}.tbar{position:relative;height:5px;background:rgba(255,255,255,.15);border-radius:3px;margin-top:3px}.tbar .tick{position:absolute;top:-2px;bottom:-2px;width:2px;background:rgba(255,255,255,.55)}.tbar i{display:block;height:100%;border-radius:3px}.stack{display:flex;height:10px;border-radius:5px;overflow:hidden;margin:3px 0}.sec{color:#9aa;border-bottom:1px solid rgba(255,255,255,.14);padding-bottom:2px;font-size:13px;letter-spacing:2px;margin:10px 0 3px}.sec:first-child{margin-top:0}.row{display:flex;justify-content:space-between;gap:12px}.row .k{color:#9aa}.row .v{font-variant-numeric:tabular-nums;text-align:right}.lamp{display:inline-block;padding:0 7px;background:rgba(255,255,255,.14);color:#9aa0a8;font-size:.8em;letter-spacing:.1em}
.lamp.on{background:#e60012;color:#fff;font-weight:bold}
.lock{color:#f44}.spin{color:#fa0}.hot{color:#f44}
#waiting{position:fixed;inset:0;display:none;align-items:center;
 justify-content:center;font-size:36px;letter-spacing:8px;
 text-shadow:0 0 6px #000}
#connerr{position:fixed;left:50%;top:24px;transform:translateX(-50%);
 display:none;background:rgba(60,0,0,.88);border:2px solid #e60012;
 border-radius:8px;padding:10px 22px;font-size:24px;font-weight:bold;
 letter-spacing:.06em;text-align:center;text-shadow:0 1px 2px #000;z-index:50}
#connerr small{display:block;font-size:16px;font-weight:normal;color:#fbb}
"""

_JS = """
const $=id=>document.getElementById(id);
function cbar(id,v,lim,color){
  const el=$(id); if(!el) return;
  const f=Math.max(-1,Math.min(1,v/lim));
  el.style.background=color;
  el.style.left=(f<0?50+f*50:50)+'%';
  el.style.width=Math.abs(f)*50+'%';
}
let _tickBusy=false;
async function tick(){
  if(_tickBusy) return;
  _tickBusy=true;
  try{
    const d=await (await fetch('/data')).json();
    $('waiting').style.display='none';
    const ce=$('connerr');
    if(d.error){
      ce.style.display='block';
      ce.innerHTML='TELEMETRY ERROR 接続不良'+
        '<small>'+(d.last_time?
          '最終受信 '+d.last_time+'（'+d.age_s+'秒前）':
          'パケット未受信')+'</small>';
    }else ce.style.display='none';
    document.querySelectorAll('.live').forEach(e=>e.style.display=d.waiting?'none':'');
    if(d.waiting) return;
    render(d);
  }catch(e){
    const ce=$('connerr');
    ce.style.display='block';
    ce.innerHTML='TELEMETRY ERROR 接続不良<small>オーバーレイサーバー応答なし</small>';
  }finally{_tickBusy=false;}
}
setInterval(tick,50); tick();
"""

_COMMON = """
function tyresHTML(d){
  return ['FL','FR','RL','RR'].map(k=>{
    const t=d.tyres[k];
    const cls=t.lock?'lock':t.spin?'spin':t.hot?'hot':'';
    const tag=`<span style="display:inline-block;min-width:52px;color:#f44;font-weight:bold">${t.lock?'LOCK':t.spin?'SPIN':t.hot?'HOT':''}</span>`;
    return `<div>${k} <span class="num ${cls}">${t.temp}°C</span>`+
      ` slip ${t.slip===null?'--':t.slip.toFixed(2)}${tag}</div>`;
  }).join('');
}
function fuelHTML(d){
  if(d.is_ev) return `Charge <span class="num">${d.fuel}</span>`;
  let s=`Fuel <span class="num">${d.fuel}/${d.fuel_cap}L</span>`;
  if(d.fuel_per_lap>0) s+=` ${d.fuel_per_lap}L/lap ~${d.laps_left} laps`;
  if(d.fuel_rate>0.05) s+=` ${d.fuel_rate}L/min`;
  return s;
}
function deltaHTML(d){
  if(d.delta===null) return 'Delta --';
  const c=d.delta<=0?'#4f4':'#f44';
  let s=`Delta <span class="num" style="color:${c}">`+
    `${d.delta>=0?'+':''}${d.delta.toFixed(2)}s</span>`;
  if(d.progress!==null&&d.progress!==undefined)
    s+=`<div style="height:4px;background:rgba(255,255,255,.25);border-radius:2px;margin-top:3px">`+
       `<div style="height:4px;width:${(d.progress*100).toFixed(1)}%;background:#fff;border-radius:2px"></div></div>`;
  return s;
}
function elecHTML(d){
  const m=d.motors.some(v=>Math.abs(v)>0.005)?d.motors.map((v,i)=>`M${i} ${v>=0?'+':''}${v.toFixed(2)}`).join(' '):'';
  return `Elec <span class="num">${d.elec===null?'--':d.elec.toFixed(2)}</span>`+
    (d.engine===null?'':` Engine <span class="num">${d.engine.toFixed(2)}</span>`)+
    (d.is_ev?'':` <span class="lamp ${d.eng_on?'on':''}">ENG</span>`)+(m?`<br>${m}`:'');
}
function statsHTML(d){
  const s=d.stats,i=d.interv;
  return `Full ${s.full}% Brk ${s.brake}% Coast ${s.coast}% Both ${s.both}%`+
    ` ${s.dist_km}km Eng ${s.eng_pct}%`+
    (s.shift_rpm===null?'':` shift ${s.shift_rpm>=0?'+':''}${s.shift_rpm}rpm x${s.shift_count}`)+
    `<br>Interv TCS ${i.tcs_pct}% x${i.tcs_count} ASM ${i.asm_pct}% x${i.asm_count}`;
}
"""


def _page(body: str, render: str, extra_css: str = "") -> bytes:
    html = (f"<!DOCTYPE html><html><head><meta charset='utf-8'>"
            f"<style>{_CSS}{extra_css}</style></head><body>"
            f"<div id='waiting'>WAITING</div><div id='connerr'></div>{body}"
            f"<script>{_COMMON}{render}{_JS}</script></body></html>")
    return html.encode()


_PAGES = {
    "/overlay": _page(
        """<div class="live" id="w-delta" style="position:fixed;left:50%;top:14.5%;
            transform:translateX(-50%);font-size:28px;background:rgba(10,10,12,.55);padding:2px 14px;border-radius:6px;background:rgba(10,10,12,.45);border-radius:8px;padding:2px 16px;
            text-shadow:0 0 5px #000,0 0 5px #000"></div>
        <div class="live" id="w-mapdot" style="display:none;position:fixed;left:0;top:0;width:12px;height:12px;border-radius:50%;background:#e60012;border:2px solid #fff;transform:translate(-50%,-50%);z-index:5"></div>
        <canvas class="live" id="demo-map" width="440" height="500" style="display:none;position:fixed;left:36px;top:230px;background:rgba(10,10,12,.45);border-radius:12px;box-shadow:0 2px 12px rgba(0,0,0,.6)"></canvas>
        <div class="live" id="demo-extra" style="display:none;position:fixed;left:36px;top:746px;width:880px;box-sizing:border-box;background:rgba(10,10,12,.94);border-radius:8px;padding:12px 18px;font-variant-numeric:tabular-nums;text-shadow:0 1px 2px #000"></div>
        <div class="live" id="demo-strip" style="display:none;position:fixed;left:16px;right:16px;top:950px;height:122px;box-sizing:border-box;background:rgba(10,10,12,.95);border-radius:8px;padding:6px 18px;font-variant-numeric:tabular-nums;text-shadow:0 1px 2px #000"></div>
        <div class="panel live" id="left-panel" style="position:fixed;left:16px;top:648px;width:245px;
            font-size:15px;line-height:1.35;box-sizing:border-box">
          <div class="sec">TYRES</div>
          <div id="tyres" style="display:grid;grid-template-columns:1fr 1fr;gap:6px"></div>
          <div class="sec" id="fuel-sec">FUEL</div><div id="fuel"></div>
          <div class="sec" id="elec-sec">ELECTRIC</div>
          <div class="bar" id="elec-bar-wrap" style="margin:2px 0 4px"><i id="elec-bar"></i><span style="position:absolute;left:50%;top:-2px;bottom:-2px;width:2px;background:rgba(255,255,255,.55)"></span></div>
          <div id="elec"></div>
          <div id="pow"></div>
        </div>
        <div class="panel" id="pit-panel" style="display:none;position:fixed;left:16px;top:600px;width:300px;
            font-size:15px;line-height:1.35;box-sizing:border-box">
          <div class="sec">PIT</div><div id="pit"></div>
        </div>
        <div class="panel live" id="right-panel" style="position:fixed;left:277px;top:648px;width:245px;
            font-size:15px;line-height:1.35;box-sizing:border-box">
          <div class="sec">DYNAMICS</div>
          <div style="display:flex;gap:14px">
            <div style="position:relative;width:64px;height:64px;flex:none;
                 border:1px solid rgba(255,255,255,.25);border-radius:50%">
              <div style="position:absolute;left:50%;top:0;bottom:0;width:1px;background:rgba(255,255,255,.2)"></div>
              <div style="position:absolute;top:50%;left:0;right:0;height:1px;background:rgba(255,255,255,.2)"></div>
              <div style="position:absolute;left:25%;top:25%;width:50%;height:50%;border:1px solid rgba(255,255,255,.18);border-radius:50%"></div>
              <div id="gdot" style="position:absolute;width:11px;height:11px;border-radius:50%;
                   background:#fc0;transform:translate(-50%,-50%)"></div>
            </div>
            <div id="dyn" style="flex:1"></div>
          </div>
          <div class="sec" style="margin-top:4px">BALANCE</div>
          <div class="stack" id="stack"></div>
          <div id="stats"></div>
        </div>""",
        """const view=new URLSearchParams(location.search).get('view')||'bumper';
        function row(k,v){return `<div class="row"><span class="k">${k}</span><span class="v">${v}</span></div>`}
        const tempHist={};function tempArrow(k,t){const h=tempHist[k]||(tempHist[k]=[]);const now=Date.now();h.push([now,t]);while(h.length&&now-h[0][0]>10000)h.shift();const d=t-h[0][1];return d>=2?' <span style="color:#f84">▲</span>':d<=-2?' <span style="color:#48f">▼</span>':''}
        function tempColor(t){return t<60?'#48f':t<90?'#4c4':t<110?'#fc0':'#f44'}

        function cbarHTML(v,lim,color){const f=Math.max(-1,Math.min(1,v/lim));
          return `<span style="position:relative;flex:1;height:9px;background:rgba(255,255,255,.14);border-radius:2px;overflow:hidden">`+
          `<i style="position:absolute;top:0;bottom:0;left:${f<0?50+f*50:50}%;width:${Math.abs(f)*50}%;background:${color}"></i>`+
          `<span style="position:absolute;left:50%;top:0;bottom:0;width:2px;background:rgba(255,255,255,.55)"></span></span>`}

        function updateMapDot(d){
          const cv=$('demo-map');if(!cv)return;
          const md=$('w-mapdot');if(md)md.style.display='none';
          if(!d.auto){cv.style.display='none';window._mapShown=false;return;}
          if(!d.map_trail||d.map_trail.length<15){if(!window._mapShown)cv.style.display='none';return;}
          window._mapShown=true;
          cv.style.display='block';
          const tr=d.map_trail.filter(q=>q);
          let x0=1e9,x1=-1e9,z0=1e9,z1=-1e9;
          if(d.map_cal){[x0,x1,z0,z1]=d.map_cal;}
          else for(const q of tr){x0=Math.min(x0,q[0]);x1=Math.max(x1,q[0]);z0=Math.min(z0,q[1]);z1=Math.max(z1,q[1]);}
          const W=cv.width,H=cv.height,pad=18;
          const sc=Math.min((W-pad*2)/Math.max(x1-x0,1),(H-pad*2)/Math.max(z1-z0,1));
          const ox=W/2-(x0+x1)/2*sc, oy=H/2-(z0+z1)/2*sc;
          const ctx=cv.getContext('2d');ctx.clearRect(0,0,W,H);
          ctx.strokeStyle='rgba(255,255,255,.95)';ctx.lineWidth=4;ctx.lineJoin='round';ctx.lineCap='round';
          ctx.shadowColor='rgba(0,0,0,.8)';ctx.shadowBlur=4;
          for(const cand of ((d.map_candidates||[]).length>=2?d.map_candidates:[])){
            ctx.strokeStyle='rgba(140,180,255,.45)';ctx.lineWidth=2;
            ctx.beginPath();let cp=null;
            for(const q of cand){
              if(!q){cp=null;continue;}
              const px=ox+q[0]*sc,py=oy+q[1]*sc;
              if(!cp||Math.hypot(px-cp[0],py-cp[1])>70)ctx.moveTo(px,py);
              else ctx.lineTo(px,py);
              cp=[px,py];
            }
            ctx.stroke();
          }
          ctx.lineWidth=4;
          ctx.strokeStyle='rgba(255,255,255,.95)';
          ctx.beginPath();
          let prev=null;
          for(const q of d.map_trail){
            if(!q){prev=null;continue;}
            const px=ox+q[0]*sc,py=oy+q[1]*sc;
            if(!prev||Math.hypot(px-prev[0],py-prev[1])>70)ctx.moveTo(px,py);
            else ctx.lineTo(px,py);
            prev=[px,py];
          }
          ctx.stroke();
          ctx.shadowBlur=0;
          const px=ox+d.pos_x*sc,py=oy+d.pos_z*sc;
          ctx.fillStyle='#e60012';ctx.strokeStyle='#fff';ctx.lineWidth=2;
          ctx.beginPath();ctx.arc(px,py,8,0,7);ctx.fill();ctx.stroke();
        }
        function renderDemo(d){
          updateMapDot(d);
          document.getElementById('left-panel').style.display='none';
          document.getElementById('right-panel').style.display='none';
          $('w-delta').style.display='none';
          const el=document.getElementById('demo-strip');el.style.display='flex';
          el.style.gap='14px';el.style.alignItems='center';
          const rf=d.rev_limit>0?Math.min(100,d.rpm/d.rev_limit*100):0;
          const grp=(t,inner,w)=>`<div style="width:${w}px;flex:none"><div style="color:#9aa;font-size:13px;letter-spacing:2px;margin-bottom:3px">${t}</div>${inner}</div>`;
          const tyres=['FL','FR','RL','RR'].map(k=>{const t=d.tyres[k];
            const slip=t.slip===null?1:Math.min(1.3,Math.max(0.7,t.slip));
            return `<div style="width:104px;font-size:16px"><span style="color:#9aa">${k}</span> <b style="color:${tempColor(t.temp)}">${t.temp}°C</b>`+
            `<div class="tbar"><i style="width:${(slip-0.7)/0.6*100}%;background:${t.lock||t.spin?'#f44':'#8cf'}"></i><span class="tick" style="left:50%"></span></div>`+
            `<span style="color:#9aa;font-size:15px">slip ${t.slip===null?'--':t.slip.toFixed(2)}${t.lock?' <b style="color:#f44">LOCK</b>':t.spin?' <b style="color:#fa0">SPIN</b>':''}</span></div>`}).join('');
          if(window._demoCar!==d.car_id){window._demoCar=d.car_id;window._eMove=false;window._eT=Date.now()}
          if(Math.abs(d.elec||0)>0.005||Math.abs(d.engine||0)>0.005||d.motors.some(v=>Math.abs(v)>0.005))window._eMove=true;
          const showElec=window._eMove||Date.now()-window._eT<15000;
          const ex=document.getElementById('demo-extra');ex.style.display='none';
          el.innerHTML=
            grp('SPEED',`<div style="display:flex;align-items:baseline;gap:10px"><span style="font-size:36px;font-weight:bold;line-height:1">${d.speed}</span><span style="color:#9aa">km/h</span>`+
              `<span style="font-size:28px;font-weight:bold">${d.gear<=0?'N':d.gear}</span><span style="color:#9aa">${d.rpm}rpm</span></div>`+
              `<div style="height:7px;background:rgba(255,255,255,.22);border-radius:3px;margin-top:6px"><div style="height:7px;width:${rf}%;background:${d.rev_warn>0&&d.rpm>=d.rev_warn?'#f44':'#fc0'};border-radius:3px"></div></div>`,230)+
            grp('PEDALS / STEER',`<div style="display:flex;align-items:center;gap:8px;color:#9aa;font-size:15px"><span style="width:32px">THR</span><span style="flex:1;height:10px;background:rgba(255,255,255,.14);border-radius:2px;overflow:hidden"><i style="display:block;height:100%;width:${d.thr_out}%;background:#4c4"></i></span><span style="width:36px;text-align:right;color:#fff">${d.thr_out}%</span></div>`+
              `<div style="display:flex;align-items:center;gap:8px;color:#9aa;font-size:15px;margin-top:7px"><span style="width:32px">BRK</span><span style="flex:1;height:10px;background:rgba(255,255,255,.14);border-radius:2px;overflow:hidden"><i style="display:block;height:100%;width:${d.brk_in}%;background:#f44"></i></span><span style="width:36px;text-align:right;color:#fff">${d.brk_in}%</span></div>`+
              `<div style="display:flex;align-items:center;gap:8px;color:#9aa;font-size:15px;margin-top:7px"><span style="width:32px">STR</span>${cbarHTML(d.steer_deg,180,'#8cf')}<span style="width:36px;text-align:right;color:#fff">${d.steer_deg}°</span></div>`,320)+
            grp('TYRES',`<div style="display:flex;gap:10px">${tyres}</div>`,446)+
            (showElec?grp('ELECTRIC',`<div style="display:flex;align-items:center;gap:8px;font-size:15px"><span style="width:52px;color:#9aa">${d.elec>0.05?'ASSIST':d.elec<-0.05?'REGEN':'Elec'}</span>${cbarHTML(d.elec||0,1,(d.elec||0)>=0?'#4af':'#4f4')}<span style="width:40px;text-align:right">${Math.abs(d.elec||0).toFixed(2)}</span></div>`+
              (d.engine===null?'':`<div style="display:flex;align-items:center;gap:8px;font-size:15px;margin-top:6px"><span style="width:52px;color:#9aa">Engine</span>${cbarHTML(d.engine,1.5,d.engine>=0?'#fa4':'#48f')}<span style="width:40px;text-align:right">${d.engine.toFixed(2)}</span></div>`)+
              `<div style="margin-top:6px;font-size:15px">${d.is_ev?'':`<span class="lamp ${d.eng_on?'on':''}">${d.eng_on?'ENG ON':'ENG OFF'}</span> `}`+
              `<span style="color:#9aa">${d.motors.some(v=>Math.abs(v)>0.005)?d.motors.map((v,i)=>Math.abs(v)>0.005?`M${i} ${v>=0?'+':''}${v.toFixed(2)}`:'').filter(Boolean).join(' '):''}</span>`+
              `<span style="color:#9aa"> ${d.boost_kpa>-99?`Boost ${d.boost_kpa}kPa `:''}OilP ${d.oilp_bar}bar</span></div>`,300):'')+
            grp('DYNAMICS',`<div style="display:flex;gap:12px;align-items:center">`+
              `<div style="position:relative;width:68px;height:68px;flex:none;border:1px solid rgba(255,255,255,.3);border-radius:50%">`+
              `<div style="position:absolute;left:50%;top:0;bottom:0;width:1px;background:rgba(255,255,255,.2)"></div>`+
              `<div style="position:absolute;top:50%;left:0;right:0;height:1px;background:rgba(255,255,255,.2)"></div>`+
              `<div style="position:absolute;left:25%;top:25%;width:50%;height:50%;border:1px solid rgba(255,255,255,.18);border-radius:50%"></div>`+
              `<div style="position:absolute;width:11px;height:11px;border-radius:50%;transform:translate(-50%,-50%);left:${50+Math.max(-1,Math.min(1,d.g_lat/2))*46}%;top:${50-Math.max(-1,Math.min(1,d.g_long/2))*46}%;background:${Math.hypot(d.g_lat,d.g_long)>=1.5?'#f44':Math.hypot(d.g_lat,d.g_long)>=1?'#fc0':'#8cf'}"></div></div>`+
              `<div style="display:grid;grid-template-columns:1fr 1fr;gap:3px 16px;font-size:15px;flex:1">`+
              `<span><span style="color:#9aa">G</span> ${d.g_lat.toFixed(2)} / ${d.g_long.toFixed(2)}g</span>`+
              `<span><span style="color:#9aa">Beta</span> <b style="color:${Math.abs(d.beta)>=10?'#f44':Math.abs(d.beta)>=5?'#fc0':'#fff'}">${d.beta.toFixed(1)}°</b></span>`+
              `<span><span style="color:#9aa">Bank/Grade</span> ${d.bank.toFixed(1)}° / ${d.grade.toFixed(1)}°</span>`+
              `<span><span style="color:#9aa">Yaw</span> ${d.yaw_dps}°/s</span>`+
              `<span><span style="color:#9aa">Pitch/Roll</span> ${d.pitch.toFixed(1)}° / ${d.roll.toFixed(1)}°</span>`+
              `<span><span style="color:#9aa">Ride</span> ${d.ride_mm}mm</span></div></div>`,500);
        }
        function render(d){
          const pit=!!d.pit;
          document.getElementById('pit-panel').style.display=pit?'block':'none';
          if(pit){
            document.getElementById('left-panel').style.display='none';
            document.getElementById('right-panel').style.display='none';
            $('w-delta').style.display='none';
            $('pit').innerHTML=
              ['FL','FR','RL','RR'].map(k=>row(k+' tyre',`<b style="color:${tempColor(d.tyres[k].temp)}">${d.tyres[k].temp}°C</b>`)).join('')+
              (d.is_ev?row('Charge',d.fuel):row('Fuel',`${d.fuel}/${d.fuel_cap}L`))+
              (d.fuel_per_lap>0?row('Per lap / left',`${d.fuel_per_lap}${d.is_ev?'':'L'} / ~${d.laps_left}`):'')+
              (d.is_ev?'':row('ENG',`<span class="lamp ${d.eng_on?'on':''}">${d.eng_on?'ON':'OFF'}</span>`));
            return;
          }
          if(d.auto){renderDemo(d);return;}
          document.getElementById('demo-strip').style.display='none';document.getElementById('demo-map').style.display='none';document.getElementById('demo-extra').style.display='none';
          document.getElementById('left-panel').style.display='block';
          document.getElementById('right-panel').style.display='block';
          $('w-delta').innerHTML=(d.auto||d.delta===null||Math.abs(d.delta)>10)?'':deltaHTML(d);$('w-delta').style.display=(!d.auto&&d.delta!==null&&Math.abs(d.delta)<=10)?'block':'none';
          const md=$('w-mapdot');if(md)md.style.display='none';
          $('tyres').innerHTML=['FL','FR','RL','RR'].map(k=>{
            const t=d.tyres[k];
            const tag=t.lock?'LOCK':t.spin?'SPIN':t.hot?'HOT':'';
            const slip=t.slip===null?0:Math.min(1.3,Math.max(0.7,t.slip));
            return `<div class="tcard">${k} <b style="color:${tempColor(t.temp)}">${t.temp}°C</b>${tempArrow(k,t.temp)}`+
              `<div class="tbar"><i style="width:${(slip-0.7)/0.6*100}%;background:${t.lock||t.spin?'#f44':'#8cf'}"></i><span class="tick" style="left:50%"></span></div>`+
              `<div style="display:flex;justify-content:space-between;color:#9aa;white-space:nowrap"><span style="flex:none">slip ${t.slip===null?'--':t.slip.toFixed(2)}</span><span style="flex:none;min-width:38px;text-align:right;color:#f44;font-weight:bold">${tag}</span></div></div>`;
          }).join('');
          $('fuel-sec').textContent=d.is_ev?'CHARGE':'FUEL';
          const cden=d.charge_peak>100?d.charge_peak:100;
          $('fuel').innerHTML=d.is_ev?
            `<div class="tbar" style="height:9px"><i style="width:${Math.min(100,d.fuel/cden*100)}%;background:${d.fuel/cden<0.15?'#f44':'#4af'}"></i></div>`+
            row('Charge',d.fuel+(d.fuel_rate>0.05?` -${d.fuel_rate}/min`:''))+
            (d.fuel_per_lap>0?row('Per lap / left',`${d.fuel_per_lap} / <span style="color:${d.laps_left<3?'#f44':'#fff'}">~${d.laps_left}</span>`):''):
            `<div class="tbar" style="height:9px"><i style="width:${d.fuel/d.fuel_cap*100}%;background:${d.fuel/d.fuel_cap<0.15?'#f44':'#fc0'}"></i></div>`+
            row('Fuel',`${d.fuel}/${d.fuel_cap}L`+(d.fuel_rate>0.05?` ${d.fuel_rate}L/min`:''))+
            (d.fuel_per_lap>0?row('Per lap / left',`${d.fuel_per_lap}L / <span style="color:${d.laps_left<3?'#f44':'#fff'}">~${d.laps_left}</span>`):'');
          if(window._eCar!==d.car_id){window._eCar=d.car_id;window._eSeen=false;window._eSince=Date.now();window._mSeen=false}
          if(Math.abs(d.elec||0)>0.005||d.motors.some(v=>Math.abs(v)>0.005))window._eSeen=true;
          const showElec=d.is_ev||window._eSeen||Date.now()-window._eSince<15000;
          $('elec-sec').textContent=showElec?'ELECTRIC':'POWERTRAIN';
          $('elec-bar-wrap').style.display=showElec?'':'none';
          cbar('elec-bar',d.elec||0,1,(d.elec||0)>=0?'#4af':'#4f4');
          $('elec').innerHTML=
            (showElec?row('Elec',d.elec===null?'--':(d.elec>0.05?'ASSIST ':d.elec<-0.05?'REGEN ':'')+Math.abs(d.elec).toFixed(2)):'')+
            (d.engine===null?'':`<div class="row"><span class="k">Engine</span><span style="flex:1;margin:0 8px;position:relative;height:9px;background:rgba(255,255,255,.14);border-radius:2px;overflow:hidden"><i style="position:absolute;top:0;bottom:0;left:${d.engine>=0?50:50+Math.max(-1.5,d.engine)/1.5*50}%;width:${Math.abs(Math.max(-1.5,Math.min(1.5,d.engine)))/1.5*50}%;background:${d.engine>=0?'#fa4':'#48f'}"></i><span style="position:absolute;left:50%;top:0;bottom:0;width:2px;background:rgba(255,255,255,.55)"></span></span><span class="v">${d.engine.toFixed(2)}</span></div>`)+
            ((window._mSeen=window._mSeen||d.motors.some(v=>Math.abs(v)>0.005))?row('Motors',`<span style="white-space:nowrap">${d.motors.map((v,i)=>Math.abs(v)>0.005?`M${i} ${v>=0?'+':''}${v.toFixed(2)}`:'').filter(Boolean).join(' ')||'--'}</span>`):'')+
            (d.is_ev?'':row('ENG',`<span class="lamp ${d.eng_on?'on':''}">${d.eng_on?'ON':'OFF'}</span>`));
          $('pow').innerHTML=d.is_ev?'':d.boost_kpa<=-99?
            row('OilP',`${d.oilp_bar}bar`):
            row('Boost / OilP',`${d.boost_kpa}kPa / ${d.oilp_bar}bar`);
          const gx=Math.max(-1,Math.min(1,d.g_lat/2)), gy=Math.max(-1,Math.min(1,d.g_long/2));
          $('gdot').style.left=(50+gx*46)+'%'; $('gdot').style.top=(50-gy*46)+'%';$('gdot').style.background=Math.hypot(d.g_lat,d.g_long)>=1.5?'#f44':Math.hypot(d.g_lat,d.g_long)>=1?'#fc0':'#8cf';
          $('dyn').innerHTML=
            row('G',`${d.g_lat.toFixed(2)} / ${d.g_long.toFixed(2)}g`)+
            row('Beta',`<span style="color:${Math.abs(d.beta)>=10?'#f44':Math.abs(d.beta)>=5?'#fc0':'#fff'}">${d.beta.toFixed(1)}°</span>`)+
            `<div class="tbar" style="margin:1px 0 3px"><i style="position:absolute;top:0;bottom:0;left:${d.beta>=0?50:50+Math.max(-15,d.beta)/15*50}%;width:${Math.abs(Math.max(-15,Math.min(15,d.beta)))/15*50}%;background:${Math.abs(d.beta)>=10?'#f44':'#c8f'}"></i><span class="tick" style="left:50%"></span></div>`+
            row('Pitch/Roll',`${d.pitch.toFixed(1)}°/${d.roll.toFixed(1)}°`)+
                        '';
          const i=d.interv;
          const fr=(d.tyres.FL.temp+d.tyres.FR.temp)/2-(d.tyres.RL.temp+d.tyres.RR.temp)/2;
          const lr=(d.tyres.FL.temp+d.tyres.RL.temp)/2-(d.tyres.FR.temp+d.tyres.RR.temp)/2;
          $('stack').innerHTML='';
          $('stats').innerHTML=
            row('Temp F-R',`${fr>=0?'+':''}${fr.toFixed(0)}°C`)+
            row('Temp L-R',`${lr>=0?'+':''}${lr.toFixed(0)}°C`)+
            row('Peak G',`${d.peak_g[0]} / ${d.peak_g[1]}g`)+
            row('Bank/Grade',`${d.bank.toFixed(1)}°/${d.grade.toFixed(1)}°`);
        }"""),
    "/overlay/21-9": _page(
        """<div class="live" style="position:fixed;left:0;right:0;top:0;
            display:flex;gap:36px;justify-content:center;align-items:center;
            font-size:24px;padding:14px;background:#000">
          <div id="delta"></div><div id="fuel"></div><div id="elec"></div>
        </div>
        <div class="live" style="position:fixed;left:0;right:0;bottom:0;
            display:flex;gap:36px;justify-content:center;align-items:center;
            font-size:24px;padding:14px;background:#000">
          <div id="tyres" style="display:flex;gap:26px"></div>
          <div>G <span class="num" id="g"></span>
               Beta <span class="num" id="beta"></span>
               Bank <span class="num" id="bank"></span></div>
          <div id="stats" style="font-size:19px"></div>
        </div>""",
        """function render(d){
          $('delta').innerHTML=deltaHTML(d);
          $('fuel').innerHTML=fuelHTML(d);
          $('elec').innerHTML=elecHTML(d);
          $('tyres').innerHTML=tyresHTML(d);
          $('g').textContent=d.g_lat.toFixed(2)+' / '+d.g_long.toFixed(2)+'g';
          $('beta').textContent=d.beta.toFixed(1)+'°';
          $('bank').textContent=d.bank.toFixed(1)+'° / '+d.grade.toFixed(1)+'°';
          $('stats').innerHTML=statsHTML(d);
        }"""),
    "/overlay/4-3": _page(
        """<div class="live" style="position:fixed;left:0;top:0;bottom:0;width:240px;
            background:#000;padding:18px;font-size:21px;line-height:1.7">
          <div id="delta"></div><div id="elec"></div><div id="fuel"></div>
          <div id="stats" style="font-size:17px"></div>
        </div>
        <div class="live" style="position:fixed;right:0;top:0;bottom:0;width:240px;
            background:#000;padding:18px;font-size:21px;line-height:1.7">
          <div id="tyres"></div>
          <div>G lat <span class="num" id="glat"></span></div>
          <div>G long <span class="num" id="glong"></span></div>
          <div>Beta <span class="num" id="beta"></span></div>
          <div>Pitch <span class="num" id="pitch"></span></div>
          <div>Roll <span class="num" id="roll"></span></div>
          <div>Bank <span class="num" id="bank"></span></div>
          <div>Grade <span class="num" id="grade"></span></div>
        </div>""",
        """function render(d){
          $('delta').innerHTML=deltaHTML(d);
          $('elec').innerHTML=elecHTML(d);
          $('fuel').innerHTML=fuelHTML(d);
          $('stats').innerHTML=statsHTML(d);
          $('tyres').innerHTML=tyresHTML(d);
          $('glat').textContent=d.g_lat.toFixed(2)+'g';
          $('glong').textContent=d.g_long.toFixed(2)+'g';
          $('beta').textContent=d.beta.toFixed(1)+'°';
          $('pitch').textContent=d.pitch.toFixed(1)+'°';
          $('roll').textContent=d.roll.toFixed(1)+'°';
          $('bank').textContent=d.bank.toFixed(1)+'°';
          $('grade').textContent=d.grade.toFixed(1)+'°';
        }"""),
}


def start_overlay(store, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/data":
                body = json.dumps(overlay_data(store.snapshot())).encode()
                ctype = "application/json"
            elif path in _PAGES:
                body = _PAGES[path]
                ctype = "text/html; charset=utf-8"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=_map_sampler, args=(store,),
                     daemon=True).start()
    return server
