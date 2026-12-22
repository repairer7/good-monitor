import os
import json
import traceback
from collections import Counter
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import Mammut
import arcteryx_offical
import arcteryx_sportinglife

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "good-monitor")
STATE_FILE_NAME = "monitor_state.json"

# 防抖与熔断配置
# 连续 N 次抓取不到才正式确认下架（避免偶发漏抓导致“假下架 -> 假上架”循环推送）
MISSING_CONFIRM_THRESHOLD = 3
# 历史基线 >= DROP_MIN_BASELINE 且单次抓取数量跌落超过 DROP_RATIO_THRESHOLD 时，判定为疑似异常骤降
DROP_RATIO_THRESHOLD = 0.5
DROP_MIN_BASELINE = 5


def setup_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


def save_titles_to_file(filename, titles):
    path = os.path.join(DATA_DIR, filename)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(titles, f, ensure_ascii=False, indent=2)
    print(f"商品标题已保存到文件: {path}")


def load_titles_from_file(filename):
    path = os.path.join(DATA_DIR, filename)
    if not os.path.exists(path):
        print(f"商品标题文件不存在，视为首次初始化: {path}")
        return [], False
    with open(path, "r", encoding="utf-8") as f:
        titles = json.load(f)
    print(f"从文件加载商品标题，共 {len(titles)} 项")
    return titles, True


def load_monitor_state():
    path = os.path.join(DATA_DIR, STATE_FILE_NAME)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        print(f"读取状态文件失败，将重置状态: {e}")
        return {}


def save_monitor_state(state):
    path = os.path.join(DATA_DIR, STATE_FILE_NAME)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def send_notice(content, title):
    if not content:
        return

    bark_host = (os.getenv("BARK_HOST") or "").strip().rstrip("/")
    bark_key = (os.getenv("BARK_KEY") or "").strip().strip("/")

    if not bark_host or not bark_key:
        print("未配置 BARK_HOST 或 BARK_KEY，跳过 Bark 推送。")
        print(f"【模拟推送】标题: {title}")
        print(f"【模拟推送】正文:\n{content}")
        return

    if bark_host.startswith(("http://", "https://")):
        base_url = bark_host
    else:
        base_url = f"https://{bark_host}"

    url = f"{base_url}/{bark_key}"
    payload = {
        "title": title,
        "body": content,
        "group": "Product monitor",
    }

    session = requests.Session()
    retries = Retry(total=3, backoff_factor=1, status_forcelist=[500, 502, 503, 504])
    session.mount("https://", HTTPAdapter(max_retries=retries))
    session.mount("http://", HTTPAdapter(max_retries=retries))

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Content-Type": "application/json; charset=utf-8",
    }

    try:
        response = session.post(url, json=payload, headers=headers, timeout=10)
        response.raise_for_status()
        print(f"推送结果: {response.text}")
    except Exception as e:
        print(f"推送失败: {e}")


def reconcile_titles(
    previous_titles,
    current_titles,
    task_state,
    threshold=MISSING_CONFIRM_THRESHOLD,
    drop_ratio=DROP_RATIO_THRESHOLD,
    drop_min_baseline=DROP_MIN_BASELINE,
):
    """结合异常骤降熔断与连续 N 次缺失防抖，计算确认后的商品列表与通知差异。

    返回:
        (confirmed_titles, new_items, old_items, next_task_state, anomaly_skipped)
    """
    prev = Counter(previous_titles)
    curr = Counter(current_titles)

    prev_total = sum(prev.values())
    curr_total = sum(curr.values())

    missing_streaks = {
        k: list(v)
        for k, v in (task_state.get("missing_streaks") or {}).items()
        if isinstance(v, list)
    }
    anomaly_streak = int(task_state.get("anomaly_streak", 0))

    # 1. 空结果 / 数量骤降熔断检查
    is_empty_drop = prev_total > 0 and curr_total == 0
    is_steep_drop = (
        prev_total >= drop_min_baseline
        and curr_total < prev_total
        and ((prev_total - curr_total) / prev_total) > drop_ratio
    )

    if is_empty_drop or is_steep_drop:
        anomaly_streak += 1
        if anomaly_streak < threshold:
            next_state = {
                "missing_streaks": missing_streaks,
                "anomaly_streak": anomaly_streak,
            }
            return list(previous_titles), [], [], next_state, True

        # 连续达到阈值，确认并非偶发抓取异常，接受当前全量变化
        new_items = []
        for item in curr:
            if curr[item] > prev[item]:
                new_items.extend([item] * (curr[item] - prev[item]))

        old_items = []
        for item in prev:
            if prev[item] > curr[item]:
                old_items.extend([item] * (prev[item] - curr[item]))

        return list(current_titles), new_items, old_items, {"missing_streaks": {}, "anomaly_streak": 0}, False

    # 2. 正常抓取：商品级下架防抖（连续 threshold 次消失才确认下架，上架立即通知）
    new_items = []
    old_items = []
    next_confirmed = Counter()
    next_missing_streaks = {}

    seen_keys = []
    seen_set = set()
    for title in list(current_titles) + list(previous_titles):
        if title not in seen_set:
            seen_set.add(title)
            seen_keys.append(title)

    for title in seen_keys:
        prev_cnt = prev[title]
        curr_cnt = curr[title]

        if curr_cnt >= prev_cnt:
            if curr_cnt > prev_cnt:
                new_items.extend([title] * (curr_cnt - prev_cnt))
            next_confirmed[title] = curr_cnt
        else:
            missing_units = prev_cnt - curr_cnt
            old_streaks = sorted(missing_streaks.get(title, []), reverse=True)
            padded = old_streaks[:missing_units] + [0] * max(0, missing_units - len(old_streaks))
            updated = [s + 1 for s in padded]

            confirmed_removed = sum(1 for s in updated if s >= threshold)
            pending = [s for s in updated if s < threshold]

            if confirmed_removed > 0:
                old_items.extend([title] * confirmed_removed)

            kept_cnt = prev_cnt - confirmed_removed
            if kept_cnt > 0:
                next_confirmed[title] = kept_cnt
            if pending:
                next_missing_streaks[title] = pending

    if next_confirmed == prev:
        # 集合完全未变化时保留原顺序，避免仅因网页排序微调产生无意义的 git diff
        new_confirmed_titles = list(previous_titles)
    else:
        remaining = Counter(next_confirmed)
        new_confirmed_titles = []
        for title in current_titles:
            if remaining[title] > 0:
                new_confirmed_titles.append(title)
                remaining[title] -= 1
        for title in previous_titles:
            if remaining[title] > 0:
                new_confirmed_titles.append(title)
                remaining[title] -= 1

    next_state = {
        "missing_streaks": next_missing_streaks,
        "anomaly_streak": 0,
    }
    return new_confirmed_titles, new_items, old_items, next_state, False


def _set_task_state(all_state, key, task_state):
    has_missing = bool(task_state.get("missing_streaks"))
    has_anomaly = int(task_state.get("anomaly_streak", 0)) > 0
    if has_missing or has_anomaly:
        all_state[key] = task_state
    else:
        all_state.pop(key, None)


def run_monitor_task(module, all_state):
    name = getattr(module, "NAME", module.__name__)
    if not getattr(module, "ENABLED", True):
        print(f"\n=== 跳过已禁用的监控: {name} ===")
        return None

    print(f"\n=== 开始监控: {name} ===")

    try:
        current_titles = module.fetch_titles()
    except Exception as e:
        print(f"[{name}] 抓取失败: {e}")
        traceback.print_exc()
        # 发生异常时直接跳过，不覆盖历史数据、不推进防抖计数、不发送通知
        return None

    data_file_name = module.DATA_FILE_NAME
    merchant_prefix = f"{module.NOTICE_PREFIX} {module.BRAND}"

    previous_titles, file_existed = load_titles_from_file(data_file_name)

    if not file_existed:
        save_titles_to_file(data_file_name, current_titles)
        _set_task_state(all_state, data_file_name, {"missing_streaks": {}, "anomaly_streak": 0})
        print(f"[{name}] 首次运行已保存初始基准，共 {len(current_titles)} 项（不发送通知）")
        print(f"=== 完成监控: {name} ===")
        return None

    task_state = all_state.get(data_file_name, {})
    (
        confirmed_titles,
        new_items,
        old_items,
        next_task_state,
        anomaly_skipped,
    ) = reconcile_titles(previous_titles, current_titles, task_state)

    _set_task_state(all_state, data_file_name, next_task_state)

    if anomaly_skipped:
        print(
            f"[{name}] 疑似抓取异常或数量骤降 "
            f"(基线 {len(previous_titles)} -> 本次 {len(current_titles)})，"
            f"连续第 {next_task_state['anomaly_streak']}/{MISSING_CONFIRM_THRESHOLD} 次，"
            f"已保留原基线并跳过推送。"
        )
        print(f"=== 完成监控: {name} ===")
        return None

    if next_task_state.get("missing_streaks"):
        pending_summary = {
            k: f"{max(v)}/{MISSING_CONFIRM_THRESHOLD}"
            for k, v in next_task_state["missing_streaks"].items()
        }
        print(f"[{name}] 待确认下架商品（暂未通知）: {pending_summary}")

    updates = []
    if new_items:
        print(f"发现新品: {new_items}")
        updates.append(f"{merchant_prefix} 上架了\n" + "\n".join(new_items))
    if old_items:
        print(f"确认下架商品: {old_items}")
        updates.append(f"{merchant_prefix} 下架了\n" + "\n".join(old_items))

    if confirmed_titles != previous_titles:
        save_titles_to_file(data_file_name, confirmed_titles)
    else:
        print(f"[{name}] 确认基线无变化，无需重写数据文件")

    print(f"=== 完成监控: {name} ===")

    if updates:
        return "\n\n".join(updates)
    return None


def main():
    setup_data_dir()

    tasks = [
        Mammut,
        arcteryx_offical,
        arcteryx_sportinglife,
    ]

    all_state = load_monitor_state()
    original_state_snapshot = json.dumps(all_state, ensure_ascii=False, sort_keys=True)

    all_updates = []
    for task in tasks:
        result = run_monitor_task(task, all_state)
        if result:
            all_updates.append(result)

    updated_state_snapshot = json.dumps(all_state, ensure_ascii=False, sort_keys=True)
    if updated_state_snapshot != original_state_snapshot:
        save_monitor_state(all_state)
        print(f"防抖状态已更新: {os.path.join(DATA_DIR, STATE_FILE_NAME)}")

    if all_updates:
        final_content = "\n\n".join(all_updates)
        send_notice(final_content, "商品有更新")


if __name__ == "__main__":
    main()
