"""查询 GitHub 上的最新发布：用于“有新版本”提示，以及从发布页下载地图素材包。

只读 GitHub 公开 API，不上传任何本地信息；调用方负责放在后台线程里执行。
"""
import json
import re
from urllib.request import Request, urlopen

from .version import VERSION

# 新バージョンの確認先（日本語版のリポジトリ）
REPO = "5ymph0r14/APbetterMap-jp"
# マップ素材パック（APbetterMap-assets-*.zip）の取得先。素材パックは元の中国語版のリリースにだけあるため、こちらは元のまま。
ASSETS_REPO = "KaCarl19/APbetterMap"


def latest_api(repo):
    return f"https://api.github.com/repos/{repo}/releases/latest"


def releases_page(repo):
    return f"https://github.com/{repo}/releases/latest"


LATEST_API = latest_api(REPO)
RELEASES_PAGE = releases_page(REPO)
ASSETS_LATEST_API = latest_api(ASSETS_REPO)
USER_AGENT = f"APbetterMap/{VERSION}"  # 如实标明是本软件发出的请求


def parse_version(tag):
    """バージョン表記を比較用のタプルにする。読めないときは None。

    日本語版は「元にした本家のバージョン + -jpN（日本語版の改訂番号）」で表す。
    'v1.8.1' -> (1, 8, 1, 1)（-jp が付かない版は改訂 1 とみなす）
    'v1.8.1-jp2' -> (1, 8, 1, 2)、'v1.8.1-jp.2' や 'V1.8.1-JP2' も同じ
    'v1.9' -> (1, 9, 0, 1)
    """
    match = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.(\d+))?(?:-jp\.?(\d+))?", str(tag).strip(), re.IGNORECASE)
    if not match:
        return None
    major, minor, patch, revision = match.groups()
    return int(major), int(minor), int(patch or 0), int(revision or 1)


def is_newer(tag, current=VERSION):
    latest, now = parse_version(tag), parse_version(current)
    return bool(latest and now and latest > now)


def latest_release(timeout=8, opener=urlopen, repo=REPO):
    """返回 {"tag", "page", "assets": [{"name", "url", "size"}]}；网络失败时抛出异常。"""
    request = Request(latest_api(repo), headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
    with opener(request, timeout=timeout) as reply:
        payload = json.loads(reply.read(2_000_000).decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("リリース情報の形式が正しくありません")
    assets = []
    for a in payload.get("assets") or ():
        if not isinstance(a, dict):
            continue
        try:
            size = int(a.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        assets.append({"name": str(a.get("name", "")), "url": str(a.get("browser_download_url", "")), "size": size})
    page = str(payload.get("html_url") or "")
    # 只打开 GitHub 上的 https 链接（被劫持的网络/门户页返回别的地址时退回发布页）。
    if not page.startswith(f"https://github.com/{repo}/"):
        page = releases_page(repo)
    return {"tag": str(payload.get("tag_name", "")), "page": page, "assets": assets}


def assets_bundle(release):
    """从发布信息里挑出地图素材包（APbetterMap-assets-*.zip）。"""
    for asset in release.get("assets", []):
        if re.fullmatch(r"APbetterMap-assets-v?[\d.]+\.zip", asset["name"]) and asset["url"].startswith("https://"):
            return asset
    return None
