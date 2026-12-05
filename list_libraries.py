# ============================================================
# 飞牛影视媒体库查询工具
#
# 功能：自动登录飞牛影视，列出所有媒体库（名称 / guid / 目录），
#       方便你填写 webhook_server.py 里的 MDB_MAP。
#
# 用法：python3 list_libraries.py
#   （账号密码从 .env 或环境变量读取，与 webhook_server.py 共用）
#
# 说明：webhook_server.py 其实支持「自动补全 guid」，你只填 prefix + dir 即可。
#       本工具用于查看有哪些媒体库、确认目录路径对不对。
# ============================================================

import hashlib
import json
import os
import random
import ssl
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode

# ---- 读取配置（优先环境变量，其次 .env）----
def load_env_file():
    env = {}
    here = os.path.dirname(os.path.abspath(__file__))
    p = os.path.join(here, ".env")
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                env[k.strip()] = v
    return env

_env = load_env_file()
def cfg(key, default=""):
    return os.environ.get(key) or _env.get(key) or default

FNOS_IP = cfg("FNOS_IP")
FNOS_PORT = cfg("FNOS_PORT", "5667")
FNOS_SCHEME = cfg("FNOS_SCHEME", "https")
FNOS_USERNAME = cfg("FNOS_USERNAME")
FNOS_PASSWORD = cfg("FNOS_PASSWORD")

SECRET_STRING = "NDzZTVxnRKP8Z0jXg1VAMonaG8akvh"
API_KEY = "16CCEB3D-AB42-077D-36A1-F355324E4237"

BASE_URL = f"{FNOS_SCHEME}://{FNOS_IP}:{FNOS_PORT}"
LOGIN_PATH = "/v/api/v1/login"
MDB_LIST_PATH = "/v/api/v1/mdb/list"

_SSL_CTX = ssl._create_unverified_context()


def md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def cse_sign(method: str, path: str) -> str:
    is_get = method.upper() == "GET"
    # GET 无参数时 body_hash = md5("")
    body_hash = md5("")
    nonce = str(random.randint(100000, 999999))
    timestamp = str(int(time.time() * 1000))
    string_to_sign = "_".join([SECRET_STRING, path, nonce, timestamp, body_hash, API_KEY])
    return f"nonce={nonce}&timestamp={timestamp}&sign={md5(string_to_sign)}"


def request(method: str, path: str, data=None, token=None):
    url = BASE_URL + path
    authx = cse_sign(method, path)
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
        try:
            return json.loads(e.read().decode("utf-8", "ignore"))
        except Exception:
            return {"http_error": e.code}
    except Exception as e:
        return {"error": str(e)}


def main():
    if not FNOS_IP or not FNOS_USERNAME or not FNOS_PASSWORD:
        print("错误：请在 .env 或环境变量里配置 FNOS_IP / FNOS_USERNAME / FNOS_PASSWORD")
        sys.exit(1)

    print(f"连接 {BASE_URL} ...")
    login = request("POST", LOGIN_PATH, data={
        "username": FNOS_USERNAME,
        "password": FNOS_PASSWORD,
        "app_name": "trimemedia-web",
    })
    token = (login.get("data") or {}).get("token") if isinstance(login, dict) else None
    if not token:
        print(f"登录失败：{login}")
        sys.exit(1)
    print("登录成功 ✅\n")

    resp = request("GET", MDB_LIST_PATH, token=token)
    libs = (resp or {}).get("data") or []
    if not libs:
        print(f"未获取到媒体库：{resp}")
        sys.exit(1)

    print("=" * 70)
    print(f"共 {len(libs)} 个媒体库：\n")
    for lib in libs:
        print(f"【{lib.get('name')}】 类型={lib.get('category')}")
        print(f"  guid = {lib.get('guid')}")
        for d in lib.get("dir_list", []):
            print(f"  目录: {d}")
        print()

    print("=" * 70)
    print("配置 MDB_MAP 说明：")
    print("  - prefix : CD2 网页里看到的网盘路径（如 /115/电影）")
    print("  - dir    : 上面某个「目录」（飞牛本地路径）")
    print("  - guid   : 可留空！webhook_server.py 启动时会自动按 dir 匹配")
    print()
    print("示例（填进 webhook_server.py 的 DEFAULT_MDB_MAP 或 .env 的 MDB_MAP）：")
    for lib in libs:
        dirs = [d for d in lib.get("dir_list", []) if "/CD2/" in d or "CloudDrive" in d]
        if dirs:
            print(f'  {{"prefix": "<你的云端路径>", "dir": "{dirs[0].rstrip("/")}"}}   # {lib.get("name")}')
    print()
    print("提示：dir 只填 CD2 挂载的那条目录（通常是含 CD2/CloudDrive 的路径）。")


if __name__ == "__main__":
    main()
