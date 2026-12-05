# ============================================================
# 飞牛影视 token 自动获取 & 验证工具
#
# 功能：
#   1. 用 username/password + 破解出的签名密钥，自动登录换取 token
#   2. 验证 token 是否有效（调一次 scanall 看返回码）
#   3. 把 token 打印出来，方便确认或复制
#
# 用法：
#   python3 get_token.py
#
# 纯标准库，飞牛自带 python3，无需 pip 安装。
#
# 已破解的签名机制（来自飞牛影视前端 JS）：
#   secret_string = NDzZTVxnRKP8Z0jXg1VAMonaG8akvh
#   api_key       = 16CCEB3D-AB42-077D-36A1-F355324E4237
#   哈希          = MD5
#   authx         = nonce=<6位>&timestamp=<毫秒>&sign=<md5(secret_path_nonce_ts_bodyHash_apiKey)>
#   POST 的 bodyHash = md5(JSON.stringify(data))，不排序
# ============================================================

import hashlib
import json
import random
import ssl
import time
import urllib.request
import urllib.error
from urllib.parse import urlencode

# ==================== 配置区（按需修改） ====================
# 优先从环境变量读取，读不到则用默认值
import os as _os
FNOS_IP = _os.environ.get("FNOS_IP", "")
FNOS_PORT = _os.environ.get("FNOS_PORT", "5667")
FNOS_SCHEME = _os.environ.get("FNOS_SCHEME", "https")
FNOS_USERNAME = _os.environ.get("FNOS_USERNAME", "")
FNOS_PASSWORD = _os.environ.get("FNOS_PASSWORD", "")

# 下面两个是飞牛影视前端的公共签名密钥，已填好，无需修改
SECRET_STRING = "NDzZTVxnRKP8Z0jXg1VAMonaG8akvh"
API_KEY = "16CCEB3D-AB42-077D-36A1-F355324E4237"
# ============================================================

BASE_URL = f"{FNOS_SCHEME}://{FNOS_IP}:{FNOS_PORT}"
LOGIN_PATH = "/v/api/v1/login"
SCAN_PATH = "/v/api/v1/mdb/scanall"

# 忽略自签名证书（飞牛影视通常使用自签证书）
_SSL_CTX = ssl._create_unverified_context()


def md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def cse_sign(method: str, path: str, params=None, data=None) -> str:
    """复刻前端 _u 函数生成 authx"""
    is_get = method.upper() == "GET"
    if is_get and params:
        # GET: pu(params) 排序序列化，+ -> %20，然后 hu() = md5(decodeURIComponent)
        serialized = urlencode(sorted(params.items())).replace("+", "%20")
        body_hash = md5(serialized)
    else:
        # POST: JSON.stringify(data)，不排序，然后 gu() = md5(原样)
        body_hash = md5(json.dumps(data) if data is not None else "")

    nonce = str(random.randint(100000, 999999))
    timestamp = str(int(time.time() * 1000))
    string_to_sign = "_".join([SECRET_STRING, path, nonce, timestamp, body_hash, API_KEY])
    sign = md5(string_to_sign)
    return f"nonce={nonce}&timestamp={timestamp}&sign={sign}"


def request(method: str, path: str, params=None, data=None, token=None):
    url = BASE_URL + path
    authx = cse_sign(method, path, params, data)
    headers = {"Content-Type": "application/json", "authx": authx}
    if token:
        headers["Authorization"] = token
    body = json.dumps(data).encode("utf-8") if data is not None else b""
    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=30, context=_SSL_CTX) as resp:
            raw = resp.read().decode("utf-8", "ignore")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        body_text = e.read().decode("utf-8", "ignore")[:300]
        print(f"HTTP 错误 {e.code}：{body_text}")
        # 尝试解析出 code/msg 返回
        try:
            return json.loads(body_text)
        except Exception:
            return {"http_error": e.code}
    except Exception as e:
        print(f"请求失败：{e}")
        return None


def main():
    if not FNOS_USERNAME or not FNOS_PASSWORD:
        print("=" * 50)
        print("请先编辑本文件顶部的配置区，填入：")
        print("  FNOS_USERNAME / FNOS_PASSWORD")
        print("（secret_string / api_key 已自动填好，无需改）")
        print("=" * 50)
        return

    print("=" * 50)
    print("第一步：登录获取 token")
    # 登录请求体（与前端一致：username/password/app_name，密码明文）
    resp = request("POST", LOGIN_PATH, data={
        "username": FNOS_USERNAME,
        "password": FNOS_PASSWORD,
        "app_name": "trimemedia-web",
    })
    if resp is None:
        print("登录请求失败，无法连接飞牛影视，请检查地址/端口/网络")
        return

    # token 可能在不同字段，做兼容
    token = None
    if isinstance(resp, dict):
        data = resp.get("data") or {}
        token = data.get("token") or data.get("access_token") or resp.get("token")

    if not token:
        print(f"登录失败 ❌ 响应：{resp}")
        print("请检查：账号密码是否正确（注意：影视账号可能不同于 NAS 管理账号）")
        return

    print(f"登录成功 ✅")
    print(f"Token: {token}")

    print()
    print("第二步：用 token 调 scanall 验证有效性")
    scan = request("POST", SCAN_PATH, data={}, token=token)
    code = (scan or {}).get("code")
    if code == 0:
        print(f"验证通过 ✅ scanall 返回 code=0，token 有效，扫描已触发")
    elif code == -2:
        print(f"验证失败 ❌ scanall 返回 code=-2（认证失败），token 无效或格式不对")
    else:
        print(f"scanall 返回 code={code}，完整响应：{scan}")

    print()
    print("=" * 50)
    print("验证通过后，把 FNOS_USERNAME / FNOS_PASSWORD 填进 webhook_server.py，")
    print("即可自动登录 + 自动续期，无需再手动抓 token。")
    print("=" * 50)


if __name__ == "__main__":
    main()
