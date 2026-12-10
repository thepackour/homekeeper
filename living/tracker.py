"""중심점 거리로 사람을 프레임 사이에 이어 붙인다(ID 유지).

프레임마다 '이전 사람들'과 '새 상자들'의 중심점 거리를 모두 재고,
가까운 쌍부터 짝지어 같은 사람으로 본다. 짝이 없는 상자는 새 사람,
일정 시간 안 보인 사람은 지운다.

겉모습: 상자마다 옷 색 분포(HSV 히스토그램)를 재서 사람마다 '안 겹친' 최근 몇 장을 평균 내 둔다.
직전 프레임에 놓쳤던 사람을 다시 이어 붙일 때 겉모습이 많이 다르면 다른 사람으로 본다.
다른 사람 상자와 겹친 부분은 색이 섞이므로 빼고 잰다(남은 부분이 너무 적으면 재지 않음).
"""
import math
from collections import deque

import cv2
import numpy as np

H_BINS, S_BINS, V_BINS = 12, 3, 6     # 색 있는 픽셀: 색상 12 x 채도 3, 무채색(흰·회·검): 밝기 6
OVERLAP = 0.2                         # 상자 넓이의 이 비율 이상 다른 상자와 겹치면 평균에 안 넣음
MIN_VISIBLE = 0.3                     # 겹친 부분을 빼고 이만큼은 남아야 겉모습을 잰다


def _hist(hsv):
    hue, sat, val = (hsv[:, k].astype(np.int32) for k in range(3))
    color = (sat >= 40) & (val >= 40)
    ch = np.bincount((hue[color] * H_BINS // 180) * S_BINS + (sat[color] - 40) * S_BINS // 216,
                     minlength=H_BINS * S_BINS)
    gh = np.bincount(val[~color] * V_BINS // 256, minlength=V_BINS)
    hist = np.concatenate([ch, gh]).astype(np.float32)
    return hist / max(1.0, hist.sum()) / 2


def appearance(frame, box, others=()):
    """상자 안 사람의 옷 색 분포. 윗옷·아랫도리를 따로 재서 이어 붙인다(합 1).
    머리·발·양옆 배경을 줄이려고 상자 가운데만 쓰고, 다른 상자(others)와 겹친 픽셀은 뺀다.
    너무 작거나 거의 다 가려졌으면 None."""
    x1, y1, x2, y2 = box[:4]
    w, h = x2 - x1, y2 - y1
    if w < 12 or h < 30:
        return None
    xa, xb = int(x1 + 0.2 * w), int(x2 - 0.2 * w)
    parts = []
    for ya, yb in ((0.15, 0.5), (0.5, 0.9)):          # 윗옷, 아랫도리
        top, bottom = int(y1 + ya * h), int(y1 + yb * h)
        crop = frame[top:bottom, xa:xb]
        if crop.size == 0:
            return None
        keep = np.ones(crop.shape[:2], bool)
        for o in others:
            ox1, oy1 = int(max(o[0] - xa, 0)), int(max(o[1] - top, 0))
            ox2, oy2 = int(min(o[2] - xa, crop.shape[1])), int(min(o[3] - top, crop.shape[0]))
            if ox2 > ox1 and oy2 > oy1:
                keep[oy1:oy2, ox1:ox2] = False
        if keep.mean() < MIN_VISIBLE:
            return None
        parts.append(_hist(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)[keep]))
    return np.concatenate(parts)


def appearances(frame, boxes):
    """상자마다 겉모습(다른 상자와 겹친 부분 뺌)."""
    if frame is None:
        return [None] * len(boxes)
    return [appearance(frame, b, [o for j, o in enumerate(boxes) if j != i]) for i, b in enumerate(boxes)]


def look_diff(a, b):
    """두 겉모습의 차이(바타차리야 거리). 0 = 똑같음, 1 = 전혀 다름. 하나라도 없으면 None."""
    if a is None or b is None:
        return None
    return float(np.sqrt(max(0.0, 1.0 - float(np.sum(np.sqrt(a * b))))))


def overlaps(boxes):
    """상자마다 다른 상자와 겹친 넓이 비율(가장 큰 것)."""
    out = []
    for i, a in enumerate(boxes):
        area = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
        best = 0.0
        for j, b in enumerate(boxes):
            if i != j:
                iw = min(a[2], b[2]) - max(a[0], b[0])
                ih = min(a[3], b[3]) - max(a[1], b[1])
                if iw > 0 and ih > 0:
                    best = max(best, iw * ih / area)
        out.append(best)
    return out


class Track:
    def __init__(self, track_id, box, t):
        self.id = track_id
        self.box = box                 # (x1, y1, x2, y2, score)
        self.center = center(box)
        self.prev_center = None
        self.velocity = (0.0, 0.0)     # 초당 이동량(px/s)
        self.first_seen = self.last_seen = t
        self.best_shot = None          # 2단계 얼굴 인식용: 가장 잘 나온 한 장
        self.best_score = -1.0
        self.looks = deque(maxlen=5)   # 최근 안 겹친 겉모습들(사라지기 직전 몇 장)
        self.look_now = None           # 이번 프레임 겉모습(겹친 부분 뺌, 많이 가려졌으면 None)

    def appearance(self):
        """최근 안 겹친 겉모습 평균. 없으면 이번 프레임 겉모습(그것도 없으면 None)."""
        return np.mean(self.looks, axis=0) if self.looks else self.look_now

    def set_look(self, look, clean):
        self.look_now = look
        if clean and look is not None:
            self.looks.append(look)

    def predict(self, t):
        """지금 속도로 계속 걸었다면 시각 t 에 있을 위치."""
        dt = t - self.last_seen
        return (self.center[0] + self.velocity[0] * dt, self.center[1] + self.velocity[1] * dt)


def center(box):
    x1, y1, x2, y2 = box[:4]
    return ((x1 + x2) / 2, (y1 + y2) / 2)


class CentroidTracker:
    """max_dist: 한 프레임 사이 같은 사람으로 볼 최대 이동 거리(px)
    max_age: 이 시간(초) 동안 안 보이면 사라진 것으로 본다
    max_look: 놓쳤다 다시 이어 붙일 때 허용하는 겉모습 차이(0~1, None 이면 겉모습을 안 봄)
    """

    def __init__(self, max_dist=160, max_age=1.0, max_look=0.5):
        self.max_dist = max_dist
        self.max_age = max_age
        self.max_look = max_look
        self.tracks = {}
        self._next_id = 1
        self._prev_t = None

    def update(self, boxes, t, frame=None, looks=None):
        """boxes: 이번 프레임의 사람 상자들, t: 시각(초). 지금 보이는 Track 목록을 돌려준다.
        looks: 상자별 겉모습(미리 재 둔 것, 영상 채점용). 없으면 frame 에서 잰다."""
        if looks is None:
            looks = appearances(frame, boxes)
        clean = [o < OVERLAP for o in overlaps(boxes)]
        # 1. 모든 (사람, 상자) 쌍의 거리를 재서 가까운 순으로 짝짓기.
        #    거리는 '지금 위치'가 아니라 '걷던 속도로 예상한 위치'에서 잰다.
        #    나란히 걷는 두 사람이 서로 바뀌거나, 잠깐 놓친 사람을 새 사람으로 보는 걸 줄인다.
        pairs = []
        for tid, tr in self.tracks.items():
            guess = tr.predict(t)
            for i, b in enumerate(boxes):
                d = math.dist(guess, center(b))
                if d <= self.max_dist and not self._looks_different(tr, looks[i]):
                    pairs.append((d, tid, i))
        pairs.sort()
        used_tracks, used_boxes = set(), set()
        for d, tid, i in pairs:
            if tid in used_tracks or i in used_boxes:
                continue
            used_tracks.add(tid)
            used_boxes.add(i)
            self._move(self.tracks[tid], boxes[i], t, frame)
            self.tracks[tid].set_look(looks[i], clean[i])

        # 2. 짝 없는 상자 = 새 사람
        for i, b in enumerate(boxes):
            if i not in used_boxes:
                tr = Track(self._next_id, b, t)
                self._next_id += 1
                self._update_best(tr, b, frame)
                tr.set_look(looks[i], clean[i])
                self.tracks[tr.id] = tr
                used_tracks.add(tr.id)

        # 3. 오래 안 보인 사람 지우기
        for tid in [tid for tid, tr in self.tracks.items() if t - tr.last_seen > self.max_age]:
            del self.tracks[tid]

        self._prev_t = t
        return [self.tracks[tid] for tid in used_tracks]

    def _looks_different(self, tr, look):
        """이 상자를 이 사람으로 이으면 안 되는지. 겉모습 차이가 max_look 보다 크면 다른 사람.
        직전 프레임에 놓쳤던 사람인데 상자가 거의 다 가려져 겉모습을 못 재면, 확인할 수 없으니
        잇지 않는다(새 ID 로 두면 계수기가 판단을 미뤄 다시 확인한다)."""
        if self.max_look is None:
            return False
        mine = tr.appearance()
        missed = self._prev_t is not None and tr.last_seen < self._prev_t
        if missed and mine is not None and look is None:
            return True
        diff = look_diff(mine, look)
        return diff is not None and diff > self.max_look

    def _move(self, tr, box, t, frame):
        new = center(box)
        dt = t - tr.last_seen
        if dt > 0:
            v = ((new[0] - tr.center[0]) / dt, (new[1] - tr.center[1]) / dt)
            # 갑자기 튀는 값을 줄이려고 이전 속도와 반반 섞는다
            tr.velocity = v if tr.velocity == (0.0, 0.0) else (
                (tr.velocity[0] + v[0]) / 2, (tr.velocity[1] + v[1]) / 2)
        tr.prev_center = tr.center
        tr.center = new
        tr.box = box
        tr.last_seen = t
        self._update_best(tr, box, frame)

    @staticmethod
    def _update_best(tr, box, frame):
        # 크게, 확실하게 찍힌 장면을 베스트로(2단계에서 얼굴 정면 점수로 바꿀 자리)
        x1, y1, x2, y2, score = box
        quality = (x2 - x1) * (y2 - y1) * score
        if frame is not None and quality > tr.best_score:
            tr.best_score = quality
            tr.best_shot = frame[int(y1):int(y2), int(x1):int(x2)].copy()
