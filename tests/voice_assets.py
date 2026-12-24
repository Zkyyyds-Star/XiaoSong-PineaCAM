"""Keep the original device audio checks runnable for maintainers with the full pack."""

from pathlib import Path
from unittest import skipUnless

_ASSETS = Path(__file__).resolve().parents[1] / "assets"
# When any part of a pack is installed, run the tests so incomplete or damaged
# installations still produce failures. The public source ships none of them.
_has_pack = any((_ASSETS / name).exists() for name in (
    "voice/manifest.json", "words/manifest.json", "star/voice-reference.wav",
)) or any(_ASSETS.glob("*/*.wav"))
requires_voice_assets = skipUnless(
    _has_pack, "需要不随公开源码分发的设备参考音、提示音和字词音包"
)
