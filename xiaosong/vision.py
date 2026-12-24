"""MaixCAM2 单路视觉、板端人脸登记和屏幕。相机画面不参与显示。"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import tempfile
import time
from pathlib import Path

PINE = (10, 24, 55)
MINT = (184, 214, 255)
GOLD = (247, 195, 104)
FACE_GROUP = 3
MAX_FACE_SAMPLES = 4 * FACE_GROUP


def screen_font(image, disp, cfg):
    """启动页、录入页和运行页共用同一份中文字体。"""
    size = max(16, min(disp.height() // 15, disp.width() // 20))
    name = "xiaosong"
    if name not in image.fonts():
        font = cfg.get("font", "/maixapp/share/font/SourceHanSansCN-Regular.otf")
        _check(image.load_font(name, str(font), size), "加载中文字体")
    return name, size


def template_path(settings, member):
    directory = Path(settings["data_dir"]) / "faces" / _token(settings["scene"])
    return directory / (_token(member) + ".json")


def _unit(values):
    vector = tuple(map(float, values))
    length = math.hypot(*vector)
    if not math.isfinite(length) or length < 1e-8:
        raise ValueError("人脸特征无效，请检查特征模型")
    return tuple(value / length for value in vector)


def _similarity(left, right):
    # 与 MaixCDK FaceRecognizer 的 (1 + cosine) / 2 量纲一致。
    if len(left) != len(right):
        raise ValueError("人脸特征维度变化，请核对模型版本并重新录入")
    return (1 + sum(x * y for x, y in zip(left, right))) / 2


def _count_people(faces, bodies):
    """每个人体至多合并一张脸。画面两侧各一人时，max(脸数, 人数) 会漏人。"""
    centers = [(face.x + face.w / 2, face.y + face.h / 2) for face in faces]
    for body in bodies:
        for i, (x, y) in enumerate(centers):
            if body.x <= x <= body.x + body.w and body.y <= y <= body.y + body.h:
                centers.pop(i)
                break
    return len(bodies) + len(centers)


def _token(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _write(path, data):
    """先写同目录的私有临时文件，整份写完后替换。"""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _check(result, operation):
    if result is not None and int(getattr(result, "value", result)) != 0:
        raise RuntimeError(f"{operation}失败，请检查板端配置")


class Vision:
    """主循环在同一线程依次调用 observe、render。稳定在场和业务权限由调用者管理。"""

    def __init__(self, settings: dict):
        from maix import app, camera, display, image, nn

        self.settings, self.cfg = settings, settings.get("vision", {})
        self.members = {str(m["id"]): m["name"] for m in settings["members"]}
        self._app, self._image = app, image
        self._cam = self._disp = self._face = self._person = None
        self._solo = self._displayed_for = None
        self.face_present = False
        self._frame_time = -math.inf
        self._max_age = float(self.cfg.get("max_frame_age", 1.0))
        self._threshold = float(self.cfg.get("match_threshold", 0.85))
        self._face_conf = float(self.cfg.get("face_threshold", 0.5))
        self._person_conf = float(self.cfg.get("person_threshold", 0.4))
        if not (
            0 < self._max_age <= 5
            and all(0 < v < 1 for v in (self._threshold, self._face_conf, self._person_conf))
        ):
            raise ValueError("请核对视觉阈值和画面有效期")

        detector = self.cfg.get("detect_model", "/root/models/yolov8n_face.mud")
        feature = self.cfg.get("feature_model", "/root/models/insghtface_webface_r50.mud")
        body = self.cfg.get("person_model", "/root/models/yolo11n.mud")
        family = self.cfg.get("person_family")
        if not family:
            family = next(
                (
                    name
                    for name in ("YOLO11", "YOLOv8", "YOLOv5")
                    if Path(body).stem.lower().startswith(name.lower())
                ),
                None,
            )
        if family not in ("YOLO11", "YOLOv8", "YOLOv5"):
            raise ValueError("请为人体检测模型指定 person_family")
        self.version = self.cfg.get("model_version", Path(feature).stem)
        self.templates = {}
        for member in self.members:
            path = self._path(member)
            if path.is_file():
                template = json.loads(path.read_text(encoding="utf-8"))
                if template["version"] != self.version or not template["samples"]:
                    raise ValueError("人脸模板与当前特征模型不匹配")
                self.templates[member] = [_unit(s) for s in template["samples"]]

        try:
            self._face = nn.FaceRecognizer(
                detect_model=str(detector), feature_model=str(feature), dual_buff=False
            )
            self._person = getattr(nn, family)(model=str(body), dual_buff=False)
            labels = [str(s).lower().strip() for s in self._person.labels]
            if "person" not in labels:
                raise ValueError("人体检测模型缺少 person 类，不能判断独处")
            self._person_id = labels.index("person")
            self._cam = camera.Camera(640, 480, self._face.input_format())
            self._disp = display.Display()
            self._width, self._height = self._disp.width(), self._disp.height()
            self._font, self._size = screen_font(image, self._disp, self.cfg)
            self._star = None
            self._paint_token = None
            self._paint_at = -math.inf
            if isinstance(getattr(image, "__name__", None), str) and hasattr(
                image, "from_bytes"
            ):
                try:
                    from .starui import FONT, Screen

                    self._star = Screen(self._width, self._height, self.cfg.get("font", FONT))
                    print("XS_STAR_READY", self._width, self._height, flush=True)
                except (ImportError, OSError) as exc:
                    print("XS_STAR_FALLBACK", type(exc).__name__, flush=True)
        except Exception:
            self.close()
            raise

    def _path(self, member):
        return template_path(self.settings, member)

    def can_supplement(self, member):
        """只追加完整的一组，不淘汰旧特征，也不替代首次录入。"""
        size = len(self.templates.get(member, ()))
        return 0 < size < MAX_FACE_SAMPLES and size % FACE_GROUP == 0

    def _capture(self):
        started = time.monotonic()
        if self.cfg.get("clear_buffer", True):
            self._cam.clear_buff()
        frame = self._cam.read(block=True, block_ms=max(1, int(self._max_age * 1000)))
        if frame is None:
            raise RuntimeError("摄像头没有返回有效画面")
        faces = self._face.recognize(frame, self._face_conf, 0.45, self._threshold, True)
        fmt = self._person.input_format()
        body_frame = frame if fmt == self._face.input_format() else frame.to_format(fmt)
        detections = self._person.detect(body_frame, self._person_conf, 0.45)
        bodies = [d for d in detections if d.class_id == self._person_id]
        total = _count_people(faces, bodies)
        # 在原生 FaceObjects 释放前复制特征，不保存 FaceObject 或图像。
        vectors = [_unit(face.feature) for face in faces]
        if time.monotonic() - started > self._max_age:
            raise RuntimeError("画面已过期，暂停使用视觉结果")
        return vectors, total, started

    @staticmethod
    def _reference_score(vector, samples):
        # 补充同次登记的中心向量，减少单份样本的角度偏差。只使用登记样本，
        # 不把刚路过的脸添加进模板，也不沿用上一帧的身份。
        score = max(_similarity(vector, s) for s in samples)
        for start in range(0, len(samples) - 2, 3):
            group = samples[start : start + 3]
            if all(_similarity(group[i], group[j]) > 0.85 for i, j in ((0, 1), (0, 2), (1, 2))):
                center = _unit(sum(column) for column in zip(*group, strict=True))
                score = max(score, _similarity(vector, center))
        return score

    def _scores(self, vector):
        return sorted(
            (
                (self._reference_score(vector, samples), member)
                for member, samples in self.templates.items()
            ),
            reverse=True,
        )

    def _identify(self, vector):
        return self._match(self._scores(vector))

    def _match(self, scores):
        if not scores or scores[0][0] <= self._threshold:
            return None
        if len(scores) > 1 and scores[0][0] - scores[1][0] < 0.02:
            return None  # 两位成员分数接近时按未知人处理。
        return scores[0][1]

    def observe(self) -> tuple[list[str], int]:
        self._solo = None
        self.face_present = False
        try:
            vectors, total, started = self._capture()
            self.face_present = bool(vectors)
            known = sorted({m for v in vectors if (m := self._identify(v)) is not None})
            self._frame_time = started
            if total == 1 and len(known) == 1:
                self._solo = known[0]
            return known, total
        except Exception as exc:
            raise RuntimeError("视觉暂不可用，本帧不参与在场判断") from exc
        finally:
            if self._displayed_for is not None and self._displayed_for != self._solo:
                self.render("内容已隐藏", ["请本人单独面对镜头"])

    def check_exit(self) -> bool:
        return bool(self._app.need_exit())

    def set_status(self, level, charging):
        if self._star is not None:
            self._star.status(level, charging)

    def _send(self, picture):
        """Pillow 图像只在内存中传入 MaixPy。"""
        raw = self._image.from_bytes(
            self._width, self._height, self._image.Format.FMT_RGB888, picture.tobytes(), True
        )
        _check(self._disp.show(raw), "刷新精灵界面")

    def hit_menu(self, page, x, y, items):
        from .starui import hit

        return hit(self._width, self._height, page, x, y, items)

    def render_menu(self, page, title, items, private=False, *, pressed=None, offset=0):
        now = time.monotonic()
        if private and (not self._solo or now - self._frame_time > self._max_age):
            if self._paint_token != "hidden":
                self.render("内容已隐藏", ["请本人单独面对镜头"])
                self._paint_token = "hidden"
            return
        if self._star is None:
            self.render(title, [label for _, label in items], private)
            return
        # 私人菜单只比较临时散列，不存储上次正文或私有画面。
        token = hash(
            (
                page,
                title,
                tuple((repr(k), v) for k, v in items),
                private,
                repr(pressed),
                offset,
                self._solo if private else None,
            )
        )
        if token == self._paint_token and now - self._paint_at < (
            0.24 if page == "home" else 3.0
        ):
            return
        pic = self._star.menu(page, title, items, pressed=pressed, now=now, private=private)
        if private and time.monotonic() - self._frame_time > self._max_age:
            self.render("内容已隐藏", ["请本人单独面对镜头"])
            return
        self._send(pic)
        if not getattr(self, "_home_reported", False) and page == "home":
            print("XS_STAR_HOME", self._width, self._height, flush=True)
            self._home_reported = True
        self._paint_token = token
        self._paint_at = now
        self._displayed_for = self._solo if private else None

    def _screen(self, title, lines, action=""):
        self._paint_token = None
        if self._star is not None and not action:
            self._send(self._star.message(title, lines))
            return
        image, size = self._image, self._size
        width, height = self._width, self._height
        canvas = image.Image(width, height)
        bg = image.Color.from_rgb(*PINE)
        accent = image.Color.from_rgb(*MINT)
        canvas.draw_rect(0, 0, width, height, bg, -1)
        pad = size
        canvas.draw_rect(pad, pad, 6, size + 4, accent, -1)
        canvas.draw_string(pad + 18, pad, title, accent, font=self._font, wrap=False)
        if not action and getattr(self, "show_exit", False):
            gold = image.Color.from_rgb(*GOLD)
            canvas.draw_rect(width - 5 * pad, pad // 2, 4 * pad, 2 * pad, gold, 2)
            canvas.draw_string(width - 4 * pad, pad, "退出", gold, font=self._font, wrap=False)
        y, step = 3 * size, size * 3 // 2
        bottom = height - (4 * size if action else size // 2)
        columns = max(1, (width - 2 * pad) // size)
        rows = [text[i : i + columns] for text in lines for i in range(0, len(text), columns)]
        for i, row in enumerate(rows):
            if y + size > bottom:
                break
            if i < len(rows) - 1 and y + step + size > bottom:
                row = row[:-1] + "…"
            canvas.draw_string(pad, y, row, image.COLOR_WHITE, font=self._font, wrap=False)
            y += step
        if action:
            gold = image.Color.from_rgb(*GOLD)
            canvas.draw_rect(width - 5 * pad, pad // 2, 4 * pad, 2 * pad, gold, 2)
            canvas.draw_string(width - 4 * pad, pad, "取消", gold, font=self._font, wrap=False)
            canvas.draw_rect(pad, height - 3 * size, width - 2 * pad, 2 * size, accent, -1)
            canvas.draw_string(
                pad * 2, height - 5 * size // 2, action, bg, font=self._font, wrap=False
            )
        _check(self._disp.show(canvas), "刷新屏幕")

    def render(self, title: str, lines: list[str], private: bool = False):
        if private and (not self._solo or time.monotonic() - self._frame_time > self._max_age):
            title, lines, private = "内容已隐藏", ["请本人单独面对镜头"], False
        self._screen(title, lines)
        self._displayed_for = self._solo if private else None

    def _guide(self, index):
        """只播放已缓存的通用引导，缺失时保持屏幕指引。"""
        from threading import Event

        from .audio import Audio, AudioError
        from .starlight import fixed_clip

        data = fixed_clip(index)
        if not data:
            return
        audio = Audio(self.settings)
        try:
            audio.play_wav(data, Event())
        except (OSError, AudioError):
            pass
        finally:
            audio.close()

    def _confirm(self, member, terminal, *, supplement=False):
        name = self.members[member]
        action = "替换原样本" if member in self.templates else "开始录入"
        if supplement:
            self._screen(
                "补录人脸",
                [name, f"编号 {member}", "保留原样本，再补录一组", "仅在本机保存人脸特征"],
                "确认补录",
            )
        else:
            self._screen(
                "核对录入成员",
                [name, f"编号 {member}", "仅在本机保存人脸特征", "请核对姓名后再继续"],
                f"{action} · {name}",
            )
        if terminal:
            return (
                input(f"确认{action}？输入屏幕上的成员编号，直接回车取消：").strip() == member
            )
        self._guide(19)
        from maix import touchscreen

        touch = touchscreen.TouchScreen()
        try:
            touch.clear()
            until = time.monotonic() + 60
            p = self._size
            # 补录需等上一页的触点松开，再完整点击确认。拖出按钮则取消这次点击。
            ready = held = False
            while not self.check_exit() and time.monotonic() < until:
                x, y, pressed = touch.read()
                if (
                    pressed
                    and self._width - 5 * p <= x <= self._width - p
                    and p // 2 <= y <= 5 * p // 2
                ):
                    return False
                inside = (
                    p <= x <= self._width - p
                    and self._height - 3 * p <= y <= self._height - p
                )
                if not supplement and pressed and inside:
                    return True
                if supplement:
                    if not pressed:
                        if held:
                            return True
                        ready = True
                    else:
                        held = ready and inside
                        ready = held
                time.sleep(0.02)
        finally:
            touch.close()
        return False

    def _sample(self, member, *, supplement=False):
        samples, last, until = [], -math.inf, time.monotonic() + 45
        while not self.check_exit() and time.monotonic() < until:
            vectors, total, now = self._capture()
            if len(vectors) != 1 or total != 1:
                samples.clear()
                self.render("请单独正对镜头", ["确保脸部光线充足，保持不动"])
                continue
            vector = vectors[0]
            scores = self._scores(vector)
            if any(score > self._threshold and other != member for score, other in scores):
                raise ValueError("与其他成员的样本相近，已取消，请核对成员")
            if supplement and self._match(scores) != member:
                samples.clear()
                self.render("请再靠近一点", ["换到光线充足处，正对镜头"])
                continue
            reference = samples if supplement else samples[:1]
            if any(_similarity(previous, vector) <= self._threshold for previous in reference):
                samples.clear()
            if not samples or now - last >= 0.4:
                samples.append(vector)
                last = now
                title = "补录人脸 · 保持正面" if supplement else "保持正面"
                self.render(title, [f"正在采集样本   {len(samples)} / {FACE_GROUP}"])
                if len(samples) == FACE_GROUP:
                    return samples
        return []

    def enroll(self, member: str, terminal: bool = False, *, supplement: bool = False) -> bool:
        from .core import Core

        if member not in self.members:
            raise ValueError("成员编号不属于当前场景")
        if supplement and (terminal or not self.can_supplement(member)):
            raise ValueError("补录需要已有样本、可用空间和本人触屏确认")
        if not self._confirm(member, terminal, supplement=supplement):
            return False
        if not terminal:
            self.render("请单独正对镜头", ["保持两秒，尽量使用平时的距离"])
            self._guide(14)
        if supplement:
            # 确认前的缓冲帧不参与补录。
            self._cam.clear_buff()
        samples = self._sample(member, supplement=supplement)
        if len(samples) != FACE_GROUP or self.check_exit():
            return False
        path = self._path(member)
        old = path.read_bytes() if path.exists() else None
        if supplement:
            # 模板可能在采集期间变化。只向本轮核验过的同一份样本追加。
            previous = json.loads(old) if old else {}
            if (
                not isinstance(previous, dict)
                or previous.get("version") != self.version
                or not isinstance(previous.get("samples"), list)
                or [_unit(s) for s in previous["samples"]] != self.templates[member]
            ):
                raise ValueError("原样本已变化，请重新核验本人")
            samples = previous["samples"] + samples
        data = json.dumps({"version": self.version, "samples": samples}, allow_nan=False)
        # 与重新加载磁盘文件采用相同的归一化步骤，不改写以前保存的向量。
        normalized = [_unit(s) for s in samples]
        core = Core(self.settings)
        try:
            _write(path, data.encode("utf-8"))
            try:
                core.set_template(member, str(path), self.version)
            except Exception:
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    _write(path, old)
                raise
        finally:
            core.close()
        self.templates[member] = normalized
        if supplement:
            self.render("人脸补录完成", ["新增一组特征，已保留原样本"])
        else:
            self.render("录入完成", ["人脸特征已保存在本机"])
        if not terminal:
            self._guide(15)
        return True

    def close(self):
        try:
            if self._disp is not None:
                try:
                    self._disp.show(self._image.Image(self._disp.width(), self._disp.height()))
                finally:
                    self._disp.close()
        finally:
            if self._cam is not None:
                self._cam.close()
            self._cam = self._disp = self._face = self._person = None
            self._star = None
            self.templates.clear()


def main():
    parser = argparse.ArgumentParser(description="在松果 CAM 上为一个已配置成员录入人脸")
    parser.add_argument("--config", required=True)
    parser.add_argument("--member", required=True, help="当前场景的成员编号")
    parser.add_argument("--terminal", action="store_true", help="在终端确认编号，默认触屏确认")
    args = parser.parse_args()
    from .settings import load_active as load

    settings = load(args.config)
    if args.member not in {str(m["id"]) for m in settings["members"]}:
        parser.error("当前场景没有该成员编号")
    vision = Vision(settings)
    try:
        if not vision.enroll(args.member, args.terminal):
            print("已取消或超时，未保存。")
            return 1
        print("录入完成。")
        time.sleep(1.5)
        return 0
    finally:
        vision.close()


if __name__ == "__main__":
    raise SystemExit(main())
