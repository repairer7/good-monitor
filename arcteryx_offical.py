import json
import re
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

PAGE_URL = "https://outlet.arcteryx.com/ca/zh/c/mens/shell-jackets"

# Config for main.py
NAME = "Arc'teryx Official"
DATA_FILE_NAME = "arcteryx_official_titles.json"
NOTICE_PREFIX = "官网"
BRAND = "Arc'teryx"
ENABLED = True

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en-CA;q=0.8,en;q=0.7",
}


def _create_session():
    session = requests.Session()
    retries = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
    )
    adapter = HTTPAdapter(max_retries=retries)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def fetch_titles():
    session = _create_session()
    print(f"[{NAME}] 正在请求页面: {PAGE_URL}")
    resp = session.get(PAGE_URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()

    match = re.search(
        r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        resp.text,
        re.S,
    )
    if not match:
        raise ValueError(f"[{NAME}] 页面中未找到 __NEXT_DATA__ 数据块")

    data = json.loads(match.group(1))
    page_props = data.get("props", {}).get("pageProps")
    if not isinstance(page_props, dict) or "initialProductList" not in page_props:
        raise ValueError(f"[{NAME}] __NEXT_DATA__ 中未找到 initialProductList")

    product_list = page_props.get("initialProductList")
    if not isinstance(product_list, list):
        raise ValueError(f"[{NAME}] initialProductList 格式异常")

    titles = [
        item["name"].strip()
        for item in product_list
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip()
    ]

    print(f"[{NAME}] 抓取到 {len(titles)} 个商品名称")
    return titles
