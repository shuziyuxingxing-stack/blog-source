#!/usr/bin/env python3
"""
wechat_to_hexo.py - 微信公众号文章一键部署到Hexo

完整流水线 (post_asset_folder 方案，无需第三方图床):
  0. 启动 v2rayN 代理 (用于最后的 deploy，自动检测已运行则跳过)
  1. 读取本地HTML → 清理导航栏/脚本/<o:p>/缩进/重复front matter
  2. 提取图片 → 下载到 source/_posts/post-xxx/ (文章同名资产文件夹)
  3. 替换 img src 为裸文件名 → 保存 .md 到 _posts/
  4. hexo clean && hexo generate && hexo deploy (通过代理)

用法:
  python wechat_to_hexo.py <本地HTML文件或URL> [--title 标题] [--tags 标签] [--date 日期]

图片会随文章一起部署到 GitHub Pages，无需外部图床。
"""

import sys
import os
import re
import subprocess
import hashlib
import argparse
import time
import socket

# ============================================================
# 常量
# ============================================================
HEXO_BLOG    = os.path.expanduser(r"~/blog")
POSTS_DIR    = os.path.join(HEXO_BLOG, "source", "_posts")
V2RAYN_PATH  = r"D:\V2ray\v2rayN-windows-64-SelfContained-With-Core\v2rayN.exe"
PROXY_HOST   = "127.0.0.1"
PROXY_PORT   = 10808


# ============================================================
# 0. 代理管理 (仅用于 deploy)
# ============================================================

def is_proxy_working(host: str = PROXY_HOST, port: int = PROXY_PORT) -> bool:
    """检查代理端口是否在监听"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(2)
        s.connect((host, port))
        s.close()
        return True
    except (ConnectionRefusedError, OSError, socket.timeout):
        return False


def ensure_v2rayn():
    """确保 v2rayN 已启动并等待代理可用"""
    if is_proxy_working():
        print("[0/4] 代理已就绪 (127.0.0.1:10808)")
        return True

    if not os.path.isfile(V2RAYN_PATH):
        print(f"[警告] 找不到 v2rayN: {V2RAYN_PATH}")
        print(f"       请手动启动代理后再运行")
        return False

    print("[0/4] 正在启动 v2rayN...")
    subprocess.Popen(
        V2RAYN_PATH,
        shell=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    for i in range(60):
        time.sleep(1)
        if is_proxy_working():
            print(f"    代理已就绪 (等待 {i+1}s)")
            return True
        if i % 5 == 4:
            print(f"    等待代理启动... ({i+1}s)")

    print("[错误] 等待60秒后代理仍不可用")
    return False


# ============================================================
# 1. HTML 处理
# ============================================================

def read_html(source: str) -> str:
    """从URL或本地文件读取HTML"""
    if source.startswith("http"):
        import requests
        print(f"[1/4] 正在下载网页: {source}")
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://mp.weixin.qq.com/",
        }
        resp = requests.get(source, headers=headers, timeout=30)
        resp.raise_for_status()
        resp.encoding = resp.apparent_encoding or "utf-8"
        html = resp.text
    elif os.path.isfile(source):
        print(f"[1/4] 正在读取本地文件: {source}")
        with open(source, "r", encoding="utf-8") as f:
            html = f.read()
    else:
        print(f"错误: 找不到文件 {source}")
        sys.exit(1)

    print(f"    HTML大小: {len(html):,} 字节")
    return html


def extract_js_content(html: str) -> str:
    """提取 js_content div 内的正文"""
    m = re.search(r'id="js_content"[^>]*>(.*)</div>\s*(?:<script|</section>\s*</div>\s*<script)',
                  html, re.DOTALL)
    if m:
        return m.group(1).strip()
    m = re.search(r'id="js_content"[^>]*>(.*)', html, re.DOTALL)
    if m:
        content = m.group(1)
        end = content.rfind("</div>")
        return content[:end].strip() if end > 0 else content.strip()
    return html


def extract_title(html: str) -> str | None:
    """从HTML提取标题"""
    for pattern in [
        r'<h1[^>]*?rich_media_title[^>]*?>(.*?)</h1>',
        r'<meta[^>]*?property=["\']og:title["\'][^>]*?content=["\']([^"\']+)["\']',
        r'<title>(.*?)</title>',
    ]:
        m = re.search(pattern, html, re.DOTALL)
        if m:
            title = re.sub(r"<[^>]+>", "", m.group(1)).strip()
            if title:
                return title
    return None


def strip_navigation(html: str) -> str:
    """删去微信导航栏、脚注、尾部推广等UI元素（BeautifulSoup + 正则双重清理）"""
    # --- 第一轮：正则删顶层大面积残骸 ---
    html = re.sub(r'<div\s+class="rich_media_area_extra".*$', "", html, flags=re.DOTALL)
    html = re.sub(r'<div\s+class="js_share_source".*$', "", html, flags=re.DOTALL)
    html = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.DOTALL)
    html = re.sub(r"<noscript>.*?</noscript>", "", html, flags=re.DOTALL)
    html = re.sub(r"<o:p[^>]*>", "", html)
    html = re.sub(r"</o:p>", "", html)
    html = re.sub(r'<div\s+class="rich_media_tool".*$', "", html, flags=re.DOTALL)

    # --- 第二轮：BeautifulSoup 精确删除嵌套的微信页面 chrome ---
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")

        # 按 id 删除
        for eid in ["js_temp_bottom_area", "js_tags_preview_toast",
                     "content_bottom_area", "js_share_btn_read_area"]:
            el = soup.find(id=eid)
            if el:
                el.decompose()

        # 按 class 关键字删除（含匹配）
        chrome_classes = [
            "rich_media_tool_area", "reward_area", "reward_dialog",
            "album_con", "font-pannel-modal", "adv_keyword_bottom_modal",
            "author-change-album-dialog", "wx_bottom_modal",
            "weui-mask", "weui-half-screen-dialog", "weui-actionsheet",
            "wx_profile_context_inner", "qr_code_pc",
            "discuss_more_dialog_wrp", "js_related_tips",
            "mp_profile_iframe_wrp",
        ]
        for cls_key in chrome_classes:
            for el in soup.find_all(class_=lambda c: c and cls_key in " ".join(c) if isinstance(c, list) else (c and cls_key in c)):
                el.decompose()

        html = str(soup)
    except Exception:
        pass  # BeautifulSoup 不可用时回退到纯正则

    # --- 第三轮：兜底正则清理残留的单个标签 ---
    html = re.sub(r'<div\s+id="js_temp_bottom_area".*?</div>\s*</div>', '', html, flags=re.DOTALL)
    html = re.sub(r'<div\s+class="reward_area.*?</div>\s*</div>', '', html, flags=re.DOTALL)
    html = re.sub(r'<div\s+class="font-pannel-modal.*?</div>\s*</div>', '', html, flags=re.DOTALL)

    return html.strip()


def strip_indent(html: str) -> str:
    """去除HTML中的缩进空白（避免marked当代码块）"""
    lines = html.split("\n")
    lines = [line.lstrip() for line in lines]
    return "\n".join(lines)


def minify_html(html: str) -> str:
    """压缩HTML为单行，避免marked产生空行"""
    html = re.sub(r">\s+<", "><", html)
    html = re.sub(r"\n\s*", "", html)
    return html.strip()


def clean_md_body(body: str) -> str:
    """清理正文中的垃圾文本（重复front matter、<o:p>等）"""
    m = re.search(r"<(section|div|p|article|table|img|h[1-6])", body)
    if m and m.start() > 0:
        body = body[m.start():]
    body = re.sub(r"<o:p[^>]*>", "", body)
    body = re.sub(r"</o:p>", "", body)
    return body


# ============================================================
# 2. 图片提取 & 下载到文章资产文件夹
# ============================================================

def extract_img_urls(html: str) -> list[str]:
    """从HTML中提取所有图片URL（src 和 data-src），清理HTML实体"""
    urls = []
    seen = set()
    for m in re.finditer(r"<img[^>]*?>", html, re.DOTALL):
        tag = m.group(0)
        ds = re.search(r'data-src=["\']([^"\']+)["\']', tag)
        if ds:
            url = ds.group(1)
        else:
            s = re.search(r'src=["\']([^"\']+)["\']', tag)
            url = s.group(1) if s else None
        if url and url.startswith("http"):
            # 先清理再去重
            url = url.replace("&amp;", "&")
            url = re.sub(r"#.*$", "", url)
            if url not in seen:
                seen.add(url)
                urls.append(url)
    return urls


def download_image(url: str, save_dir: str) -> str:
    """下载单张图片，返回本地文件名"""
    import requests

    ext = ".jpg"
    for e in [".png", ".gif", ".webp", ".jpeg", ".svg", ".bmp"]:
        if e in url.lower():
            ext = e
            break
    if "wx_fmt=png" in url:
        ext = ".png"
    elif "wx_fmt=gif" in url:
        ext = ".gif"
    elif "wx_fmt=webp" in url:
        ext = ".webp"

    filename = hashlib.md5(url.encode()).hexdigest()[:12] + ext
    filepath = os.path.join(save_dir, filename)

    if os.path.exists(filepath):
        return filename

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://mp.weixin.qq.com/",
    }
    resp = requests.get(url, headers=headers, timeout=30, stream=True)
    resp.raise_for_status()

    with open(filepath, "wb") as f:
        for chunk in resp.iter_content(8192):
            f.write(chunk)

    size_kb = os.path.getsize(filepath) / 1024
    print(f"    已下载: {filename} ({size_kb:.0f} KB)")
    return filename


def download_all_images(img_urls: list[str], save_dir: str) -> dict[str, str]:
    """
    批量下载图片到 save_dir (文章资产文件夹)
    返回 {URL: 本地文件名}
    """
    if not img_urls:
        return {}

    os.makedirs(save_dir, exist_ok=True)

    print(f"\n[2/4] 正在下载 {len(img_urls)} 张图片到 {save_dir}")
    url_to_file = {}
    for i, url in enumerate(img_urls, 1):
        try:
            fname = download_image(url, save_dir)
            url_to_file[url] = fname
        except Exception as e:
            print(f"    [跳过] {url[:60]}... ({e})")

    print(f"    成功下载: {len(url_to_file)}/{len(img_urls)} 张")
    return url_to_file


# ============================================================
# 3. 替换 img src 为裸文件名 & 生成 .md
# ============================================================

def replace_img_src(html: str, url_to_file: dict[str, str]) -> str:
    """将HTML中的图片URL替换为裸文件名（post_asset_folder 格式）"""
    if not url_to_file:
        return html

    def replace_img(match):
        tag = match.group(0)

        ds = re.search(r'data-src=["\']([^"\']*)["\']', tag)
        src_m = re.search(r'(?<!data-)src=["\']([^"\']*)["\']', tag)
        current_url = (ds.group(1) if ds else None) or (src_m.group(1) if src_m else None)
        if not current_url:
            return tag
        # 解码 HTML 实体和 fragment，与 extract_img_urls 保持一致
        current_url = current_url.replace("&amp;", "&")
        current_url = re.sub(r"#.*$", "", current_url)

        local_name = url_to_file.get(current_url)
        if not local_name:
            return tag

        # 替换或插入 src 为裸文件名
        if src_m:
            tag = re.sub(r'(?<!data-)src=["\'][^"\']*["\']', f'src="{local_name}"', tag)
        else:
            tag = tag.replace("<img", f'<img src="{local_name}"', 1)

        # 移除 data-src
        tag = re.sub(r'\s*data-src=["\'][^"\']*["\']', "", tag)
        # 移除 lazyload 相关 class
        tag = re.sub(r'\s*class="[^"]*lazyload[^"]*"', '', tag)
        return tag

    html = re.sub(r"<img[^>]*?>", replace_img, html, flags=re.DOTALL)
    print(f"    已替换 {len(url_to_file)} 个图片链接为本地文件名")
    return html


def make_md_content(title: str, date: str, tags: str, body: str) -> str:
    """组装 .md 文件内容"""
    lines = [
        "---",
        f"title: {title}",
        f"date: {date}",
    ]
    if tags:
        lines.append(f"tags: {tags}")
    lines.append("lazyload: false")
    lines.append("---")
    lines.append("")
    lines.append(body)
    return "\n".join(lines)


# ============================================================
# 4. Hexo 部署
# ============================================================

def hexo_deploy():
    """hexo clean && hexo generate && hexo deploy (通过代理)"""
    print(f"\n[4/4] 正在部署 Hexo (代理 {PROXY_HOST}:{PROXY_PORT})...")

    proxy_url = f"http://{PROXY_HOST}:{PROXY_PORT}"
    deploy_env = os.environ.copy()
    deploy_env["HTTP_PROXY"] = proxy_url
    deploy_env["HTTPS_PROXY"] = proxy_url

    subprocess.run(["git", "config", "--global", "http.proxy", proxy_url],
                    capture_output=True, shell=True)
    subprocess.run(["git", "config", "--global", "https.proxy", proxy_url],
                    capture_output=True, shell=True)

    for cmd in ["hexo clean", "hexo generate", "hexo deploy"]:
        print(f"    > {cmd}")
        result = subprocess.run(
            cmd, shell=True, cwd=HEXO_BLOG,
            capture_output=True, timeout=120, env=deploy_env,
        )
        stdout = result.stdout.decode("utf-8", errors="replace") if result.stdout else ""
        stderr = result.stderr.decode("utf-8", errors="replace") if result.stderr else ""

        if result.returncode != 0:
            print(f"    [错误] {cmd} 失败:")
            print(stderr[-500:] if stderr else stdout[-500:])
            return False

        for line in stdout.split("\n"):
            if any(k in line for k in ["Generated", "Deploy done", "error", "FATAL"]):
                print(f"    {line.strip()}")

    print(f"\n{'='*50}")
    print(f"  部署完成!")
    print(f"{'='*50}")
    return True


# ============================================================
# 主流程
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="微信公众号文章 → Hexo 一键部署")
    parser.add_argument("source", help="本地HTML文件路径 或 微信文章URL")
    parser.add_argument("--title", help="文章标题（默认从HTML自动提取）")
    parser.add_argument("--tags",  default="", help="标签，逗号分隔")
    parser.add_argument("--date",  default="", help="日期 YYYY-MM-DD HH:MM")
    parser.add_argument("--no-deploy", action="store_true", help="跳过部署步骤")
    args = parser.parse_args()

    # ---- 0. 启动代理 (仅用于最后 deploy) ----
    if not args.no_deploy:
        if not ensure_v2rayn():
            sys.exit(1)
    else:
        print("[0/4] 跳过代理检查 (--no-deploy)")

    # ---- 1. 读取 & 处理 HTML ----
    raw_html = read_html(args.source)

    title = args.title or extract_title(raw_html) or "未命名文章"
    title = re.sub(r"\.html?$", "", title)  # 去掉 .html 后缀
    print(f"    标题: {title}")

    body = extract_js_content(raw_html)
    body = strip_navigation(body)
    body = strip_indent(body)
    body = minify_html(body)
    body = clean_md_body(body)
    print(f"    处理后: {len(body):,} 字节")

    # ---- 2. 提取图片 & 下载到文章资产文件夹 ----
    img_urls = extract_img_urls(body)
    print(f"    发现图片: {len(img_urls)} 张")

    safe_name = re.sub(r"[^\w\u4e00-\u9fff-]", "", title)[:30]
    post_slug = f"post-{safe_name}"
    asset_dir = os.path.join(POSTS_DIR, post_slug)

    url_to_file = download_all_images(img_urls, asset_dir)

    # ---- 3. 替换 img src & 保存 .md ----
    body = replace_img_src(body, url_to_file)

    date = args.date
    if not date:
        from datetime import datetime
        date = datetime.now().strftime("%Y-%m-%d %H:%M")

    md_content = make_md_content(title, date, args.tags, body)

    md_path = os.path.join(POSTS_DIR, f"{post_slug}.md")
    os.makedirs(POSTS_DIR, exist_ok=True)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md_content)
    print(f"\n[3/4] 已保存: {md_path}")
    print(f"    文件大小: {os.path.getsize(md_path):,} 字节")
    if url_to_file:
        print(f"    资产文件夹: {asset_dir} ({len(url_to_file)} 张图片)")

    # ---- 4. Hexo 部署 ----
    if args.no_deploy:
        print(f"\n[4/4] 跳过部署 (--no-deploy)")
    else:
        hexo_deploy()


if __name__ == "__main__":
    main()
