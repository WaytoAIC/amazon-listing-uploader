#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批次级缓存:LLM 与目录调用按(种类, 产品ID, 输入哈希)存进 <批次>/cache/,重跑/续跑命中不再花钱花时间。
缓存是派生物,可删;原始付费响应仍以 runs/ 留档为准。线程安全(并发 3 时同一键只算一次)。"""
import hashlib
import json
import pathlib
import threading


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16]


class Cache:
    def __init__(self, root):
        self.root = pathlib.Path(root) if root else None
        self._locks = {}
        self._guard = threading.Lock()
        self.hits = self.misses = 0

    def path(self, kind, pid, key):
        return self.root / kind / f"{pid}-{digest(key)}.json"

    def get(self, kind, pid, key):
        if not self.root:
            return None
        p = self.path(kind, pid, key)
        return json.loads(p.read_text())["value"] if p.exists() else None

    def put(self, kind, pid, key, value):
        if not self.root:
            return value
        p = self.path(kind, pid, key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"kind": kind, "pid": pid, "key": key, "value": value}, ensure_ascii=False, indent=1))
        tmp.replace(p)
        return value

    def get_or(self, kind, pid, key, fn):
        """命中返回缓存;否则调 fn() 存起来。fn 抛错不缓存(失败只重跑失败项)。"""
        with self._guard:
            lock = self._locks.setdefault((kind, pid, digest(key)), threading.Lock())
        with lock:
            v = self.get(kind, pid, key)
            if v is not None:
                self.hits += 1
                return v
            self.misses += 1
            return self.put(kind, pid, key, fn())
