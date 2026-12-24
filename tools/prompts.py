"""核对并安装此版星光女声。默认在板上缓存，--check 仅检查随包音频。"""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xiaosong.settings import load
from xiaosong.starlight import CUES, PACK, ROOT, cue_name, fixed_clip


def verify():
    info = json.loads((ROOT / "manifest.json").read_text(encoding="utf8"))
    if info["version"] != PACK or len(info["cues"]) != len(CUES):
        raise ValueError("星光提示音版本或数量不符")
    for i, line in enumerate(CUES):
        entry = info["cues"][i]
        clip = fixed_clip(i)
        if (
            clip is None
            or entry["number"] != i
            or entry["text"] != line
            or entry["filename"] != cue_name(i)
            or entry["sha256"] != sha256(clip).hexdigest()
        ):
            raise ValueError(f"提示音 {i} 需要重新安装")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="检查软件包，不写入设备")
    options = parser.parse_args()
    verify()
    print(f"XS {PACK} verified {len(CUES)}")
    if options.check:
        return
    directory = Path(load()["data_dir"]) / "prompts" / PACK
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    for i in range(len(CUES)):
        dest = directory / cue_name(i)
        wav = fixed_clip(i)
        if dest.is_file() and dest.read_bytes() == wav:
            continue
        tmp = dest.with_suffix(".part")
        tmp.write_bytes(wav)
        tmp.replace(dest)
    print(f"XS {PACK} installed")


if __name__ == "__main__":
    main()
