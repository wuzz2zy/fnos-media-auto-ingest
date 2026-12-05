# ============================================================
# 根据 .env 自动生成 CD2 的 webhook.toml
#
# 用法：python3 generate_webhook_toml.py
#   - 读取同目录 .env 里的 WEBHOOK_BASE_URL
#   - 生成 webhook.toml（内容固定，只需 base_url 变化）
#
# 改配置流程：编辑 .env → 运行本脚本 → 把生成的 webhook.toml 放进 CD2 配置目录 → 重启 CD2
# ============================================================

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(HERE, ".env")
TOML_PATH = os.path.join(HERE, "webhook.toml")


def load_env():
    """读取 .env 文件为 dict（简单解析）"""
    env = {}
    if not os.path.exists(ENV_PATH):
        print(f"错误：找不到 {ENV_PATH}")
        sys.exit(1)
    with open(ENV_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            env[key] = val
    return env


# 注意：模板里的 {version}、{device_name} 等是 CD2 的运行时占位符，原样保留；
# 只有 __BASE_URL__ 会被替换。
TOML_TEMPLATE = '''# 本文件由 generate_webhook_toml.py 根据 .env 自动生成，请勿手动编辑
# 如需修改，请编辑 .env 里的 WEBHOOK_BASE_URL，然后重新运行：
#   python3 generate_webhook_toml.py

[global_params]
base_url = "__BASE_URL__"
enabled = true

[global_params.default_headers]
content-type = "application/json"
user-agent = "clouddrive2/{version}"
# authorization = "basic usernamepassword"   # 如需认证可打开

# 文件系统监视器：文件变更时推送到这里
[file_system_watcher]
url = "{base_url}/file_notify"
method = "POST"
enabled = true

# 推送体模板（保持默认即可，接收端会解析 data 数组）
body = \'\'\'
{
  "device_name": "{device_name}",
  "user_name": "{user_name}",
  "version": "{version}",
  "event_category": "{event_category}",
  "event_name": "{event_name}",
  "event_time": "{event_time}",
  "send_time": "{send_time}",
  "data": [
    {
      "action": "{action}",
      "is_dir": "{is_dir}",
      "source_file": "{source_file}",
      "destination_file": "{destination_file}"
    }
  ]
}
\'\'\'

# 如需额外的自定义请求头
[file_system_watcher.headers]
# additional_header = "value"
'''


def main():
    env = load_env()
    base_url = env.get("WEBHOOK_BASE_URL", "")
    if not base_url:
        print("错误：.env 里缺少 WEBHOOK_BASE_URL，请先填写")
        sys.exit(1)

    content = TOML_TEMPLATE.replace("__BASE_URL__", base_url)

    with open(TOML_PATH, "w", encoding="utf-8") as f:
        f.write(content)

    print(f"已生成 {TOML_PATH}")
    print(f"  base_url = {base_url}")
    print()
    print("下一步：把 webhook.toml 放进 CD2 配置目录，然后重启 CD2。")


if __name__ == "__main__":
    main()
