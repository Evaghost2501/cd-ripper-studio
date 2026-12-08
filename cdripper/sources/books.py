"""Book sources for audiobooks: Yes24 and Wendybook (Korea), Amazon US, Google Books.

Yes24 and Amazon have no public search API, so their normal search result pages are read.
That works as long as the sites keep their page layout and do not block the request
(Amazon in particular sometimes answers automated requests with a CAPTCHA page).
Google Books has a free official API and serves as a dependable fallback.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..core.metadata import AlbumMeta

BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

YES24_SEARCH = "https://www.yes24.com/product/search"
AMAZON_SEARCH = "https://www.amazon.com/s"
GOOGLE_BOOKS = "https://www.googleapis.com/books/v1/volumes"


class BlockedError(RuntimeError):
    """The site answered with a CAPTCHA / robot check instead of results."""


def _book(title, author, publisher, date, cover, source, url="") -> AlbumMeta:
    a = AlbumMeta(album=title.strip(), albumartist=author.strip(), label=publisher.strip(),
                  date=date, genre="Audiobook", source=source, cover_url=cover)
    a._book_url = url
    a._is_book = True
    return a


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


# ----------------------------------------------------------------------------- Yes24
def _yes24_date(text: str) -> str:
    """'2021년 03월 15일' / '2021년 03월' → '2021-03-15' / '2021-03'."""
    m = re.search(r"(\d{4})\s*년(?:\s*(\d{1,2})\s*월)?(?:\s*(\d{1,2})\s*일)?", text or "")
    if not m:
        return ""
    y, mo, d = m.groups()
    return "-".join([y] + [f"{int(x):02d}" for x in (mo, d) if x])


# role words after the names, possibly several stuck together ("글그림", "저 · 역")
_YES24_ROLE = re.compile(r"(?:\s*[·,]?\s*(?:저|글|그림|지음|원작|편저|편|엮음|역|옮김|감수|기획|사진|각색))+\s*$")


def parse_yes24(html: str, limit: int = 20) -> list[AlbumMeta]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    items = soup.select("#yesSchList > li") or soup.select("div.itemUnit")
    for item in items:
        name = item.select_one("a.gd_name")
        if not name:
            continue
        href = name.get("href", "")
        m = re.search(r"/Goods/(\d+)", href) or re.search(r"(\d{5,})", item.get("data-goods-no", ""))
        goods = m.group(1) if m else ""
        auth = item.select_one(".info_auth")
        # "생텍쥐페리 저 / 김화영 역" → first credit only (the author), role word removed
        first_credit = _clean(auth.get_text(" ") if auth else "").split("/")[0]
        author = _YES24_ROLE.sub("", first_credit).strip()       # "박세랑 글그림" → "박세랑"
        author = re.sub(r"\s*,\s*", ", ", author)               # "A ,  B" → "A, B"
        pub = item.select_one(".info_pub")
        date = item.select_one(".info_date")
        img = item.select_one("img")
        thumb = (img.get("data-original") or img.get("src") or "") if img else ""
        cover = f"https://image.yes24.com/goods/{goods}/XL" if goods else thumb
        out.append(_book(_clean(name.get_text()), author, _clean(pub.get_text() if pub else ""),
                         _yes24_date(date.get_text() if date else ""), cover, "Yes24",
                         urljoin("https://www.yes24.com", href)))
        if len(out) >= limit:
            break
    return out


def yes24_search(session, query: str, limit: int = 20) -> list[AlbumMeta]:
    # Yes24 only serves search results to a browser session: without its cookie the search URL
    # redirects to the home page. Visit the home page once to get the cookie, then search.
    if not any("yes24" in (c.domain or "") for c in session.cookies):
        session.get("https://www.yes24.com/", headers=BROWSER_HEADERS, timeout=15)
    r = session.get(YES24_SEARCH, params={"domain": "BOOK", "query": query},
                    headers={**BROWSER_HEADERS, "Referer": "https://www.yes24.com/"}, timeout=15)
    r.raise_for_status()
    if "/Main/default.aspx" in r.url:
        raise BlockedError("Yes24가 검색 요청을 첫 화면으로 돌려보냈습니다 (자동 요청 차단)")
    return parse_yes24(r.text, limit)


# ----------------------------------------------------------------------------- Amazon
_AMZ_SIZE = re.compile(r"\._[^/]*_\.(jpg|jpeg|png)$", re.I)
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _amazon_date(text: str) -> str:
    m = re.search(r"\b([A-Z][a-z]{2})[a-z]*\.? (\d{1,2}), (\d{4})", text or "")
    if m and m.group(1).lower() in _MONTHS:
        return f"{m.group(3)}-{_MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    m = re.search(r"\b(19|20)\d{2}\b", text or "")
    return m.group(0) if m else ""


def parse_amazon(html: str, limit: int = 20) -> list[AlbumMeta]:
    if "captcha" in html.lower() and "s-search-result" not in html:
        raise BlockedError("Amazon이 자동 검색을 막았습니다 (로봇 확인 페이지)")
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for item in soup.select('div[data-component-type="s-search-result"]'):
        asin = item.get("data-asin", "")
        h2 = item.select_one("h2")
        title = _clean(h2.get_text()) if h2 else ""
        if not title:
            continue
        img = item.select_one("img.s-image")
        thumb = img.get("src", "") if img else ""
        cover = _AMZ_SIZE.sub(r".\1", thumb)          # strip size suffix → original resolution
        row_text = _clean(item.get_text(" "))
        author = ""
        by = re.search(r"\bby\s+(.+?)(?:\s+\|\s+|\s{2,}|\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
                       r"[a-z]*\.? \d{1,2}, \d{4}|$)", row_text)
        if by:
            author = by.group(1).split(" and ")[0].strip(" ,")
        link = item.select_one("h2 a, a.a-link-normal[href*='/dp/']")
        url = urljoin("https://www.amazon.com", link.get("href", "")) if link else ""
        out.append(_book(title, author, "", _amazon_date(row_text), cover, "Amazon", url))
        out[-1]._asin = asin
        if len(out) >= limit:
            break
    return out


def amazon_search(session, query: str, limit: int = 20) -> list[AlbumMeta]:
    """Amazon answers automated requests unevenly: the same request gets a full result page one time
    and a ~2 KB stub without results the next. A stub is retried a couple of times."""
    import time
    last_status = 200
    for attempt in range(3):
        r = session.get(AMAZON_SEARCH, params={"k": query, "i": "stripbooks"}, headers=BROWSER_HEADERS,
                        timeout=15)
        last_status = r.status_code
        if r.status_code in (503, 429):
            time.sleep(1.0 + attempt)
            continue
        r.raise_for_status()
        res = parse_amazon(r.text, limit)
        if res or 's-search-result' in r.text or len(r.text) > 100_000:
            return res                      # real page (possibly with no matches)
        time.sleep(0.8 + attempt)           # stub page → try again
    raise BlockedError("Amazon이 자동 검색을 제한했습니다 (빈 페이지"
                       + (f", HTTP {last_status}" if last_status != 200 else "") + ")")


# ----------------------------------------------------------------------------- Google Books
def parse_google_books(data: dict, limit: int = 20) -> list[AlbumMeta]:
    out = []
    for it in data.get("items", [])[:limit]:
        v = it.get("volumeInfo", {})
        links = v.get("imageLinks", {})
        thumb = links.get("extraLarge") or links.get("large") or links.get("medium") or \
            links.get("thumbnail") or links.get("smallThumbnail") or ""
        thumb = thumb.replace("http://", "https://").replace("&edge=curl", "")
        if "zoom=" in thumb and not (links.get("extraLarge") or links.get("large")):
            thumb = re.sub(r"zoom=\d", "zoom=0", thumb)   # largest size Google Books serves
        title = v.get("title", "")
        if v.get("subtitle"):
            title += f": {v['subtitle']}"
        out.append(_book(title, ", ".join(v.get("authors", [])), v.get("publisher", ""),
                         v.get("publishedDate", ""), thumb, "Google Books", v.get("infoLink", "")))
    return out


def google_books_search(session, query: str, limit: int = 20) -> list[AlbumMeta]:
    r = session.get(GOOGLE_BOOKS, params={"q": query, "maxResults": min(limit, 40), "printType": "books"},
                    timeout=15)
    r.raise_for_status()
    return parse_google_books(r.json(), limit)


# ----------------------------------------------------------------------------- Wendybook (웬디북)
WENDY_BASE = "https://www.wendybook.com"


def _abs_url(u: str) -> str:
    u = (u or "").strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("/"):
        return WENDY_BASE + u
    return u


def parse_wendybook_search(html: str, limit: int = 20) -> list[AlbumMeta]:
    """Search result list: title, cover, product number, ISBN, binding. Author / publisher / date
    are only on the detail page (see parse_wendybook_detail)."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for row in soup.select("div.goods-type-row"):
        link = row.select_one("a.item-link[href*='/book/detail/']")
        img = row.select_one(".goods-image-wrap img")
        name = row.select_one(".name")
        if not link or not (img or name):
            continue
        m = re.search(r"/book/detail/(\d+)", link.get("href", ""))
        goods = m.group(1) if m else ""
        title = (img.get("alt") if img else "") or ""
        if not title and name:      # "[외국도서] Title (미국판)" → Title
            title = re.sub(r"^\[[^\]]*\]\s*", "", _clean(name.get_text()))
        isbn = ""
        isbn_box = row.select_one(".isbn")
        if isbn_box:
            mi = re.search(r"ISBN\s*:\s*([0-9Xx-]+)", isbn_box.get_text())
            isbn = mi.group(1) if mi else ""
        opt = row.select_one(".option")
        a = _book(_clean(title), "", "", "", _abs_url(img.get("src", "")) if img else "", "Wendybook",
                  _abs_url(link.get("href", "")))
        a.barcode = isbn
        a._goods_no = goods
        a._format = _clean(opt.get_text()) if opt else ""
        out.append(a)
        if len(out) >= limit:
            break
    return out


def parse_wendybook_detail(html: str) -> dict:
    """Detail page → {'authors': [...], 'publisher', 'date', 'isbn', 'title', 'cover'}."""
    soup = BeautifulSoup(html, "html.parser")
    info = {"authors": [], "publisher": "", "date": "", "isbn": "", "title": "", "cover": ""}
    for it in soup.select("div.item"):
        t, d = it.select_one(".item-title"), it.select_one(".item-desc")
        if not (t and d):
            continue
        key = _clean(t.get_text())
        if key == "작가":
            info["authors"] = [_clean(x.get_text()) for x in d.select("a")] or \
                [x.strip(" •,") for x in _clean(d.get_text()).split(",") if x.strip(" •,")]
        elif key == "출판사":
            a = d.select_one("a")
            info["publisher"] = _clean(a.get_text() if a else d.get_text()).strip(" •")
        elif key in ("출간일", "발행일", "출판일"):
            info["date"] = _clean(d.get_text())
        elif key == "ISBN":
            info["isbn"] = _clean(d.get_text())
    og_t = soup.select_one('meta[property="og:title"]')
    if og_t:
        info["title"] = re.sub(r"\s*-\s*웬디북\s*$", "", og_t.get("content", "")).strip()
    og_i = soup.select_one('meta[property="og:image"]')
    if og_i:
        info["cover"] = _abs_url(og_i.get("content", ""))
    return info


def wendybook_search(session, query: str, limit: int = 20, details: int = 8) -> list[AlbumMeta]:
    r = session.get(f"{WENDY_BASE}/search/result", params={"term": query}, headers=BROWSER_HEADERS, timeout=15)
    r.raise_for_status()
    res = parse_wendybook_search(r.text, limit)

    def fill(a):                     # author / publisher / date come from the detail page
        try:
            d = session.get(a._book_url, headers=BROWSER_HEADERS, timeout=15)
            d.raise_for_status()
            info = parse_wendybook_detail(d.text)
        except Exception:  # noqa: BLE001
            return
        a.albumartist = ", ".join(info["authors"])
        a.label = info["publisher"]
        a.date = info["date"]
        a.barcode = info["isbn"] or a.barcode
        a.cover_url = info["cover"] or a.cover_url
    import threading
    threads = [threading.Thread(target=fill, args=(a,)) for a in res[:details]]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return res


SEARCHERS = {"Yes24": yes24_search, "Wendybook": wendybook_search, "Amazon": amazon_search,
             "Google Books": google_books_search}
