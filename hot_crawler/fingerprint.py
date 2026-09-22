"""
SimHash 内容指纹去重

入库前调用 is_duplicate() 判断文章是否已存在相似内容，
避免同一新闻被多个来源重复入库。

指纹存储在 Elasticsearch 文档的 simhash 字段，
每次入库前拉取最近 N 条指纹做比对。
"""
from __future__ import annotations

import hashlib
import struct
import unicodedata

_MASK64 = 0xFFFFFFFFFFFFFFFF


def _tokenize(text: str) -> list[str]:
    """CJK 字级 + ASCII 词级混合分词"""
    text = unicodedata.normalize("NFKC", text.lower())
    tokens: list[str] = []
    buf = ""
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff":
            if buf.strip():
                tokens.extend(buf.split())
                buf = ""
            tokens.append(ch)          # CJK 单字保留
        else:
            buf += ch
    if buf.strip():
        tokens.extend(buf.split())
    # CJK 单字有意义，ASCII token 过滤长度 1 的噪声
    return [t for t in tokens if len(t) >= 1 and (
        "\u4e00" <= t[0] <= "\u9fff" or len(t) > 1
    )]


def _hash_token(token: str) -> int:
    """确定性 64-bit 哈希，避免 PYTHONHASHSEED 导致跨进程结果不同"""
    return int(hashlib.md5(token.encode()).hexdigest(), 16) & _MASK64


def simhash(text: str) -> int:
    """计算 64-bit SimHash 指纹"""
    tokens = _tokenize(text)
    if not tokens:
        return 0
    v = [0] * 64
    for token in tokens:
        h = _hash_token(token)
        for i in range(64):
            v[i] += 1 if (h >> i) & 1 else -1
    result = 0
    for i in range(64):
        if v[i] > 0:
            result |= 1 << i
    return struct.unpack("q", struct.pack("Q", result))[0]


def hamming(a: int, b: int) -> int:
    return bin((a ^ b) & _MASK64).count("1")


def is_duplicate(fp: int, existing: list[int], threshold: int = 3) -> bool:
    """fp 与 existing 中任意一个海明距离 ≤ threshold 则视为重复"""
    return any(hamming(fp, e) <= threshold for e in existing)


def fingerprint_text(title: str, content: str = "") -> int:
    """用标题 + 正文前 300 字生成指纹（正文太长影响效果）"""
    return simhash(title + " " + content[:300])
