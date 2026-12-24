"""播报用的称呼和短句只在本机组合，不改账号、关系称呼或留言原文。"""


def address(member):
    title = member.get("address")
    if isinstance(title, str) and title.strip():
        return title.strip()
    return member["name"]


def addressed(name, text):
    return f"{name}，{text}" if name and not text.startswith(f"{name}，") else text


def sentence(body):
    body = body.strip()
    return body if body.endswith(("。", "？", "！", "!", "?", "…", ".")) else body + "。"


def timed(name, body, *, public=False):
    topic = body.strip().rstrip("。！!").strip()
    if public:
        name = "大家"
    if topic in ("喝水", "喝点水", "喝口水"):
        line = "喝口水，歇一歇吧。"
    elif topic in ("休息", "休息一下", "休息一会儿"):
        line = "休息一下吧，起来活动活动，放松一下。"
    elif topic in ("睡觉", "早点睡觉"):
        line = "该睡觉啦，今晚做个好梦。"
    elif topic == "开会":
        line = "到开会的时间啦。"
    else:
        # 任意正文可能包含数字、否定词或多项要求，保持原意和语序。
        line = "时间到啦。" + sentence(body)
    return addressed(name, line)


def departure(name, body):
    task = body.strip()
    if task.startswith(("带", "拿", "关", "锁", "检查")):
        line = "出门记得" + sentence(task)
    else:
        line = "出门前，提醒你一声。" + sentence(task)
    return addressed(name, line + "路上小心。")


# 对应现有固定语音编号。本机交互与离线备用音不加入云端 GENERIC 白名单。
PROMPTS = {
    4: "我在呢，请说。",
    6: "听到啦，稍等一下。",
    20: "还需要一点时间，请稍等。",
    2: "记好啦，大家都能来问我。",
    21: "记好啦，下次出门我会提醒你。",
    22: "记好啦，我会帮你转告。",
    23: "记好啦，到点我会提醒你。",
    24: "好，到点我会提醒大家。",
    26: "刚才没听清。点我说话，再试一次吧。",
}
WITH_NAME = (4, 2, 21, 22, 23, 24)


def line_for(index, name=None):
    return addressed(name if index in WITH_NAME else None, PROMPTS[index])
