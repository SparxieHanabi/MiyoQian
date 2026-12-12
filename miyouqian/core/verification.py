# -*- coding: utf-8 -*-
"""米游社 1034 人机验证：createVerification → 打码 → verifyVerification → 带 x-rpc-challenge 重发。"""

from __future__ import annotations

from typing import Any, Callable

from .. import constants as c
from . import captcha, cookies, crypto
from . import device as devicelib
from .http import ApiClient

CAPTCHA_RETCODE = 1034

Log = Callable[[str], None]
Send = Callable[[dict[str, str]], dict[str, Any]]


def app_headers(account: dict[str, Any], device: dict[str, Any]) -> dict[str, str]:
    """米游社 App 请求头（stoken 鉴权），社区接口和验证码接口共用。"""
    headers = {
        "DS": crypto.ds(web=False),
        "cookie": cookies.stoken_cookie(account),
        "x-rpc-client_type": "2",
        "x-rpc-app_version": c.BBS_VERSION,
        "x-rpc-sys_version": devicelib.sys_version(device),
        "x-rpc-channel": "miyousheluodi",
        "x-rpc-device_id": str(device["id"]),
        "x-rpc-device_name": devicelib.device_name(device),
        "x-rpc-device_model": devicelib.device_model(device),
        "x-rpc-h265_supported": "1",
        "Referer": "https://app.mihoyo.com",
        "Content-Type": "application/json; charset=UTF-8",
        "Host": "bbs-api.miyoushe.com",
        "x-rpc-verify_key": c.PASSPORT_APP_ID,
        "x-rpc-csm_source": "home",
        "User-Agent": "okhttp/4.9.3",
    }
    # 没有可用的 fp 就不带这个头，不拿随机串顶替
    device_fp = devicelib.effective_fp(device)
    if device_fp:
        headers["x-rpc-device_fp"] = device_fp
    return headers


def captcha_max_retries(config: dict[str, Any]) -> int:
    try:
        return max(int(config.get("captcha", {}).get("max_retries") or 3), 1)
    except (TypeError, ValueError):
        return 3


class Verifier:
    def __init__(
        self,
        client: ApiClient,
        config: dict[str, Any],
        account: dict[str, Any],
        device: dict[str, Any],
        emit: Log | None = None,
    ) -> None:
        self.client = client
        self.config = config
        self.account = account
        self.device = device
        self.emit = emit

    def send(self, request: Send, scene: str, log: Log | None = None) -> dict[str, Any]:
        """request(extra_headers) 发出一次请求；返回 1034 时过验证码后带 x-rpc-challenge 重发。

        每次重发都会重新调用 request，DS 等带时间戳的头应在 request 里现算。
        验证码未开启或始终没过时，返回最后一次的接口响应（retcode 仍是 1034）。
        """
        log = log or self.emit
        data = request({})
        if data.get("retcode") != CAPTCHA_RETCODE or not captcha.is_enabled(self.config):
            return data
        max_retries = captcha_max_retries(self.config)
        for attempt in range(1, max_retries + 1):
            challenge = self._pass(scene, attempt, max_retries, log)
            if not challenge:
                continue
            data = request({"x-rpc-challenge": challenge})
            if data.get("retcode") != CAPTCHA_RETCODE:
                return data
            if attempt < max_retries and log:
                log(f"{scene}验证码提交后仍需验证，准备重新获取验证码")
        return data

    def get(self, url: str, headers: Callable[[], dict[str, str]], scene: str, log: Log | None = None, **kwargs: Any) -> dict[str, Any]:
        return self.send(lambda extra: self.client.get_json(url, headers={**headers(), **extra}, **kwargs), scene, log)

    def post(self, url: str, headers: Callable[[], dict[str, str]], scene: str, log: Log | None = None, **kwargs: Any) -> dict[str, Any]:
        return self.send(lambda extra: self.client.post_json(url, headers={**headers(), **extra}, **kwargs), scene, log)

    def _pass(self, scene: str, attempt: int, max_retries: int, log: Log | None) -> str:
        def note(message: str) -> None:
            if log:
                log(message)

        provider = captcha.active_provider_label(self.config)
        note(f"{scene}触发验证码，正在调用{provider}识别({attempt}/{max_retries})")
        try:
            headers = app_headers(self.account, self.device)
            create_data = self.client.get_json(c.BBS_CREATE_VERIFICATION_URL, headers=headers)
            if create_data.get("retcode") != 0:
                note(f"{scene}验证码初始化失败: {create_data.get('message')}")
                return ""
            task = captcha.parse_task(create_data.get("data") or {})
            if not task:
                note(f"{scene}验证码初始化结果缺少 gt/challenge")
                return ""
            solution = captcha.solve(self.client, self.config, task, emit=self.emit)
            if not solution:
                note(f"{scene}验证码识别失败，准备重新获取验证码")
                return ""
            verify_data = self.client.post_json(
                c.BBS_VERIFY_VERIFICATION_URL,
                json=solution.verification_body(),
                headers=app_headers(self.account, self.device),
            )
        except Exception as exc:
            # 缺 stoken、网络异常等都只算这一轮没过，不能把调用方的任务整个打断
            note(f"{scene}验证码处理异常: {exc}")
            return ""
        if verify_data.get("retcode") != 0:
            note(f"{scene}验证码校验失败，准备重新获取验证码: {verify_data.get('message')}")
            return ""
        challenge = str((verify_data.get("data") or {}).get("challenge") or "")
        if not challenge:
            note(f"{scene}验证码校验结果缺少 challenge，准备重新获取验证码")
        return challenge
