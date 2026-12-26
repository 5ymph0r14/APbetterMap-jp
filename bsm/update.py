"""新しいバージョンの確認（日本語版の GitHub リリース）と、マップ素材パックの取得元の問い合わせ。

GitHub の公開 API を読むだけで、ローカルの情報は送らない。呼び出し側がバックグラウンドのスレッドで実行する。
本家にある Mirror酱（中国の有料配信サービス）への問い合わせは、日本語版では使わない。
"""
import json
import re
from urllib.request import Request, urlopen

from .version import VERSION

# 新バージョンの確認先とアプリ内アップデートのダウンロード元（日本語版のリポジトリ）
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
USER_AGENT = f"APbetterMap/{VERSION}"  # このソフトからの通信であることを正直に名乗る
# アプリ内アップデートで使う日本語版の配布ファイル（tools/package_release.py と installer/APbetterMap.iss の出力名）
PACKAGES = {"setup": re.compile(r"APbetterMap-jp-v[\d.]+(?:-jp\d+)?-win64-setup\.exe"),
            "zip": re.compile(r"APbetterMap-v[\d.]+(?:-jp\d+)?-win64\.zip")}
SHA256 = re.compile(r"[0-9a-f]{64}")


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
    """{"tag", "page", "notes", "assets": [{"name", "url", "size", "sha256"}]} を返す。通信に失敗したら例外。"""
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
        digest = str(a.get("digest") or "").lower().removeprefix("sha256:")
        assets.append({"name": str(a.get("name", "")), "url": str(a.get("browser_download_url", "")), "size": size,
                       "sha256": digest if SHA256.fullmatch(digest) else ""})
    page = str(payload.get("html_url") or "")
    # GitHub の https のリンクだけを開く（通信を乗っ取られて別のアドレスが返ってきたらリリースページに戻す）。
    if not page.startswith(f"https://github.com/{repo}/"):
        page = releases_page(repo)
    return {"tag": str(payload.get("tag_name", "")), "page": page, "assets": assets,
            "notes": str(payload.get("body") or "")}


def assets_bundle(release):
    """リリース情報からマップ素材パック（APbetterMap-assets-*.zip）を選ぶ。"""
    for asset in release.get("assets", []):
        if re.fullmatch(r"APbetterMap-assets-v?[\d.]+\.zip", asset["name"]) and asset["url"].startswith("https://"):
            return asset
    return None


def github_package(release, kind):
    """リリースからインストーラー版／zip 版の配布ファイルを選ぶ。SHA-256 がないものは自動では入れない。"""
    for asset in release["assets"]:
        if (PACKAGES[kind].fullmatch(asset["name"]) and asset["url"].startswith(f"https://github.com/{REPO}/")
                and asset["sha256"]):
            return {key: asset[key] for key in ("url", "sha256", "size")}
    return None


def check(kind=None, opener=urlopen):
    """最新バージョンを調べる：{"tag", "page", "notes", "github": 配布ファイル または None}。失敗したら例外。"""
    release = latest_release(opener=opener)
    if parse_version(release["tag"]) is None:
        raise ValueError("リリースのバージョン表記を読み取れません")
    return {"tag": release["tag"], "page": release["page"], "notes": release["notes"],
            "github": github_package(release, kind) if kind else None}


def release_notes(markdown, tag):
    """リリースの説明から「主な変更点」の節だけを取り出し、Markdown の記号を外す（更新カード用）。"""
    text = markdown.replace("\r\n", "\n")
    match = re.search(r"^#{2,4}\s*主な変更点\s*\n(.*?)(?=^#{1,4}\s|\Z)", text, re.MULTILINE | re.DOTALL)
    text = match[1] if match else text
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\*\*|`|\ufe0f|^#+ ", "", text, flags=re.MULTILINE)
    text = re.sub(r"^(\s*)[-*] ", r"\1• ", text, flags=re.MULTILINE).strip()
    return text if len(text) <= 1500 else text[:1500].rstrip() + "…"
