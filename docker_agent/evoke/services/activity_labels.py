"""Only identify an activity when the app or page has a specific purpose."""
import re


def page_matches(keyword: str, host: str, text: str) -> bool:
    """Domain rules apply to the actual host, never a title or embedded link."""
    if host and re.fullmatch(r"[a-z0-9-]+(?:[.][a-z0-9-]+)+", keyword):
        domain = keyword.removeprefix("www.")
        host = host.rstrip(".")
        return host == domain or host.endswith("." + domain)
    if host and keyword.endswith("."):
        return host.startswith(keyword) or "." + keyword in host
    return keyword in text


LISTENING_IDS = {"com.eusoft.ting.en", "com.eusoft.ting-en"}


def identify_activity(app: str, bundle: str = "", detail: str = "") -> str:
    name = (app or "").strip().casefold()
    bid = (bundle or "").casefold()
    host = name.split(" · ")[-1].removeprefix("www.")
    if bid in LISTENING_IDS or name in {"每日听力", "每日英语听力", "每日英語聽力", "每日聽力", "daily english listening"}:
        return "english"
    if host in {"ting.eudic.net", "dict.eudic.net"} and "每日英语听力" in detail:
        return "english"
    if name in {"code", "visual studio code", "cursor", "xcode", "pycharm", "antigravity", "webstorm"}:
        return "development"
    if host in {"binance", "binance.com", "币安", "tradingview", "tradingview.com", "okx", "okx.com"}:
        return "markets"
    if host in {"x", "x.com", "twitter.com"} and (
        "x.com/compose/post" in detail or "twitter.com/compose/tweet" in detail
    ):
        return "writing"
    return ""


def describe_activity(name: str) -> str:
    """Name the visible app without guessing what was read, sent or completed."""
    if " + " in name:
        return "同时使用 " + name
    host = name.casefold().split(" · ")[-1].removeprefix("www.")
    kind = identify_activity(name)
    if kind == "english":
        return "英语听力"
    if kind == "markets":
        return "看盘 · " + name
    if kind == "development":
        return "编程开发 · " + name
    if host in {"x", "x.com", "twitter", "twitter.com", "微博", "小红书", "threads"}:
        return "社交浏览 · " + name
    if host in {"微信", "wechat", "飞书", "telegram", "discord", "slack", "messages", "信息"}:
        return "消息与沟通 · " + name
    if host in {"京东", "淘宝", "拼多多", "天猫", "虾皮"}:
        return "购物浏览 · " + name
    if host in {"gemini", "chatgpt", "claude", "gemini.google.com", "chatgpt.com", "claude.ai", "豆包", "deepseek"}:
        return "AI 助手 · " + name
    if host in {"抖音", "快手", "tiktok", "netflix", "爱奇艺", "腾讯视频"}:
        return "影音娱乐 · " + name
    if host in {"youtube", "youtube.com", "bilibili", "bilibili.com", "哔哩哔哩"}:
        return "视频浏览 · " + name
    return name
