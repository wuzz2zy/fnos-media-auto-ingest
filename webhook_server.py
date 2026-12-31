# ============================================================
# CloudDrive2 Webhook 接收服务 —— 定向刷新飞牛影视媒体库
#
# 原理：
#   CD2 的 webhook（会员功能）会把网盘文件变更（create/delete/rename）
#   以 POST JSON 推送到本服务。本服务收到后：
#     1. 按「监控范围」过滤（只处理影视库目录的事件）
#     2. 把 CD2 云端路径映射到飞牛影视的媒体库
#     3. 调用「定向刷新」接口 mdb/scan/{guid}，只刷对应媒体库/目录，
#        不做全局 scanall（避免整库遍历、触发网盘风控）
#
# 鉴权：自动登录 + 自动续期（token 失效自动重登）
#
# 已破解的签名机制（来自飞牛影视前端 JS，无需再配置）：
#   secret_string = NDzZTVxnRKP8Z0jXg1VAMonaG8akvh
#   api_key       = 16CCEB3D-AB42-077D-36A1-F355324E4237
#   哈希          = MD5
#
# 运行：python3 webhook_server.py
#   （飞牛自带 python3，仅用标准库，无需 pip 装任何东西）
# ============================================================

import hashlib
import json
import random
import re
import ssl
import struct
import threading
import time
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlencode

import os as _os

# ==================== 配置区（按需修改） ====================
# 读取同目录 .env（宿主机直跑时用；Docker 部署时由 compose 注入环境变量，
# 环境变量优先于 .env，所以两种部署方式都能用）。
def _load_dotenv():
    here = _os.path.dirname(_os.path.abspath(__file__))
    p = _os.path.join(here, ".env")
    env = {}
    if _os.path.exists(p):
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

_DOTENV = _load_dotenv()

def cfg(key, default=""):
    """优先环境变量，其次 .env，最后默认值"""
    return _os.environ.get(key) or _DOTENV.get(key) or default

LISTEN_PORT = int(cfg("LISTEN_PORT", "8090"))

# ---- 飞牛影视地址 ----
FNOS_IP = cfg("FNOS_IP", "")          # 飞牛影视域名或 IP（如 192.168.1.100 或 nas.example.com）
FNOS_PORT = cfg("FNOS_PORT", "5667")  # 飞牛影视服务端口
FNOS_SCHEME = cfg("FNOS_SCHEME", "https")  # http 或 https

# ---- 自动登录凭据（必填） ----
FNOS_USERNAME = cfg("FNOS_USERNAME", "")  # 飞牛影视登录账号
FNOS_PASSWORD = cfg("FNOS_PASSWORD", "")  # 飞牛影视登录密码

# ---- 手动 token（可选兜底；留空则自动登录） ----
MANUAL_TOKEN = cfg("MANUAL_TOKEN", "")

# 去抖时间（秒）
DEBOUNCE_SEC = int(cfg("DEBOUNCE_SEC", "30"))

# 日志级别
VERBOSE = cfg("VERBOSE", "true").lower() in ("true", "1", "yes")

# ---- CD2 API（gRPC-Web，用于「临时目录 delete → 刷新整理后的目录」） ----
# 背景：在 115 自己的 App/网页（网盘服务端）做的「整理」操作，CD2 感知不到，
#   不会推 webhook（官方机制：CD2 只感知经过它自己的操作）。
#   解决：临时目录有 delete（说明文件被整理走了）时，主动调 CD2 的
#   GetSubFiles(forceRefresh=True) 刷新「整理后目录」，CD2 就会重新感知变化并推事件。
# 留空 CD2_API_HOST 则关闭该功能。
CD2_API_HOST = cfg("CD2_API_HOST", "")            # CD2 地址（IP/域名，如 192.168.1.100）
CD2_API_PORT = int(cfg("CD2_API_PORT", "19798"))  # CD2 gRPC-Web 端口（默认 19798）
CD2_API_TOKEN = cfg("CD2_API_TOKEN", "")          # CD2 API 令牌（CD2 网页「API 令牌」页创建）
# 触发刷新的 delete 事件路径前缀（临时目录，逗号分隔）。例：/115/media/临时下载
CD2_REFRESH_TRIGGERS = cfg("CD2_REFRESH_TRIGGERS", "")
# 刷新目标（CD2 云端路径，逗号分隔）。留空则自动从媒体库目录推导（推荐）
CD2_REFRESH_TARGETS = cfg("CD2_REFRESH_TARGETS", "")
# CD2 刷新去抖时间（秒）：等整理动作和 CD2 状态稳定
CD2_REFRESH_DEBOUNCE_SEC = int(cfg("CD2_REFRESH_DEBOUNCE_SEC", "15"))


# ---- 媒体库映射（重要！） ----
# 格式：每项包含
#   prefix：（必填）CD2 webhook 推送的「云端路径」前缀（如 /115/电影）
#   dir：   （必填）该媒体库在飞牛上的「本地路径」（飞牛影视媒体库设置里登记的目录）
#   guid：  （可留空！）飞牛影视媒体库 ID。留空时启动会自动按 dir 匹配，
#           无需手动查 guid。也可用 `python3 list_libraries.py` 查看所有库的 guid。
#
# 添加/修改媒体库：直接改下面列表；也可通过 .env 的 MDB_MAP（JSON 数组）配置。
# 说明：prefix 和 dir 层级必须对应（dir 是 prefix 对应的飞牛本地路径），
#       定向刷新时会用 dir 替换 prefix，得到精确到文件夹的本地路径。
DEFAULT_MDB_MAP = [
    # {"prefix": "/你的网盘/电影",   "dir": "/vol1/1000/电影"},     # guid 留空，自动匹配
    # {"prefix": "/你的网盘/电视剧", "dir": "/vol1/1000/电视剧"},
]

def _load_mdb_map():
    raw = cfg("MDB_MAP", "")
    if raw:
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            print("[警告] MDB_MAP 不是合法 JSON，回退到默认值")
    return DEFAULT_MDB_MAP

MDB_MAP = _load_mdb_map()
# ============================================================

# 签名密钥（飞牛影视前端写死的公共常量，所有飞牛用户通用，非个人隐私）
# 用于生成 API 请求的 authx 签名头，无需修改。
SECRET_STRING = "NDzZTVxnRKP8Z0jXg1VAMonaG8akvh"
API_KEY = "16CCEB3D-AB42-077D-36A1-F355324E4237"

BASE_URL = f"{FNOS_SCHEME}://{FNOS_IP}:{FNOS_PORT}"
LOGIN_PATH = "/v/api/v1/login"
MDB_LIST_PATH = "/v/api/v1/mdb/list"
TASK_STOP_PATH = "/v/api/v1/task/stop"

_SSL_CTX = ssl._create_unverified_context()
_log_lock = threading.Lock()


def log(msg):
    if not VERBOSE:
        return
    with _log_lock:
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def normalize_path(p: str) -> str:
    """归一化路径：去首尾空格、去尾斜杠"""
    return p.strip().rstrip("/")


def match_mdb(path: str):
    """把 CD2 云端路径匹配到媒体库映射，返回命中的映射项（最长前缀优先）"""
    p = normalize_path(path)
    best = None
    for item in MDB_MAP:
        prefix = normalize_path(item.get("prefix", ""))
        if not prefix:
            continue
        if p == prefix or p.startswith(prefix + "/"):
            if best is None or len(prefix) > len(normalize_path(best.get("prefix", ""))):
                best = item
    return best


def cloud_to_local(cloud_path: str, item: dict):
    """把 CD2 云端路径精确映射成飞牛本地路径。

    原理：item 里同时有 prefix（云端）和 dir（本地），
    把 cloud_path 中的 prefix 部分替换成 dir，得到精确的本地路径。
    例：云端 /你的网盘/电影/某片
        → 本地 /vol1/1000/电影/某片
    """
    prefix = normalize_path(item.get("prefix", ""))
    local_dir = normalize_path(item.get("dir", ""))
    p = normalize_path(cloud_path)
    if not prefix or not local_dir:
        return local_dir
    if p == prefix:
        return local_dir
    if p.startswith(prefix + "/"):
        suffix = p[len(prefix):]  # 形如 /港台电影/xxx
        return local_dir + suffix
    return local_dir


def local_to_cloud(local_path: str):
    """本地路径 → CD2 云端路径（用 MDB_MAP 的 dir→prefix 反推）。

    例：本地 /vol1/1000/电视剧/国产剧 → 云端 /你的网盘/电视剧/国产剧
    """
    p = normalize_path(local_path)
    best = None
    for item in MDB_MAP:
        d = normalize_path(item.get("dir", ""))
        prefix = normalize_path(item.get("prefix", ""))
        if not d or not prefix:
            continue
        if p == d or p.startswith(d + "/"):
            if best is None or len(d) > len(normalize_path(best.get("dir", ""))):
                best = item
    if best is None:
        return None
    d = normalize_path(best.get("dir", ""))
    prefix = normalize_path(best.get("prefix", ""))
    return prefix + p[len(d):] if p != d else prefix


def path_in_prefixes(path: str, prefixes: str) -> bool:
    """路径是否命中前缀列表（逗号分隔）"""
    if not prefixes:
        return False
    p = normalize_path(path)
    for prefix in prefixes.split(","):
        pref = normalize_path(prefix)
        if pref and (p == pref or p.startswith(pref + "/")):
            return True
    return False


# ---------------- CD2 gRPC-Web 刷新（纯标准库，手写 protobuf） ----------------
# gRPC-Web 帧：1 字节标志 + 4 字节大端长度 + protobuf 消息体
# ListSubFileRequest: field1=path(string) field2=forceRefresh(bool)
def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _enc_string(field: int, s: str) -> bytes:
    b = s.encode("utf-8")
    return _varint((field << 3) | 2) + _varint(len(b)) + b


def _enc_bool(field: int, v: bool) -> bytes:
    return _varint((field << 3) | 0) + (b"\x01" if v else b"\x00")


def _read_varint(buf, i):
    shift = 0
    val = 0
    while True:
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return val, i


def _pb_fields(buf):
    """极简 protobuf 字段遍历（只解析我们需要的 wire type）"""
    i = 0
    n = len(buf)
    while i < n:
        key, i = _read_varint(buf, i)
        field = key >> 3
        wt = key & 7
        if wt == 0:
            val, i = _read_varint(buf, i)
        elif wt == 2:
            ln, i = _read_varint(buf, i)
            val = buf[i:i + ln]
            i += ln
        elif wt == 5:
            val = buf[i:i + 4]
            i += 4
        elif wt == 1:
            val = buf[i:i + 8]
            i += 8
        else:
            break
        yield field, wt, val


def _parse_subfiles_reply(body):
    """解析 GetSubFiles 的 gRPC-Web 响应，返回 [(name, is_dir)]"""
    out = []
    i = 0
    while i + 5 <= len(body):
        flag = body[i]
        ln = struct.unpack(">I", body[i + 1:i + 5])[0]
        payload = body[i + 5:i + 5 + ln]
        i += 5 + ln
        if flag != 0:       # trailer 帧
            continue
        for field, wt, val in _pb_fields(payload):
            if field == 1 and wt == 2:      # SubFilesReply.subFiles = CloudDriveFile
                name = ""
                is_dir = None
                for f2, w2, v2 in _pb_fields(val):
                    if f2 == 2 and w2 == 2:         # name
                        name = v2.decode("utf-8", "ignore")
                    elif f2 == 30 and w2 == 0:      # isDirectory
                        is_dir = bool(v2)
                out.append((name, bool(is_dir)))
    return out


def cd2_subfiles(cloud_path: str, force_refresh: bool = False):
    """调 CD2 GetSubFiles 列目录（force_refresh=True 时强制回源刷新）。

    返回 [(name, is_dir)]；失败返回 None。
    说明：force_refresh=True 时 CD2 会把云端列表和本地缓存比对，
    有差异会触发变更通知（webhook），这正是我们刷新的目的。
    """
    if not CD2_API_HOST or not CD2_API_TOKEN:
        return None
    payload = _enc_string(1, cloud_path) + _enc_bool(2, force_refresh)
    frame = b"\x00" + struct.pack(">I", len(payload)) + payload
    url = f"http://{CD2_API_HOST}:{CD2_API_PORT}/clouddrive.CloudDriveFileSrv/GetSubFiles"
    req = urllib.request.Request(url, data=frame, method="POST")
    req.add_header("Content-Type", "application/grpc-web+proto")
    req.add_header("x-grpc-web", "1")
    req.add_header("authorization", "Bearer " + CD2_API_TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        log(f"CD2 请求失败 HTTP {e.code}：{cloud_path}")
        return None
    except Exception as e:
        log(f"CD2 请求失败：{cloud_path}（{e}）")
        return None
    m = re.search(rb"grpc-status:(\d+)", body[-300:])
    if m and m.group(1) != b"0":
        log(f"CD2 返回 grpc-status={m.group(1).decode()}：{cloud_path}")
        return None
    return _parse_subfiles_reply(body)


def cd2_refresh_dir(cloud_path: str) -> bool:
    """刷新单个目录（GetSubFiles forceRefresh=True），返回是否成功。"""
    return cd2_subfiles(cloud_path, force_refresh=True) is not None


def build_cd2_refresh_targets():
    """构造 CD2 刷新目标（云端路径列表）。

    优先用 CD2_REFRESH_TARGETS 配置；留空则从飞牛媒体库的 dir_list 自动推导
    （用 MDB_MAP 的 dir→prefix 反推）。这样能覆盖所有登记的子目录。
    """
    if CD2_REFRESH_TARGETS:
        return [t.strip() for t in CD2_REFRESH_TARGETS.split(",") if t.strip()]
    targets = set()
    try:
        client = get_client()
        resp = client._request("GET", MDB_LIST_PATH)
        libs = (resp or {}).get("data") or []
        for lib in libs:
            for d in lib.get("dir_list", []):
                cloud = local_to_cloud(d)
                if cloud:
                    targets.add(cloud)
    except Exception as e:
        log(f"推导 CD2 刷新目标失败：{e}")
    return sorted(targets)


_cd2_targets = None
_cd2_targets_lock = threading.Lock()


def _get_cd2_targets():
    global _cd2_targets
    if _cd2_targets is None:
        with _cd2_targets_lock:
            if _cd2_targets is None:
                _cd2_targets = build_cd2_refresh_targets()
    return _cd2_targets or []


def _derive_refresh_hints(paths):
    """从临时目录被删文件的路径，推断它整理后落在哪个剧集/影片文件夹。

    返回 (tokens, names)：
      tokens —— tmdbid 片段（如 tmdbid-226045），最可靠
      names  —— 去掉年份/集数/扩展名后的片名（如 完美世界），子串匹配兜底
    """
    tokens, names = set(), set()
    prefixes = [normalize_path(x) for x in CD2_REFRESH_TRIGGERS.split(",") if x.strip()]
    for raw in paths:
        p = normalize_path(raw)
        for mm in re.finditer(r"tmdbid-\d+", p):
            tokens.add(mm.group(0))
        rel = p
        for pref in prefixes:
            if pref and p.startswith(pref + "/"):
                rel = p[len(pref) + 1:]
                break
        if "/" in rel:
            seg = rel.split("/")[0]
        else:
            seg = rel.split("/")[-1]
            # 文件名：去扩展名后再截断
            if "." in seg:
                seg = seg.rsplit(".", 1)[0]
        s = re.sub(r"\{[^}]*\}", "", seg)              # 去 {tmdbid-xxx}
        s = re.sub(r"\((19|20)\d{2}\)", "", s)         # 去 (2021)
        parts = s.split(".")
        keep = []
        for part in parts:
            if re.fullmatch(r"(19|20)\d{2}", part) or re.match(r"(?i)s\d+(e\d+)?$", part):
                break
            keep.append(part)
        nm = " ".join(keep).strip(" ._-")
        if len(nm) >= 2:
            names.add(nm)
    return tokens, names


def cd2_deep_refresh(paths):
    """按片名/tmdbid 往深层刷新：剧集目录 + 它下面的 Season 子目录。

    背景：只刷新媒体库根目录时，CD2 只能发现一级目录变化（新剧集文件夹）。
    已存在剧集新增单集发生在「剧集/Season N/」这一层，必须逐层 forceRefresh，
    CD2 才能比对出差异并推送 webhook。
    """
    if not CD2_API_HOST or not CD2_API_TOKEN or not paths:
        return
    tokens, names = _derive_refresh_hints(paths)
    if not tokens and not names:
        return
    log(f"CD2 深度刷新：线索 tmdbid={sorted(tokens) or '-'} 片名={sorted(names) or '-'}")
    hit_series = []
    for t in _get_cd2_targets():
        children = cd2_subfiles(t, force_refresh=False)
        if not children:
            continue
        for name, is_dir in children:
            if not is_dir or not name:
                continue
            matched = any(tok in name for tok in tokens) or any(nm in name for nm in names)
            if matched:
                hit_series.append(t.rstrip("/") + "/" + name)
    if not hit_series:
        log("CD2 深度刷新：未找到对应剧集文件夹（新剧由一级刷新处理）")
        return
    for sp in hit_series:
        subs = cd2_subfiles(sp, force_refresh=True) or []
        seasons = [s for s in subs if s[1] and s[0]]
        for sname, _ in seasons:
            cd2_subfiles(sp + "/" + sname, force_refresh=True)
        log(f"  CD2 深度刷新：{sp}（{len(seasons)} 个子目录）")
    log(f"CD2 深度刷新完成：{len(hit_series)} 个剧集")


def trigger_cd2_refresh(paths=None):
    """执行 CD2 刷新（由去抖器调用）

    先刷新媒体库根目录（发现新剧集/新影片），再按临时目录删除的文件名
    做深度刷新（发现已有剧集的新增单集）。
    """
    targets = _get_cd2_targets()
    if not targets:
        log("CD2 刷新：没有可刷新的目标目录（请检查 CD2_API_* 配置或媒体库目录）")
        return
    log(f"CD2 刷新：开始刷新 {len(targets)} 个目录")
    ok = 0
    for t in targets:
        if cd2_refresh_dir(t):
            ok += 1
    log(f"CD2 刷新完成：{ok}/{len(targets)} 成功")
    if paths:
        cd2_deep_refresh(paths)


class Cd2RefreshDebouncer:
    """CD2 刷新去抖器：合并短时间内的多次 delete 事件，只刷新一次"""

    def __init__(self, debounce_sec):
        self.debounce_sec = debounce_sec
        self._timer = None
        self._lock = threading.Lock()
        self._pending_paths = set()   # 待深度刷新用的「被删文件路径」线索

    def bump(self, paths=None):
        with self._lock:
            if paths:
                if isinstance(paths, str):
                    paths = [paths]
                self._pending_paths.update(paths)
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.debounce_sec, self._fire)
            self._timer.daemon = True
            self._timer.start()

    def _fire(self):
        with self._lock:
            paths = sorted(self._pending_paths)
            self._pending_paths.clear()
        trigger_cd2_refresh(paths)


class FnosClient:
    """飞牛影视客户端：登录、cse 签名、token 自动续期、定向刷新"""

    def __init__(self):
        self.token = MANUAL_TOKEN.strip() if MANUAL_TOKEN else None
        self._lock = threading.Lock()

    def _cse_sign(self, method: str, path: str, params=None, data=None) -> str:
        is_get = method.upper() == "GET"
        if is_get and params:
            serialized = urlencode(sorted(params.items())).replace("+", "%20")
            body_hash = md5(serialized)
        else:
            body_hash = md5(json.dumps(data) if data is not None else "")
        nonce = str(random.randint(100000, 999999))
        timestamp = str(int(time.time() * 1000))
        string_to_sign = "_".join([SECRET_STRING, path, nonce, timestamp, body_hash, API_KEY])
        sign = md5(string_to_sign)
        return f"nonce={nonce}&timestamp={timestamp}&sign={sign}"

    def _request(self, method: str, path: str, params=None, data=None):
        url = BASE_URL + path
        if params:
            url += "?" + urlencode(params)
        authx = self._cse_sign(method, path, params, data)
        headers = {"Content-Type": "application/json", "authx": authx}
        if self.token:
            headers["Authorization"] = self.token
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
            log(f"请求 {path} 失败：{e}")
            return None

    def login(self) -> bool:
        with self._lock:
            log(f"正在登录飞牛影视（{FNOS_USERNAME}）...")
            resp = self._request("POST", LOGIN_PATH, data={
                "username": FNOS_USERNAME,
                "password": FNOS_PASSWORD,
                "app_name": "trimemedia-web",
            })
            data = (resp or {}).get("data") or {}
            token = data.get("token") or data.get("access_token") or (resp or {}).get("token")
            if token:
                self.token = token
                log("登录成功 ✅")
                return True
            log(f"登录失败 ❌：{resp}")
            return False

    def _ensure_login(self) -> bool:
        if self.token:
            return True
        return self.login()

    def stop_task(self, guid: str) -> bool:
        """停止指定媒体库正在跑的刮削任务（处理 code=-14 重复任务）"""
        resp = self._request("POST", TASK_STOP_PATH, data={"guid": guid, "type": "TaskItemScrap"})
        return bool(resp and resp.get("code") == 0)

    def scan_mdb(self, guid: str, dir_list=None, retry=True) -> bool:
        """定向刷新指定媒体库（可带 dir_list 只刷指定目录）"""
        path = f"/v/api/v1/mdb/scan/{guid}"
        data = {"dir_list": dir_list} if dir_list else {}
        resp = self._request("POST", path, data=data)
        if resp is None:
            return False
        code = resp.get("code")
        if code == 0:
            return True
        if code == -14:
            # 有重复任务：先停旧任务，再重发一次
            log("检测到重复刮削任务，尝试停止旧任务后重发...")
            if self.stop_task(guid):
                resp = self._request("POST", path, data=data)
                return bool(resp and resp.get("code") == 0)
            return False
        if code == -2:
            # token 失效，重新登录后重试
            log("token 失效，尝试重新登录...")
            if self.login() and retry:
                return self.scan_mdb(guid, dir_list, retry=False)
        log(f"定向刷新返回非成功码：{resp}")
        return False


_client = None
_client_lock = threading.Lock()


def get_client() -> FnosClient:
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = FnosClient()
                if not _client.token and FNOS_USERNAME and FNOS_PASSWORD:
                    _client.login()
    return _client


class ScanDebouncer:
    """去抖器：合并短时间内的多次变更，按媒体库分组触发定向刷新"""

    def __init__(self, debounce_sec):
        self.debounce_sec = debounce_sec
        self._timer = None
        self._lock = threading.Lock()
        self._pending_guids = set()   # 待刷新的媒体库 guid 集合
        self._pending_dirs = {}       # guid -> set(dir)

    def bump(self, guid, dir_path=None):
        if not guid:
            # 没有 guid 的刷新毫无意义，还会让 scan 接口返回 Invalid Params
            return
        with self._lock:
            self._pending_guids.add(guid)
            if dir_path:
                self._pending_dirs.setdefault(guid, set()).add(dir_path)
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.debounce_sec, self._fire)
            self._timer.daemon = True
            self._timer.start()

    def _fire(self):
        with self._lock:
            guids = list(self._pending_guids)
            dirs = {g: list(self._pending_dirs.get(g, [])) for g in guids}
            self._pending_guids.clear()
            self._pending_dirs.clear()
        for guid in guids:
            dir_list = dirs.get(guid)
            trigger_refresh(guid, dir_list if dir_list else None)


def trigger_refresh(guid, dir_list=None):
    if not guid:
        log("⚠️ 刷新被跳过：媒体库 guid 为空")
        return
    if dir_list:
        log(f"定向刷新媒体库 {guid}，目录：{dir_list}")
    else:
        log(f"定向刷新媒体库 {guid}")
    client = get_client()
    ok = client.scan_mdb(guid, dir_list)
    log("刷新成功 ✅" if ok else "刷新失败 ❌")


class WebhookHandler(BaseHTTPRequestHandler):
    debouncer = None
    cd2_debouncer = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""

        # 立刻回 204，避免阻塞 CD2
        self.send_response(204)
        self.end_headers()

        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            log(f"收到无法解析的 JSON：{raw[:200]}")
            return

        # 打印收到的原始推送内容（用于排查 CD2 推送格式）
        log(f"[RAW] 收到推送 body={raw.decode('utf-8', 'ignore')[:2000]}")

        data = payload.get("data", [])
        # 容错：data 可能是数组，也可能被 CD2 渲染成其他结构
        if not isinstance(data, list):
            if isinstance(data, dict):
                data = [data]
            else:
                data = []

        events = []
        delete_hits = 0
        delete_paths = []
        for item in data:
            if not isinstance(item, dict):
                continue
            action = str(item.get("action", "")).strip().lower()
            is_dir = item.get("is_dir", False)
            if isinstance(is_dir, str):
                is_dir = is_dir.strip().lower() in ("true", "1", "yes")
            src = item.get("source_file", "")
            dst = item.get("destination_file", "")

            # delete 事件：若命中「临时目录」前缀，说明文件被整理移走（外部整理 CD2 看不到），
            # 触发 CD2 刷新「整理后目录」，让 CD2 重新感知变化并推送事件。
            if action == "delete":
                if CD2_REFRESH_TRIGGERS and path_in_prefixes(src, CD2_REFRESH_TRIGGERS):
                    delete_hits += 1
                    delete_paths.append(src)
                continue

            if action not in ("create", "rename"):
                continue
            # 说明：create 和 rename 事件（无论文件还是目录）都要处理。
            #   - create 目录 = 复制/移动整个文件夹进库（目录里有完整内容），需要刷新
            #   - rename 目录 = 移动文件夹入库，需要刷新
            #   - create/rename 文件 = 新增/移动单个文件，需要刷新
            # delete 事件已在上面处理（只用于触发 CD2 刷新，不直接入库）。

            target = dst if (action == "rename" and dst) else src
            events.append((action, target, is_dir))

        # delete 命中临时目录 → 触发 CD2 刷新（去抖，等整理动作稳定）
        if delete_hits:
            if CD2_API_HOST and CD2_API_TOKEN:
                log(f"检测到 {delete_hits} 个临时目录删除事件 → {CD2_REFRESH_DEBOUNCE_SEC}s 后刷新 CD2 目录")
                if WebhookHandler.cd2_debouncer is not None:
                    WebhookHandler.cd2_debouncer.bump(delete_paths)
            else:
                log(f"检测到 {delete_hits} 个临时目录删除事件，但未配置 CD2_API_*，跳过 CD2 刷新")

        if not events:
            log(f"无有效文件事件，忽略。原始 data={data}")
            return

        for action, target, is_dir in events:
            # 匹配媒体库
            m = match_mdb(target)
            if m is None:
                log(f"事件 [{action}] {target} 不在监控范围内，忽略")
                continue
            if not m.get("guid") and not ensure_guid(m):
                log(f"⚠️ 映射项 {m.get('prefix')} 没有可用 guid，跳过刷新：{target}")
                continue
            log(f"CD2 文件事件 [{action}] {target} → 媒体库 {m.get('name') or m.get('guid')}")
            # 精确到文件夹：把云端路径映射成飞牛本地路径
            #   - 目录事件：直接用目录本身
            #   - 文件事件：取其父目录（dir_list 需要的是目录）
            local_path = cloud_to_local(target, m)
            if not is_dir:
                local_path = local_path.rsplit("/", 1)[0] or local_path
            log(f"  定向刷新目录：{local_path}")
            WebhookHandler.debouncer.bump(m.get("guid"), local_path)

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def _match_library_for_item(item, libs):
    """在 mdb/list 结果里，为一条映射项找到对应的媒体库。

    先用 dir 按目录匹配（相等/包含关系都算），失败再按 prefix 最后一段
    去匹配媒体库名称（如前缀 .../国漫 → 库名「国漫」）。
    """
    def norm(p):
        return (p or "").strip().rstrip("/")

    target = norm(item.get("dir", ""))
    if target:
        for lib in libs:
            for d in lib.get("dir_list", []):
                dn = norm(d)
                if not dn:
                    continue
                if dn == target or dn.startswith(target + "/") or target.startswith(dn + "/"):
                    return lib
    seg = norm(item.get("prefix", "")).split("/")[-1]
    if seg:
        for lib in libs:
            if norm(lib.get("name", "")) == seg:
                return lib
    return None


def resolve_mdb_guids():
    """自动补全 MDB_MAP 里缺失的 guid。

    原理：用每项的 dir（飞牛本地路径）去匹配飞牛影视 mdb/list 返回的 dir_list，
    命中则自动填入该媒体库的 guid，无需手动查 guid。
    """
    need = [m for m in MDB_MAP if not m.get("guid")]
    if not need:
        return True
    log(f"检测到 {len(need)} 个未填 guid 的媒体库映射，尝试自动匹配...")
    client = get_client()
    if not client.token:
        log("⚠️ 未登录，无法自动匹配 guid，请手动填写（或查看启动时的登录失败原因）")
        return False
    resp = client._request("GET", MDB_LIST_PATH)
    libs = (resp or {}).get("data") or []
    if not libs:
        log(f"⚠️ 获取媒体库列表失败：{resp}，请手动填写 guid")
        return False

    for item in need:
        if not item.get("dir"):
            log(f"⚠️ 映射项缺少 dir，无法自动匹配：{item}")
            continue
        found = _match_library_for_item(item, libs)
        if found:
            item["guid"] = found.get("guid")
            item["name"] = found.get("name")
            log(f"  ✅ {item.get('prefix')} → {found.get('name')} ({found.get('guid')})")
        else:
            log(f"  ⚠️ 无法匹配（dir={item.get('dir')}），请检查 dir 是否与飞牛媒体库目录一致")
    return True


_resolve_lock = threading.Lock()


def ensure_guid(item) -> bool:
    """事件到达时，若映射项还没有 guid，惰性再解析一次。

    应对「启动那一刻飞牛没登录成功/媒体库列表没拉到」导致 guid 永久为空的场景。
    返回 True 表示该项现在有可用的 guid。
    """
    if item.get("guid"):
        return True
    with _resolve_lock:
        if item.get("guid"):
            return True
        client = get_client()
        if not client.token and not client.login():
            log("⚠️ 惰性解析 guid 失败：飞牛影视未登录")
            return False
        resp = client._request("GET", MDB_LIST_PATH)
        libs = (resp or {}).get("data") or []
        if not libs:
            log(f"⚠️ 惰性解析 guid 失败：mdb/list 返回 {resp}")
            return False
        found = _match_library_for_item(item, libs)
        if found and found.get("guid"):
            item["guid"] = found.get("guid")
            item["name"] = found.get("name")
            log(f"  ✅ 惰性匹配媒体库：{item.get('prefix')} → {found.get('name')} ({found.get('guid')})")
            return True
        log(f"  ⚠️ 惰性解析 guid 仍未匹配：{item.get('prefix')} (dir={item.get('dir')})")
        return False


def main():
    WebhookHandler.debouncer = ScanDebouncer(DEBOUNCE_SEC)
    WebhookHandler.cd2_debouncer = Cd2RefreshDebouncer(CD2_REFRESH_DEBOUNCE_SEC)

    if FNOS_USERNAME and FNOS_PASSWORD and not MANUAL_TOKEN:
        get_client()
    elif not MANUAL_TOKEN:
        log("警告：既没填自动登录凭据，也没填 MANUAL_TOKEN")

    # 启动时自动补全 MDB_MAP 里缺失的 guid（只填 prefix + dir 即可）
    resolve_mdb_guids()

    log(f"已加载 {len(MDB_MAP)} 个媒体库映射：")
    for m in MDB_MAP:
        log(f"  {m.get('prefix')} → guid={m.get('guid') or '未填'}")

    # CD2 刷新功能状态
    if CD2_API_HOST and CD2_API_TOKEN and CD2_REFRESH_TRIGGERS:
        global _cd2_targets
        _cd2_targets = build_cd2_refresh_targets()
        log(f"CD2 刷新已启用：{CD2_API_HOST}:{CD2_API_PORT}，触发前缀 {CD2_REFRESH_TRIGGERS}")
        log(f"  CD2 刷新目标 {len(_cd2_targets)} 个：")
        for t in _cd2_targets:
            log(f"    {t}")
    else:
        log("CD2 刷新未启用（需配置 CD2_API_HOST / CD2_API_TOKEN / CD2_REFRESH_TRIGGERS）")

    server = HTTPServer(("0.0.0.0", LISTEN_PORT), WebhookHandler)
    log(f"CD2 webhook 接收服务已启动，监听 0.0.0.0:{LISTEN_PORT}")
    log(f"请把 CD2 的 base_url 配成 http://<本机IP>:{LISTEN_PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("服务已停止")
        server.shutdown()


if __name__ == "__main__":
    main()
