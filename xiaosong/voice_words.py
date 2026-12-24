"""小松的公开录音词表。生成端只遍历这份常量，不接受用户输入。"""

from .public_info import DIGITS, LETTERS, SIGNS

PHRASES = {
    "screen": "我把内容放在屏幕上啦，请看一下哦。",
    "timer": "时间到啦，记得看看屏幕上的提醒哦。",
    "leave": "要出门啦，记得看一下屏幕上的提醒哦。",
    "private": "语音暂时没准备好，等会儿再来听吧。",
    "charge": "小松的电量有点低啦，方便时帮我充个电吧。",
    "urgent": "小松快没电啦，请尽快帮我充电吧。",
    "supply": "电量还在下降，请帮小松检查一下供电哦。",
    "wifi": "访客无线网密码是，",
    "password_saved": "访客无线网密码已经更新啦。",
    "saved": "好呀，已经帮你记好啦。",
    "wifi_missing": "还没有访客无线网密码，请登记成员添加吧。",
    "verify": "请先让我认出你，再试一次哦。",
    "detail": "请看看屏幕上的提示，再试一次吧。",
}
WORDS = tuple(DIGITS) + ("大写", "小写", "空格") + tuple(LETTERS) + tuple(SIGNS.values())
# 扩展整句放在词段之后，保留已有文件编号。
EXTRA = {
    "multi_timer": "你有多条新提醒。",
    "member_name": "请说出名字，等我听完，再核对屏幕上的字。",
    "waiting_enrollment": "留言保存好啦，等对方登记人脸或声纹后，就能收听了。",
}
SCRIPT = tuple(PHRASES.values()) + tuple(word + "。" for word in WORDS) + tuple(EXTRA.values())
