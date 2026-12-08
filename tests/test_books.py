"""Book sources (audiobooks). Fixtures mimic the structure of the real result pages / API."""
import os

import pytest

from cdripper.sources import books, web

YES24_HTML = """
<ul id="yesSchList">
 <li data-goods-no="123456789">
  <div class="itemUnit">
   <div class="item_img"><a href="/Product/Goods/123456789">
     <img class="lazy" data-original="https://image.yes24.com/goods/123456789/M" src="blank.gif"></a></div>
   <div class="item_info">
    <div class="info_row info_name"><a class="gd_name" href="/Product/Goods/123456789">어린 왕자</a></div>
    <div class="info_row info_pubGrp">
      <span class="authPub info_auth"><a href="#">생텍쥐페리</a> 저 / <a href="#">김화영</a> 역</span>
      <span class="authPub info_pub"><a href="#">문학동네</a></span>
      <span class="authPub info_date">2007년 05월 21일</span>
    </div>
   </div>
  </div>
 </li>
 <li data-goods-no="987">
  <div class="itemUnit"><div class="item_info">
    <a class="gd_name" href="/Product/Goods/987">세이노의 가르침</a>
    <span class="authPub info_auth">세이노 글</span><span class="authPub info_pub">데이원</span>
    <span class="authPub info_date">2023년 03월</span></div></div>
 </li>
</ul>"""

AMAZON_HTML = """
<div data-component-type="s-search-result" data-asin="0156012197">
  <img class="s-image" src="https://m.media-amazon.com/images/I/71OZY035QKL._AC_UY218_.jpg">
  <h2><a class="a-link-normal" href="/Little-Prince/dp/0156012197"><span>The Little Prince</span></a></h2>
  <div class="a-row"><span>by </span><a>Antoine de Saint-Exupéry</a> <span>and Richard Howard</span>
    <span> | </span><span>May 15, 2000</span></div>
</div>
<div data-component-type="s-search-result" data-asin="X2">
  <img class="s-image" src="https://m.media-amazon.com/images/I/41abc._SY300_.png">
  <h2><span>Audio Book Two</span></h2>
  <div class="a-row"><span>by </span><a>Jane Doe</a>  <span>2019</span></div>
</div>"""


def test_parse_yes24():
    r = books.parse_yes24(YES24_HTML)
    assert len(r) == 2                                    # no duplicates
    a = r[0]
    assert (a.album, a.albumartist, a.label, a.date) == ("어린 왕자", "생텍쥐페리", "문학동네", "2007-05-21")
    assert a.cover_url == "https://image.yes24.com/goods/123456789/XL"   # large cover
    assert a.genre == "Audiobook" and a.source == "Yes24" and a._is_book and not a.tracks
    assert (r[1].albumartist, r[1].date) == ("세이노", "2023-03")


def test_parse_amazon():
    r = books.parse_amazon(AMAZON_HTML)
    assert [x.album for x in r] == ["The Little Prince", "Audio Book Two"]
    assert r[0].albumartist == "Antoine de Saint-Exupéry" and r[0].date == "2000-05-15"
    assert r[0].cover_url == "https://m.media-amazon.com/images/I/71OZY035QKL.jpg"   # original size
    assert r[1].cover_url.endswith("/41abc.png") and r[1].date == "2019"


def test_amazon_captcha_is_reported():
    with pytest.raises(books.BlockedError):
        books.parse_amazon("<html><form action='/errors/validateCaptcha'>Enter the characters "
                           "you see below (captcha)</form></html>")


def test_parse_google_books():
    data = {"items": [{"volumeInfo": {
        "title": "The Little Prince", "subtitle": "Audiobook", "authors": ["Antoine de Saint-Exupéry"],
        "publisher": "HMH", "publishedDate": "2000-06-29",
        "imageLinks": {"thumbnail": "http://books.google.com/books/content?id=X&printsec=frontcover&img=1"
                                    "&zoom=1&edge=curl&source=gbs_api"}}}]}
    [a] = books.parse_google_books(data)
    assert (a.album, a.albumartist, a.label, a.date) == ("The Little Prince: Audiobook",
                                                         "Antoine de Saint-Exupéry", "HMH", "2000-06-29")
    assert a.cover_url.startswith("https://") and "zoom=0" in a.cover_url and "edge=curl" not in a.cover_url


def test_search_all_includes_books(monkeypatch):
    calls = {}

    def fake_search(name):
        def f(session, term, limit=20):
            calls[name] = term
            return [books._book(f"{name} book", "A", "P", "2020", "", name)]
        return f
    monkeypatch.setattr(books, "SEARCHERS", {n: fake_search(n) for n in ("Yes24", "Amazon", "Google Books")})
    res = web.search_all("생텍쥐페리", "어린 왕자", sources=("Yes24", "Amazon", "Google Books"))
    assert {a.source for a in res} == {"Yes24", "Amazon", "Google Books"}
    assert calls["Yes24"] == "생텍쥐페리 어린 왕자"


def test_book_result_applies_album_fields_and_audiobook(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("CDRIPPER_FAKE", "1")
    from cdripper.gui import main_window as mw
    monkeypatch.setattr(mw.MainWindow, "lookup_disc", lambda self, manual=False: None)
    monkeypatch.setattr(mw.MainWindow, "load_disc", lambda self: None)
    w = mw.MainWindow()
    d = w.drive()
    w._disc_loaded((d.read_toc(), d.read_cdtext()))
    titles = [t.title for t in w.album.tracks]
    w.apply_album(books.parse_yes24(YES24_HTML)[0], replace=True)
    assert (w.album.album, w.album.albumartist, w.album.label) == ("어린 왕자", "생텍쥐페리", "문학동네")
    assert w.album.genre == "Audiobook" and w.genre_btns["Audiobook"].isChecked()
    assert [t.title for t in w.album.tracks] == titles      # track titles untouched
    w.close()


def test_label_preset_button(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("CDRIPPER_FAKE", "1")
    from PySide6.QtWidgets import QPushButton
    from cdripper.gui import main_window as mw
    monkeypatch.setattr(mw.MainWindow, "lookup_disc", lambda self, manual=False: None)
    monkeypatch.setattr(mw.MainWindow, "load_disc", lambda self: None)
    w = mw.MainWindow()
    btn = next(b for b in w._rip_page.findChildren(QPushButton) if b.text() == "JYbooks")
    btn.click()
    assert w.album.label == "JYbooks" and w.album_edits["label"].text() == "JYbooks"
    w.close()


def test_book_author_goes_to_album_artist_author_and_tracks(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("CDRIPPER_FAKE", "1")
    from cdripper.gui import main_window as mw
    monkeypatch.setattr(mw.MainWindow, "lookup_disc", lambda self, manual=False: None)
    monkeypatch.setattr(mw.MainWindow, "load_disc", lambda self: None)
    w = mw.MainWindow()
    d = w.drive()
    w._disc_loaded((d.read_toc(), {}))
    # something was typed before (auto-filled into the tracks); one track has its own artist
    w.album_edits["albumartist"].setText("Unknown"); w._album_edited("albumartist", "Unknown")
    w.album.tracks[3].artist = "Guest Singer"
    book = books.parse_yes24(YES24_HTML)[0]                 # 생텍쥐페리 / 어린 왕자
    w._fill_empty_only = True                               # even in "fill blanks only" mode
    w._lookup_done([book])
    assert w.album.albumartist == "생텍쥐페리"
    assert w.album_edits["albumartist"].text() == "생텍쥐페리"
    assert w._albumartist_label.text() == "앨범 아티스트 · 작가"   # genre switched to Audiobook
    assert [t.artist for t in w.album.tracks] == ["생텍쥐페리"] * 3 + ["Guest Singer"]
    w.close()


FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def test_parse_wendybook_search_and_detail():
    html = open(os.path.join(FIX, "wendybook_search.html"), encoding="utf-8").read()
    r = books.parse_wendybook_search(html)
    assert len(r) == 3
    a = next(x for x in r if x._goods_no == "5004")        # result order on the site changes
    assert a.album == "Brown Bear, Brown Bear, What Do You See?" and a.source == "Wendybook"
    assert a.barcode == "9780805047905" and a._format == "Board book" and a._goods_no == "5004"
    assert a.cover_url == "https://img.wendybook.com/image_main/img500/5004_l.jpg"
    assert a._book_url == "https://www.wendybook.com/book/detail/5004"
    assert a.genre == "Audiobook" and a._is_book
    d = books.parse_wendybook_detail(open(os.path.join(FIX, "wendybook_detail.html"), encoding="utf-8").read())
    assert d["authors"] == ["Eric Carle", "Bill Martin Jr."]
    assert (d["publisher"], d["date"], d["isbn"]) == ("Henry Holt & Company", "1996-09-15", "9780805047905")
    assert d["title"] == "Brown Bear, Brown Bear, What Do You See?"
    assert d["cover"].startswith("https://img.wendybook.com/")


def test_wendybook_search_fills_author_from_detail():
    search = open(os.path.join(FIX, "wendybook_search.html"), encoding="utf-8").read()
    detail = open(os.path.join(FIX, "wendybook_detail.html"), encoding="utf-8").read()
    asked = []

    class R:
        def __init__(self, text): self.text = text
        def raise_for_status(self): pass

    class S:
        def get(self, url, params=None, **k):
            asked.append((url, params))
            return R(search if "/search/" in url else detail)
    res = books.wendybook_search(S(), "Brown Bear", details=2)
    assert asked[0] == ("https://www.wendybook.com/search/result", {"term": "Brown Bear"})
    assert res[0].albumartist == "Eric Carle, Bill Martin Jr." and res[0].label == "Henry Holt & Company"
    assert res[0].date == "1996-09-15"                     # (every detail request gets the 5004 page)
    assert res[2].albumartist == ""                       # beyond `details`: list data only


def test_wendybook_is_a_search_source(tmp_path, monkeypatch):
    import json
    assert "Wendybook" in web.BOOK_SOURCES and "Wendybook" in books.SEARCHERS
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from cdripper.core.settings import Settings, config_dir
    with open(os.path.join(config_dir(), "settings.json"), "w") as f:   # saved before Wendybook existed
        json.dump({"settings_version": 2, "search_sources": ["MusicBrainz", "Yes24"]}, f)
    assert Settings.load().search_sources == ["MusicBrainz", "Yes24", "Wendybook"]


def test_yes24_role_words_removed():
    html = """<ul id="yesSchList">
      <li><a class="gd_name" href="/Product/Goods/1">A</a><span class="info_auth"> 박세랑  글그림 </span></li>
      <li><a class="gd_name" href="/Product/Goods/2">B</a><span class="info_auth"> 교집합 연구소 ,  권태형 ,  주단  글</span></li>
      <li><a class="gd_name" href="/Product/Goods/3">C</a><span class="info_auth"> 최태성  글/ 류경은  그림</span></li>
    </ul>"""
    assert [a.albumartist for a in books.parse_yes24(html)] == ["박세랑", "교집합 연구소, 권태형, 주단", "최태성"]


def test_yes24_visits_home_first_for_the_cookie():
    calls = []

    class Cookie:
        domain = ".yes24.com"

    class R:
        url = "https://www.yes24.com/product/search?query=x"
        text = "<ul id='yesSchList'></ul>"
        def raise_for_status(self): pass

    class S:
        cookies = []
        def get(self, url, params=None, headers=None, **k):
            calls.append(url)
            if url == "https://www.yes24.com/":
                S.cookies = [Cookie()]
            return R()
    books.yes24_search(S(), "x")
    books.yes24_search(S(), "y")
    assert calls == ["https://www.yes24.com/", books.YES24_SEARCH, books.YES24_SEARCH]


def test_amazon_stub_page_is_retried_then_reported(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    pages = []

    class R:
        status_code = 200
        def __init__(self, text): self.text = text
        def raise_for_status(self): pass

    class S:
        def get(self, url, **k):
            return R(pages.pop(0))
    pages[:] = ["<html>stub</html>", AMAZON_HTML]                # stub first, real page on the retry
    assert [a.album for a in books.amazon_search(S(), "x")] == ["The Little Prince", "Audio Book Two"]
    pages[:] = ["<html>stub</html>"] * 3
    with pytest.raises(books.BlockedError):
        books.amazon_search(S(), "x")
