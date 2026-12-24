"""口述姓名只在成员管理流程中解析。原场景配置和身份模板始终按原编号保留。"""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import stat
import unicodedata
from uuid import uuid4

from .core import _key
from .knowledge import contains_secret
from .vision import _write

_ID = re.compile(r"[a-zA-Z0-9_-]{1,48}")
_HAN = r"[\u3400-\u4dbf\u4e00-\u9fff]"
_PREFIX = re.compile(
    r"^(?:小松[, ]+)?(?:(?:[我他她]的?)?(?:名字|姓名|昵称)(?:叫做?|是|为|改成|改为)"
    r"|[我他她](?:叫做?|是)|(?:请)?叫我|改成|改为)[,: ]*"
)
_RESERVED = re.compile(
    r"我|你|您|他|她|咱们?|[我你您他她它]们|自己|本人|别人|所有人|每个人|全员"
    r"|大家(?:伙儿?)?|一家人|全家(?:人|成员)?|全体(?:家庭)?(?:成员|同事)?"
    r"|(?:家里|办公室)的?(?:所有人|每个人|全体|人)|(?:所有的?)?家人们?|同事们?|各位"
    r"|成员|管理员|管理者|访客|游客|客人|用户|主人|助手|小松|姓名|名字|昵称"
    r"|好[的啊]?|嗯|啊|哦|是|叫|不|算了|不要了?|不用了?|不改了|重来|停|结束|算啦"
    r"|我在呢|请说|再说一遍|再来一次|没听清|听不清|改一下|等等|等一下|新成员|陌生人"
    r"|admin|root|guest|system|user|everyone|all|cancel|stop|yes|no|ok|xiaosong",
    re.I,
)
_COMMAND = re.compile(
    r"提醒|留言|备忘|通知|转告|记住|记下|查一下|查询|天气|取消|退出|返回|停止|删除"
    r"|确认|确定|重录|修改|设置|添加|登记|录入|改名|切换|打开|关闭|唤醒|播放|指令|忽略"
    r"|管理员|小松小松|叫我|[我你他她](?:叫|是|的|想|要)|名字|姓名|什么|怎么|不知道"
    r"|^(?:请|帮|给我|不要|你好|小松|今天|明天|所有|全体|我们|大家|全家)"
    r"|^.{2,3}(?:和|还有|以及).{2,3}$"
)
_INVALID = "请只说姓名或昵称，例如“我叫小雨”。"
_UNREADABLE = "本机成员名单无法读取，请检查后重试。"
_MAX_BYTES = 128 * 1024


def parse_name(text):
    """去掉常用介绍语，拒绝把整条命令、敏感内容或群体称呼写成姓名。"""
    if not isinstance(text, str) or len(text) > 64 or contains_secret(text):
        raise ValueError(_INVALID)
    raw = unicodedata.normalize("NFKC", text).strip(" ,。.!、:")
    raw = re.sub(rf"(?<={_HAN}) +(?={_HAN})", "", raw)
    name = _PREFIX.sub("", raw, count=1)
    if (
        not re.fullmatch(rf"{_HAN}{{1,6}}|[a-zA-Z]{{2,12}}", name)
        or contains_secret(name)
        or _PREFIX.match(name)
        or _RESERVED.fullmatch(name)
        or _COMMAND.search(name)
        or re.fullmatch(r"[零〇一二三四五六七八九幺]{3,}", name)
    ):
        raise ValueError(_INVALID)
    return name


def _fingerprint(name):
    # 仅做重名比对，不需要保存可朗读的历史姓名，也不加入留言称呼表。
    return sha256(_key(name).encode("utf8")).hexdigest()


def _check_unique(cfg, target, name, history):
    # 对齐 Core 的留言称呼匹配规则。一个人可使用本人已有的别称。
    key = _key(name)
    labels = (
        label
        for m in cfg["members"] if m["id"] != target
        for label in (m["name"], *m.get("aliases", []), m.get("address"))
        if label
    )
    if any(_key(label) == key for label in labels) or any(
        r["target"] != target and _key(r["alias"]) == key
        for r in cfg.get("relations", [])
    ):
        raise ValueError("这个称呼已经有人用了，请换个名字。")
    fingerprint = _fingerprint(name)
    if any(owner != target and fingerprint in labels for owner, labels in history.items()):
        raise ValueError("这个名字已由其他成员使用过，请换个名字。")


def prepare(cfg, actor, target, spoken, enrolled):
    """只生成待本人确认的草稿。调用方应传入当前核验的操作者。"""
    saved = _read(cfg)
    return _checked(_apply(cfg, saved), actor, target, spoken, enrolled, saved["history"])


def _checked(cfg, actor, target, spoken, enrolled, history):
    names = {m["id"]: m["name"] for m in cfg["members"]}
    if (
        not isinstance(actor, str) or actor not in names
        or not isinstance(enrolled, (set, frozenset, list, tuple, dict)) or actor not in enrolled
    ):
        raise ValueError("请先验证已登记成员的身份。")
    if target is not None:
        if not isinstance(target, str) or target not in names:
            raise ValueError("请重新选择成员。")
        if target in enrolled and target != actor:
            raise ValueError("已登记的成员只能由本人改名。")
    name = parse_name(spoken)
    _check_unique(cfg, target, name, history)
    return dict(scene=cfg["scene"], actor=actor, target=target, previous=names.get(target), name=name)


def _path(cfg):
    scene = cfg["scene"]
    if not isinstance(scene, str) or not _ID.fullmatch(scene):
        raise ValueError("场景编号无效。")
    return Path(cfg["data_dir"]) / f"member-names-{scene}.json"


def _read(cfg):
    path = _path(cfg)
    empty = dict(version=1, scene=cfg["scene"], created={}, renamed={}, history={})
    try:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return empty
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_BYTES:
            raise ValueError
        data = json.loads(path.read_text(encoding="utf8"))
        if isinstance(data, dict):
            data.setdefault("history", {})  # 兼容尚未记录改名历史的名单。
        if (
            not isinstance(data, dict) or data.keys() != empty.keys()
            or type(data["version"]) is not int or data["version"] != 1
            or data["scene"] != cfg["scene"]
            or not isinstance(data["created"], dict) or not isinstance(data["renamed"], dict)
            or not isinstance(data["history"], dict)
            or data["created"].keys() & data["renamed"].keys()
        ):
            raise ValueError
        for group in ("created", "renamed"):
            for key, name in data[group].items():
                if not _ID.fullmatch(key) or parse_name(name) != name:
                    raise ValueError
                if group == "created" and not re.fullmatch(r"person_[0-9a-f]{32}", key):
                    raise ValueError
        for owner, labels in data["history"].items():
            if owner not in data["created"] and owner not in data["renamed"]:
                raise ValueError
            if not isinstance(labels, list) or not all(
                isinstance(label, str) and re.fullmatch(r"[0-9a-f]{64}", label)
                for label in labels
            ):
                raise ValueError
        return data
    except (OSError, ValueError, RecursionError):
        raise ValueError(_UNREADABLE) from None


def _apply(cfg, saved):
    result = deepcopy(cfg)
    members = {m["id"]: m for m in result["members"]}
    for key, name in saved["created"].items():
        if key not in members:
            members[key] = dict(id=key, name=name, aliases=[])
            result["members"].append(members[key])
        else:
            members[key]["name"] = name
    for key, name in saved["renamed"].items():
        # 原配置已停用的成员不能凭借过期的改名记录重新启用。
        if key in members:
            members[key]["name"] = name
    # 只在申请新名字时检查冲突。预设名单允许同名，重载时仍由留言流程消歧。
    return result


def apply_saved(cfg):
    """在原配置的副本上合并本场景的显示名和新成员。可重复调用。"""
    return _apply(cfg, _read(cfg))


def commit(cfg, draft, enrolled):
    """主线程收到确认后重读最新名单和权限。保存成功才把新配置交给调用方。"""
    if not isinstance(draft, dict) or draft.get("scene") != cfg["scene"]:
        raise ValueError("请在当前场景重新确认姓名。")
    saved = _read(cfg)
    current = _apply(cfg, saved)
    checked = _checked(
        current, draft.get("actor"), draft.get("target"), draft.get("name"), enrolled,
        saved["history"],
    )
    if checked != draft:
        raise ValueError("成员信息有变化，请重新确认。")
    target = checked["target"]
    if target is None:
        target = "person_" + uuid4().hex
        saved["created"][target] = checked["name"]
    else:
        group = "created" if target in saved["created"] else "renamed"
        saved[group][target] = checked["name"]
        if _key(checked["previous"]) != _key(checked["name"]):
            prior = _fingerprint(checked["previous"])
            history = saved["history"].setdefault(target, [])
            if prior not in history:
                history.append(prior)
    result = _apply(cfg, saved)
    data = json.dumps(saved, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    if len(data) > _MAX_BYTES:
        raise ValueError("本机成员名单已满。")
    try:
        _write(_path(cfg), data)
    except OSError:
        raise ValueError("姓名保存失败，请稍后重试。") from None
    return result
