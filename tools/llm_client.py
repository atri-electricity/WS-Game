# -*- coding: utf-8 -*-
"""LLM 客户端（DeepSeek 官方 API，纯标准库）。

凭证来源（按优先级，取到即用）：
  1. 显式传入 api_key
  2. 环境变量 DEEPSEEK_API_KEY
  3. 项目根的本地配置 llm_config.json（可选；字段 api_key / base_url / model）
     —— 可用 tools/llm_settings.py 的界面写入；该文件已列入 .gitignore，切勿提交。


用法：
    python tools/llm_client.py --selftest              # 连通性自检
    python tools/llm_client.py --prompt "用一句话说明WS的伤害取消"
    from tools.llm_client import LLMClient             # 作为库使用
    c = LLMClient()
    txt = c.chat("...")
    obj = c.chat_json("...")                           # 要求返回 JSON
    texts = c.map_concurrent(items, fn, workers=8)     # 并发批量
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Sequence

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-reasoner"       # 推理模型：返回 reasoning_content（思考过程）

# 项目本地配置：整个项目目录拷走即带配置（便于环境移植）。
# 注意：文件里会存 api_key，**不要提交到版本库**（见项目根 .gitignore）。
CONFIG_NAME = "llm_config.json"
CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           CONFIG_NAME)


def config_path() -> str:
    """本地 LLM 配置文件路径。"""
    return CONFIG_PATH


def load_config(path: str = "") -> dict:
    """读取本地 LLM 配置（llm_config.json）；不存在/损坏返回空 dict。

    可用字段：api_key / base_url / model / timeout / max_retries
    """
    p = path or CONFIG_PATH
    try:
        with open(p, "r", encoding="utf-8") as fp:
            obj = json.load(fp)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def save_config(cfg: dict, path: str = "") -> str:
    """写入本地 LLM 配置并返回路径。文件含 api_key，请勿提交版本库。"""
    p = path or CONFIG_PATH
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(p, "w", encoding="utf-8") as fp:
        json.dump(cfg, fp, ensure_ascii=False, indent=2)
    return p


# 可重试的 HTTP 状态码
_RETRY_STATUS = (408, 409, 425, 429, 500, 502, 503, 504)


# ---------------------------------------------------------------- 凭证


def resolve_api_key(explicit: Optional[str] = None) -> Optional[str]:
    """按优先级解析 API key：显式 > 环境变量 > llm_config.json。"""
    if explicit:
        return explicit.strip()
    for env_name in ("DEEPSEEK_API_KEY", "WS_LLM_API_KEY"):
        v = os.environ.get(env_name)
        if v and v.strip():
            return v.strip()
    cfg_key = (load_config().get("api_key") or "").strip()
    if cfg_key:
        return cfg_key
    return None


def key_source(explicit: Optional[str] = None) -> str:
    """返回当前 key 的来源描述（不泄露 key 本身）。"""
    if explicit:
        return "explicit"
    for env_name in ("DEEPSEEK_API_KEY", "WS_LLM_API_KEY"):
        if (os.environ.get(env_name) or "").strip():
            return "env:%s" % env_name
    if (load_config().get("api_key") or "").strip():
        return "本地配置 %s" % CONFIG_NAME
    return "未配置"


# ---------------------------------------------------------------- 异常
class LLMError(RuntimeError):
    """LLM 调用失败（网络/鉴权/超时/服务端错误）。"""


# ---------------------------------------------------------------- 计数
class Usage:
    """累计用量（token 级，便于成本核算）。"""

    def __init__(self):
        self.calls = 0
        self.ok = 0
        self.failed = 0
        self.retries = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.seconds = 0.0

    def add(self, prompt: int, completion: int, seconds: float):
        self.calls += 1
        self.ok += 1
        self.prompt_tokens += int(prompt or 0)
        self.completion_tokens += int(completion or 0)
        self.seconds += float(seconds or 0.0)

    def as_dict(self) -> dict:
        return {
            "calls": self.calls, "ok": self.ok, "failed": self.failed,
            "retries": self.retries,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.prompt_tokens + self.completion_tokens,
            "seconds": round(self.seconds, 2),
        }

    def __repr__(self):
        d = self.as_dict()
        return ("<Usage ok=%d failed=%d retries=%d tokens=%d/%d %.1fs>"
                % (d["ok"], d["failed"], d["retries"], d["prompt_tokens"],
                   d["completion_tokens"], d["seconds"]))


# ---------------------------------------------------------------- 客户端
class LLMClient:
    """OpenAI 兼容 chat/completions 客户端（默认指向 DeepSeek 官方 API）。

    设计取向：批量离线任务优先——同步调用 + 重试 + 并发映射 + 用量统计，
    不引入第三方依赖，便于在纯标准库项目里直接跑。
    """

    def __init__(self, api_key: Optional[str] = None,
                 base_url: Optional[str] = None,
                 model: Optional[str] = None,
                 timeout: float = 90.0,
                 max_retries: int = 3,
                 temperature: float = 0.0,
                 retry_base_delay: float = 1.0,
                 verbose: bool = False,
                 trace_file: str = ""):
        self.api_key = resolve_api_key(api_key)
        _cfg = load_config()          # 本地 llm_config.json（可移植）
        self.base_url = (base_url or _cfg.get("base_url")
                         or DEFAULT_BASE_URL).rstrip("/")
        self.model = model or _cfg.get("model") or DEFAULT_MODEL
        self.timeout = float(timeout)
        self.max_retries = max(0, int(max_retries))
        self.temperature = float(temperature)
        self.retry_base_delay = float(retry_base_delay)
        self.verbose = verbose
        self.trace_file = trace_file or ""      # 非空时把每次调用（含思考过程）追加成 jsonl
        self.last_reasoning = ""                # 最近一次调用的思考过程
        self.last_exchange: Dict[str, Any] = {}
        self._resp = None                       # 流式响应对象（供 stop() 中断）
        self.usage = Usage()
        if not self.api_key:
            raise LLMError(
                "未找到 DEEPSEEK_API_KEY：请设置环境变量 DEEPSEEK_API_KEY，"
                "或确认 DSH 凭证文件存在（%s）" % DSH_CRED_PATH)

    # ---------------- 底层 HTTP ----------------
    def _post(self, path: str, payload: dict) -> dict:
        url = "%s%s" % (self.base_url, path)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer %s" % self.api_key,
            "Accept": "application/json",
        }
        last_err = None
        for attempt in range(self.max_retries + 1):
            if attempt:
                self.usage.retries += 1
                delay = self.retry_base_delay * (2 ** (attempt - 1))
                if self.verbose:
                    print("  [llm] 重试 %d/%d（%.1fs 后）：%s"
                          % (attempt, self.max_retries, delay, last_err), flush=True)
                time.sleep(delay)
            t0 = time.time()
            try:
                req = urllib.request.Request(url, data=data, headers=headers,
                                             method="POST")
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", "replace")
                obj = json.loads(raw)
                u = obj.get("usage") or {}
                self.usage.add(u.get("prompt_tokens", 0),
                               u.get("completion_tokens", 0),
                               time.time() - t0)
                return obj
            except urllib.error.HTTPError as e:
                body = ""
                try:
                    body = e.read().decode("utf-8", "replace")
                except Exception:
                    pass
                last_err = "HTTP %s %s" % (e.code, body[:200])
                if e.code not in _RETRY_STATUS:
                    self.usage.failed += 1
                    raise LLMError(last_err)
            except Exception as e:                       # 网络/超时/解析
                last_err = "%s: %s" % (type(e).__name__, str(e)[:200])
        self.usage.failed += 1
        raise LLMError("调用失败（已重试 %d 次）：%s" % (self.max_retries, last_err))

    # ---------------- 高层接口 ----------------
    def chat_ex(self, messages, model: Optional[str] = None,
                temperature: Optional[float] = None,
                max_tokens: Optional[int] = None,
                json_mode: bool = False,
                system: Optional[str] = None) -> Dict[str, Any]:
        """完整响应：{"content", "reasoning", "model", "usage"}。

        reasoning 即模型的「思考过程」，来自推理模型的 reasoning_content 字段。
        实测（2026-09，api.deepseek.com）：
          deepseek-reasoner / deepseek-v4-pro / deepseek-flash  -> 返回 reasoning_content
          deepseek-chat（别名，非推理模式）                      -> 不返回（reasoning 为空）
        """
        if isinstance(messages, str):
            msgs = [{"role": "user", "content": messages}]
        else:
            msgs = list(messages)
        if system:
            msgs = [{"role": "system", "content": system}] + msgs

        payload: Dict[str, Any] = {
            "model": model or self.model,
            "messages": msgs,
            "temperature": self.temperature if temperature is None else temperature,
            "stream": False,
        }
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        obj = self._post("/chat/completions", payload)
        try:
            msg = obj["choices"][0]["message"]
        except Exception as e:
            raise LLMError("响应结构异常：%s" % str(obj)[:300]) from e
        out = {"content": msg.get("content") or "",
               "reasoning": msg.get("reasoning_content") or "",
               "model": obj.get("model") or payload["model"],
               "usage": obj.get("usage") or {}}
        self._trace(msgs, out)
        return out

    def chat(self, messages, model: Optional[str] = None, **kw) -> str:
        return self.chat_ex(messages, model=model, **kw)["content"]

    def chat_stream(self, messages, model: Optional[str] = None,
                    temperature: Optional[float] = None,
                    max_tokens: Optional[int] = None,
                    system: Optional[str] = None,
                    on_reasoning=None, on_content=None,
                    stop_flag=None) -> Dict[str, Any]:
        """流式调用（SSE）：逐块回调 on_reasoning / on_content。

        推理模型的 reasoning_content 会先于正文增量返回，GUI 据此实时滚动显示
        「思考过程」。返回 {"content", "reasoning", "model", "usage", "seconds", "stopped"}。
        中断：stop_flag() 返回 True，或外部调用 self.stop()。
        """
        if isinstance(messages, str):
            msgs = [{"role": "user", "content": messages}]
        else:
            msgs = list(messages)
        if system:
            msgs = [{"role": "system", "content": system}] + msgs

        payload: Dict[str, Any] = {
            "model": model or self.model,
            "messages": msgs,
            "temperature": self.temperature if temperature is None else temperature,
            "stream": True,
        }
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)

        url = "%s/chat/completions" % self.base_url
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json",
                   "Authorization": "Bearer %s" % self.api_key,
                   "Accept": "text/event-stream"}

        content_parts: List[str] = []
        reasoning_parts: List[str] = []
        usage: dict = {}
        stopped = False
        resp_model = payload["model"]
        t0 = time.time()
        last_err = None

        for attempt in range(self.max_retries + 1):
            if attempt:
                self.usage.retries += 1
                time.sleep(self.retry_base_delay * (2 ** (attempt - 1)))
                content_parts, reasoning_parts = [], []
            try:
                req = urllib.request.Request(url, data=data, headers=headers,
                                             method="POST")
                resp = urllib.request.urlopen(req, timeout=self.timeout)
                self._resp = resp
                try:
                    for raw in resp:
                        if stop_flag is not None and stop_flag():
                            stopped = True
                            break
                        line = raw.decode("utf-8", "replace").strip()
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        if chunk == "[DONE]":
                            break
                        try:
                            obj = json.loads(chunk)
                        except Exception:
                            continue
                        if obj.get("model"):
                            resp_model = obj["model"]
                        if obj.get("usage"):
                            usage = obj["usage"]
                        chs = obj.get("choices") or []
                        if not chs:
                            continue
                        delta = chs[0].get("delta") or {}
                        rc = delta.get("reasoning_content")
                        if rc:
                            reasoning_parts.append(rc)
                            if on_reasoning:
                                on_reasoning(rc)
                        cc = delta.get("content")
                        if cc:
                            content_parts.append(cc)
                            if on_content:
                                on_content(cc)
                finally:
                    self._resp = None
                    try:
                        resp.close()
                    except Exception:
                        pass
                last_err = None
                break
            except Exception as e:
                last_err = "%s: %s" % (type(e).__name__, str(e)[:200])
                if stopped:
                    break

        seconds = time.time() - t0
        out = {"content": "".join(content_parts),
               "reasoning": "".join(reasoning_parts),
               "model": resp_model, "usage": usage,
               "seconds": round(seconds, 2), "stopped": stopped}
        if usage:
            self.usage.add(usage.get("prompt_tokens", 0),
                           usage.get("completion_tokens", 0), seconds)
        self._trace(msgs, out)
        if last_err and not content_parts and not reasoning_parts:
            raise LLMError("流式调用失败：%s" % last_err)
        return out

    def stop(self):
        """中止当前流式调用（GUI 的「停止」按钮）。"""
        r = getattr(self, "_resp", None)
        if r is not None:
            try:
                r.close()
            except Exception:
                pass

    def _trace(self, msgs, out: dict):
        """记录一次调用（供教练审计思考过程）；trace_file 非空时追加落盘。"""
        rec = {"ts": round(time.time(), 3), "model": out.get("model"),
               "messages": msgs, "reasoning": out.get("reasoning", ""),
               "content": out.get("content", ""),
               "usage": out.get("usage") or {}}
        self.last_exchange = rec
        self.last_reasoning = out.get("reasoning", "")
        if self.trace_file:
            try:
                with open(self.trace_file, "a", encoding="utf-8") as fp:
                    fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except Exception:
                pass

    def chat_json(self, messages, model: Optional[str] = None,
                  max_tokens: Optional[int] = None,
                  system: Optional[str] = None,
                  retries: int = 1) -> Optional[Any]:
        """要求返回 JSON 并解析；解析失败返回 None（调用方负责回退）。

        容错顺序：直接 json.loads -> 提取 ```json 代码块 -> 截取最外层 {} / []。
        """
        for attempt in range(retries + 1):
            try:
                ex = self.chat_ex(messages, model=model, max_tokens=max_tokens,
                                  json_mode=True, system=system)
                txt = ex["content"]
                self.last_reasoning = ex.get("reasoning", "")
            except LLMError:
                if attempt >= retries:
                    return None
                continue
            parsed = _extract_json(txt)
            if parsed is not None:
                return parsed
            if attempt >= retries:
                return None
        return None

    def map_concurrent(self, items: Sequence[Any], fn: Callable[[Any], Any],
                       workers: int = 8, on_error: Optional[Callable] = None) -> List[Any]:
        """并发映射（线程池）。fn 内通常调用 self.chat/chat_json。

        单个 item 抛异常时：有 on_error 则用其返回值填充，否则填 None。
        """
        results: List[Any] = [None] * len(items)
        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
            futs = {pool.submit(fn, it): i for i, it in enumerate(items)}
            for fut in futs:
                i = futs[fut]
                try:
                    results[i] = fut.result()
                except Exception as e:
                    results[i] = on_error(e, items[i]) if on_error else None
        return results

    # ---------------- 自检 ----------------
    def selftest(self) -> bool:
        print("[llm] key 来源：%s（值不打印）" % key_source())
        print("[llm] base_url=%s model=%s" % (self.base_url, self.model))
        try:
            txt = self.chat("请只回复一个词：pong", max_tokens=8)
            print("[llm] 普通调用 OK -> %r" % txt.strip()[:40])
        except LLMError as e:
            print("[llm] 普通调用失败：%s" % e)
            return False
        obj = self.chat_json('只输出 JSON：{"ok": true, "n": 3}', max_tokens=32)
        print("[llm] JSON 调用 -> %r" % (obj,))
        print("[llm] 用量：%r" % self.usage)
        return isinstance(obj, dict) and obj.get("ok") is True


# ---------------------------------------------------------------- JSON 容错
def _extract_json(text: str) -> Optional[Any]:
    """从模型输出里尽力提取 JSON 对象/数组。"""
    if not text:
        return None
    s = text.strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    m = re.search(r"```(?:json)?\s*(.+?)```", s, re.S)
    if m:
        try:
            return json.loads(m.group(1).strip())
        except Exception:
            pass
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        i, j = s.find(open_ch), s.rfind(close_ch)
        if 0 <= i < j:
            try:
                return json.loads(s[i:j + 1])
            except Exception:
                continue
    return None


# ---------------------------------------------------------------- CLI
def _main(argv: List[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="DeepSeek LLM 客户端（复用 DSH 凭证）")
    ap.add_argument("--selftest", action="store_true", help="连通性自检")
    ap.add_argument("--prompt", default=None, help="直接问一句")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL)
    ap.add_argument("--max-tokens", type=int, default=None)
    ap.add_argument("--json", action="store_true", help="要求 JSON 输出")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)

    try:
        c = LLMClient(model=a.model, base_url=a.base_url, verbose=a.verbose)
    except LLMError as e:
        print("[错误] %s" % e)
        return 2

    if a.selftest or not a.prompt:
        return 0 if c.selftest() else 1

    try:
        if a.json:
            print(json.dumps(c.chat_json(a.prompt, max_tokens=a.max_tokens),
                             ensure_ascii=False, indent=2))
        else:
            print(c.chat(a.prompt, max_tokens=a.max_tokens))
    except LLMError as e:
        print("[错误] %s" % e)
        return 1
    print("[用量] %r" % c.usage, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
