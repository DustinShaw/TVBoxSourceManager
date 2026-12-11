# -*- coding: utf-8 -*-
"""pyinj_freshness —— 源新鲜度标注（零 Qt，纯逻辑）
=====================================================
目标（2026-12-11）：把管理目标从「管得多」转向「只留能看的」。本模块只做
**标注数据**——记录每个源的自检历史、算新鲜度分数，供主表新增「新鲜度」列
展示与排序。**不含任何删除/改写配置的逻辑**（先只标注，不加删除）。

设计要点：
  · 身份用 `pyinj_core.site_fingerprint`（type,api,jar,ext 四元组，不含 key）的
    稳定 hash；改名不影响历史，改 api/jar/ext 则视为新源。
  · 数据存调用方给的 dict（通常由 QSettings 反序列化），本模块不碰 Qt / 注册表。
  · 分类：`classify_unreachable` 的 timeout / dns_fail 属「疑似本机网络」，
    不按源停滞扣满，避免误杀好源（沿用既有口径）。
  · 冷启动无记录 → 标「未检」，不参与活跃/停滞判定。

数据结构（每个指纹一条）：
    {
      "last_ok": <float epoch, 最近一次活源时间, 0=从未>,
      "last_seen": <float epoch, 最近一次自检时间>,
      "fail_streak": <int, 连续失败次数>,
      "last_kind": <str, 最近失败分类 timeout/dns_fail/...>,
      "samples": [[<epoch>, <1=通过 0=失败>, <kind或"">], ...]  # 最近 MAX_SAMPLES 条
    }
"""
import hashlib
import json as _json
import time

try:
    import pyinj_core
except Exception:  # 极端独立加载场景，退化为内联最小实现
    pyinj_core = None

try:
    from pyinj_core import classify_unreachable
except Exception:
    classify_unreachable = None


MAX_SAMPLES = 20
SEVEN_DAYS = 7 * 24 * 3600

LEVEL_NONE = "未检"
LEVEL_ACTIVE = "活跃"
LEVEL_SUSPECT = "疑似"
LEVEL_STALE = "停滞"

# 结算等级（用于排序/着色），数值越大越健康
_LEVEL_RANK = {LEVEL_NONE: 0, LEVEL_STALE: 1, LEVEL_SUSPECT: 2, LEVEL_ACTIVE: 3}


def fingerprint(entry):
    """返回源身份的稳定字符串 key（不含 name/key，改名不影响）。

    复用 site_fingerprint 四元组，再做 sha1 定长化，避免把 api 长串/JSON 塞进
    QSettings 键名。若 pyinj_core 不可用，退化为 (type,api,jar,ext) 的手工拼接。
    """
    if pyinj_core is not None:
        sig = pyinj_core.site_fingerprint(entry or {})
        raw = _json.dumps(list(sig), ensure_ascii=False, sort_keys=True)
    else:
        ext = (entry or {}).get("ext")
        try:
            ext_sig = _json.dumps(ext, ensure_ascii=False, sort_keys=True) if ext is not None else ""
        except Exception:
            ext_sig = repr(ext)
        raw = _json.dumps([
            str((entry or {}).get("type", "") or ""),
            str((entry or {}).get("api") or ""),
            str((entry or {}).get("jar") or ""),
            ext_sig,
        ], ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _bucket_key(repo_dir, cfg_file):
    return "%s|%s" % (str(repo_dir or ""), str(cfg_file or ""))


def load_all(store, repo_dir, cfg_file):
    """从外部 dict（QSettings 反序列化结果）取当前仓库/配置的记录表。

    store 形如 {bucket_key: {fp: record, ...}, ...}。返回**可写引用**（不存在则建）。
    """
    if not isinstance(store, dict):
        store = {}
    bk = _bucket_key(repo_dir, cfg_file)
    bucket = store.get(bk)
    if not isinstance(bucket, dict):
        bucket = {}
        store[bk] = bucket
    return bucket


def new_record():
    return {"last_ok": 0, "last_seen": 0, "fail_streak": 0,
            "last_kind": "", "samples": []}


def normalize_kind(kind, info=""):
    """把失败分类归一到已知 kind；优先用参数，缺失时尝试 classify_unreachable。"""
    k = str(kind or "").strip()
    if k:
        return k
    if classify_unreachable is not None and info:
        try:
            return str(classify_unreachable(info)[0] or "")
        except Exception:
            return ""
    return ""


def is_network_kind(kind):
    """网络类失败（疑似本机网络）不作为源停滞的硬证据。"""
    return str(kind or "") in ("timeout", "dns_fail")


def record_check(bucket, entry, ok, kind="", now=None):
    """记一条自检结果。ok=True 记活源；False 记失败及其分类。"""
    fp = fingerprint(entry)
    rec = bucket.get(fp)
    if not isinstance(rec, dict):
        rec = new_record()
    now = float(now if now is not None else time.time())
    kind = normalize_kind(kind)
    rec["last_seen"] = now
    rec["last_kind"] = kind
    samples = rec.get("samples")
    if not isinstance(samples, list):
        samples = []
    samples.append([now, 1 if ok else 0, kind])
    if len(samples) > MAX_SAMPLES:
        samples = samples[-MAX_SAMPLES:]
    rec["samples"] = samples
    if ok:
        rec["last_ok"] = now
        rec["fail_streak"] = 0
    else:
        rec["fail_streak"] = int(rec.get("fail_streak") or 0) + 1
    bucket[fp] = rec
    return rec


def level_of(rec, now=None):
    """返回等级字符串（LEVEL_*）。无记录/无样本 → 未检。"""
    if not isinstance(rec, dict):
        return LEVEL_NONE
    samples = rec.get("samples")
    if not isinstance(samples, list) or not samples:
        return LEVEL_NONE
    now = float(now if now is not None else time.time())
    last_ok = float(rec.get("last_ok") or 0)
    streak = int(rec.get("fail_streak") or 0)

    # 以最近一次样本为准：最后通过 → 按距今天数分档；最后失败 → 按失败分类/连败数判定。
    # 注意 last_ok 只是「历史最好」，不能压过之后的失败（否则连续失败仍显示活跃）。
    last_sample_passed = bool(samples[-1][1])
    if last_sample_passed:
        age = now - last_ok if last_ok else 0
        if age <= 3 * SEVEN_DAYS:
            return LEVEL_ACTIVE
        if age <= 6 * SEVEN_DAYS:
            return LEVEL_SUSPECT
        return LEVEL_STALE

    # 最近一次失败：网络类失败只标疑似，不直接判停滞
    if is_network_kind(rec.get("last_kind")):
        return LEVEL_SUSPECT if streak >= 2 else LEVEL_ACTIVE
    if streak >= 3:
        return LEVEL_STALE
    if streak >= 1:
        return LEVEL_SUSPECT
    return LEVEL_NONE


def score_of(rec, now=None):
    """返回 (level, score, reason)。score 0-100，仅用于排序/展示。"""
    level = level_of(rec, now)
    if level == LEVEL_NONE:
        return (level, 0, "未检测")
    now = float(now if now is not None else time.time())
    samples = rec.get("samples") or []
    recent = [s for s in samples if now - float(s[0]) <= SEVEN_DAYS]
    passed = sum(1 for s in recent if s[1])
    total = len(recent)

    score = 0.0
    last_ok = float(rec.get("last_ok") or 0)
    if last_ok:
        score += 40
        age = now - last_ok
        if age > 6 * SEVEN_DAYS:
            score -= 25
        elif age > 3 * SEVEN_DAYS:
            score -= 12
    if total:
        score += 30.0 * passed / total
    streak = int(rec.get("fail_streak") or 0)
    if streak:
        penalty = 10 * streak
        if is_network_kind(rec.get("last_kind")):
            penalty = penalty // 2
        score -= min(penalty, 30)
    score = max(0, min(100, int(round(score))))

    kind = str(rec.get("last_kind") or "")
    last_failed = bool(samples) and not bool(samples[-1][1])
    if is_network_kind(kind) and last_failed:
        reason = "疑似本机网络（%s），非源失效" % kind
    elif level == LEVEL_ACTIVE:
        reason = "近期自检通过"
    elif level == LEVEL_SUSPECT:
        reason = "近期有失败，待复检"
    else:
        reason = "长期未通过自检"
    return (level, score, reason)


def level_rank(level):
    """排序权重：活跃 3 > 疑似 2 > 停滞 1 > 未检 0。"""
    return _LEVEL_RANK.get(str(level), 0)


def prune_store(store, max_buckets=50):
    """简单上限保护：桶数超限时丢最旧的（按插入顺序）。返回是否发生裁剪。"""
    if not isinstance(store, dict) or len(store) <= max_buckets:
        return False
    keys = list(store.keys())
    for k in keys[:-max_buckets]:
        store.pop(k, None)
    return True
