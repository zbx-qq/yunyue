"""读取外部配置的待审批接口示例。"""

import os
import requests


def main():
    url = os.environ["PENDING_APPROVAL_URL"]
    headers = {
        "X-Access-Key": os.environ["X_ACCESS_KEY"],
        "Content-Type": "application/json",
        "Accept-Language": "zh_CN",
    }
    if os.getenv("ACCESS_TOKEN"):
        headers["Authorization"] = os.environ["ACCESS_TOKEN"]
    response = requests.get(url, headers=headers, timeout=(10, 30))
    print("状态码:", response.status_code)
    response.raise_for_status()
    print("返回JSON:", response.json())


if __name__ == "__main__":
    main()
