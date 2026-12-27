import json
import queue
import re
from datetime import datetime

import requests

BASE_URL = "https://www.iqihang.com"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
TIMEOUT = 15
session = requests.Session()
session.headers.update({"User-Agent": USER_AGENT})


def make_session(cookie=None):
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    if cookie:
        s.headers.update({"Authorization": f"Bearer {cookie}"})
    return s


def request_json(method, url, **kwargs):
    try:
        resp = session.request(method, url, timeout=TIMEOUT, **kwargs)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as exc:
        raise RuntimeError(f"网络请求失败：{exc}") from exc


def get_cookie(phone, password):
    url = f"{BASE_URL}/api/ark/sso/login"
    data = {
        "loginType": 2,
        "clientType": 2,
        "registerPlatform": 2,
        "account": phone,
        "password": password,
    }
    result = request_json("POST", url, json=data)
    try:
        return result["data"]["token"]
    except (KeyError, TypeError) as exc:
        raise RuntimeError(f"登录失败，请检查 config.json 的手机号和密码：{result}") from exc


def auth_headers(cookie):
    return {"Authorization": f"Bearer {cookie}"}


def get_course_list(cookie):
    url = f"{BASE_URL}/api/ark/web/v1/user/course/course-list?isMarketingCourse=0&type=1"
    data = request_json("GET", url, headers=auth_headers(cookie))["data"]
    course_list = []
    for course in data:
        course_list.append(
            {
                "id": course["id"],
                "name": course["productName"],
                "progress_id": course["lastLearningChapterId"] or None,
                "progress_name": course["lastLearningChapterName"] or None,
                "user_id": course["userId"],
                "product_id": course["productId"],
                "skuId": course["skuId"],
                "catalog": course["productCurriculumId"],
            }
        )
    return course_list


def get_lesson_tree(course_catalog, cookie):
    url = f"{BASE_URL}/api/ark/web/v1/course/catalog/{course_catalog}"
    data = request_json("GET", url, headers=auth_headers(cookie))["data"]
    lesson_tree = []
    for tree in data["courseNodes"]:
        root = {
            "id": tree["id"],
            "name": tree["name"],
            "children": tree["children"],
            "vid": tree["resourceList"][0]["vid"] if tree["resourceList"] else None,
        }
        node_queue = queue.Queue()
        node_queue.put(root)
        while not node_queue.empty():
            parent = node_queue.get()
            children = parent["children"]
            parent["children"] = []
            if not children:
                continue
            for node in children:
                child = {
                    "id": node["id"],
                    "name": node["name"],
                    "children": node["children"],
                    "vid": (
                        node["resourceList"][0]["vid"] if node["resourceList"] else None
                    ),
                }
                node_queue.put(child)
                parent["children"].append(child)
        lesson_tree.append(root)
    return lesson_tree


def number_lessons(nodes, start=1):
    """按目录顺序给所有可下载课时分配稳定序号，写入 lesson['_seq']。"""
    seq = start
    for node in nodes:
        if node["children"]:
            seq = number_lessons(node["children"], seq)
        elif node["vid"]:
            node["_seq"] = seq
            seq += 1
    return seq


def collect_downloadable(nodes):
    """递归收集当前目录及子目录下所有可下载课时，按全局序号排序。"""
    result = []
    for node in nodes:
        if node["children"]:
            result.extend(collect_downloadable(node["children"]))
        elif node["vid"]:
            result.append(node)
    return sorted(result, key=lambda n: n.get("_seq", 0))


def get_video_url(vid, cookie):
    url = "https://p.bokecc.com/servlet/getvideofile"
    params = {"vid": vid, "siteid": "A183AC83A2983CCC"}
    resp = session.get(url, headers=auth_headers(cookie), params=params, timeout=TIMEOUT)
    resp.raise_for_status()
    match = re.search(r"\((.*)\)", resp.text)
    if not match:
        return None
    copies = json.loads(match.group(1)).get("copies", [])
    for copy in copies:
        if copy.get("desp") == "1080P":
            return copy["playurl"]
    return copies[0]["playurl"] if copies else None


def finish_progress(course, lesson, cookie):
    url = f"{BASE_URL}/api/ark/report/v1/user/course/user/learn/new/report"
    data = {
        "userId": course["user_id"],
        "productId": course["product_id"],
        "productSkuId": course["skuId"],
        "userProductId": course["id"],
        "curriculumId": course["catalog"],
        "chapterId": lesson["id"],
        "chapterName": lesson["name"],
        "sourceType": 3,
        "position": 0,
        "learnProgress": "1.00",
        "reportTime": 0,
        "isDrag": 1,
        "source": 4,
        "updateTime": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    request_json("POST", url, headers=auth_headers(cookie), json=data)
