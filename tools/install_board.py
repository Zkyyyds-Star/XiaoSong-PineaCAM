"""板端本地注册小松图标。保留已有应用和设置，直接从项目目录启动。"""

import os
import re
import stat
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = Path("/maixapp/apps")
INDEX = APPS / "app.info"
LINK = APPS / "xiaosong"


def updated_index(original, version):
    """仅更新小松自身的版本，不改已有名称、入口路径或其他应用。"""
    if not re.fullmatch(rb"[0-9]+(?:\.[0-9]+){2}", version):
        raise ValueError("版本格式错误")
    existing = re.search(rb"(?m)^\[xiaosong\]\r?$", original)
    if not existing:
        return None
    tail = original[existing.end() :]
    end = re.search(rb"(?m)^\[", tail)
    section = tail[: end.start()] if end else tail
    data, changes = re.subn(rb"(?m)^version=[^\r\n]*", b"version=" + version, section)
    if changes != 1:
        raise ValueError("无法确认已注册的小松版本")
    return original[: existing.end()] + data + tail[len(section) :]


def install():
    if ROOT != Path("/root/xiaosong") or not INDEX.is_file():
        raise RuntimeError("仅在已部署的松果板上运行")
    for required in ("icon.png", "main.py", "app.yaml", "xiaosong/menu.py", "config/home.json"):
        if not (ROOT / required).is_file():
            raise FileNotFoundError(required)
    original = INDEX.read_bytes()
    registered = re.search(rb"(?m)^\[xiaosong\]\s*$", original)
    linked = LINK.is_symlink() and LINK.resolve() == ROOT
    if not linked and (os.path.lexists(LINK) or registered):
        raise RuntimeError("已有其他同名应用，未覆盖")
    (ROOT / "main.py").chmod(0o755)
    version = re.search(
        rb"(?m)^version:[ \t]*(\d+\.\d+\.\d+)", (ROOT / "app.yaml").read_bytes()
    ).group(1)
    updated = updated_index(original, version)
    if updated == original:
        print("XS already installed")
        return
    backup = ROOT / ".local"
    backup.mkdir(exist_ok=True, mode=0o700)
    file = backup / ("app.info.before-xiaosong-" + version.decode())
    if not file.exists():
        with file.open("xb") as out:
            out.write(original)
    if not linked:
        LINK.symlink_to(ROOT, target_is_directory=True)
    block = (
        (
            "[xiaosong]\nname=Xiaosong\nname[zh]=小松\n"
            "icon=/maixapp/apps/xiaosong/icon.png\nversion={version}\nexec=main.py\n"
            "author=Xiaosong\ndesc=Reminders, messages and shared notes\n"
        )
        .format(version=version.decode())
        .encode()
    )
    with tempfile.NamedTemporaryFile(dir=APPS, delete=False) as out:
        tmp = Path(out.name)
        out.write(
            updated
            if updated is not None
            else original + (b"" if original.endswith(b"\n") else b"\n") + block
        )
        out.flush()
        os.fsync(out.fileno())
    try:
        tmp.chmod(stat.S_IMODE(INDEX.stat().st_mode))
        if INDEX.read_bytes() != original:
            raise RuntimeError("应用列表已变化，请重新执行")
        os.replace(tmp, INDEX)
    finally:
        tmp.unlink(missing_ok=True)
    print("XS launcher registered")


if __name__ == "__main__":
    install()
