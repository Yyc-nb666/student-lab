"""把一句话整理成结构化的借用候选。只整理，不入账。"""
from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

FIELDS = ("asset_no", "borrower", "purpose", "due_date", "evidence")

SYSTEM = """你是实训室值班台的整理助手。把老师或同学的一句话整理成借用登记候选字段。
只输出一个 JSON 对象，不要解释，不要代码块标记。字段含义：
asset_no：资产编号，形如 DK-01、MT-03。只能取原文出现过的编号；原文没出现、或原文自相矛盾（例如先说 DK-07 后改成 DK-01）时填 null，并在 evidence 里摘录相关原话。
borrower：借用人姓名；原文没写填 null。
purpose：用途；原文没写填 null。
due_date：约定归还日，格式 YYYY-MM-DD。今天是 {today}，据此推算“明天”“下周二”等说法；原文没有约定归还时间填 null，不要自己编一个日期。
evidence：支撑上面判断的原文片段，逐字摘录，不要改写。
无法判断的字段一律填 null。"""


class ExtractionError(Exception):
    """整理没有完成，不能当作成功。"""


def _parse(content, source):
    cleaned = (content or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1] if "\n" in cleaned else ""
        cleaned = cleaned.rsplit("```", 1)[0]
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ExtractionError("模型没有返回可用的 JSON，本次整理未完成。") from exc
    if not isinstance(data, dict):
        raise ExtractionError("模型返回的结构不是对象，本次整理未完成。")
    result = {}
    for field in FIELDS:
        value = data.get(field)
        result[field] = None if value is None else (str(value).strip() or None)
    if result["due_date"]:
        try:
            result["due_date"] = date.fromisoformat(result["due_date"]).isoformat()
        except ValueError:
            result["due_date"] = None
    result["source"] = source
    return result


def extract(text, today=None):
    """返回候选字段；任何一步不成立都抛 ExtractionError，绝不返回伪造结果。"""
    text = (text or "").strip()
    if not text:
        raise ExtractionError("请先输入一句话。")
    base, key, model = (os.environ.get(name, "").strip() for name in
                        ("COURSE_BASE_URL", "COURSE_API_KEY", "COURSE_MODEL"))
    if not (base.startswith("https://") and key and model):
        raise ExtractionError(
            "未配置课程模型（.env 中的 COURSE_BASE_URL / COURSE_API_KEY / COURSE_MODEL），本次整理未完成。")
    day = (today or date.today()).isoformat()
    body = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": SYSTEM.format(today=day)},
            {"role": "user", "content": text},
        ],
    }
    request = Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    try:
        with urlopen(request, timeout=45) as response:
            payload = json.load(response)
        content = payload["choices"][0]["message"]["content"]
    except (URLError, OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ExtractionError("模型调用未完成（网络或凭据问题），本次整理未完成。") from exc
    return _parse(content, text)
