#!/usr/bin/env python3
"""
Truyện -> EPUB
Dán link truyện (WordPress / Wattpad) -> tải về file EPUB để đọc offline.

Chạy:  python app.py   (sau đó mở http://127.0.0.1:5055)
"""
import hmac
import html
import io
import ipaddress
import socket
import json
import os
import re
import sys
import threading
import time
import uuid
import webbrowser
import zipfile
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import Comment, PreformattedString
from flask import Flask, jsonify, request, send_file, Response

PORT = int(os.environ.get("PORT", "5055"))
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "epub_output")
os.makedirs(OUT_DIR, exist_ok=True)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA, "Accept-Language": "vi,en;q=0.8"})


class ConvertError(Exception):
    pass


PUBLIC_MODE = bool(os.environ.get("PUBLIC_MODE"))   # bật khi đưa lên hosting
ACCESS_CODE = os.environ.get("ACCESS_CODE", "")     # mật khẩu tuỳ chọn khi đưa lên hosting


def check_public_url(url):
    """Khi chạy trên hosting: không cho app truy cập mạng nội bộ."""
    if not PUBLIC_MODE:
        return
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ConvertError("Link không hợp lệ.")
    try:
        infos = socket.getaddrinfo(p.hostname, None)
    except OSError:
        raise ConvertError(f"Không tìm thấy máy chủ {p.hostname}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise ConvertError("Không được phép truy cập địa chỉ nội bộ.")


# --------------------------------------------------------------------------
# Tiện ích mạng
# --------------------------------------------------------------------------
def http_get(url, retries=3, timeout=30, **kw):
    last = None
    check_public_url(url)
    for i in range(retries):
        try:
            r = SESSION.get(url, timeout=timeout, **kw)
            check_public_url(r.url)
            if r.status_code == 429:
                time.sleep(3 * (i + 1))
                last = ConvertError("Bị giới hạn tốc độ (429)")
                continue
            if 400 <= r.status_code < 500 and r.status_code not in (408, 429):
                raise ConvertError(f"Không tải được {url}: HTTP {r.status_code}")
            r.raise_for_status()
            return r
        except ConvertError:
            raise
        except requests.RequestException as e:
            last = e
            time.sleep(1.5 * (i + 1))
    raise ConvertError(f"Không tải được {url}: {last}")


def get_soup(url):
    r = http_get(url)
    if not r.encoding or r.encoding.lower() in ("iso-8859-1", "ascii"):
        r.encoding = r.apparent_encoding or "utf-8"
    return BeautifulSoup(r.text, "html.parser"), r.url


# --------------------------------------------------------------------------
# Làm sạch HTML -> XHTML đơn giản (chỉ giữ cấu trúc đoạn văn)
# --------------------------------------------------------------------------
DROP = {
    "script", "style", "iframe", "form", "noscript", "ins", "button", "nav",
    "aside", "svg", "img", "picture", "figure", "video", "audio", "canvas",
    "input", "select", "textarea", "head", "template", "object", "embed",
}
INLINE_KEEP = {"em": "em", "strong": "strong", "i": "i", "b": "b", "u": "u",
               "s": "s", "strike": "s", "del": "s", "sub": "sub", "sup": "sup"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCK_CONTAINERS = {"p", "div", "section", "article", "main", "center", "table",
                    "tbody", "thead", "tr", "td", "th", "li", "ul", "ol",
                    "blockquote", "pre", "hr", "dl", "dd", "dt"} | HEADINGS
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
WS_RE = re.compile(r"[ \t\r\n\f]+")


def esc(s):
    return html.escape(s, quote=False)


def _is_text(c):
    return isinstance(c, NavigableString) and not isinstance(c, PreformattedString)


def inline_html(node):
    out = []
    for c in node.children:
        if _is_text(c):
            out.append(esc(WS_RE.sub(" ", str(c))))
        elif isinstance(c, Tag):
            n = c.name
            if n in DROP:
                continue
            if n == "br":
                out.append("<br/>")
            elif n in INLINE_KEEP:
                m = INLINE_KEEP[n]
                out.append(f"<{m}>{inline_html(c)}</{m}>")
            elif n in BLOCK_CONTAINERS:
                out.append(" " + inline_html(c) + " ")
            else:
                out.append(inline_html(c))
    return "".join(out)


_TRIM_RE = re.compile(r"^(?:\s|&nbsp;|\xa0|<br/>)+|(?:\s|&nbsp;|\xa0|<br/>)+$")
_TAG_RE = re.compile(r"<[^>]+>")


def has_text(s):
    return bool(_TAG_RE.sub("", s).replace("\xa0", " ").strip())


class Builder:
    def __init__(self):
        self.blocks = []
        self.cur = []

    def flush(self):
        s = "".join(self.cur)
        self.cur = []
        s = _TRIM_RE.sub("", s)
        s = _TRIM_RE.sub("", s)
        if has_text(s):
            self.blocks.append(f"<p>{s.strip()}</p>")

    def walk(self, node):
        for c in node.children:
            if _is_text(c):
                self.cur.append(esc(WS_RE.sub(" ", str(c))))
                continue
            if not isinstance(c, Tag):
                continue
            n = c.name
            if n in DROP:
                continue
            if n == "br":
                self.cur.append("<br/>")
            elif n == "hr":
                self.flush()
                self.blocks.append("<hr/>")
            elif n in INLINE_KEEP:
                m = INLINE_KEEP[n]
                self.cur.append(f"<{m}>{inline_html(c)}</{m}>")
            elif n in HEADINGS:
                self.flush()
                s = inline_html(c).strip()
                if has_text(s):
                    self.blocks.append(f"<{n}>{s}</{n}>")
            elif n == "blockquote":
                self.flush()
                inner = Builder()
                inner.walk(c)
                inner.flush()
                if inner.blocks:
                    self.blocks.append("<blockquote>" + "".join(inner.blocks) + "</blockquote>")
            elif n in ("ul", "ol"):
                self.flush()
                items = []
                for li in c.find_all("li", recursive=False):
                    s = inline_html(li).strip()
                    if has_text(s):
                        items.append(f"<li>{s}</li>")
                if items:
                    self.blocks.append(f"<{n}>" + "".join(items) + f"</{n}>")
            elif n == "pre" and not c.find(list(BLOCK_CONTAINERS)):
                self.flush()
                for line in c.get_text().split("\n"):
                    line = line.strip()
                    if line:
                        self.blocks.append(f"<p>{esc(line)}</p>")
            elif n in BLOCK_CONTAINERS:
                self.flush()
                if c.find(list(BLOCK_CONTAINERS)):
                    self.walk(c)
                else:
                    self.cur.append(inline_html(c))
                self.flush()
            else:  # span, a, font, ...
                if c.find(list(BLOCK_CONTAINERS)):
                    self.flush()
                    self.walk(c)
                    self.flush()
                else:
                    self.cur.append(inline_html(c))


def html_to_blocks(container):
    b = Builder()
    b.walk(container)
    b.flush()
    return [CTRL_RE.sub("", x) for x in b.blocks]


def block_text(b):
    return html.unescape(_TAG_RE.sub("", b)).strip()


NAV_RE = re.compile(
    r"^[\W_]*(?:<<|>>|«|»|‹|›|←|→)?\s*(?:chương|chuong|chap|chapter|prev(?:ious)?|next|"
    r"trước|truoc|sau|tiếp|tiep|mục lục|muc luc|trang chủ|home|index|back|list)\b",
    re.I,
)


def strip_nav_junk(container):
    """Bỏ các dòng điều hướng 'Chương trước | Chương sau | Mục lục' lọt vào nội dung."""
    for el in list(container.find_all(["p", "div", "span", "center"])):
        if getattr(el, "decomposed", False):
            continue
        txt = el.get_text(" ", strip=True)
        if not txt or len(txt) > 90:
            continue
        links = el.find_all("a")
        if not links:
            continue
        link_txt = " ".join(a.get_text(" ", strip=True) for a in links)
        # toàn bộ chữ nằm trong link (trừ dấu phân cách) và giống nút điều hướng
        rest = txt
        for a in links:
            rest = rest.replace(a.get_text(" ", strip=True), "", 1)
        if re.sub(r"[\W_]+", "", rest) == "" and NAV_RE.search(link_txt):
            el.decompose()


def guess_language(text):
    sample = text[:20000].lower()
    if not sample:
        return "vi"
    vi = sum(1 for ch in sample if ch in "ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ")
    letters = sum(1 for ch in sample if ch.isalpha()) or 1
    return "vi" if vi / letters > 0.008 else "en"


# --------------------------------------------------------------------------
# WordPress
# --------------------------------------------------------------------------
CONTENT_SELECTORS = [
    ".entry-content", ".post-content", ".td-post-content", ".single-content",
    ".the-content", "[itemprop=articleBody]", ".article-content", ".post-entry",
    ".post_content", ".entry-body", ".content-inner", ".entry", "article", "main",
]
JUNK_SELECTORS = [
    ".sharedaddy", ".jp-relatedposts", ".wpcnt", ".addtoany_share_save_container",
    ".post-navigation", ".nav-links", ".code-block", ".adsbygoogle", "#comments",
    ".comments-area", ".yarpp-related", ".essb_links", ".wp-block-buttons",
    ".post-tags", ".entry-meta", ".entry-footer", ".navigation", ".pagination",
    ".wp-pagenavi", ".social-share", ".shareaholic-canvas", "#jp-post-flair",
    ".google-auto-placed", ".ad", ".ads", ".advertisement", ".related-posts",
]
SKIP_LINK_RE = re.compile(
    r"/(tag|category|author|feed|wp-content|wp-json|wp-admin|wp-login|comments?|page|search)/"
    r"|\.(jpe?g|png|gif|webp|pdf|zip|rar|css|js)(\?|$)|[?&](replytocom|share|s)=|/feed/?$",
    re.I,
)
NEXT_TEXT_RE = re.compile(
    r"^\W*(chương sau|chương tiếp|chương kế|chuong sau|chap sau|chap tiếp|chapter sau|"
    r"next(?: chapter| chap| post)?|tiếp theo|bài sau|sau|tiếp|→|»|>>|›)\W*$",
    re.I,
)


def norm_host(u):
    h = urlparse(u).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def clean_title(t, site=None):
    t = html.unescape(t or "").strip()
    parts = re.split(r"\s+[\|–—-]\s+", t)
    if len(parts) > 1:
        # bỏ phần tên site ở cuối nếu nó ngắn hơn / trùng site_name
        tail = parts[-1].strip()
        if (site and tail.lower() == site.lower()) or len(tail) < len(parts[0]):
            t = " – ".join(parts[:-1]).strip()
    return t


def find_content(soup):
    for sel in CONTENT_SELECTORS:
        el = soup.select_one(sel)
        if el and len(el.get_text(strip=True)) > 80:
            return el
    return soup.body or soup


def page_title(soup):
    for sel in ("h1.entry-title", "h1.post-title", ".entry-title", ".post-title", "article h1", "h1"):
        el = soup.select_one(sel)
        if el and el.get_text(strip=True):
            return el.get_text(" ", strip=True)
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        return og["content"]
    return soup.title.get_text(strip=True) if soup.title else "Không có tiêu đề"


def site_name(soup, url):
    og = soup.find("meta", property="og:site_name")
    if og and og.get("content"):
        return og["content"].strip()
    return norm_host(url)


def wp_extract_chapter(soup):
    """Trả về (tiêu đề, danh sách block XHTML)."""
    title = page_title(soup)
    container = find_content(soup)
    container = BeautifulSoup(str(container), "html.parser")  # bản sao để chỉnh sửa
    for sel in JUNK_SELECTORS:
        for el in container.select(sel):
            el.decompose()
    for t in container.find_all(["script", "style", "ins", "iframe", "form", "noscript"]):
        t.decompose()
    strip_nav_junk(container)
    blocks = html_to_blocks(container)
    # bỏ dòng tiêu đề lặp ở đầu
    if blocks and block_text(blocks[0]).lower() == title.lower():
        blocks = blocks[1:]
    return title, blocks


def wp_find_next(soup, url):
    host = norm_host(url)
    cands = []
    for sel in ("link[rel=next]", "a[rel=next]", ".nav-next a", ".post-navigation .nav-next a",
                "a.next", ".next-chapter a", "a.next-chap", "a#next_chap", "a.btn-next"):
        for el in soup.select(sel):
            if el.get("href"):
                cands.append(el["href"])
    if not cands:
        for a in soup.find_all("a", href=True):
            if NEXT_TEXT_RE.match(a.get_text(" ", strip=True) or ""):
                cands.append(a["href"])
    for href in cands:
        full = urljoin(url, href).split("#")[0]
        if norm_host(full) == host and full.rstrip("/") != url.rstrip("/") and not SKIP_LINK_RE.search(full):
            return full
    return None


def wp_toc_links(soup, base_url, contains=None):
    host = norm_host(base_url)

    def collect(container):
        seen, out = set(), []
        for a in container.find_all("a", href=True):
            full = urljoin(base_url, a["href"]).split("#")[0]
            p = urlparse(full)
            if p.scheme not in ("http", "https") or norm_host(full) != host:
                continue
            if full.rstrip("/") == base_url.rstrip("/") or p.path in ("", "/"):
                continue
            if SKIP_LINK_RE.search(full):
                continue
            if contains and contains.lower() not in full.lower():
                continue
            if full in seen:
                continue
            seen.add(full)
            title = a.get_text(" ", strip=True)
            out.append((full, title))
        return out

    content = find_content(soup)
    links = collect(content)
    if len(links) < 3:
        body = BeautifulSoup(str(soup.body or soup), "html.parser")
        for sel in ("header", "footer", "nav", "aside", "#comments", ".sidebar", ".widget", "#sidebar"):
            for el in body.select(sel):
                el.decompose()
        alt = collect(body)
        if len(alt) > len(links):
            links = alt
    return links


def convert_wordpress(url, opts, job):
    mode = opts.get("mode", "auto")
    max_ch = int(opts.get("max") or 0) or 5000
    delay = float(opts.get("delay", 0.6))
    contains = (opts.get("contains") or "").strip() or None

    job_log(job, "Đang mở trang…")
    soup, final_url = get_soup(url)
    site = site_name(soup, final_url)

    links = wp_toc_links(soup, final_url, contains) if mode in ("auto", "toc") else []
    if mode == "auto":
        mode = "toc" if len(links) >= 5 else "next"
    if mode == "toc" and not links:
        raise ConvertError("Không tìm thấy danh sách chương trong trang này. Thử chọn chế độ 'Chương đơn lẻ'.")

    book = {"title": None, "author": None, "description": "", "cover_url": None}
    og_img = soup.find("meta", property="og:image")
    if og_img and og_img.get("content"):
        book["cover_url"] = urljoin(final_url, og_img["content"])
    au = soup.find("meta", attrs={"name": "author"})
    if au and au.get("content"):
        book["author"] = au["content"].strip()
    else:
        el = soup.select_one("a[rel=author], .author a, .entry-author a, .byline a")
        if el:
            book["author"] = el.get_text(strip=True)
    og_desc = soup.find("meta", property="og:description")
    if og_desc and og_desc.get("content"):
        book["description"] = og_desc["content"].strip()

    chapters = []
    if mode == "toc":
        book["title"] = clean_title(page_title(soup), site)
        links = links[:max_ch]
        job["total"] = len(links)
        job_log(job, f"Tìm thấy {len(links)} chương trong mục lục.")
        for i, (link, ltitle) in enumerate(links, 1):
            if job.get("cancel"):
                raise ConvertError("Đã huỷ")
            try:
                s, u = get_soup(link)
                t, blocks = wp_extract_chapter(s)
                t = clean_title(t, site) or ltitle
                if not blocks:
                    job_log(job, f"⚠ Bỏ qua (không có nội dung): {link}")
                else:
                    chapters.append({"title": t, "blocks": blocks})
            except ConvertError as e:
                job_log(job, f"⚠ Lỗi chương {i}: {e}")
            job["done"] = i
            job_log(job, f"[{i}/{len(links)}] {ltitle or link}", replace_last=True)
            time.sleep(delay)
    else:
        job["total"] = 0
        visited = set()
        cur_url, cur_soup = final_url, soup
        n = 0
        while cur_url and cur_url not in visited and n < max_ch:
            if job.get("cancel"):
                raise ConvertError("Đã huỷ")
            visited.add(cur_url)
            t, blocks = wp_extract_chapter(cur_soup)
            t = clean_title(t, site)
            n += 1
            if blocks:
                chapters.append({"title": t, "blocks": blocks})
            else:
                job_log(job, f"⚠ Chương không có nội dung: {cur_url}")
            job["done"] = n
            job_log(job, f"[{n}] {t}", replace_last=True)
            nxt = wp_find_next(cur_soup, cur_url)
            if not nxt:
                break
            time.sleep(delay)
            try:
                cur_soup, cur_url = get_soup(nxt)
            except ConvertError as e:
                job_log(job, f"⚠ Dừng vì lỗi: {e}")
                break
            # Chương cuối thường trỏ về trang mục lục: dừng nếu trang kế tiếp trông như mục lục
            if len(wp_toc_links(cur_soup, cur_url, contains)) >= 8 and \
                    len(find_content(cur_soup).get_text(" ", strip=True)) < 1500:
                job_log(job, "Đã tới trang mục lục — dừng.")
                break
        job["total"] = n
        book["title"] = site if not chapters else (opts.get("title") or site)
        if len(chapters) == 1:
            book["title"] = chapters[0]["title"]

    return book, chapters


# --------------------------------------------------------------------------
# Wattpad
# --------------------------------------------------------------------------
WP_API = "https://www.wattpad.com"


def wattpad_story_id(url):
    m = re.search(r"wattpad\.com/story/(\d+)", url)
    if m:
        return m.group(1)
    m = re.search(r"wattpad\.com/(\d+)", url)
    if not m:
        raise ConvertError("Link Wattpad không đúng dạng (…/story/123456-ten-truyen hoặc …/123456-ten-chuong).")
    part_id = m.group(1)
    try:
        d = http_get(f"{WP_API}/api/v3/story_parts/{part_id}?fields=groupId,group(id)").json()
        gid = d.get("groupId") or (d.get("group") or {}).get("id")
        if gid:
            return str(gid)
    except Exception:
        pass
    soup, _ = get_soup(url)
    a = soup.select_one("a[href*='/story/']")
    if a:
        m = re.search(r"/story/(\d+)", a["href"])
        if m:
            return m.group(1)
    raise ConvertError("Không tìm được truyện chứa chương này trên Wattpad.")


def wattpad_info(story_id):
    d = None
    for fields in (
        "id,title,description,cover,user(name,username),parts(id,title),numParts",
        None,
    ):
        try:
            u = f"{WP_API}/api/v3/stories/{story_id}"
            if fields:
                u += f"?fields={fields}"
            d = http_get(u).json()
            if d.get("parts"):
                break
        except Exception:
            d = None
    if not d or not d.get("parts"):
        raise ConvertError("Không lấy được danh sách chương từ Wattpad (truyện riêng tư / đã xoá / bị giới hạn?).")
    return d


def wattpad_part_blocks(part_id):
    r = http_get(f"{WP_API}/apiv2/storytext?id={part_id}")
    txt = r.text
    if txt.lstrip().startswith("{"):
        try:
            txt = json.loads(txt).get("text", "")
        except Exception:
            pass
    soup = BeautifulSoup(txt, "html.parser")
    blocks = html_to_blocks(soup)
    if blocks:
        return blocks
    # dự phòng: đọc thẳng trang chương
    s, _ = get_soup(f"{WP_API}/{part_id}")
    el = s.select_one("pre") or s.select_one(".panel-reading") or s.select_one("[data-p-id]")
    if el:
        return html_to_blocks(el if el.name != "p" else el.parent)
    return []


def convert_wattpad(url, opts, job):
    delay = float(opts.get("delay", 0.6))
    max_ch = int(opts.get("max") or 0) or 100000
    job_log(job, "Đang lấy thông tin truyện từ Wattpad…")
    sid = wattpad_story_id(url)
    info = wattpad_info(sid)
    user = info.get("user") or {}
    book = {
        "title": info.get("title") or f"Wattpad {sid}",
        "author": user.get("name") or user.get("username") or "Wattpad",
        "description": (info.get("description") or "").strip(),
        "cover_url": info.get("cover"),
    }
    parts = info["parts"][:max_ch]
    job["total"] = len(parts)
    job_log(job, f"Truyện: {book['title']} — {len(parts)} chương.")
    chapters = []
    for i, p in enumerate(parts, 1):
        if job.get("cancel"):
            raise ConvertError("Đã huỷ")
        pid, ptitle = p.get("id"), (p.get("title") or f"Chương {i}").strip()
        try:
            blocks = wattpad_part_blocks(pid)
            if blocks:
                chapters.append({"title": ptitle, "blocks": blocks})
            else:
                job_log(job, f"⚠ Chương trống / bị khoá (Paid Story?): {ptitle}")
        except ConvertError as e:
            job_log(job, f"⚠ Lỗi chương {i}: {e}")
        job["done"] = i
        job_log(job, f"[{i}/{len(parts)}] {ptitle}", replace_last=True)
        time.sleep(delay)
    return book, chapters


# --------------------------------------------------------------------------
# Tạo EPUB
# --------------------------------------------------------------------------
CSS = """
body { font-family: serif; line-height: 1.6; margin: 0 4%; }
h1, h2, h3 { text-align: center; line-height: 1.3; }
h1 { font-size: 1.4em; margin: 1.5em 0 1em; }
p { margin: 0 0 0.8em 0; text-indent: 0; text-align: justify; }
blockquote { margin: 1em 1.5em; font-style: italic; }
hr { margin: 1.5em 25%; }
.desc { font-style: italic; }
.center { text-align: center; }
"""

XHTML_HEAD = (
    '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
    '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
    'xml:lang="{lang}" lang="{lang}">\n<head><meta charset="utf-8"/><title>{title}</title>'
    '<link rel="stylesheet" type="text/css" href="style.css"/></head>\n<body>\n'
)
XHTML_TAIL = "\n</body>\n</html>\n"


def safe_filename(s):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", s).strip().strip(".")
    return (s[:120] or "truyen")


def fetch_cover(url):
    if not url:
        return None
    try:
        r = http_get(url, retries=2, timeout=20)
        ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}.get(ct)
        if not ext:
            e = os.path.splitext(urlparse(url).path)[1].lower().lstrip(".")
            ext = e if e in ("jpg", "jpeg", "png", "gif", "webp") else None
            if not ext:
                return None
            ct = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                  "gif": "image/gif", "webp": "image/webp"}[ext]
        if len(r.content) < 500:
            return None
        return r.content, ("jpg" if ext == "jpeg" else ext), ct
    except Exception:
        return None


def build_epub(book, chapters, cover):
    title = book["title"] or "Truyện"
    author = book.get("author") or "Không rõ"
    desc = book.get("description") or ""
    sample = " ".join(block_text(b) for c in chapters[:3] for b in c["blocks"][:40])
    lang = guess_language(sample or title)
    uid = "urn:uuid:" + str(uuid.uuid4())
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    files = []  # (path, bytes)
    manifest, spine, nav_items = [], [], []

    # Trang giới thiệu
    intro = XHTML_HEAD.format(lang=lang, title=esc(title))
    intro += f'<h1>{esc(title)}</h1>\n<p class="center">{esc(author)}</p>\n'
    if desc:
        intro += "".join(f'<p class="desc">{esc(x.strip())}</p>\n' for x in desc.split("\n") if x.strip())
    intro += XHTML_TAIL
    files.append(("OEBPS/intro.xhtml", intro.encode("utf-8")))
    manifest.append('<item id="intro" href="intro.xhtml" media-type="application/xhtml+xml"/>')
    spine.append('<itemref idref="intro"/>')
    nav_items.append(("intro.xhtml", "Giới thiệu"))

    for i, ch in enumerate(chapters, 1):
        fn = f"chap_{i:04d}.xhtml"
        body = XHTML_HEAD.format(lang=lang, title=esc(ch["title"]))
        body += f"<h1>{esc(ch['title'])}</h1>\n" + "\n".join(ch["blocks"]) + XHTML_TAIL
        files.append((f"OEBPS/{fn}", body.encode("utf-8")))
        manifest.append(f'<item id="c{i}" href="{fn}" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="c{i}"/>')
        nav_items.append((fn, ch["title"]))

    nav = XHTML_HEAD.format(lang=lang, title="Mục lục")
    nav += '<nav epub:type="toc" id="toc"><h1>Mục lục</h1>\n<ol>\n'
    nav += "\n".join(f'<li><a href="{f}">{esc(t)}</a></li>' for f, t in nav_items)
    nav += "\n</ol></nav>" + XHTML_TAIL
    files.append(("OEBPS/nav.xhtml", nav.encode("utf-8")))

    ncx = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n<head>'
           f'<meta name="dtb:uid" content="{uid}"/><meta name="dtb:depth" content="1"/>'
           '<meta name="dtb:totalPageCount" content="0"/><meta name="dtb:maxPageNumber" content="0"/></head>\n'
           f'<docTitle><text>{esc(title)}</text></docTitle>\n<navMap>\n')
    for i, (f, t) in enumerate(nav_items, 1):
        ncx += (f'<navPoint id="n{i}" playOrder="{i}"><navLabel><text>{esc(t)}</text></navLabel>'
                f'<content src="{f}"/></navPoint>\n')
    ncx += "</navMap>\n</ncx>\n"
    files.append(("OEBPS/toc.ncx", ncx.encode("utf-8")))
    files.append(("OEBPS/style.css", CSS.encode("utf-8")))

    cover_meta = ""
    if cover:
        data, ext, mime = cover
        files.append((f"OEBPS/cover.{ext}", data))
        manifest.append(f'<item id="cover-image" href="cover.{ext}" media-type="{mime}" properties="cover-image"/>')
        cover_meta = '<meta name="cover" content="cover-image"/>'

    opf = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" '
           f'xml:lang="{lang}">\n<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
           f'<dc:identifier id="bookid">{uid}</dc:identifier>\n<dc:title>{esc(title)}</dc:title>\n'
           f'<dc:creator>{esc(author)}</dc:creator>\n<dc:language>{lang}</dc:language>\n')
    if desc:
        opf += f"<dc:description>{esc(desc[:2000])}</dc:description>\n"
    opf += f'<meta property="dcterms:modified">{now}</meta>\n{cover_meta}\n</metadata>\n<manifest>\n'
    opf += '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>\n'
    opf += '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>\n'
    opf += '<item id="css" href="style.css" media-type="text/css"/>\n'
    opf += "\n".join(manifest) + '\n</manifest>\n<spine toc="ncx">\n' + "\n".join(spine) + "\n</spine>\n</package>\n"
    files.append(("OEBPS/content.opf", opf.encode("utf-8")))

    container = ('<?xml version="1.0" encoding="utf-8"?>\n'
                 '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                 '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                 "</rootfiles></container>")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        for path, data in files:
            z.writestr(path, data, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


# --------------------------------------------------------------------------
# Quản lý job
# --------------------------------------------------------------------------
JOBS = {}
SEM = threading.Semaphore(2)


def job_log(job, msg, replace_last=False):
    log = job["log"]
    if replace_last and log and log[-1].startswith("["):
        log[-1] = msg
    else:
        log.append(msg)
    if len(log) > 200:
        del log[: len(log) - 200]


def run_job(job, url, opts):
    with SEM:
        job["status"] = "running"
        try:
            host = norm_host(url)
            if "wattpad.com" in host:
                book, chapters = convert_wattpad(url, opts, job)
            else:
                book, chapters = convert_wordpress(url, opts, job)
            if not chapters:
                raise ConvertError("Không lấy được nội dung chương nào.")
            if opts.get("title"):
                book["title"] = opts["title"].strip()
            if opts.get("author"):
                book["author"] = opts["author"].strip()
            job_log(job, "Đang tải ảnh bìa và đóng gói EPUB…")
            cover = fetch_cover(book.get("cover_url"))
            data = build_epub(book, chapters, cover)
            fname = safe_filename(book["title"]) + ".epub"
            path = os.path.join(OUT_DIR, fname)
            with open(path, "wb") as f:
                f.write(data)
            job.update(status="done", file=path, filename=fname, title=book["title"],
                       chapters=len(chapters), size=len(data))
            job_log(job, f"Xong! {len(chapters)} chương, {len(data)/1024:.0f} KB.")
        except ConvertError as e:
            job.update(status="error", error=str(e))
        except Exception as e:  # lỗi không lường trước
            job.update(status="error", error=f"Lỗi không mong muốn: {type(e).__name__}: {e}")


def public(job):
    return {k: job.get(k) for k in ("id", "url", "status", "done", "total", "error",
                                    "filename", "title", "chapters", "size")} | {"log": job["log"][-6:]}


# --------------------------------------------------------------------------
# Web
# --------------------------------------------------------------------------
app = Flask(__name__)


@app.before_request
def require_code():
    if not ACCESS_CODE:
        return None
    a = request.authorization
    if a and hmac.compare_digest((a.password or ""), ACCESS_CODE):
        return None
    return Response("Cần mật khẩu", 401, {"WWW-Authenticate": 'Basic realm="Truyen EPUB"'})


@app.get("/")
def index():
    return Response(PAGE, mimetype="text/html")


@app.post("/api/convert")
def api_convert():
    data = request.get_json(force=True)
    urls = [u.strip() for u in (data.get("urls") or []) if u.strip()]
    opts = data.get("opts") or {}
    out = []
    for u in urls:
        if not re.match(r"^https?://", u):
            u = "https://" + u
        job = {"id": uuid.uuid4().hex[:10], "url": u, "status": "queued", "done": 0, "total": 0, "log": []}
        JOBS[job["id"]] = job
        threading.Thread(target=run_job, args=(job, u, opts), daemon=True).start()
        out.append(public(job))
    return jsonify(jobs=out)


@app.get("/api/jobs")
def api_jobs():
    ids = [i for i in request.args.get("ids", "").split(",") if i]
    return jsonify(jobs=[public(JOBS[i]) for i in ids if i in JOBS])


@app.post("/api/cancel/<jid>")
def api_cancel(jid):
    if jid in JOBS:
        JOBS[jid]["cancel"] = True
    return jsonify(ok=True)


@app.get("/api/download/<jid>")
def api_download(jid):
    job = JOBS.get(jid)
    if not job or job.get("status") != "done":
        return "Chưa sẵn sàng", 404
    return send_file(job["file"], as_attachment=True, download_name=job["filename"],
                     mimetype="application/epub+zip")


PAGE = r"""<!doctype html>
<html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Truyện → EPUB</title>
<style>
:root{--bg:#faf8f4;--card:#fff;--ink:#2a2723;--mute:#7b756b;--line:#e6e1d8;--acc:#b5532b;--acc2:#8f3f1f;--ok:#2f7d4f;--err:#b3261e}
@media(prefers-color-scheme:dark){:root{--bg:#1c1a18;--card:#262320;--ink:#ece7de;--mute:#9a9388;--line:#38342f;--acc:#e0824f;--acc2:#f0975f;--ok:#6cc08b;--err:#f2867e}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:760px;margin:0 auto;padding:40px 20px 80px}
h1{font-size:28px;margin:0 0 4px;letter-spacing:-.01em}.sub{color:var(--mute);margin:0 0 24px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px}
textarea{width:100%;min-height:96px;resize:vertical;border:1px solid var(--line);border-radius:10px;padding:12px;background:transparent;color:inherit;font:inherit}
textarea:focus,input:focus,select:focus{outline:2px solid var(--acc);outline-offset:1px}
button{font:inherit;cursor:pointer;border:0;border-radius:10px;padding:11px 20px;background:var(--acc);color:#fff;font-weight:600}
button:hover{background:var(--acc2)}button:disabled{opacity:.5;cursor:default}
button.ghost{background:transparent;color:var(--ink);border:1px solid var(--line);padding:6px 12px;font-weight:500;font-size:14px}
.row{display:flex;gap:12px;align-items:center;margin-top:12px;flex-wrap:wrap}
details{margin-top:12px}summary{cursor:pointer;color:var(--mute);font-size:14px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:10px}@media(max-width:560px){.grid{grid-template-columns:1fr}}
label{display:block;font-size:13px;color:var(--mute);margin-bottom:3px}
input,select{width:100%;padding:9px 10px;border:1px solid var(--line);border-radius:8px;background:transparent;color:inherit;font:inherit}
.job{margin-top:14px}.job h3{margin:0 0 2px;font-size:16px;word-break:break-word}.job .u{color:var(--mute);font-size:13px;word-break:break-all}
.bar{height:6px;background:var(--line);border-radius:6px;margin:10px 0 6px;overflow:hidden}.bar>i{display:block;height:100%;background:var(--acc);width:0;transition:width .3s}
.log{font-size:13px;color:var(--mute);white-space:pre-wrap;word-break:break-word}.err{color:var(--err)}.ok{color:var(--ok)}
a.dl{display:inline-block;background:var(--ok);color:#fff;text-decoration:none;padding:10px 18px;border-radius:10px;font-weight:600;margin-top:8px}
</style></head><body><main>
<h1>Truyện → EPUB</h1>
<p class="sub">Dán link truyện WordPress hoặc Wattpad (mỗi dòng một link), bấm chuyển, rồi tải file EPUB về đọc offline.</p>
<div class="card">
<textarea id="urls" placeholder="https://www.wattpad.com/story/123456-ten-truyen&#10;https://ten-truyen.wordpress.com/muc-luc/"></textarea>
<details><summary>Tuỳ chọn nâng cao</summary><div class="grid">
<div><label>Chế độ WordPress</label><select id="mode"><option value="auto">Tự nhận diện</option><option value="toc">Trang mục lục (nhiều chương)</option><option value="next">Chương đơn lẻ (đi theo nút "chương sau")</option></select></div>
<div><label>Số chương tối đa (để trống = tất cả)</label><input id="max" type="number" min="1"></div>
<div><label>Chỉ lấy link chứa chữ (lọc mục lục)</label><input id="contains" placeholder="vd: chuong"></div>
<div><label>Nghỉ giữa các chương (giây)</label><input id="delay" type="number" step="0.1" min="0" value="0.6"></div>
<div><label>Tên truyện (nếu muốn đổi)</label><input id="title"></div>
<div><label>Tác giả (nếu muốn đổi)</label><input id="author"></div>
</div></details>
<div class="row"><button id="go">Chuyển thành EPUB</button><span class="log" id="hint"></span></div>
</div>
<div id="jobs"></div>
</main>
<script>
const $=id=>document.getElementById(id);let ids=[],timer=null;
function render(jobs){
  $('jobs').innerHTML=jobs.map(j=>{
    const pct=j.total?Math.round(100*j.done/j.total):(j.status==='done'?100:0);
    let body='';
    if(j.status==='done')body=`<div class="ok">✓ ${j.chapters} chương · ${(j.size/1024).toFixed(0)} KB</div><a class="dl" href="/api/download/${j.id}">Tải ${esc(j.filename)}</a>`;
    else if(j.status==='error')body=`<div class="err">✗ ${esc(j.error)}</div>`;
    else body=`<div class="bar"><i style="width:${pct}%"></i></div><div class="log">${esc((j.log||[]).slice(-3).join('\n'))}</div><button class="ghost" onclick="cancel('${j.id}')">Huỷ</button>`;
    return `<div class="card job"><h3>${esc(j.title||j.url)}</h3><div class="u">${esc(j.url)}</div>${body}</div>`}).join('')}
function esc(s){return String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
async function poll(){
  const r=await fetch('/api/jobs?ids='+ids.join(','));const d=await r.json();render(d.jobs);
  if(d.jobs.every(j=>j.status==='done'||j.status==='error')){clearInterval(timer);timer=null;$('go').disabled=false}
}
async function cancel(id){await fetch('/api/cancel/'+id,{method:'POST'})}
$('go').onclick=async()=>{
  const urls=$('urls').value.split(/\s+/).filter(Boolean);
  if(!urls.length){$('hint').textContent='Hãy dán ít nhất một link.';return}
  $('hint').textContent='';$('go').disabled=true;
  const opts={mode:$('mode').value,max:$('max').value,contains:$('contains').value,delay:$('delay').value,title:$('title').value,author:$('author').value};
  const r=await fetch('/api/convert',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({urls,opts})});
  const d=await r.json();ids=d.jobs.map(j=>j.id);render(d.jobs);
  if(timer)clearInterval(timer);timer=setInterval(poll,1000)};
</script></body></html>
"""


def main():
    url = f"http://127.0.0.1:{PORT}"
    print(f"\n  Truyện → EPUB đang chạy tại {url}\n  (file EPUB cũng được lưu trong thư mục: {OUT_DIR})\n  Nhấn Ctrl+C để tắt.\n")
    if not os.environ.get("NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="0.0.0.0" if PUBLIC_MODE else "127.0.0.1", port=PORT, threaded=True)


if __name__ == "__main__":
    main()
