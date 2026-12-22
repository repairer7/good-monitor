import json
import re
from urllib.parse import urlencode, urlsplit, urlunsplit, parse_qsl
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

URL = "https://www.thelasthunt.com/c/mammut?target_audience=Men"
MAX_PAGES = 20

# Config for main.py
NAME = "TheLastHunt Mammut"
DATA_FILE_NAME = "mammut_titles.json"
NOTICE_PREFIX = "TheLastHunt"
BRAND = "Mammut"
ENABLED = True

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-CA,en;q=0.9",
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


def _build_page_url(base_url, page):
    if page <= 1:
        return base_url
    parts = urlsplit(base_url)
    query = dict(parse_qsl(parts.query))
    query["page"] = str(page)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _extract_page_response(html):
    match = re.search(
        r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        html,
        re.S,
    )
    if not match:
        raise ValueError(f"[{NAME}] 页面中未找到 __NEXT_DATA__ 数据块")

    data = json.loads(match.group(1))
    queries = (
        data.get("props", {})
        .get("pageProps", {})
        .get("dehydratedState", {})
        .get("queries", [])
    )
    for query in queries:
        query_key = query.get("queryKey")
        if (
            isinstance(query_key, list)
            and len(query_key) >= 2
            and query_key[1] == "product-and-category-infinite"
        ):
            pages = query.get("state", {}).get("data", {}).get("pages")
            if isinstance(pages, list) and pages:
                resp = pages[0].get("response")
                if isinstance(resp, dict) and isinstance(resp.get("docs"), list):
                    return resp

    raise ValueError(f"[{NAME}] __NEXT_DATA__ 中未找到商品列表查询结果")


def fetch_titles():
    session = _create_session()
    titles = []
    expected_total = None

    for page in range(1, MAX_PAGES + 1):
        page_url = _build_page_url(URL, page)
        print(f"[{NAME}] 正在请求第 {page} 页: {page_url}")
        resp = session.get(page_url, headers=HEADERS, timeout=20)
        resp.raise_for_status()

        page_data = _extract_page_response(resp.text)
        num_found = int(page_data.get("numFound", 0))
        docs = page_data.get("docs", [])

        if expected_total is None:
            expected_total = num_found

        if not docs:
            break

        for doc in docs:
            title = (doc.get("title") or "").strip()
            if title:
                titles.append(title)

        if len(titles) >= expected_total:
            break

    if expected_total is not None and expected_total > 0 and len(titles) < expected_total:
        raise RuntimeError(
            f"[{NAME}] 抓取不完整: 预期 {expected_total} 条，实际仅获取 {len(titles)} 条"
        )

    print(f"[{NAME}] 获取到 {len(titles)} 个商品标题 (预期总数: {expected_total})")
    return titles
